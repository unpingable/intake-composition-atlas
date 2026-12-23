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

States:
    kept            first copy
    identical       same bytes as the copy held
    page changed    different bytes, same extracted text
    TEXT CHANGED    different text; the line says how to see the difference
    OTHER SITE      another host answered (a block page, a login, a moved page), so
                    what was saved is probably not the source
    UNREACHABLE     not fetched; says whether an earlier copy is held

FederalRegister.gov turns programs away, so its documents are fetched from GovInfo,
which publishes the official PDF of the same document.

Exit code: 0 nothing to review, 1 something in capitals above, 2 usage or setup error.
"""
import argparse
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


def keep(stacks, receipt):
    """Save one receipt's source. Returns (state, detail, needs_review)."""
    url = source_url(receipt["url"])
    got = stacks.run("save", url, "--no-resources", "--tag", receipt["id"], "--json")
    try:
        row = json.loads(got.stdout)[0]
    except (ValueError, IndexError, KeyError):
        row = {"status": "error", "error": (got.stderr.strip() or "no answer from stacks").splitlines()[-1]}

    if row["status"] == "error":
        held = stacks.held(url)
        copy = "copy of %s held" % held["versions"][-1]["acquired_at"][:10] if held else "NO COPY HELD"
        return "UNREACHABLE", "%s; %s" % (row["error"], copy), True
    final = stacks.held(row["id"])["versions"][row["version"] - 1]["source"].get("final_url") or url
    if host(final) != host(url):
        return "OTHER SITE", "%s answered for %s; saved as %s" % (host(final), host(url), row["id"]), True
    if row["status"] == "new":
        return "kept", row["id"], False
    if row["status"] == "duplicate":
        return "identical", row["id"], False

    item, now = row["id"], row["version"]
    before, after = stacks.text(item, now - 1), stacks.text(item, now)
    if before is not None and before == after:
        return "page changed", item, False
    return "TEXT CHANGED", "%s diff %s %d %d" % (stacks.shown, item, now - 1, now), True


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("ids", nargs="*", help="receipt ids (default: all)")
    ap.add_argument("--library", help="Stacks library directory (default: Stacks' own default)")
    ap.add_argument("--receipts", default=os.path.join(REPO, "receipts"))
    ap.add_argument("--stacks", default="stacks", help="the stacks command")
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between fetches")
    args = ap.parse_args()

    receipts = {}
    for path in sorted(glob.glob(os.path.join(args.receipts, "*.yaml"))):
        with open(path, encoding="utf-8") as f:
            receipt = yaml.safe_load(f)
        receipts[receipt["id"]] = receipt
    unknown = [i for i in args.ids if i not in receipts]
    if unknown or not receipts:
        ap.error("no such receipt: %s" % ", ".join(unknown) if unknown else "no receipts found")

    library = os.path.abspath(os.path.expanduser(args.library)) if args.library else None
    stacks = Stacks(args.stacks, library)
    try:
        ready = stacks.run("init") if library and not os.path.isdir(library) else stacks.run("--version")
    except OSError as e:
        ap.error("cannot run %s: %s" % (args.stacks, e))
    if ready.returncode != 0:
        ap.error("stacks failed: %s" % ready.stderr.strip())

    review = 0
    for n, rid in enumerate(args.ids or receipts):
        if n:
            time.sleep(args.pause)
        state, detail, needs_review = keep(stacks, receipts[rid])
        review += needs_review
        print("%-13s %-20s %s" % (state, rid, detail), flush=True)
    print("\n%d receipt(s), %d to review." % (len(args.ids or receipts), review))
    return 1 if review else 0


if __name__ == "__main__":
    sys.exit(main())
