"""The return-free preflight of study AS1: counts, ISO day names and month names, no value of a bar or a funding row.

SANDBOX, exploration, no claim.

The specification is build brief 62e2 of the study brief `briefs/AS1-activity-states-draft7.md`. The module counts what
the data can support before anything is scored. From the usable days of the three signals it decides which coin and day
could carry a fresh score and which could carry the stale scores that a line of the engine also needs, and it prints
how many and from which day on. It computes no score, no return, no position and no rank of results, and it reads no
price: the only fields of the panel it touches are the presence of a bar, the volume, the quote volume, the days and the
symbols. Nothing here reads a bar dated 2025-01-01 or later.

    python -m sandbox.as1_preflight --bars-pull DIR --funding-pull DIR --classes FILE
        --declaration FILE --declaration-sha256 HEX --out FILE

Day t is the daily bar that opens at `days[t]`. A count at row t is known at the close of day t.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
import zlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from sandbox import EXPLORE_END_MS, book, x1_preflight
from sandbox import as1_declaration as decl
from sandbox.as1_features import ActivityMarket, open_market, usable_days
from sandbox.x1_universe import (
    BARS_DATASET,
    FUNDING_DATASET,
    Classes,
    ReaderError,
    UniverseError,
    included_symbols,
    iso_day,
    load_classes,
)
from sandbox.xs2_features import month_ends, pull_fingerprint, window_all

QUOTE_CLASSES = ("quoteVolumeNotFinite", "quoteVolumeNegative", "quoteVolumeZero")
TRADES_CLASSES = ("tradesNotFinite", "tradesNegative", "tradesZero")

AVAILABILITY_NOTE = (
    "firstDayWith10Fresh counts coins with a fresh score only. firstDayWith10Candidates counts coins that also have "
    "the three stale scores of the line, whose lags depend on the hold and the delay, under the rule of the engine. "
    "Both name a decision day, and the engine fills at the open of the next day at delay 0 and of the day after that "
    "at delay 1. A cell's own start is recorded by the study run and is not in this file."
)

__all__ = [
    "AVAILABILITY_NOTE",
    "QUOTE_CLASSES",
    "TRADES_CLASSES",
    "build_parser",
    "candidate_mask",
    "defect_masks",
    "fresh_mask",
    "grid_lags",
    "main",
    "preflight_as1",
    "preflight_json",
]


# 1. The masks


# CHOICE: `_bar` is a copy of `as1_features._bar` (`as1_features.py:249-252`), which is private. A test ties the copy.
def _bar(panel: book.Panel) -> np.ndarray:
    """A bar of the usable-day rule: the panel has a bar and its volume is above zero."""
    with np.errstate(invalid="ignore"):
        return np.isfinite(panel.open) & (panel.volume > 0)


def fresh_mask(usable: np.ndarray, L: int) -> np.ndarray:
    """True where the L-day window and the 60-day reference window of a score are all usable days.

    The L-day window ends on day t and the reference window ends on day t - L, so the two together cover the days
    t - L - 59 to t: a window of L + 60 days. This is the finite pattern of the score at row t.
    """
    if isinstance(L, bool) or not isinstance(L, (int, np.integer)) or L < 1:
        raise ValueError("L must be an integer >= 1")
    # CHOICE: the fresh pattern is derived from the usable days and never from a score, so that no return is computed
    # here. The finite pattern of every score is a function of the usable days alone, and a test ties the two.
    return window_all(usable, int(L) + decl.REFERENCE_WINDOW_DAYS)


def candidate_mask(fresh: np.ndarray, lags: Sequence[int]) -> np.ndarray:
    """True where a coin has a fresh score on day t and on every lagged day t - lag.

    It uses `book.restrict`, so the candidate rule is the engine's own by construction.
    """
    return np.isfinite(book.restrict(np.where(fresh, 1.0, np.nan), lags))


def grid_lags(signal: str, L: int, H: int, delay: int) -> tuple[int, ...]:
    """The stale lags of a line of the grid, as the engine reads them for its cell."""
    # CHOICE: the direction, the universe and the weights do not change the lags, so the first of each is used. A
    # universe of 30 is valid for every hold.
    cell = decl.AS1Cell(signal, L, decl.DIRECTIONS[0], H, decl.UNIVERSES[0], decl.WEIGHTS[0], delay)
    return decl.stale_lags(cell)


def defect_masks(panel: book.Panel, trades: np.ndarray) -> dict[str, dict[str, np.ndarray]]:
    """For each signal, exclusive bool (T, N) masks of the bar days that fail the signal's own test.

    The classes of a signal are pairwise disjoint and their union is `bar & ~usable_days(...)[signal]` with no month
    masks. `avol` and `vret` have the three quote classes, `ats` has those and the three trade classes.
    """
    bar = _bar(panel)
    quote = panel.quote_volume
    with np.errstate(invalid="ignore"):
        finite = np.isfinite(quote)
        positive = bar & finite & (quote > 0)
        counted = np.isfinite(trades)
        quote_masks = (bar & ~finite, bar & finite & (quote < 0), bar & finite & (quote == 0))
        trade_masks = (positive & ~counted, positive & counted & (trades < 0), positive & counted & (trades == 0))
    quote_classes = dict(zip(QUOTE_CLASSES, quote_masks, strict=True))
    trade_classes = dict(zip(TRADES_CLASSES, trade_masks, strict=True))
    return {
        signal: {**quote_classes, **trade_classes} if signal == "ats" else dict(quote_classes)
        for signal in decl.SIGNALS
    }


# 2. The preflight


# CHOICE: `_kept_names` is a copy of the logic of `as1_features._check_signals` (`as1_features.py:292-298`), which is
# private, with the refusal of an empty set added. A test ties the copy.
def _kept_names(kept: Sequence[str]) -> tuple[str, ...]:
    if isinstance(kept, str):
        raise ValueError("signals must be a sequence of signal names")
    names = tuple(dict.fromkeys(kept))
    if any(name not in decl.SIGNALS for name in names):
        raise ValueError(f"signal must be one of {decl.SIGNALS}")
    if not names:
        raise ValueError("at least one kept signal is required")
    return names


def _first_day(flags: np.ndarray, day_names: Sequence[str]) -> str | None:
    """The name of the first day on which at least `book.MIN_CANDIDATES` coins hold the flag, or None."""
    hit = np.flatnonzero(flags.sum(axis=1) >= book.MIN_CANDIDATES)
    return day_names[int(hit[0])] if len(hit) else None


def _candidate_days(
    signal: str, L: int, fresh: np.ndarray, in_universe: Mapping[int, np.ndarray], day_names: Sequence[str]
) -> dict[str, dict[str, str | None]]:
    """The first day with ten candidates of each hold, delay and universe of the grid (the excluded pair has no key)."""
    out: dict[str, dict[str, str | None]] = {}
    for H in decl.HOLDS:
        for delay in decl.DELAYS:
            cand = candidate_mask(fresh, grid_lags(signal, L, H, delay))
            out[f"H{H}-d{delay}"] = {
                str(U): _first_day(cand & in_universe[U], day_names)
                for U in decl.UNIVERSES
                if not (U == decl.EXCLUDED_UNIVERSE and H == decl.EXCLUDED_HOLD)
            }
    return out


def preflight_as1(
    market: ActivityMarket, windows: Mapping[str, tuple[str, Iterable[str]]], kept: Sequence[str]
) -> dict[str, Any]:
    """The return-free preflight of AS1: counts, ISO day names and month names, no value of a bar or a funding row.

    `windows` maps a signal to `(first_month, masked_months)` (`decl.declared_windows`), `kept` is the tuple of kept
    signals. The result has two blocks, `base` (X1's preflight without its signal block) and `as1`. The market, its
    panel and its trade counts are never changed.
    """
    if not isinstance(market, ActivityMarket):
        raise ValueError("the market must be an ActivityMarket")
    panel, trades = market.panel, market.trades
    # CHOICE: a second, independent refusal of a panel that holds a day after the end of exploration, so that a market
    # built any other way, or a future change of a loader, cannot reach a count. The test is strictly above: a last day
    # of 2024-12-31 ends exactly at the end of exploration and is valid.
    if int(panel.days[-1]) + book.DAY_MS > EXPLORE_END_MS:
        raise ValueError("the panel holds a day in the sealed span")
    names = _kept_names(kept)
    absent = [signal for signal in names if signal not in windows]
    if absent:
        raise ValueError(f"windows lack the kept signals {absent}")
    # CHOICE: reusing the public function keeps the funding gap counts and the reader totals identical to X1's.
    base = {
        key: value
        for key, value in x1_preflight.preflight(market.universe).items()
        if key not in ("label", "notes", "signalAvailability")
    }
    shown = {signal: (str(windows[signal][0]), tuple(str(m) for m in windows[signal][1])) for signal in names}
    masks = {signal: shown[signal][1] for signal in names}
    unmasked = usable_days(panel, trades)
    usable = usable_days(panel, trades, masks)
    bar = _bar(panel)
    classes = defect_masks(panel, trades)
    rank = book.decision_ranks(panel)
    month_names, month_last = month_ends(panel.days)
    day_names = [iso_day(int(d)) for d in panel.days]
    with np.errstate(invalid="ignore"):
        in_universe = {U: rank <= U for U in decl.UNIVERSES}

    usable_block: dict[str, Any] = {}
    defect_block: dict[str, Any] = {}
    per_coin: dict[str, dict[str, int]] = {symbol: {} for symbol in panel.symbols}
    blocked_block: dict[str, Any] = {}
    availability_block: dict[str, Any] = {}
    for signal in names:
        failing = bar & ~unmasked[signal]
        usable_block[signal] = {
            "barDays": int(bar.sum()),
            "defectDays": int(failing.sum()),
            "maskedDays": int((unmasked[signal] & ~usable[signal]).sum()),
            "usableDays": int(usable[signal].sum()),
        }
        defect_block[signal] = {name: int(mask.sum()) for name, mask in classes[signal].items()}
        for j, symbol in enumerate(panel.symbols):
            per_coin[symbol][f"{signal}DefectDays"] = int(failing[:, j].sum())
        blocked_block[signal] = {}
        availability_block[signal] = {}
        for L in decl.LOOKBACKS_BY_SIGNAL[signal]:
            # CHOICE: an AS1 score needs the reference window too, so a window of L + 60 days is tested here (XS2's
            # preflight tests L days).
            width = L + decl.REFERENCE_WINDOW_DAYS
            blocked = window_all(bar, width) & ~window_all(usable[signal], width)
            blocked_block[signal][str(L)] = int(blocked.sum())
            fresh = fresh_mask(usable[signal], L)
            total = fresh.sum(axis=1)
            availability_block[signal][str(L)] = {
                "monthEnd": {m: int(total[i]) for m, i in zip(month_names, month_last, strict=True)},
                "firstDayWith10Fresh": {str(U): _first_day(fresh & in_universe[U], day_names) for U in decl.UNIVERSES},
                "firstDayWith10Candidates": _candidate_days(signal, L, fresh, in_universe, day_names),
            }
    return {
        "base": base,
        "as1": {
            "keptSignals": list(names),
            "windows": {
                signal: {"firstMonth": shown[signal][0], "maskedMonths": list(shown[signal][1])} for signal in names
            },
            "usable": usable_block,
            "defects": defect_block,
            "perCoin": per_coin,
            "blockedWindows": blocked_block,
            "availability": availability_block,
            "availabilityNote": AVAILABILITY_NOTE,
        },
    }


def preflight_json(result: dict[str, Any]) -> str:
    return json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)


# 3. The command


# CHOICE: a copy of `xs2_features._fail` (`xs2_features.py:642-644`), which is private.
def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


# CHOICE: a copy of `xs2_features._write_new` (`xs2_features.py:647-659`), which is private, changed in two ways. It has
# no mode argument. And the file is opened with "xb" before and outside the `try`, so that a file that already exists
# raises there and is never removed, while the whole `with` block (the write and the close at its end) sits inside the
# `try`, so that an error of the write or of the flush at close leaves no file. The XS2 copy leaves a partial file on
# an error at close.
def _write_new(path: str | Path, text: str) -> bytes:
    """Create `path` exclusively and write `text`. A file that this call created is removed again if writing fails."""
    data = text.encode("utf-8")
    handle = Path(path).open("xb")
    try:
        with handle:
            handle.write(data)
    except OSError:
        Path(path).unlink(missing_ok=True)
        raise
    return data


# CHOICE: a copy of `xs2_features._declared_text` (`xs2_features.py:724-729`), which is private.
def _declared_text(mapping: Mapping[str, Any], section: str, key: str) -> str:
    block = mapping.get(section) if isinstance(mapping, Mapping) else None
    value = block.get(key) if isinstance(block, Mapping) else None
    if not isinstance(value, str):
        raise ValueError(f"the declaration has no {section}.{key}")
    return value


# CHOICE: a copy of `xs2_features._open_checked` (`xs2_features.py:662-679`), which is private. A deliberate change: it
# returns the market, or None after the failure line is printed, in place of the tuple `(market, code)` of XS2.
def _open_checked(args: argparse.Namespace, classes: Classes) -> ActivityMarket | None:
    """The market, or None after the failure line is printed (the exit code is then 2).

    A refusal of the loader (`UniverseError`, counts and constant names only) is printed in full. A `ReaderError`
    is a subclass of `UniverseError` and is caught first. Any other `ValueError` or `zipfile.BadZipFile` comes from a
    reader or from the pull's own validation, whose messages can quote rows, so one line with the exception class and
    the two paths is printed instead, as `x1_preflight._reader_failure` does.
    """
    try:
        return open_market(args.bars_pull, args.funding_pull, classes)
    except ReaderError as exc:
        _fail(f"{type(exc).__name__} {args.bars_pull} {args.funding_pull}")
    except UniverseError as exc:
        _fail(str(exc))
    except (zipfile.BadZipFile, zlib.error, ValueError) as exc:
        _fail(f"{type(exc).__name__} {args.bars_pull} {args.funding_pull}")
    except (KeyError, OSError) as exc:
        _fail(str(exc))
    return None


# CHOICE: `_run_preflight` takes the parsed arguments only, as `xs2_features._run_preflight` does
# (`xs2_features.py:732`). The output path is `args.out`, so no second parameter is needed.
def _run_preflight(args: argparse.Namespace) -> int:
    try:
        classes = load_classes(args.classes)
    except (ValueError, OSError) as exc:
        return _fail(str(exc))
    try:
        mapping = decl.read_declaration(args.declaration, args.declaration_sha256)
        kept = decl.declared_kept(mapping)
        windows = decl.declared_windows(mapping)
        if _declared_text(mapping, "exclusion", "classesSha256") != classes.file_sha256:
            return _fail("the declaration was made with another classes file")
        for dataset, directory in ((BARS_DATASET, args.bars_pull), (FUNDING_DATASET, args.funding_pull)):
            if pull_fingerprint(directory, dataset=dataset) != _declared_text(mapping, "fingerprints", dataset):
                return _fail(f"the {dataset} pull differs from the fingerprint of the declaration")
    except (ValueError, OSError) as exc:
        return _fail(str(exc))
    market = _open_checked(args, classes)
    if market is None:
        return 2
    try:
        result = preflight_as1(market, windows, kept)
        text = preflight_json(result)
        data = _write_new(args.out, text)
        n_symbols = len(included_symbols(classes))
    except (ValueError, OSError) as exc:
        return _fail(str(exc))
    print(f"out {args.out}")
    print(f"sha256 {hashlib.sha256(data).hexdigest()}")
    print(f"months {len(result['base']['months'])}")
    print(f"coins {result['base']['summary']['symbolsWithBars']}")
    print(f"symbols {n_symbols}")
    print(f"kept {','.join(kept)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.as1_preflight")
    parser.add_argument("--bars-pull", required=True)
    parser.add_argument("--funding-pull", required=True)
    parser.add_argument("--classes", required=True)
    parser.add_argument("--declaration", required=True)
    parser.add_argument("--declaration-sha256", required=True)
    parser.add_argument("--out", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    return _run_preflight(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
