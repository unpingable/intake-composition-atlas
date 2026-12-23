#!/usr/bin/env python3
"""Keep a local copy of every receipt source, and say what changed since last time.

Each receipt's URL is saved into a Stacks library (a separate local tool; its
`stacks` command must be on PATH or named with --stacks). Stacks keeps the bytes
as received and adds a version when they differ, so a receipt can still be read,
searched and compared after the source moves or changes.

This reports; it never edits a receipt or a case. What a changed or missing source
means for an edge is a human decision (METHODOLOGY.md, "Sweep and currency
protocol"). Copies stay in the library, outside this repository.

Usage:
    python tools/keep_receipts.py --library ~/atlas-evidence            # all receipts
    python tools/keep_receipts.py --library ~/atlas-evidence r-ta-sorn  # some

States, each compared with what this tool last reported for the receipt:
    kept            first report of this source
    identical       same bytes
    page changed    different bytes, same extracted text
    TEXT CHANGED    different text; the line says how to see the difference
    OTHER SITE      another host answered (a block page, a login, a moved page), so
                    what was saved is probably not the source
    SAME BYTES      another address gave exactly these bytes (often a block page), so
                    what was saved may not be the source
    UNREACHABLE     not fetched; says whether an earlier copy is held
    BAD RECEIPT     the file cannot be used: no id, no web address, or not YAML
    DUPLICATE ID    several files use one id; every one of them is still checked
    FAILED          checking this receipt went wrong; the rest are still checked

What was reported is written to keep-receipts.json in the library, after the line is
printed, so a run that is stopped reports the same change again. OTHER SITE and
SAME BYTES are never taken as the copy to compare with. One run at a time may use a
library; a second one stops at once.

FederalRegister.gov turns programs away, so its documents are fetched from GovInfo,
which publishes the official PDF of the same document.

Exit code: 0 nothing to review, 1 something in capitals above, 2 usage or setup error.
"""
import argparse
import fcntl
import glob
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

try:
    import yaml
except ImportError:
    sys.stderr.write("error: PyYAML required (pip install -r tools/requirements.txt)\n")
    sys.exit(2)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Stacks:
    def __init__(self, command, library):
        self.base = [command] + (["-L", library] if library else [])
        self.shown = " ".join(self.base)

    def run(self, *args):
        return subprocess.run(self.base + list(args), capture_output=True, text=True)

    def text(self, item, version):
        got = self.run("show", item, "--text", "--version", str(version))
        return got.stdout if got.returncode == 0 else None

    def held(self, item):
        """The record of a held item, by id or URL, or None."""
        got = self.run("show", item, "--json")
        return json.loads(got.stdout) if got.returncode == 0 else None


def source_url(url):
    """Where to fetch a receipt's source: GovInfo's PDF for a Federal Register document."""
    m = re.match(r"https://www\.federalregister\.gov/documents/(\d{4})/(\d\d)/(\d\d)/([\w-]+)/", url)
    return "https://www.govinfo.gov/content/pkg/FR-%s-%s-%s/pdf/%s.pdf" % m.groups() if m else url


