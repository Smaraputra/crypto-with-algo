"""The union of every month's top symbols by 30 day median quote volume. SANDBOX, exploration, no claim.

Descriptive: no return is computed, so nothing is charged to the ledger.

    python -m sandbox.top30 --pull FOLDER --out FILE.json [--top 30]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END, HISTORY_END
from sandbox.costs import monthly_volume_ranks
from sandbox.pulls import daily_panel, open_pull

_ALLOWED_DATASETS = frozenset({"spot-1d", "um-1d"})


def top_union(ranks: pd.DataFrame, top: int) -> list[str]:
    """Return sorted distinct symbols with `rank <= top` at any monthly close."""
    if isinstance(top, (bool, np.bool_)) or not isinstance(top, (int, np.integer)) or int(top) < 1:
        raise ValueError(f"top must be an integer >= 1, got {top!r}")
    missing_cols = {"symbol", "rank"} - set(ranks.columns)
    if missing_cols:
        raise ValueError(f"ranks missing required columns: {sorted(missing_cols)}")
    if ranks.empty:
        return []
    matched = ranks.loc[ranks["rank"] <= int(top), "symbol"]
    return sorted({str(sym) for sym in matched.tolist()})


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compute the top-N monthly volume symbol union from a daily pull.")
    parser.add_argument("--pull", required=True, help="Path to a spot-1d or um-1d pull folder.")
    parser.add_argument("--out", required=True, help="Output JSON file path (must not already exist).")
    parser.add_argument("--top", type=int, default=30, help="Rank threshold per monthly close (default: 30).")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for writing the monthly top-N symbol union JSON."""
    args = _parse_args(argv)
    out_path = Path(args.out)
    if out_path.exists():
        print(f"Refusing to overwrite existing output file: {out_path}", file=sys.stderr)
        return 2

    try:
        pull = open_pull(args.pull)
        if pull.dataset not in _ALLOWED_DATASETS:
            raise ValueError(f"top30 requires um-1d or spot-1d dataset, got {pull.dataset!r}")
        panel = daily_panel(pull)
        ranks = monthly_volume_ranks(panel)
        union = top_union(ranks, args.top)
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not union:
        print("Top symbol union is empty; nothing written.", file=sys.stderr)
        return 2

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(union, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    closes_count = len(ranks.attrs.get("closes", []))
    ranked_symbols_count = int(ranks["symbol"].nunique()) if not ranks.empty else 0
    after_end_rows = int(panel.attrs.get("after_end_rows", 0))
    sealed_files = int(panel.attrs.get("sealed_files", 0))
    sealed_rows = int(panel.attrs.get("sealed_rows", 0))
    conflicts = int(panel.attrs.get("conflicts", 0))

    print("SANDBOX, exploration, no claim")
    print(f"dataset: {pull.dataset}")
    print(f"monthly closes: {closes_count}")
    print(f"symbols ranked at least once: {ranked_symbols_count}")
    print(f"top {args.top} union size: {len(union)}")
    print(f"sealed from {EXPLORE_END} onward, not read: {sealed_files} files, {sealed_rows} rows")
    print(f"rows at or after the history end: {after_end_rows}")
    print(f"conflicting monthly and daily rows: {conflicts}")
    if after_end_rows > 0:
        print(f"PULL DEFECT: {after_end_rows} rows at or after {HISTORY_END}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
