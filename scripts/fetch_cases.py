#!/usr/bin/env python3
"""Download the public study cases into the Chat LMP data directory (never into git).

    uv run python scripts/fetch_cases.py            # all cases
    uv run python scripts/fetch_cases.py texas2k    # one case
    uv run python scripts/fetch_cases.py texas2k --from-zip /path/to/activsg2000.zip

The same as `chatlmp cases fetch` (an installed tool has that command and not this script): the downloads, sources,
checksums and terms are in `chatlmp.cases.fetch`.

Data directory: the one `chatlmp.config` resolves ($CHATLMP_DATA, else the settings file, else the
platform's user data directory; `uv run chatlmp doctor` prints it). Each case lands in
<data>/cases/<id>/ with a SOURCE.txt recording the URL, the checksum and the terms (see docs/data.md).
"""
from __future__ import annotations

import argparse
import sys

from chatlmp.cases.fetch import CASES, ZIP_CASE, FetchError, fetch


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cases", nargs="*", default=list(CASES), help="case ids (default: all)")
    ap.add_argument("--from-zip", help="use an already-downloaded Texas2k zip instead of the network")
    args = ap.parse_args(argv)
    unknown = [cid for cid in args.cases if cid not in CASES]
    if unknown:
        raise SystemExit(f"unknown case {', '.join(map(repr, unknown))}; choose from {', '.join(CASES)}")
    failed = []
    for cid in dict.fromkeys(args.cases):  # every case asked for: one that fails stops none of the others
        try:
            fetch(cid, args.from_zip if cid == ZIP_CASE else None, log=print)
        except FetchError as e:
            print(e, file=sys.stderr)
            failed.append(cid)
    if failed:
        rest = [c for c in dict.fromkeys(args.cases) if c not in failed]
        placed = f" ({', '.join(rest)} in place)" if rest else ""
        print(f"not fetched: {', '.join(failed)}{placed}; run again for those, and "
              f"`chatlmp cases fetch {' '.join(failed)}` names each one's offline route if the network stays out",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
