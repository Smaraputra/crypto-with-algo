"""The check-only command of Amendment 6 (A6.2). SANDBOX, exploration, no claim.

    python -m sandbox.scan_check --out-root OUT --study STUDY [--replacement RUNID --defect-note TEXT]

For a covered study it runs the identity check of the scan on every run the scan would read, and nothing else: it
computes no item, writes no file and prints no figure. On success it prints exactly `identity check passed` and returns
0. On a refusal it prints `identity check refused:` and the first line of the error to stderr and returns 2. On any
other error it prints `identity check failed:` and the name of the error type to stderr and returns 2, because the
message of any other error can hold a figure of the run. It is not the scan of clause C1 and it leaves no record.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from sandbox import scan


def main(argv: Sequence[str] | None = None) -> int:
    """Run the identity check. Prints one line on stdout when it passes and one line on stderr when it does not."""
    parser = argparse.ArgumentParser(prog="python -m sandbox.scan_check")
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--study", required=True)
    parser.add_argument("--replacement")
    parser.add_argument("--defect-note")
    args = parser.parse_args(argv)
    try:
        scan.check_only(args.out_root, args.study, replacement=args.replacement, defect_note=args.defect_note)
    except scan.ScanError as exc:
        print(f"identity check refused: {exc}".splitlines()[0], file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"identity check failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print("identity check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
