#!/usr/bin/env python3
"""End-to-end check of keep_receipts.py: a real Stacks library, a loopback web server.

Needs the `stacks` command (on PATH, or named by STACKS); says so and exits 0 without it.
"""
import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time

from keep_receipts import source_url

HERE = os.path.dirname(os.path.abspath(__file__))
STACKS = os.environ.get("STACKS") or shutil.which("stacks")
PAGE = "<html><head><title>Notice</title><!-- %s --></head><body><h1>Notice</h1><p>The agency %s disclose the records to the other agency for matching.</p></body></html>"
site = {"status": 200, "body": PAGE % ("a", "may")}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if site["status"] == 302 and self.headers["Host"].startswith("127."):
            self.send_response(302)
            self.send_header("Location", "http://localhost:%d/blocked" % self.server.server_port)
            self.end_headers()
            return
        body = site.get(self.path, site["body"]).encode()
        self.send_response(200 if site["status"] == 302 else site["status"])
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def scenario(tmp, name, base, files):
    """A fresh library and receipt directory; returns a function that runs the tool."""
    root = os.path.join(tmp, name)
    os.makedirs(os.path.join(root, "receipts"))
    for file_name, text in files.items():
        with open(os.path.join(root, "receipts", file_name), "w", encoding="utf-8") as f:
            f.write(text.replace("BASE", base))

    def run(stacks=STACKS):
        got = subprocess.run([sys.executable, os.path.join(HERE, "keep_receipts.py"), "--stacks", stacks,
                              "--library", os.path.join(root, "lib"), "--receipts", os.path.join(root, "receipts"),
                              "--pause", "0"], capture_output=True, text=True)
        return got.returncode, got.stdout + got.stderr
    return run


def nothing_is_lost(tmp, base):
    """(name, passed, output) for each way a receipt could be lost or skipped."""
    one = {"a.yaml": "id: r-a\nurl: BASE/a\n"}

    run = scenario(tmp, "revert", base, one)
    site["/a"] = PAGE % ("a", "may")
    run()
    site["/a"] = PAGE % ("a", "shall")
    run()
    site["/a"] = PAGE % ("a", "may")
    code, out = run()
    yield "text that changes back is a change", code == 1 and "TEXT CHANGED" in out and " 2 1" in out, out
    code, out = run()
    yield "and is reported once", code == 0 and "identical" in out, out

    run = scenario(tmp, "killed", base, one)
    run()
    site["/a"] = PAGE % ("a", "must never")
    wrapper = os.path.join(tmp, "stacks-then-kill")
    with open(wrapper, "w", encoding="utf-8") as f:
        f.write(textwrap.dedent("""\
            #!%s
            import os, signal, subprocess, sys
            code = subprocess.run([%r] + sys.argv[1:]).returncode
            if "save" in sys.argv:
                os.kill(os.getppid(), signal.SIGKILL)
            sys.exit(code)
            """) % (sys.executable, STACKS))
    os.chmod(wrapper, 0o755)
    code, out = run(wrapper)
    yield "the run was killed before it reported", code == -9 and "CHANGED" not in out, out
    code, out = run()
    yield "a change saved by a killed run is still reported", code == 1 and "TEXT CHANGED" in out, out

    run = scenario(tmp, "blocked", base, {"x.yaml": "id: r-x\nurl: BASE/x\n", "y.yaml": "id: r-y\nurl: BASE/y\n"})
    site["/x"] = site["/y"] = "<html><title>Access denied</title><p>Request blocked.</p></html>"
    code, out = run()
    yield "one page for two addresses is flagged", code == 1 and "SAME BYTES    r-y" in out, out
    code, out = run()
    yield "for both of them on the next run", code == 1 and out.count("SAME BYTES") == 2, out
    site["/y"] = PAGE % ("y", "could")
    code, out = run()
    yield "until the real page arrives", "kept          r-y" in out and "SAME BYTES    r-x" in out, out

    run = scenario(tmp, "shared", base, {"a.yaml": "id: r-1\nurl: BASE/s\n", "b.yaml": "id: r-2\nurl: BASE/s\n"})
    run()
    code, out = run()
    yield "two receipts may cite one address", code == 0 and out.count("identical") == 2, out
    site["/s"] = PAGE % ("s", "shall")
    code, out = run()
    yield "and both hear of a change", out.count("TEXT CHANGED") == 2, out

    run = scenario(tmp, "bad", base, {
        "a.yaml": "id: r-same\nurl: BASE/p\n", "b.yaml": "id: r-same\nurl: BASE/q\n", "c.yaml": "id: r-c\nurl:\n",
        "d.yaml": "id: [\n", "e.yaml": "url: BASE/e\n", "z.yml": "id: r-z\nurl: BASE/z\n"})
    site.update({"/p": PAGE % ("p", "may"), "/q": PAGE % ("q", "may"), "/z": PAGE % ("z", "may")})
    code, out = run()
    yield "bad files are named", all("BAD RECEIPT   %s.yaml" % c in out for c in "cde"), out
    yield "a repeated id is named and both files are checked", \
        "DUPLICATE ID  r-same" in out and "a.yaml, b.yaml" in out and out.count("kept          r-same") == 2, out
    yield "and the receipts after them are checked", code == 1 and "kept          r-z" in out, out


