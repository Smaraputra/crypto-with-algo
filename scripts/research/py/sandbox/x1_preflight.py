"""The return-free preflight of study X1. SANDBOX, exploration, no claim.

It counts what the data can support before anything is scored: per month and universe the coins with a rank, per
signal the coins that have every bar the signal needs, the first day on which each universe has 10 of them, the
missing bars per coin and the gaps of the funding data by kind. It computes no position, no return, no score and
no ranking of results, and it does not call `book.signal`. A price never enters: only which days have a bar, the
volumes (through the monthly ranks) and the funding times.

    python -m sandbox.x1_preflight --bars-pull DIR --funding-pull DIR --classes FILE --out FILE
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import book, pulls, scan
from sandbox.book import BETA_DAYS, DAY_MS, MIN_CANDIDATES
from sandbox.x1_declaration import LOOKBACKS, SIGNALS, UNIVERSES, skip_values
from sandbox.x1_universe import (
    UniverseData,
    UniverseError,
    included_symbols,
    iso_day,
    load_classes,
    load_universe,
)

BTC = "BTCUSDT"
BASE_UNIVERSE = UNIVERSES[0]

NOTES = (
    "A coin listed or delisted during a day shows one funding gap of kind b or c against the daily reference bars. "
    "This is expected and is not a data defect.",
)

__all__ = ["NOTES", "preflight"]


def _day_names(days: np.ndarray) -> list[str]:
    return [iso_day(int(d)) for d in days]


def _month_ends(days: np.ndarray) -> tuple[list[str], np.ndarray]:
    """The `YYYY-MM` of every calendar month in the panel and the index of its last panel day."""
    months = days.astype("datetime64[ms]").astype("datetime64[M]")
    uniq, first = np.unique(months, return_index=True)
    last = np.append(first[1:], len(days)) - 1
    return [str(m) for m in uniq], last


def _empty_funding() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": np.empty(0, dtype=np.int64),
            "rate": np.empty(0, dtype=np.float64),
            "intervalHours": np.empty(0, dtype=np.float64),
        }
    )


def _covered(bar: np.ndarray, need: int) -> np.ndarray:
    """True where the coin has a bar on each of the `need` days up to and including the day (a rolling count)."""
    t_len = bar.shape[0]
    out = np.zeros(bar.shape, dtype=bool)
    if t_len < need:
        return out
    counts = np.zeros((t_len + 1, bar.shape[1]), dtype=np.int64)
    np.cumsum(bar, axis=0, out=counts[1:])
    rows = np.arange(need - 1, t_len)
    out[rows] = (counts[rows + 1] - counts[rows + 1 - need]) == need
    return out


def _availability(
    panel: book.Panel, bar: np.ndarray, rank: np.ndarray, month_names: list[str], month_last: np.ndarray
) -> dict[str, Any]:
    btc = panel.symbols.index(BTC)
    day_names = _day_names(panel.days)
    out: dict[str, Any] = {}
    for kind in SIGNALS:
        for L in LOOKBACKS:
            for S in skip_values(L):
                need = L + S + (BETA_DAYS if kind == "res" else 0)
                have = _covered(bar, need)
                if kind == "res":
                    # CHOICE: `res` needs BTC covered on the same days and has no signal for BTC itself. A beta
                    # window in which BTC's return is constant has no beta, but that depends on prices, so it is
                    # not applied here.
                    have = have & have[:, [btc]]
                    have[:, btc] = False
                first_day: dict[str, str | None] = {}
                for U in UNIVERSES:
                    members = (have & (rank <= U)).sum(axis=1)
                    hit = np.flatnonzero(members >= MIN_CANDIDATES)
                    first_day[str(U)] = day_names[int(hit[0])] if len(hit) else None
                total = have.sum(axis=1)
                out[f"{kind}-L{L}-S{S}"] = {
                    "monthEnd": {m: int(total[i]) for m, i in zip(month_names, month_last, strict=True)},
                    "firstDayWith10": first_day,
                }
    return out


def _missing_bars(universe: UniverseData, bar: np.ndarray) -> dict[str, Any]:
    per_coin: dict[str, int] = {}
    for j, symbol in enumerate(universe.panel.symbols):
        idx = np.flatnonzero(bar[:, j])
        per_coin[symbol] = int(idx[-1] - idx[0] + 1 - len(idx)) if len(idx) else 0
    return {"perCoin": per_coin, "total": sum(per_coin.values())}


def _funding_gaps(universe: UniverseData) -> dict[str, Any]:
    per_coin: dict[str, dict[str, int]] = {}
    no_file: list[str] = []
    totals = dict.fromkeys(scan.GAP_KINDS, 0)
    for symbol in universe.panel.symbols:
        info = universe.coins[symbol]
        if info.first_open_ms is None or info.last_open_ms is None:
            continue
        frame = universe.funding.get(symbol)
        if frame is None:
            no_file.append(symbol)
            frame = _empty_funding()
        # The first and last um-1d bar of the coin are the reference bars of kinds (b) and (c) (A2.1): the first
        # open and the close of the last bar.
        gaps = scan.funding_gaps(frame, info.first_open_ms, info.last_open_ms + DAY_MS)
        counts = {kind: sum(1 for g in gaps if g.kind == kind) for kind in scan.GAP_KINDS}
        per_coin[symbol] = counts
        for kind, n in counts.items():
            totals[kind] += n
    return {
        "perCoin": per_coin,
        "totals": totals,
        "coinsWithGaps": sum(1 for c in per_coin.values() if any(c.values())),
        "noFundingFile": no_file,
    }


def _reader(universe: UniverseData) -> dict[str, Any]:
    coins = universe.coins.values()
    totals = universe.reader_totals
    return {
        "bars": {
            "droppedRows": sum(c.dropped_rows for c in coins),
            "duplicateRows": sum(c.duplicate_rows for c in coins),
            "conflicts": sum(c.conflicts for c in coins),
            "sealedRows": totals["bars_sealed_rows"],
            "sealedFiles": totals["bars_sealed_files"],
            "afterEndRows": totals["bars_after_end_rows"],
        },
        "funding": {
            "droppedRows": sum(c.funding_dropped_rows for c in coins),
            "duplicateRows": sum(c.funding_duplicate_rows for c in coins),
            "sealedRows": totals["funding_sealed_rows"],
            "sealedFiles": totals["funding_sealed_files"],
            "afterEndRows": totals["funding_after_end_rows"],
        },
    }


def preflight(universe: UniverseData) -> dict[str, Any]:
    """The return-free preflight of a loaded universe, as a JSON-serialisable dict (ints, ISO dates and strings).

    Months are labelled by the calendar month of the last panel day in them. The rank of that day is the one read
    at its decision, the instant that closes the month.

    `universeDiffMonth` names, for U = 50 and U = 100, the month whose volume window formed the rank (the rank read on
    that month's last day) in which the universe first holds a coin that U = 30 does not. The universes trade
    differently from the NEXT month, because the rank of a month's last day is used from the following day on.
    """
    panel = universe.panel
    if BTC not in panel.symbols:
        raise ValueError(f"the panel has no {BTC} column, which `res` needs")
    bar = book.has_bar(panel)
    rank = book.decision_ranks(panel)
    month_names, month_last = _month_ends(panel.days)

    months: dict[str, Any] = {}
    for name, d in zip(month_names, month_last, strict=True):
        row: dict[str, Any] = {"day": iso_day(int(panel.days[d])), "ranked": int((np.isfinite(rank[d]) & bar[d]).sum())}
        for U in UNIVERSES:
            row[f"U{U}"] = int(((rank[d] <= U) & bar[d]).sum())
        months[name] = row

    # CHOICE: a universe's members are the coins with a rank at most U on the month's last day, a bar or not.
    diff: dict[str, str | None] = {}
    for U in UNIVERSES[1:]:
        first: str | None = None
        for name, d in zip(month_names, month_last, strict=True):
            if bool(((rank[d] > BASE_UNIVERSE) & (rank[d] <= U)).any()):
                first = name
                break
        diff[f"U{U}"] = first

    return {
        "label": "SANDBOX, exploration, no claim",
        "notes": list(NOTES),
        "summary": universe.summary(),
        "months": months,
        "universeDiffMonth": diff,
        "signalAvailability": _availability(panel, bar, rank, month_names, month_last),
        "missingBars": _missing_bars(universe, bar),
        "fundingGaps": _funding_gaps(universe),
        "reader": _reader(universe),
    }


def preflight_json(result: dict[str, Any]) -> str:
    return json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.x1_preflight")
    parser.add_argument("--bars-pull", required=True)
    parser.add_argument("--funding-pull", required=True)
    parser.add_argument("--classes", required=True)
    parser.add_argument("--out", required=True)
    return parser


def _reader_failure(exc: Exception, *paths: str) -> int:
    """One line on stderr with the exception class and the path(s) only, never the message of a reader."""
    print(f"{type(exc).__name__} {' '.join(paths)}", file=sys.stderr)
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        classes = load_classes(args.classes)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    # CHOICE: a refusal of `x1_universe` (`UniverseError`, counts only) is printed in full. Any other `ValueError` or
    # `zipfile.BadZipFile` comes from a reader or from the pull's own validation, whose messages can quote rows, so one
    # line with the exception class and the path(s) is printed instead (a `ReaderError` already says that).
    try:
        bars_pull = pulls.open_pull(args.bars_pull)
        funding_pull = pulls.open_pull(args.funding_pull)
        universe = load_universe(bars_pull, funding_pull, classes)
    except UniverseError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (zipfile.BadZipFile, ValueError) as exc:
        return _reader_failure(exc, args.bars_pull, args.funding_pull)
    except (KeyError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        result = preflight(universe)
        text = preflight_json(result)
        # CHOICE: the output file is created exclusively, an existing file is never overwritten.
        with Path(args.out).open("x", encoding="utf-8", newline="") as handle:
            handle.write(text)
        n_symbols = len(included_symbols(classes))
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"out {args.out}")
    print(f"sha256 {hashlib.sha256(text.encode('utf-8')).hexdigest()}")
    print(f"months {len(result['months'])}")
    # CHOICE: "coins" is the symbols with at least one bar in the panel, "symbols" the included symbols of the
    # classes file.
    print(f"coins {result['summary']['symbolsWithBars']}")
    print(f"symbols {n_symbols}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
