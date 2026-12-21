"""The market loader, the usable days and the three scores of study AS1.

SANDBOX, exploration, no claim.

The specification is build brief 62d (draft 3) of the study brief `briefs/AS1-activity-states-draft7.md`. The module
does three things. It loads the `um-1d` and `um-funding` pulls into the X1 universe object and also keeps the daily
trade count (field 8 of an archive kline row, column `trades` of the bar frames), which `book.Panel` does not carry
(`ActivityMarket`). It decides, for each coin, day and signal, whether the day is usable (`usable_days`). And it
computes the three scores `avol`, `ats` and `vret` at their lookbacks as matrices keyed by signal and lookback
(`scores_from_activity`, which takes plain arrays so that the registered calibration can call it unchanged on
synthetic arrays).

The quote volume of the scores is `panel.quote_volume`, the column `quoteVolume` of the bars that
`book.panel_from_frames` reads. The open and close of `vret` are `panel.open` and `panel.close`.

Nothing here computes the return of a book, a position or a rank of results, nothing is drawn at random, nothing is
written to the console, and nothing reads a bar dated 2025-01-01 or later. Day t is the daily bar that opens at
`days[t]`: a score at row t uses the inputs at rows t - L - 59 to t only, it is known at the close of day t and the
decision is taken at the open of day t + 1.
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, book, pulls
from sandbox import as1_declaration as decl
from sandbox.series import as_ms
from sandbox.x1_universe import (
    BARS_DATASET,
    FUNDING_DATASET,
    HAND_EXCLUDED,
    REQUIRED_COINS,
    SEALED_FROM_PERIOD,
    Classes,
    ReaderError,
    UniverseData,
    UniverseError,
    included_symbols,
    universe_from_frames,
)
from sandbox.xs2_features import day_month_labels, shift_rows, window_all, window_sum

TRADES_COLUMN = "trades"

_MONTH_NAME = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

# CHOICE: the rolling median is computed in blocks of 256 rows (ruling 6 of brief 62d), so that no array of shape
# (T, N, 60) is made at once. The time and memory on a panel of the calibration's size are measured in the calibration
# part, not here.
_MEDIAN_BLOCK_ROWS = 256

__all__ = [
    "ActivityMarket",
    "ActivityScores",
    "load_market",
    "market_from_frames",
    "open_market",
    "rolling_median",
    "scores_from_activity",
    "signal_matrix",
    "usable_days",
]


# 1. The loader


@dataclass(frozen=True, eq=False)
class ActivityMarket:
    """The X1 universe object and the daily trade count on its panel.

    `trades` is float64 of the panel's shape, NaN where the panel has no bar.
    """

    universe: UniverseData
    trades: np.ndarray

    def __post_init__(self) -> None:
        shape = self.universe.panel.open.shape
        trades = self.trades
        if not isinstance(trades, np.ndarray) or trades.dtype != np.float64 or trades.shape != shape:
            raise ValueError(f"trades must be a float64 array of shape {shape}")
        stray = int(np.isfinite(trades[~book.has_bar(self.universe.panel)]).sum())
        if stray:
            raise ValueError(f"trades is finite on {stray} days without a bar")

    @property
    def panel(self) -> book.Panel:
        return self.universe.panel


# CHOICE: `_check_frames` is a copy of `xs2_features._check_frames` (`xs2_features.py:124-138`), which is private and
# tests the column of the signals of XS2. This one tests the column `trades`. It is the second guard of the seal: the
# first is the reader (`bars.py:479-483`) and the third is `universe_from_frames` (`x1_universe.py:303-304`).
def _check_frames(bars: Mapping[str, pd.DataFrame]) -> None:
    """Refuse a frame without the trades column and a frame with a bar that ends after the end of exploration."""
    lacking = sum(1 for frame in bars.values() if TRADES_COLUMN not in frame.columns)
    if lacking:
        raise UniverseError(f"{lacking} bar frames lack the column {TRADES_COLUMN}")
    beyond = 0
    for frame in bars.values():
        if len(frame) and "openTime" in frame.columns:
            opens = as_ms(frame["openTime"], "openTime")
            # The test is strictly above (ruling A53 of XS2): a bar that opens on 2024-12-31 00:00 UTC ends exactly at
            # the end of exploration and is valid.
            if bool((opens + book.DAY_MS > EXPLORE_END_MS).any()):
                beyond += 1
    if beyond:
        raise UniverseError(f"{beyond} bar frames hold a bar beyond the end of exploration")


# CHOICE: a copy of xs2_features.market_from_frames (xs2_features.py:141-172) that builds trades from the column
# trades in place of the flow array of XS2, nothing else changed.
def market_from_frames(
    bars: Mapping[str, pd.DataFrame],
    funding: Mapping[str, pd.DataFrame],
    *,
    classes_sha256: str,
    exchange_info_sha256: str,
    missing_bars: Iterable[str] = (),
    unclassified_sealed_only: int = 0,
) -> ActivityMarket:
    """Build an `ActivityMarket` from one daily bar frame and one funding frame per symbol.

    The panel is `x1_universe.universe_from_frames`, unchanged. The trades array follows the panel's rows and columns,
    and a day without a bar (a flat zero-volume bar included) has no trade count either. A NaN trade count on a bar
    stays NaN.
    """
    _check_frames(bars)
    universe = universe_from_frames(
        bars,
        funding,
        classes_sha256=classes_sha256,
        exchange_info_sha256=exchange_info_sha256,
        missing_bars=missing_bars,
        unclassified_sealed_only=unclassified_sealed_only,
    )
    panel = universe.panel
    trades = np.full(panel.open.shape, np.nan, dtype=np.float64)
    first = int(panel.days[0])
    for j, symbol in enumerate(panel.symbols):
        frame = bars[symbol]
        rows = (as_ms(frame["openTime"], "openTime") - first) // book.DAY_MS
        trades[rows, j] = frame[TRADES_COLUMN].to_numpy(dtype=np.float64)
    trades[~book.has_bar(panel)] = np.nan
    return ActivityMarket(universe, trades)


# CHOICE: `load_market` is a copy of `xs2_features.load_market` (`xs2_features.py:191-222`, itself a copy of
# `x1_universe.load_universe`, `x1_universe.py:364-401`), because `load_universe` discards the bar frames and the trade
# count is read from them. It cannot call the private helpers `_has_exploration_period` and `_read`
# (`x1_universe.py:352-361`), so both are copied here (`xs2_features.py:179-188`). The copy compares with
# `SEALED_FROM_PERIOD`, imported by name, and this module defines no constant of that name.
def _has_exploration_period(periods: Iterable[tuple[str, str]]) -> bool:
    """True when a manifest entry (period, key) names a period before 2025-01. Periods are `YYYY-MM` or `YYYY-MM-DD`."""
    return any(period[:7] < SEALED_FROM_PERIOD for period, _key in periods)


def _read(reader: Any, pull: pulls.Pull, symbol: str) -> pd.DataFrame:
    try:
        return reader(pull, symbol)
    except (zipfile.BadZipFile, ValueError) as exc:
        raise ReaderError(f"{type(exc).__name__} {pull.directory}") from exc


def load_market(bars_pull: pulls.Pull, funding_pull: pulls.Pull, classes: Classes) -> ActivityMarket:
    """Load the included symbols of the `um-1d` pull, their funding and their trade counts.

    The refusals are those of `x1_universe.load_universe`: a pull of the wrong dataset, a folder that the classes file
    never saw and that has a period before 2025-01 (the count only), and a missing required coin.
    """
    if bars_pull.dataset != BARS_DATASET:
        raise UniverseError(f"the bars pull must be {BARS_DATASET!r}, got {bars_pull.dataset!r}")
    if funding_pull.dataset != FUNDING_DATASET:
        raise UniverseError(f"the funding pull must be {FUNDING_DATASET!r}, got {funding_pull.dataset!r}")
    manifest = set(bars_pull.files)
    unseen = [s for s in manifest if s not in classes.folders and s not in HAND_EXCLUDED]
    unclassified = [s for s in unseen if _has_exploration_period(bars_pull.files[s])]
    if unclassified:
        raise UniverseError(f"{len(unclassified)} um-1d folders are not in the classes file")
    sealed_only = len(unseen) - len(unclassified)
    symbols = included_symbols(classes)
    present = [s for s in symbols if s in manifest]
    missing = [s for s in symbols if s not in manifest]
    absent = [s for s in REQUIRED_COINS if s not in set(present)]
    if absent:
        raise UniverseError(f"the um-1d manifest lacks required coins {absent}")
    bars = {s: _read(pulls.load_bars, bars_pull, s) for s in present}
    funding = {s: _read(pulls.load_funding, funding_pull, s) for s in present if s in funding_pull.files}
    return market_from_frames(
        bars,
        funding,
        classes_sha256=classes.file_sha256,
        exchange_info_sha256=classes.exchange_info_sha256,
        missing_bars=missing,
        unclassified_sealed_only=sealed_only,
    )


def open_market(bars_dir: str | Path, funding_dir: str | Path, classes: Classes) -> ActivityMarket:
    """Open both pulls and load the market, in one function that a test can replace."""
    return load_market(pulls.open_pull(bars_dir), pulls.open_pull(funding_dir), classes)


# 2. Usable days


def _check_inputs(panel: book.Panel, trades: np.ndarray) -> None:
    if not isinstance(panel, book.Panel):
        raise ValueError("panel must be a book.Panel")
    shape = panel.open.shape
    if not isinstance(trades, np.ndarray) or trades.dtype != np.float64 or trades.shape != shape:
        raise ValueError(f"trades must be a float64 array of shape {shape}")


# CHOICE: `_month_masks` is a copy of `xs2_features._month_masks` (`xs2_features.py:285-302`), which is private and
# tests the signal names of XS2. The refusals are the same, against `decl.SIGNALS` of AS1.
def _month_masks(panel: book.Panel, masked_months: Mapping[str, Iterable[str]] | None) -> dict[str, np.ndarray]:
    """For each signal named in `masked_months`, a bool (T,) array that is True on the days of its masked months."""
    if masked_months is None:
        return {}
    if not isinstance(masked_months, Mapping):
        raise ValueError("masked_months must be None or a mapping from a signal name to months")
    labels = day_month_labels(panel.days)
    out: dict[str, np.ndarray] = {}
    for signal, months in masked_months.items():
        if signal not in decl.SIGNALS:
            raise ValueError(f"masked_months key must be one of {decl.SIGNALS}")
        if isinstance(months, str):
            raise ValueError("the months of a signal must be an iterable of month names, not one string")
        names = list(months)
        if any(not isinstance(m, str) or not _MONTH_NAME.fullmatch(m) for m in names):
            raise ValueError("a masked month must be a string YYYY-MM")
        out[signal] = np.isin(labels, names)
    return out


# CHOICE: `_bar` is a copy of `xs2_features._bar` (`xs2_features.py:270-273`), which is private.
def _bar(panel: book.Panel) -> np.ndarray:
    """A bar of the usable-day rule: the panel has a bar and its volume is above zero."""
    with np.errstate(invalid="ignore"):
        return np.isfinite(panel.open) & (panel.volume > 0)


def usable_days(
    panel: book.Panel, trades: np.ndarray, masked_months: Mapping[str, Iterable[str]] | None = None
) -> dict[str, np.ndarray]:
    """`{"avol": bool (T, N), "ats": bool (T, N), "vret": bool (T, N)}`, the days that a score may use.

    The rule is the Stage 0 definition (`classify_rows`, `sandbox/checks/as1_activity_coverage.py:259-291`) on the
    panel. A bar is a panel bar with volume above zero, so a bar with zero volume that is not flat is no bar here.
    `avol` and `vret` need a finite quote volume above zero. `ats` needs that and a finite trade count above zero (a
    count that is not a whole number is usable). A day in a masked month of the signal is unusable for it. No price is
    tested: a panel built by `book.panel_from_frames` holds finite, positive prices on every bar.
    """
    _check_inputs(panel, trades)
    masks = _month_masks(panel, masked_months)
    bar = _bar(panel)
    with np.errstate(invalid="ignore"):
        quote = bar & np.isfinite(panel.quote_volume) & (panel.quote_volume > 0)
        counted = quote & np.isfinite(trades) & (trades > 0)
    tests = {"avol": quote, "ats": counted, "vret": quote}
    out: dict[str, np.ndarray] = {}
    for signal in decl.SIGNALS:
        usable = tests[signal].copy()
        if signal in masks:
            usable &= ~masks[signal][:, None]
        out[signal] = usable
    return out


# 3. The three scores


@dataclass(frozen=True, eq=False)
class ActivityScores:
    """The score matrices by `(signal, L)`, each float64 (T, N) with NaN where the score is missing."""

    matrices: Mapping[tuple[str, int], np.ndarray]


def _check_signals(signals: Sequence[str]) -> tuple[str, ...]:
    if isinstance(signals, str):
        raise ValueError("signals must be a sequence of signal names")
    names = tuple(dict.fromkeys(signals))
    if any(name not in decl.SIGNALS for name in names):
        raise ValueError(f"signal must be one of {decl.SIGNALS}")
    return names


def _check_lookbacks(lookbacks: Sequence[int]) -> tuple[int, ...]:
    if isinstance(lookbacks, (str, bytes)) or not isinstance(lookbacks, Iterable):
        raise ValueError("lookbacks must be a sequence of integers")
    out: list[int] = []
    for L in lookbacks:
        if isinstance(L, bool) or not isinstance(L, (int, np.integer)) or L < 1:
            raise ValueError("a lookback must be an integer >= 1")
        out.append(int(L))
    return tuple(dict.fromkeys(out))


# CHOICE (question 3 of brief 62d): `lookbacks` has three forms. `None` is each signal's own declared lookbacks
# (`decl.LOOKBACKS_BY_SIGNAL`), a sequence of integers is those lookbacks for every signal in `signals`, and a mapping
# from a signal name to a sequence is those lookbacks for that signal, with a key for each signal in `signals` and no
# other key. The lookbacks are not restricted to the declared ones.
def _lookbacks_by_signal(
    names: tuple[str, ...], lookbacks: Sequence[int] | Mapping[str, Sequence[int]] | None
) -> dict[str, tuple[int, ...]]:
    if lookbacks is None:
        return {name: _check_lookbacks(decl.LOOKBACKS_BY_SIGNAL[name]) for name in names}
    if isinstance(lookbacks, Mapping):
        if set(lookbacks) != set(names):
            raise ValueError("a lookbacks mapping needs exactly one key for each signal asked for")
        return {name: _check_lookbacks(lookbacks[name]) for name in names}
    lengths = _check_lookbacks(lookbacks)
    return {name: lengths for name in names}


def rolling_median(a: np.ndarray, length: int) -> np.ndarray:
    """For each column, `numpy.median` of the rows t - length + 1 to t, NaN for t < length - 1 and for any window
    that holds a value that is not finite.

    The NaN rows are set by an explicit mask (`window_all` of the finite values), never by how numpy treats a NaN. The
    medians are taken from `sliding_window_view` in blocks of rows, and a block gives the value that one unblocked
    computation gives at every row. For fewer rows than `length` the result is all NaN.
    """
    if isinstance(length, bool) or not isinstance(length, (int, np.integer)) or length < 1:
        raise ValueError("length must be an integer >= 1")
    length = int(length)
    values = np.asarray(a, dtype=np.float64)
    if values.ndim != 2:
        raise ValueError("a must be a 2-D array")
    out = np.full(values.shape, np.nan, dtype=np.float64)
    t_len = values.shape[0]
    if t_len < length:
        return out
    finite = np.isfinite(values)
    complete = window_all(finite, length)
    # A zero stands in for a value that is not finite, so that no median reads a NaN. The rows are masked below.
    safe = np.where(finite, values, 0.0)
    for start in range(length - 1, t_len, _MEDIAN_BLOCK_ROWS):
        stop = min(start + _MEDIAN_BLOCK_ROWS, t_len)
        chunk = safe[start - length + 1 : stop]
        windows = np.lib.stride_tricks.sliding_window_view(chunk, length, axis=0)
        out[start:stop] = np.median(windows, axis=-1)
    out[~complete] = np.nan
    return out


def scores_from_activity(
    panel: book.Panel,
    trades: np.ndarray,
    *,
    masked_months: Mapping[str, Iterable[str]] | None = None,
    signals: Sequence[str] = decl.SIGNALS,
    lookbacks: Sequence[int] | Mapping[str, Sequence[int]] | None = None,
) -> ActivityScores:
    """The scores of the signals at the lookbacks. The signature is the interface of the registered calibration.

    With Q the quote volume, N the trade count and r = ln(C / O) of the day, the L-day window of day t is the days
    t - L + 1 to t and the reference window is the days t - L - 59 to t - L. A coin has a score on day t only if every
    day of both windows is usable for that signal. A missing score is NaN: nothing is carried, replaced by zero,
    clipped, standardised or filled.

    `avol` is ln of the mean of Q over the L days less ln of the mean of Q over the reference window. `ats` is ln of
    (the sum of Q over the L days divided by the sum of N over them) less the same quantity over the reference window.
    `vret` is the sum of r over the days of the L-day window whose Q is above the median of Q over the reference window
    of day t, less the sum of r over the other days (a day equal to the median is an other day, and a side with no day
    sums to zero).
    """
    names = _check_signals(signals)
    lengths = _lookbacks_by_signal(names, lookbacks)
    _check_inputs(panel, trades)
    usable = usable_days(panel, trades, masked_months)
    ref = decl.REFERENCE_WINDOW_DAYS
    matrices: dict[tuple[str, int], np.ndarray] = {}
    with np.errstate(invalid="ignore", divide="ignore"):
        if "avol" in names:
            quote = np.where(usable["avol"], panel.quote_volume, np.nan)
            ref_sum = window_sum(quote, ref)
            for L in lengths["avol"]:
                mean_l = window_sum(quote, L) / L
                mean_ref = shift_rows(ref_sum, L) / ref
                matrices[("avol", L)] = np.log(mean_l) - np.log(mean_ref)
        if "ats" in names:
            quote = np.where(usable["ats"], panel.quote_volume, np.nan)
            count = np.where(usable["ats"], trades, np.nan)
            ref_quote = window_sum(quote, ref)
            ref_count = window_sum(count, ref)
            for L in lengths["ats"]:
                ratio_l = window_sum(quote, L) / window_sum(count, L)
                ratio_ref = shift_rows(ref_quote, L) / shift_rows(ref_count, L)
                matrices[("ats", L)] = np.log(ratio_l) - np.log(ratio_ref)
        if "vret" in names:
            ok_day = usable["vret"]
            quote = np.where(ok_day, panel.quote_volume, np.nan)
            ret = np.where(ok_day, np.log(panel.close / panel.open), np.nan)
            # The rolling median is taken once per panel and shifted by L: med_ref[t] is the median of days t - 59 to t.
            med_ref = rolling_median(quote, ref)
            for L in lengths["vret"]:
                med = shift_rows(med_ref, L)
                ok = window_all(ok_day, L) & np.isfinite(med)
                heavy = np.zeros(quote.shape, dtype=np.float64)
                other = np.zeros(quote.shape, dtype=np.float64)
                for k in range(L):
                    q_k, r_k = shift_rows(quote, k), shift_rows(ret, k)
                    is_heavy = q_k > med
                    heavy += np.where(is_heavy, r_k, 0.0)
                    other += np.where(~is_heavy, r_k, 0.0)
                matrices[("vret", L)] = np.where(ok, heavy - other, np.nan)
    return ActivityScores(MappingProxyType(matrices))


def signal_matrix(scores: ActivityScores, name: str, L: int) -> np.ndarray:
    """The (T, N) matrix of a signal at lookback L. An unknown name or a lookback that was not computed raises."""
    if name not in decl.SIGNALS:
        raise ValueError(f"unknown signal name {name!r}")
    try:
        return scores.matrices[(name, int(L))]
    except KeyError:
        raise ValueError(f"{name} was not computed at L = {L}") from None