def host(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def version_with(record, sha):
    return next((v for v in record["versions"] if v["sha256"] == sha), None) if record else None


def usable(receipt):
    """Why a receipt file cannot be checked, or None."""
    if not isinstance(receipt, dict):
        return "not a receipt record"
    if receipt.get("id") in (None, ""):
        return "no id"
    url = receipt.get("url")
    if not isinstance(url, str) or not re.match(r"https?://[^/\s]", url):
        return "no web address in url: %r" % (url,)
    return None


def keep(stacks, receipt, last):
    """Save one receipt's source and compare it with `last`, the copy last reported.

    Returns (state, detail, needs_review, copy to compare with next time or None)."""
    url = source_url(receipt["url"].strip())
    got = stacks.run("save", url, "--no-resources", "--tag", str(receipt["id"]), "--json")
    try:
        row = json.loads(got.stdout)[0]
    except (ValueError, IndexError, KeyError):
        row = {"status": "error", "error": (got.stderr.strip() or "no answer from stacks").splitlines()[-1]}

    if row["status"] == "error":
        if last:
            copy = version_with(stacks.held(last["item"]), last["sha256"])
        else:
            record = stacks.held(url)
            copy = record["versions"][-1] if record else None
        copy = "copy of %s held" % copy["acquired_at"][:10] if copy else "NO COPY HELD"
        return "UNREACHABLE", "%s; %s" % (row["error"], copy), True, None

    record = stacks.held(row["id"])
    sighting = record["provenance"][-1]  # the save just made
    sha, source = sighting["sha256"], sighting["source"]
    now = version_with(record, sha)
    final = source.get("final_url") or url
    if host(final) != host(url):
        return "OTHER SITE", "%s answered for %s; saved as %s" % (host(final), host(url), row["id"]), True, None
    others = sorted({e["source"]["url"] for e in record["provenance"]
                     if e.get("sha256") == sha and e["source"].get("url")} - {source.get("url")})
    if others:
        return "SAME BYTES", "%s also gave these bytes; saved as %s" % (", ".join(others), row["id"]), True, None

    copy = {"url": url, "item": row["id"], "sha256": sha}
    if last:
        old_record = stacks.held(last["item"])
        old = version_with(old_record, last["sha256"])
        if last["sha256"] == sha:
            return "identical", row["id"], False, copy
        if old is None:
            return "TEXT CHANGED", "%s; the copy last reported is no longer in the library" % row["id"], True, copy
    else:
        # Never reported. Other versions mean a change that nobody was told about.
        old_record = record
        old = next((v for v in reversed(record["versions"]) if v["sha256"] != sha
                    and host(v["source"].get("final_url") or url) == host(url)), None)
        if old is None:
            return "kept", row["id"], False, copy

    before, after = stacks.text(old_record["id"], old["n"]), stacks.text(record["id"], now["n"])
    if before is not None and before == after:
        return "page changed", row["id"], False, copy
    if old_record["id"] == record["id"]:
        how = "%s diff %s %d %d" % (stacks.shown, record["id"], old["n"], now["n"])
    else:
        how = "compare %s v%d with %s v%d" % (old_record["id"], old["n"], record["id"], now["n"])
    return "TEXT CHANGED", how, True, copy


def load_receipts(directory):
    """([(file name, receipt)], [(state, name, detail)] for what is wrong with the files)."""
    receipts, problems, names = [], [], {}
    for path in sorted(glob.glob(os.path.join(directory, "*.yaml")) + glob.glob(os.path.join(directory, "*.yml"))):
        name = os.path.basename(path)
        try:
            with open(path, encoding="utf-8") as f:
                receipt = yaml.safe_load(f)
            wrong = usable(receipt)
        except (OSError, ValueError, yaml.YAMLError) as e:
            wrong = " ".join(str(e).split())
        if wrong:
            problems.append(("BAD RECEIPT", name, wrong))
            continue
        receipts.append((name, receipt))
        names.setdefault(str(receipt["id"]), []).append(name)
    problems += [("DUPLICATE ID", rid, ", ".join(files)) for rid, files in names.items() if len(files) > 1]
    return receipts, problems


def read_ledger(path):
    """{receipt file: copy last reported}. Raises ValueError for anything else."""
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        ledger = json.load(f)
    if not isinstance(ledger, dict):
        raise ValueError("not a record of reported receipts")
    for name, copy in ledger.items():
        if not isinstance(copy, dict) or not all(isinstance(copy.get(k), str) for k in ("url", "item", "sha256")):
            raise ValueError("the entry for %s is not usable" % name)
    return ledger


def write_ledger(path, ledger):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(path + ".tmp", path)


def say(state, name, detail):
    print("%-13s %-20s %s" % (state, name, detail), flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("ids", nargs="*", help="receipt ids (default: all)")
    ap.add_argument("--library", help="Stacks library directory (default: Stacks' own default)")
    ap.add_argument("--receipts", default=os.path.join(REPO, "receipts"))
    ap.add_argument("--stacks", default="stacks", help="the stacks command")
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between fetches")
    args = ap.parse_args()

    receipts, problems = load_receipts(args.receipts)
    for problem in problems:
        say(*problem)
    unknown = sorted(set(args.ids) - {str(r["id"]) for _, r in receipts})
    if unknown:
        ap.error("no such receipt: %s" % ", ".join(unknown))
    if not receipts and not problems:
        ap.error("no receipts found")
    wanted = [(name, r) for name, r in receipts if not args.ids or str(r["id"]) in args.ids]

    library = os.path.abspath(os.path.expanduser(args.library)) if args.library else None
    stacks = Stacks(args.stacks, library)
    try:
        ready = stacks.run("init") if library and not os.path.isdir(library) else stacks.run("--version")
    except OSError as e:
        ap.error("cannot run %s: %s" % (args.stacks, e))
    if ready.returncode != 0:
        ap.error("stacks failed: %s" % ready.stderr.strip())

    # Kept per file: two receipts may cite one address, and each is reported on its own.
    root = library or os.environ.get("STACKS_LIBRARY") or os.path.expanduser("~/Stacks")
    try:
        # Held until this process ends, however it ends. The file stays; only the lock matters.
        lock = open(os.path.join(root, "keep-receipts.lock"), "a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        ap.error("another run is using %s; try again when it has finished" % root)
    except OSError as e:
        ap.error("cannot lock %s: %s" % (root, e))
    ledger_path = os.path.join(root, "keep-receipts.json")
    try:
        ledger = read_ledger(ledger_path)
    except (OSError, ValueError) as e:
        ap.error("cannot read %s: %s" % (ledger_path, e))

    review = len(problems)
    for n, (name, receipt) in enumerate(wanted):
        if n:
            time.sleep(args.pause)
        last = ledger.get(name)
        if last and last["url"] != source_url(receipt["url"].strip()):
            last = None  # the receipt now cites something else
        try:
            state, detail, needs_review, copy = keep(stacks, receipt, last)
        except Exception as e:  # one receipt must not stop the others from being checked
            state, detail, needs_review, copy = "FAILED", "%s: %s" % (type(e).__name__, e), True, None
        review += needs_review
        say(state, str(receipt["id"]), detail)
        if copy and copy != last:
            ledger[name] = copy
            write_ledger(ledger_path, ledger)
    print("\n%d receipt(s) checked, %d to review." % (len(wanted), review))
    return 1 if review else 0


if __name__ == "__main__":
    sys.exit(main())
