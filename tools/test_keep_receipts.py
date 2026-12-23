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
import threading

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
        body = site["body"].encode()
        self.send_response(200 if site["status"] == 302 else site["status"])
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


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
    server.shutdown()
    print("\n%s" % ("all assertions passed." if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