def one_run_at_a_time(tmp, base):
    """(name, passed, output) for a second run, a killed run and a damaged ledger."""
    run = scenario(tmp, "locked", base, {"a.yaml": "id: r-a\nurl: BASE/l\n"})
    root = os.path.join(tmp, "locked")
    run()
    ledger = os.path.join(root, "lib", "keep-receipts.json")
    with open(ledger, "rb") as f:
        good = f.read()
    started = os.path.join(root, "started")
    wrapper = os.path.join(root, "slow-stacks")
    with open(wrapper, "w", encoding="utf-8") as f:
        f.write("#!%s\nimport sys, time\nif 'save' in sys.argv:\n    open(%r, 'w').close()\n    time.sleep(20)\n"
                % (sys.executable, started))
    os.chmod(wrapper, 0o755)
    first = subprocess.Popen([sys.executable, os.path.join(HERE, "keep_receipts.py"), "--stacks", wrapper,
                              "--library", os.path.join(root, "lib"), "--receipts", os.path.join(root, "receipts")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while not os.path.exists(started) and time.monotonic() < deadline:
            time.sleep(0.05)
        code, out = run()
        with open(ledger, "rb") as f:
            same = f.read() == good
        yield "a second run stops at once", code == 2 and "another run is using" in out and same, out
    finally:
        first.kill()
        first.wait()
    code, out = run()  # the killed run's own stacks command is still asleep
    yield "a killed run leaves no lock behind", code == 0 and "identical" in out, out

    for text in ("{", "[]", "null", '{"a.yaml": null}', '{"a.yaml": {"item": "u1", "sha256": "0"}}'):
        with open(ledger, "w", encoding="utf-8") as f:
            f.write(text)
        code, out = run()
        with open(ledger, encoding="utf-8") as f:
            same = f.read() == text
        yield "a ledger holding %s is refused" % text, \
            code == 2 and "cannot read" in out and "Traceback" not in out and same, out


def main():
    if not STACKS:
        print("SKIPPED: the stacks command is not installed (set STACKS=/path/to/stacks)")
        return 0
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        receipts = os.path.join(tmp, "receipts")
        os.mkdir(receipts)
        path = os.path.join(receipts, "r-test.yaml")
        with open(path, "w", encoding="utf-8") as f:
            f.write("id: r-test\nkind: sorn\nurl: http://127.0.0.1:%d/notice\nretrieved: 2026-06-12\nbasis: test\n"
                    % server.server_port)
        original = open(path, "rb").read()

        def step(name, expect_code, *expected):
            nonlocal failed
            got = subprocess.run([sys.executable, os.path.join(HERE, "keep_receipts.py"), "--stacks", STACKS,
                                  "--library", os.path.join(tmp, "lib"), "--receipts", receipts, "--pause", "0"],
                                 capture_output=True, text=True)
            ok = got.returncode == expect_code and all(e in got.stdout for e in expected)
            failed += not ok
            print("%s %s" % ("ok  " if ok else "FAIL", name))
            if not ok:
                print(got.returncode, got.stdout, got.stderr)

        site["status"] = 403
        step("a refused first fetch says no copy is held", 1, "UNREACHABLE", "403", "NO COPY HELD")
        site["status"] = 200
        step("first copy is kept", 0, "kept ")
        step("same bytes are identical", 0, "identical ")
        site["body"] = PAGE % ("b", "may")
        step("markup noise is not a text change", 0, "page changed ")
        site["body"] = PAGE % ("b", "shall")
        step("a changed word is reported with the diff command", 1, "TEXT CHANGED ", " diff ")
        site["status"] = 404
        step("a dead link says which copy is held", 1, "UNREACHABLE", "404", "copy of 20")
        site["status"], site["body"] = 302, "<html><title>Request Access</title><p>Programs are not served here.</p></html>"
        step("a block page on another host is not taken for the source", 1, "OTHER SITE", "localhost answered")
        ok = source_url("https://www.federalregister.gov/documents/2026/04/17/2026-07514/privacy-act") == \
            "https://www.govinfo.gov/content/pkg/FR-2026-04-17/pdf/2026-07514.pdf"
        failed += not ok
        print("%s Federal Register documents are fetched from GovInfo" % ("ok  " if ok else "FAIL"))
        ok = open(path, "rb").read() == original
        failed += not ok
        print("%s the receipt file is never edited" % ("ok  " if ok else "FAIL"))
        site["status"] = 200
        base = "http://127.0.0.1:%d" % server.server_port
        for name, ok, out in [*nothing_is_lost(tmp, base), *one_run_at_a_time(tmp, base)]:
            failed += not ok
            print("%s %s" % ("ok  " if ok else "FAIL", name))
            if not ok:
                print(out)
    server.shutdown()
    print("\n%s" % ("all assertions passed." if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
