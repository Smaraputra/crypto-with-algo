"""The market loader, the usable days, the two scores and the return-free commands of study XS2.

SANDBOX, exploration, no claim.

The specification is build brief 32c (draft 3 and its addendum 1) of the study brief
`briefs/XS2-flow-activity-draft4.md`. The module does four things. It loads the `um-1d` and `um-funding` pulls into the
X1 universe object and also keeps the daily taker-buy volume, which `book.Panel` does not carry (`FlowMarket`). It
decides, for each coin, day and signal, whether the day is usable (`usable_days`). It computes the two scores, `tbi`
(taker-buy imbalance) and `clv` (close location value) at the lookbacks as matrices keyed by signal and lookback
(`scores_from_flow`, which takes plain arrays so that the registered calibration can call it unchanged on synthetic
arrays). And it runs two return-free commands that print counts only:

    python -m sandbox.xs2_features price-test --bars-pull DIR --funding-pull DIR --classes FILE
        --bars-fingerprint HEX --out FILE
    python -m sandbox.xs2_features preflight --bars-pull DIR --funding-pull DIR --classes FILE
        --declaration FILE --declaration-sha256 HEX --out FILE

Nothing here computes a return, a position or a rank of results, and nothing reads a bar dated 2025-01-01 or later.
Day t is the daily bar that opens at `days[t]`: a score at row t uses the inputs at rows up to t only, it is known at
the close of day t and the decision is taken at the open of day t + 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, book, pulls, x1_preflight
from sandbox import xs2_declaration as decl
from sandbox.checks import xs2_flow_coverage as stage0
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
    iso_day,
    load_classes,
    universe_from_frames,
)

TAKER_COLUMN = "takerBuyVolume"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_MONTH_NAME = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

AVAILABILITY_NOTE = (
    "firstDayWith10Fresh counts coins with a fresh score only. A candidate of the engine also needs its three stale "
    "scores, so the engine's first day with ten candidates is later by up to the longest stale lag of the line "
    "(119 days at delay 0 and 120 days at delay 1 for L = 30 and H = 28)."
)

__all__ = [
    "FlowMarket",
    "FlowScores",
    "clv_price_test",
    "build_parser",
    "day_month_labels",
    "load_market",
    "main",
    "market_from_frames",
    "month_ends",
    "open_market",
    "preflight_json",
    "preflight_xs2",
    "price_test_json",
    "pull_fingerprint",
    "scores_from_flow",
    "shift_rows",
    "signal_matrix",
    "usable_days",
    "window_all",
    "window_sum",
]


# 1. The loader


@dataclass(frozen=True, eq=False)
class FlowMarket:
    """The X1 universe object and the daily taker-buy volume on its panel.

    `taker_buy` is float64 of the panel's shape, NaN where the panel has no bar.
    """

    universe: UniverseData
    taker_buy: np.ndarray

    def __post_init__(self) -> None:
        shape = self.universe.panel.open.shape
        taker = self.taker_buy
        if not isinstance(taker, np.ndarray) or taker.dtype != np.float64 or taker.shape != shape:
            raise ValueError(f"taker_buy must be a float64 array of shape {shape}")
        stray = int(np.isfinite(taker[~book.has_bar(self.universe.panel)]).sum())
        if stray:
            raise ValueError(f"taker_buy is finite on {stray} days without a bar")

    @property
    def panel(self) -> book.Panel:
        return self.universe.panel


def _check_frames(bars: Mapping[str, pd.DataFrame]) -> None:
    """Refuse a frame without the taker-buy column and a frame with a bar that ends after the end of exploration."""
    lacking = sum(1 for frame in bars.values() if TAKER_COLUMN not in frame.columns)
    if lacking:
        raise UniverseError(f"{lacking} bar frames lack the column {TAKER_COLUMN}")
    beyond = 0
    for frame in bars.values():
        if len(frame) and "openTime" in frame.columns:
            opens = as_ms(frame["openTime"], "openTime")
            # CHOICE: this is the study brief's refusal with the boundary corrected (ruling A53). A bar that opens on
            # 2024-12-31 00:00 UTC ends exactly at the end of exploration and is valid, so the test is strictly above.
            if bool((opens + book.DAY_MS > EXPLORE_END_MS).any()):
                beyond += 1
    if beyond:
        raise UniverseError(f"{beyond} bar frames hold a bar beyond the end of exploration")


def market_from_frames(
    bars: Mapping[str, pd.DataFrame],
    funding: Mapping[str, pd.DataFrame],
    *,
    classes_sha256: str,
    exchange_info_sha256: str,
    missing_bars: Iterable[str] = (),
    unclassified_sealed_only: int = 0,
) -> FlowMarket:
    """Build a `FlowMarket` from one daily bar frame and one funding frame per symbol.

    The panel is `x1_universe.universe_from_frames`, unchanged. The taker-buy array follows the panel's rows and
    columns, and a day without a bar (a flat zero-volume bar included) has no taker-buy volume either.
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
    taker = np.full(panel.open.shape, np.nan, dtype=np.float64)
    first = int(panel.days[0])
    for j, symbol in enumerate(panel.symbols):
        frame = bars[symbol]
        rows = (as_ms(frame["openTime"], "openTime") - first) // book.DAY_MS
        taker[rows, j] = frame[TAKER_COLUMN].to_numpy(dtype=np.float64)
    taker[~book.has_bar(panel)] = np.nan
    return FlowMarket(universe, taker)


# CHOICE: `load_market` is a copy of `x1_universe.load_universe` (`x1_universe.py:364-401`), because `load_universe`
# discards the bar frames and the taker-buy column is read from them. It cannot call the private helpers
# `_has_exploration_period` and `_read` of `x1_universe.py:352-361`, so both are copied here (three lines each). The
# copy compares with `SEALED_FROM_PERIOD`, imported by name, and defines no second constant of its own.
def _has_exploration_period(periods: Iterable[tuple[str, str]]) -> bool:
    """True when a manifest entry (period, key) names a period before 2025-01. Periods are `YYYY-MM` or `YYYY-MM-DD`."""
    return any(period[:7] < SEALED_FROM_PERIOD for period, _key in periods)


def _read(reader: Any, pull: pulls.Pull, symbol: str) -> pd.DataFrame:
    try:
        return reader(pull, symbol)
    except (zipfile.BadZipFile, ValueError) as exc:
        raise ReaderError(f"{type(exc).__name__} {pull.directory}") from exc


def load_market(bars_pull: pulls.Pull, funding_pull: pulls.Pull, classes: Classes) -> FlowMarket:
    """Load the included symbols of the `um-1d` pull, their funding and their taker-buy volume.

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


def open_market(bars_dir: str | Path, funding_dir: str | Path, classes: Classes) -> FlowMarket:
    """Open both pulls and load the market. Both commands call this one function, so that a test can replace it."""
    return load_market(pulls.open_pull(bars_dir), pulls.open_pull(funding_dir), classes)


def pull_fingerprint(directory: str | Path, *, dataset: str = "pull") -> str:
    """The sha256 hex of the bytes of `<directory>/SHA256SUMS`.

    CHOICE: the keyword-only `dataset` is an addition to the signature of ruling A47 and is used only in the message of
    the refusal. Limit: the sums file is hashed and the zip files are not hashed again, as in the scan, so a
    fingerprint shows that the caller named the pull whose sums file it hashed and nothing more.
    """
    path = Path(directory) / "SHA256SUMS"
    if not path.is_file():
        raise UniverseError(f"the {dataset} pull has no SHA256SUMS file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


# 2. Usable days


def _check_taker(panel: book.Panel, taker_buy: np.ndarray) -> None:
    if not isinstance(panel, book.Panel):
        raise ValueError("panel must be a book.Panel")
    shape = panel.open.shape
    if not isinstance(taker_buy, np.ndarray) or taker_buy.dtype != np.float64 or taker_buy.shape != shape:
        raise ValueError(f"taker_buy must be a float64 array of shape {shape}")


def day_month_labels(days: np.ndarray) -> np.ndarray:
    """The `YYYY-MM` label of every day (epoch milliseconds, UTC)."""
    return np.asarray(days).astype("datetime64[ms]").astype("datetime64[M]").astype(str)


def month_ends(days: np.ndarray) -> tuple[list[str], np.ndarray]:
    """The `YYYY-MM` of every calendar month in the panel and the index of its last panel day.

    A copy of `x1_preflight._month_ends` (`x1_preflight.py:53`), which is private.
    """
    months = np.asarray(days).astype("datetime64[ms]").astype("datetime64[M]")
    uniq, first = np.unique(months, return_index=True)
    last = np.append(first[1:], len(days)) - 1
    return [str(m) for m in uniq], last


def _bar(panel: book.Panel) -> np.ndarray:
    """A bar of section 6: the panel has a bar and its volume is above zero."""
    with np.errstate(invalid="ignore"):
        return np.isfinite(panel.open) & (panel.volume > 0)


def _day_tests(panel: book.Panel, taker_buy: np.ndarray) -> dict[str, np.ndarray]:
    """The day-level test of each signal on its own, before the bar and the masks (a NaN compares false)."""
    with np.errstate(invalid="ignore"):
        return {
            "tbi": np.isfinite(taker_buy) & (taker_buy > 0) & (taker_buy < panel.volume),
            "clv": (panel.low <= panel.close) & (panel.close <= panel.high),
        }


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


def usable_days(
    panel: book.Panel, taker_buy: np.ndarray, masked_months: Mapping[str, Iterable[str]] | None = None
) -> dict[str, np.ndarray]:
    """`{"tbi": bool (T, N), "clv": bool (T, N)}`, the days that a score may use.

    A bar is a panel bar with volume above zero. `tbi` needs 0 < B < V, `clv` needs lo <= C <= H. A day in a masked
    month of the signal is unusable for it. A bar with zero volume that is not flat is a bar for the book and is
    unusable here for both signals.
    """
    _check_taker(panel, taker_buy)
    masks = _month_masks(panel, masked_months)
    bar = _bar(panel)
    tests = _day_tests(panel, taker_buy)
    out: dict[str, np.ndarray] = {}
    for signal in decl.SIGNALS:
        usable = bar & tests[signal]
        if signal in masks:
            usable = usable & ~masks[signal][:, None]
        out[signal] = usable
    return out


# 3. The two scores


def shift_rows(a: np.ndarray, k: int) -> np.ndarray:
    """`out[t] = a[t - k]`, NaN for t < k. A copy of `c1m_features._shift` (`c1m_features.py:548`), which is private."""
    out = np.full(a.shape, np.nan, dtype=np.float64)
    if k < a.shape[0]:
        out[k:] = a[: a.shape[0] - k]
    return out


def window_sum(a: np.ndarray, length: int) -> np.ndarray:
    """The sum of `a` over rows t - length + 1 to t, NaN if any of them is NaN or before the first row.

    A copy of `c1m_features._window_sum` (`c1m_features.py:555`), which is private: start from a copy of `a`, then add
    `shift_rows(a, k)` for k from 1 to length - 1.
    """
    acc = a.copy()
    for k in range(1, length):
        acc = acc + shift_rows(a, k)
    return acc


def window_all(mask: np.ndarray, length: int) -> np.ndarray:
    """True at row t when `mask` is True on every row t - length + 1 to t, and False for t < length - 1.

    A copy of the rolling rule of `x1_preflight._covered` (`x1_preflight.py:71`), which is private.
    """
    if isinstance(length, bool) or not isinstance(length, (int, np.integer)) or length < 1:
        raise ValueError("length must be an integer >= 1")
    length = int(length)
    t_len = mask.shape[0]
    out = np.zeros(mask.shape, dtype=bool)
    if t_len < length:
        return out
    counts = np.zeros((t_len + 1, mask.shape[1]), dtype=np.int64)
    np.cumsum(mask, axis=0, out=counts[1:])
    rows = np.arange(length - 1, t_len)
    out[rows] = (counts[rows + 1] - counts[rows + 1 - length]) == length
    return out


@dataclass(frozen=True, eq=False)
class FlowScores:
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
    out: list[int] = []
    for L in lookbacks:
        if isinstance(L, bool) or not isinstance(L, (int, np.integer)) or L < 1:
            raise ValueError("a lookback must be an integer >= 1")
        out.append(int(L))
    return tuple(dict.fromkeys(out))


def scores_from_flow(
    panel: book.Panel,
    taker_buy: np.ndarray,
    *,
    masked_months: Mapping[str, Iterable[str]] | None = None,
    signals: Sequence[str] = decl.SIGNALS,
    lookbacks: Sequence[int] = decl.LOOKBACKS,
) -> FlowScores:
    """The scores of the signals at the lookbacks. The signature is the interface of the registered calibration.

    A score exists at (t, i) only if all L days t - L + 1 to t are usable for that signal for coin i. A window that
    starts before the first row, or holds one unusable day, gives NaN. Nothing is carried and nothing is replaced by
    zero, clipped or standardised.

    `tbi` is the sum of B over the window divided by the sum of V over it, less 0.5. `clv` is the mean over the window
    of the day's centred term (C - lo) / (H - lo) - 0.5, a term of zero on a day with H equal to lo.
    """
    names = _check_signals(signals)
    lengths = _check_lookbacks(lookbacks)
    _check_taker(panel, taker_buy)
    usable = usable_days(panel, taker_buy, masked_months)
    matrices: dict[tuple[str, int], np.ndarray] = {}
    with np.errstate(invalid="ignore", divide="ignore"):
        if "tbi" in names:
            taken = np.where(usable["tbi"], taker_buy, np.nan)
            volume = np.where(usable["tbi"], panel.volume, np.nan)
            for L in lengths:
                matrices[("tbi", L)] = window_sum(taken, L) / window_sum(volume, L) - 0.5
        if "clv" in names:
            span = panel.high - panel.low
            # CHOICE: "the day's term counting as zero when H equals lo" is read as the CENTRED term being zero, so
            # frac is 0.5 on such a day (the study brief's table of choices, ruling A52).
            frac = np.where(span > 0, (panel.close - panel.low) / span, 0.5)
            term = np.where(usable["clv"], frac - 0.5, np.nan)
            for L in lengths:
                matrices[("clv", L)] = window_sum(term, L) / L
    return FlowScores(MappingProxyType(matrices))


def signal_matrix(scores: FlowScores, name: str, L: int) -> np.ndarray:
    """The (T, N) matrix of a signal at lookback L. An unknown name or a lookback that was not computed raises."""
    if name not in decl.SIGNALS:
        raise ValueError(f"unknown signal name {name!r}")
    try:
        return scores.matrices[(name, int(L))]
    except KeyError:
        raise ValueError(f"{name} was not computed at L = {L}") from None


# 4. The preflight


def _month_set(windows: Mapping[str, tuple[str, Iterable[str]]], signal: str) -> tuple[str, tuple[str, ...]]:
    first, masked = windows[signal]
    return str(first), tuple(str(m) for m in masked)


def preflight_xs2(
    market: FlowMarket, windows: Mapping[str, tuple[str, Iterable[str]]], kept: Sequence[str]
) -> dict[str, Any]:
    """The return-free preflight of XS2: counts, ISO day names and month names, no value of a bar or a funding row.

    `windows` maps a signal to `(first_month, masked_months)` (`decl.declared_windows`), `kept` is the tuple of kept
    signals. The result has two blocks, `base` (X1's preflight without its signal availability) and `xs2`.
    """
    kept_names = _check_signals(kept)
    if not kept_names:
        raise ValueError("at least one kept signal is required")
    absent = [s for s in kept_names if s not in windows]
    if absent:
        raise ValueError(f"windows lack the kept signals {absent}")
    panel, taker = market.panel, market.taker_buy
    # CHOICE: reusing the public function keeps the funding gap counts and the reader totals identical to X1's.
    base = {
        key: value
        for key, value in x1_preflight.preflight(market.universe).items()
        if key not in ("label", "notes", "signalAvailability")
    }
    shown = {signal: _month_set(windows, signal) for signal in kept_names}
    masks = {signal: shown[signal][1] for signal in kept_names}
    usable = usable_days(panel, taker, masks)
    bar = _bar(panel)
    tests = _day_tests(panel, taker)
    labels = day_month_labels(panel.days)
    volume, taken = panel.volume, taker
    with np.errstate(invalid="ignore"):
        classes = {
            "tbi": {
                "takerBuyMissing": bar & np.isnan(taken),
                "takerBuyNegative": bar & (taken < 0),
                "takerBuyZero": bar & (taken == 0),
                "takerBuyEqualVolume": bar & (taken == volume),
                "takerBuyAboveVolume": bar & (taken > volume),
            },
            "clv": {
                "closeAboveHigh": bar & (panel.close > panel.high),
                "closeBelowLow": bar & (panel.close < panel.low) & ~(panel.close > panel.high),
            },
        }
    flat = usable["clv"] & (panel.high == panel.low) if "clv" in kept_names else None

    usable_block: dict[str, Any] = {}
    defect_block: dict[str, Any] = {}
    per_coin: dict[str, dict[str, int]] = {symbol: {} for symbol in panel.symbols}
    blocked_block: dict[str, Any] = {}
    availability_block: dict[str, Any] = {}
    scores = scores_from_flow(panel, taker, masked_months=masks, signals=kept_names, lookbacks=decl.LOOKBACKS)
    rank = book.decision_ranks(panel)
    month_names, month_last = month_ends(panel.days)
    day_names = [iso_day(int(d)) for d in panel.days]
    for signal in kept_names:
        failing = bar & ~tests[signal]
        masked_days = bar & tests[signal] & np.isin(labels, list(masks[signal]))[:, None]
        usable_block[signal] = {
            "barDays": int(bar.sum()),
            "defectDays": int(failing.sum()),
            "maskedDays": int(masked_days.sum()),
            "usableDays": int(usable[signal].sum()),
        }
        defect_block[signal] = {name: int(mask.sum()) for name, mask in classes[signal].items()}
        if signal == "tbi":
            for j, symbol in enumerate(panel.symbols):
                per_coin[symbol]["tbiDefectDays"] = int(failing[:, j].sum())
        else:
            assert flat is not None
            # CHOICE: `flatRangeDays` sits in the `clv` block of `defects`, beside the two classes and not among them:
            # it counts usable days after the masks, so it is not a part of the sum that equals `defectDays`.
            defect_block[signal]["flatRangeDays"] = int(flat.sum())
            for j, symbol in enumerate(panel.symbols):
                per_coin[symbol]["clvOutsideDays"] = int(failing[:, j].sum())
                per_coin[symbol]["clvFlatRangeDays"] = int(flat[:, j].sum())
        blocked_block[signal] = {}
        availability_block[signal] = {}
        for L in decl.LOOKBACKS:
            blocked = window_all(bar, L) & ~window_all(usable[signal], L)
            blocked_block[signal][str(L)] = int(blocked.sum())
            score = np.isfinite(signal_matrix(scores, signal, L))
            first_day: dict[str, str | None] = {}
            for U in decl.UNIVERSES:
                members = (score & (rank <= U)).sum(axis=1)
                hit = np.flatnonzero(members >= book.MIN_CANDIDATES)
                first_day[str(U)] = day_names[int(hit[0])] if len(hit) else None
            total = score.sum(axis=1)
            availability_block[signal][str(L)] = {
                "monthEnd": {m: int(total[i]) for m, i in zip(month_names, month_last, strict=True)},
                "firstDayWith10Fresh": first_day,
            }
    return {
        "base": base,
        "xs2": {
            "keptSignals": list(kept_names),
            "windows": {
                signal: {"firstMonth": shown[signal][0], "maskedMonths": list(shown[signal][1])}
                for signal in kept_names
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


# 5. The price test of clv


def clv_price_test(
    panel: book.Panel, *, included_count: int, bars_fingerprint: str, classes_sha256: str
) -> dict[str, Any]:
    """The verdict document of the return-free price test of `clv`, as section 7 of brief 32b lays it out.

    It reads the panel only by comparison (a bar exists, `lo <= C <= H`, `H == lo`), makes no score and no rank, and
    counts the days of the 60 months of Stage 0 (2020-01 to 2024-12) only. Every count is a Python int.
    """
    if not isinstance(panel, book.Panel):
        raise ValueError("panel must be a book.Panel")
    if isinstance(included_count, bool) or not isinstance(included_count, (int, np.integer)) or included_count < 0:
        raise ValueError("included_count must be a non-negative integer")
    for name, value in (("bars_fingerprint", bars_fingerprint), ("classes_sha256", classes_sha256)):
        if not isinstance(value, str) or not _HEX64.fullmatch(value):
            raise ValueError(f"{name} must be 64 lowercase hex characters")
    months = stage0.MONTHS
    index = {month: i for i, month in enumerate(months)}
    month_of_day = np.array([index.get(label, -1) for label in day_month_labels(panel.days).tolist()], dtype=np.int64)
    bar = _bar(panel)
    with np.errstate(invalid="ignore"):
        inside = (panel.low <= panel.close) & (panel.close <= panel.high)
        flat_range = panel.high == panel.low
    in_months = (month_of_day >= 0)[:, None]
    bar_in = bar & in_months
    ok = bar & inside
    outside = bar_in & ~inside
    flat = bar_in & inside & flat_range
    with_bar = int((bar_in.sum(axis=0) > 0).sum())
    if included_count < with_bar:
        raise ValueError("included_count is below the number of symbols with a bar in the 60 months")
    rows: list[stage0.MonthRow] = []
    for i, month in enumerate(months):
        selected = month_of_day == i
        bar_days = bar[selected].sum(axis=0)
        ok_days = ok[selected].sum(axis=0)
        for j, symbol in enumerate(panel.symbols):
            # The second count is a filler equal to the bar days, so that no count exceeds them.
            rows.append(stage0.MonthRow(symbol, month, int(bar_days[j]), int(bar_days[j]), int(ok_days[j])))
    counts = stage0.monthly_counts(rows, set(panel.symbols))
    rule = stage0.apply_input_rule(counts, 0, 1)["clv"]
    return {
        "marking": stage0.MARKING,
        "schema": decl.PRICE_TEST_SCHEMA,
        "inputs": {"barsFingerprint": bars_fingerprint, "classesSha256": classes_sha256},
        "counts": {
            "includedSymbols": int(included_count),
            "symbolsWithAnyBar": with_bar,
            "barDays": int(bar_in.sum()),
            "closeOutsideRange": int(outside.sum()),
            "flatRangeDays": int(flat.sum()),
            "symbolsWithAnyOutside": int((outside.sum(axis=0) > 0).sum()),
        },
        "monthly": [
            {
                "month": c.month,
                "symbolsWithBars": int(c.symbols_with_bars),
                "clvInput": int(c.symbols_with_input["clv"]),
            }
            for c in counts
        ],
        "verdict": {
            "enters": bool(rule.enters),
            "reason": rule.reason,
            "firstMonth": rule.first_month,
            "masked": list(rule.masked),
        },
    }


def price_test_json(document: dict[str, Any]) -> str:
    return json.dumps(document, sort_keys=True, indent=1, allow_nan=False) + "\n"


# 6. The commands


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def _write_new(path: str | Path, text: str, mode: int | None = None) -> bytes:
    """Create `path` exclusively and write `text`. A file that this call created is removed again if writing fails."""
    data = text.encode("utf-8")
    with Path(path).open("xb") as handle:
        try:
            handle.write(data)
        except OSError:
            handle.close()
            Path(path).unlink(missing_ok=True)
            raise
    if mode is not None:
        os.chmod(path, mode)
    return data


def _open_checked(args: argparse.Namespace, classes: Classes) -> tuple[FlowMarket | None, int]:
    """The market, or None and the exit code 2 after the failure line is printed.

    A refusal of the loader (`UniverseError`, counts and constant names only) is printed in full. A `ReaderError`
    is a subclass of `UniverseError` and is caught first. Any other `ValueError` or `zipfile.BadZipFile` comes from a
    reader or from the pull's own validation, whose messages can quote rows, so one line with the exception class and
    the two paths is printed instead, as `x1_preflight._reader_failure` does.
    """
    try:
        return open_market(args.bars_pull, args.funding_pull, classes), 0
    except ReaderError as exc:
        return None, _fail(f"{type(exc).__name__} {args.bars_pull} {args.funding_pull}")
    except UniverseError as exc:
        return None, _fail(str(exc))
    except (zipfile.BadZipFile, zlib.error, ValueError) as exc:
        return None, _fail(f"{type(exc).__name__} {args.bars_pull} {args.funding_pull}")
    except (KeyError, OSError) as exc:
        return None, _fail(str(exc))


def _run_price_test(args: argparse.Namespace) -> int:
    try:
        classes = load_classes(args.classes)
    except (ValueError, OSError) as exc:
        return _fail(str(exc))
    if not _HEX64.fullmatch(args.bars_fingerprint):
        return _fail("--bars-fingerprint must be 64 lowercase hex characters")
    try:
        computed = pull_fingerprint(args.bars_pull, dataset=BARS_DATASET)
    except (UniverseError, OSError) as exc:
        return _fail(str(exc))
    if computed != args.bars_fingerprint:
        return _fail(f"the {BARS_DATASET} fingerprint given differs from the SHA256SUMS of the pull")
    market, code = _open_checked(args, classes)
    if market is None:
        return code
    try:
        document = clv_price_test(
            market.panel,
            included_count=len(included_symbols(classes)),
            bars_fingerprint=args.bars_fingerprint,
            classes_sha256=classes.file_sha256,
        )
        data = _write_new(args.out, price_test_json(document), 0o444)
    except (ValueError, OSError) as exc:
        return _fail(str(exc))
    verdict, counts = document["verdict"], document["counts"]
    if verdict["enters"]:
        third = f"clv enters first_month {verdict['firstMonth']} masked_months {len(verdict['masked'])}"
    else:
        third = f"clv leaves reason {verdict['reason']}"
    print(f"out {args.out}")
    print(f"sha256 {hashlib.sha256(data).hexdigest()}")
    print(third)
    print(f"months {len(document['monthly'])}")
    print(f"symbols_with_any_bar {counts['symbolsWithAnyBar']}")
    print(f"bar_days {counts['barDays']}")
    print(f"close_outside_range {counts['closeOutsideRange']}")
    print(f"flat_range_days {counts['flatRangeDays']}")
    return 0


def _declared_text(mapping: Mapping[str, Any], section: str, key: str) -> str:
    block = mapping.get(section) if isinstance(mapping, Mapping) else None
    value = block.get(key) if isinstance(block, Mapping) else None
    if not isinstance(value, str):
        raise ValueError(f"the declaration has no {section}.{key}")
    return value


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
    market, code = _open_checked(args, classes)
    if market is None:
        return code
    try:
        result = preflight_xs2(market, windows, kept)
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
    parser = argparse.ArgumentParser(prog="python -m sandbox.xs2_features")
    commands = parser.add_subparsers(dest="command", required=True)
    price = commands.add_parser("price-test")
    price.add_argument("--bars-pull", required=True)
    price.add_argument("--funding-pull", required=True)
    price.add_argument("--classes", required=True)
    price.add_argument("--bars-fingerprint", required=True)
    price.add_argument("--out", required=True)
    preflight = commands.add_parser("preflight")
    preflight.add_argument("--bars-pull", required=True)
    preflight.add_argument("--funding-pull", required=True)
    preflight.add_argument("--classes", required=True)
    preflight.add_argument("--declaration", required=True)
    preflight.add_argument("--declaration-sha256", required=True)
    preflight.add_argument("--out", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "price-test":
        return _run_price_test(args)
    return _run_preflight(args)


if __name__ == "__main__":
    raise SystemExit(main())
