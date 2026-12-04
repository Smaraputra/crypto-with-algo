"""The feature builder of study C1m, in two layers. SANDBOX, exploration, no claim.

The specification is the study brief `briefs/C1m-carry-positioning-draft5.md` (sections "Common quantities", "Pairs of
perp and spot", "Funding as an input and as a cost", "The registered calibration for C1m" and engine part 4). Nothing
here reads a file of a pull, a price level of a real market or the network: every function takes frames or arrays that
the caller has loaded, and every function is pure.

Layer 0 (funding): `funding_daily` turns one coin's funding frame into one sum of settlement rates per UTC day and a
per-day coverage flag from Amendment 1's gaps (`scan.funding_gaps`).

Layer 1 (rows to daily values): `coin_daily_metrics` reads one coin's 5-minute metrics frame once and keeps daily
values only (the open interest at the cut-off instant, and per ratio column the sum of ln(ratio) and the count of rows
with a positive finite ratio over the day's window). `daily_metrics` does it for several coins.

Layer 2 (daily values to scores): `scores_from_daily` takes ONLY daily arrays (`DailyInputs`) and returns the scores
of the grid. The registered calibration calls this layer on synthetic daily values.

Day t is the daily bar that opens at `days[t]`. The decision instant is D(t) = `days[t]` + 1 day. The metrics cut-off
is T(t) = D(t) less 1 hour. A score at row t uses only inputs at rows up to t.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, book
from sandbox import c1m_declaration as decl
from sandbox.bars import funding_settlement_hour
from sandbox.checks.c1m_coverage import LOCKED_METRICS_FILES
from sandbox.scan import funding_gaps
from sandbox.series import as_ms

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
FIVE_MIN_MS = 300_000

# The three ratio columns of the metrics frame, and the signal name that reads each.
RATIO_COLUMNS = ("topTraderPositionRatio", "globalAccountRatio", "takerLongShortRatio")
RATIO_SIGNALS = {
    "lsrTop": "topTraderPositionRatio",
    "lsrGlobal": "globalAccountRatio",
    "taker": "takerLongShortRatio",
}
OI_COLUMN = "openInterest"

# Every signal name of the grid, the funding level included (single-coin cells read it, book cells do not).
SIGNAL_NAMES = ("fund", "fdelta", "basis", "bchg", "doi", "oipx", "lsrTop", "lsrGlobal", "taker")

# The 80% rule as an integer comparison: lncount_sum * 5 >= 4 * 288 * L (a test pins both numbers to the declaration).
SHARE_NUMERATOR = 4
SHARE_DENOMINATOR = 5

_PERIOD_DAY = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_VALID_MULTIPLIERS = (1, 1000, 1_000_000)
_GAP_KINDS = ("a", "b", "c")

__all__ = [
    "DAY_MS",
    "HOUR_MS",
    "OI_COLUMN",
    "RATIO_COLUMNS",
    "RATIO_SIGNALS",
    "SIGNAL_NAMES",
    "CoinDaily",
    "DailyInputs",
    "DailyMetrics",
    "FundingDaily",
    "Pair",
    "Scores",
    "assemble_daily_metrics",
    "coin_daily_metrics",
    "daily_inputs",
    "daily_metrics",
    "decision_instants",
    "funding_daily",
    "locked_metrics_days",
    "metrics_cutoffs",
    "multiplier_vector",
    "read_pairs",
    "scores_from_daily",
    "signal_matrix",
    "spot_close_matrix",
]


# 1. Days and instants


def _check_days(days: object) -> np.ndarray:
    if not isinstance(days, np.ndarray) or days.ndim != 1 or days.dtype != np.int64 or len(days) == 0:
        raise ValueError("panel_days must be a non-empty 1-D int64 array")
    if (days % DAY_MS != 0).any() or (np.diff(days) != DAY_MS).any():
        raise ValueError("panel_days must be consecutive whole days")
    if int(days[-1]) >= EXPLORE_END_MS:
        raise ValueError("panel_days reach 2025-01-01 or later: the sealed span is not read")
    return days


def decision_instants(panel_days: np.ndarray) -> np.ndarray:
    """D(j) = the open of day j plus one day, in milliseconds."""
    return _check_days(panel_days) + DAY_MS


def metrics_cutoffs(panel_days: np.ndarray) -> np.ndarray:
    """T(j) = D(j) less `METRICS_LAG_HOURS` hours: the last instant whose metrics row day j may use."""
    return decision_instants(panel_days) - decl.METRICS_LAG_HOURS * HOUR_MS


# 2. The list of pairs


@dataclass(frozen=True)
class Pair:
    """One entry of the committed list of pairs: a perp, its spot symbol and the multiplier m."""

    perp: str
    spot: str
    multiplier: int
    kind: str
    name_only: bool


def read_pairs(path: Path | None = None) -> dict[str, Pair]:
    """The committed list of pairs by perp symbol.

    The bytes are hashed and the same bytes are parsed, so the file read is the file checked. The hash must equal
    `c1m_declaration.PAIRS_SHA256`, else a ValueError is raised. `path` defaults to `c1m_declaration.PAIRS_PATH`.
    """
    source = decl.PAIRS_PATH if path is None else Path(path)
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != decl.PAIRS_SHA256:
        raise ValueError("the list of pairs differs from the committed list (sha256 mismatch)")
    document = json.loads(raw.decode("utf-8"))
    out: dict[str, Pair] = {}
    for entry in document["pairs"]:
        multiplier = entry["multiplier"]
        if isinstance(multiplier, bool) or multiplier not in _VALID_MULTIPLIERS:
            raise ValueError(f"{entry['perp']}: multiplier must be one of {_VALID_MULTIPLIERS}")
        perp = entry["perp"]
        if perp in out:
            raise ValueError(f"{perp}: listed twice")
        out[perp] = Pair(perp, entry["spot"], int(multiplier), entry["kind"], bool(entry["nameOnly"]))
    return out


def multiplier_vector(pairs: Mapping[str, Pair], symbols: Sequence[str]) -> np.ndarray:
    """The multiplier m of each symbol, NaN for a perp without a pair (its basis is all NaN)."""
    return np.array([float(pairs[s].multiplier) if s in pairs else math.nan for s in symbols], dtype=np.float64)


def spot_close_matrix(
    spot_frames: Mapping[str, pd.DataFrame], pairs: Mapping[str, Pair], panel: book.Panel
) -> np.ndarray:
    """The paired spot symbol's daily close on the panel's day grid, NaN where the spot has no bar.

    `spot_frames` holds one daily frame per SPOT symbol with the columns `openTime`, `open`, `high`, `low`, `close`
    and `volume`. A bar with zero volume and open = high = low = close is missing (as in the panel). A kept bar with a
    non-positive or non-finite price is refused.
    """
    t_len, n = panel.open.shape
    out = np.full((t_len, n), np.nan, dtype=np.float64)
    d0 = int(_check_days(panel.days)[0])
    needed = ("openTime", "open", "high", "low", "close", "volume")
    for j, symbol in enumerate(panel.symbols):
        pair = pairs.get(symbol)
        if pair is None or pair.spot not in spot_frames:
            continue
        frame = spot_frames[pair.spot]
        absent = [c for c in needed if c not in frame.columns]
        if absent:
            raise ValueError(f"{pair.spot}: missing columns {absent}")
        if len(frame) == 0:
            continue
        times = as_ms(frame["openTime"], f"{pair.spot} openTime")
        if (times % DAY_MS != 0).any():
            raise ValueError(f"{pair.spot}: openTime must be whole days")
        if len(np.unique(times)) != len(times):
            raise ValueError(f"{pair.spot}: duplicate day")
        o, h, lo, c, v = (np.asarray(frame[k], dtype=np.float64) for k in ("open", "high", "low", "close", "volume"))
        flat_empty = (v == 0.0) & (o == h) & (h == lo) & (lo == c)
        kept = ~flat_empty
        if not np.isfinite(c[kept]).all() or (c[kept] <= 0.0).any():
            raise ValueError(f"{pair.spot}: a kept bar has a non-positive or non-finite close")
        day = (times - d0) // DAY_MS
        inside = (day >= 0) & (day < t_len) & kept
        out[day[inside], j] = c[inside]
    return out


# 3. Layer 0: funding to daily sums and coverage flags


@dataclass(frozen=True, eq=False)
class FundingDaily:
    """`sums[t, i]`: the sum of the rates of the settlements whose rounded time falls in UTC day t, a per-day rate on
    notional whatever the stated interval. `ok[t, i]`: no funding gap of Amendment 1 meets day t. `gaps`: the number
    of gaps by kind (a, b, c) of each coin. The rule for days before a coin's first bar is not here: layer 2 applies
    it from the panel."""

    sums: np.ndarray
    ok: np.ndarray
    gaps: Mapping[str, Mapping[str, int]]


def funding_daily(
    frames: Mapping[str, pd.DataFrame],
    panel: book.Panel,
    gap_info: Mapping[str, tuple[int, int]] | None = None,
) -> FundingDaily:
    """Daily funding sums and coverage flags for every coin of the panel.

    `frames` holds one funding frame per perp symbol with the columns `time` (ms), `rate` and `intervalHours`. The
    settlement time of a row is `bars.funding_settlement_hour(time)`, and a rate is summed into the UTC day of that
    time. A settlement outside the panel's days is ignored, except that a rounded time at or after 2025-01-01 raises a
    ValueError (the sealed span is not read), and so does a panel whose last day is at or after 2025-01-01.

    Coverage: the gaps are those of `scan.funding_gaps` (Amendment 1: kinds a and b, and kind c up to the end), with
    the coin's first and last perp 1d bar as reference bars, as the brief says for the funding window rule. The first
    reference open is the open of the coin's first bar on the panel, and the last reference close is the open of its
    last bar plus one day, at most the end of exploration. `gap_info` may give `(first_open_ms, last_close_ms)` for a
    coin instead (a coin without bars on the panel needs it to have any coverage).
    """
    t_len, n = panel.open.shape
    d0 = int(_check_days(panel.days)[0])
    bar = book.has_bar(panel)
    sums = np.zeros((t_len, n), dtype=np.float64)
    ok = np.ones((t_len, n), dtype=bool)
    gaps_by_symbol: dict[str, dict[str, int]] = {}
    for j, symbol in enumerate(panel.symbols):
        frame = frames.get(symbol)
        if frame is None:
            frame = pd.DataFrame(
                {"time": np.empty(0, dtype=np.int64), "rate": np.empty(0), "intervalHours": np.empty(0)}
            )
        for column in ("time", "rate", "intervalHours"):
            if column not in frame.columns:
                raise ValueError(f"{symbol}: funding frame lacks the column {column}")
        if len(frame):
            times = as_ms(frame["time"], f"{symbol} time")
            rates = np.asarray(frame["rate"], dtype=np.float64)
            if not np.isfinite(rates).all():
                raise ValueError(f"{symbol}: funding rate must be finite")
            settle = np.fromiter((funding_settlement_hour(int(t)) for t in times), dtype=np.int64, count=len(times))
            if (settle >= EXPLORE_END_MS).any():
                raise ValueError(f"{symbol}: a settlement is dated 2025-01-01 or later: the sealed span is not read")
            day = (settle - d0) // DAY_MS
            inside = (day >= 0) & (day < t_len)
            if inside.any():
                sums[:, j] = np.bincount(day[inside], weights=rates[inside], minlength=t_len)
        if gap_info is not None and symbol in gap_info:
            first_open, last_close = int(gap_info[symbol][0]), int(gap_info[symbol][1])
        else:
            # CHOICE: the reference bars are the first and last bar of the PANEL (a bar that is not flat and empty),
            # which `scan.funding_gaps` takes as `first_open_ms` and `last_close_ms`. `checks/c1m_coverage.py` takes
            # them from the raw file rows (`_span_counts`), and `gap_info` lets a caller give those instead.
            present = np.flatnonzero(bar[:, j])
            if present.size == 0:
                ok[:, j] = False
                gaps_by_symbol[symbol] = dict.fromkeys(_GAP_KINDS, 0)
                continue
            first_open = d0 + int(present[0]) * DAY_MS
            last_close = min(d0 + (int(present[-1]) + 1) * DAY_MS, EXPLORE_END_MS)
        found = funding_gaps(frame[["time", "intervalHours"]], first_open, last_close)
        counts = dict.fromkeys(_GAP_KINDS, 0)
        for gap in found:
            counts[gap.kind] += 1
            lo = max((gap.first - d0) // DAY_MS, 0)
            hi = min((gap.last - d0) // DAY_MS, t_len - 1)
            if lo <= hi:
                ok[lo : hi + 1, j] = False
        gaps_by_symbol[symbol] = counts
    return FundingDaily(sums, ok, MappingProxyType({s: MappingProxyType(c) for s, c in gaps_by_symbol.items()}))


# 4. Layer 1: metrics rows to daily values


@dataclass(frozen=True, eq=False)
class CoinDaily:
    """One coin's daily values over the panel's days (arrays of length T).

    `oi[j]` is the open interest column value of the last row at or before T(j) and not older than 1 hour, else NaN.
    `lnsum[col][j]` and `lncount[col][j]` are the sum of ln(ratio) and the number of rows with a positive finite ratio
    over the rows with time in (T(j) less 1 day, T(j)], per ratio column.
    """

    oi: np.ndarray
    lnsum: Mapping[str, np.ndarray]
    lncount: Mapping[str, np.ndarray]


@dataclass(frozen=True, eq=False)
class DailyMetrics:
    """The daily values of several coins as (T, N) arrays, columns in `symbols` order. `missing[t, i]` is true for a
    day with no metrics because a named file was treated as missing."""

    symbols: tuple[str, ...]
    oi: np.ndarray
    lnsum: Mapping[str, np.ndarray]
    lncount: Mapping[str, np.ndarray]
    missing: np.ndarray


def locked_metrics_days(
    missing_pairs: Sequence[tuple[str, str]], symbols: Sequence[str], panel_days: np.ndarray
) -> np.ndarray:
    """A (T, N) mask of the days of the named (symbol, period) metrics files that are treated as missing.

    A period is a UTC day `YYYY-MM-DD`. The list is named (`checks.c1m_coverage.LOCKED_METRICS_FILES` is the default
    of `daily_metrics`), a file is never judged missing by catching an error. A pair whose symbol or day is not on
    the panel marks nothing.
    """
    days = _check_days(panel_days)
    mask = np.zeros((len(days), len(symbols)), dtype=bool)
    column = {s: i for i, s in enumerate(symbols)}
    for symbol, period in missing_pairs:
        match = _PERIOD_DAY.fullmatch(period)
        if match is None:
            raise ValueError(f"{symbol}: the period {period!r} is not a day")
        start = int(datetime(int(match[1]), int(match[2]), int(match[3]), tzinfo=UTC).timestamp()) * 1000
        t = (start - int(days[0])) // DAY_MS
        if symbol in column and 0 <= t < len(days):
            mask[t, column[symbol]] = True
    return mask


def coin_daily_metrics(
    frame: pd.DataFrame, panel_days: np.ndarray, *, missing: np.ndarray | None = None
) -> tuple[CoinDaily, dict[str, int]]:
    """Layer 1 for one coin: its 5-minute frame is read once and only daily values are kept.

    The frame has the columns `time` (ms), `openInterest` and the three ratio columns (the output of
    `pulls.load_metrics`). Rows not on the 5-minute grid are dropped and counted, never valued. A row dated
    2025-01-01 or later is refused with a ValueError (the readers return none). `missing` is a boolean array of
    length T of days with no metrics (a named file): such a day has no open interest and no ratio rows.

    Returns the daily values and the counts `rows` (all rows of the frame), `offGridRows` and `lockedDays`.
    """
    days = _check_days(panel_days)
    t_len = len(days)
    if missing is None:
        missing = np.zeros(t_len, dtype=bool)
    if not isinstance(missing, np.ndarray) or missing.dtype != bool or missing.shape != (t_len,):
        raise ValueError("missing must be a boolean array of length T")
    for column in ("time", OI_COLUMN, *RATIO_COLUMNS):
        if column not in frame.columns:
            raise ValueError(f"the metrics frame lacks the column {column}")
    rows = len(frame)
    oi = np.full(t_len, np.nan, dtype=np.float64)
    lnsum = {c: np.zeros(t_len, dtype=np.float64) for c in RATIO_COLUMNS}
    lncount = {c: np.zeros(t_len, dtype=np.int64) for c in RATIO_COLUMNS}
    counts = {"rows": rows, "offGridRows": 0, "lockedDays": int(missing.sum())}
    if rows:
        times = as_ms(frame["time"], "time")
        if (times >= EXPLORE_END_MS).any():
            raise ValueError("a metrics row is dated 2025-01-01 or later: the sealed span is not read")
        on_grid = times % FIVE_MIN_MS == 0
        counts["offGridRows"] = int((~on_grid).sum())
        order = np.flatnonzero(on_grid)
        times = times[order]
        if len(times) > 1 and (np.diff(times) <= 0).any():
            perm = np.argsort(times, kind="stable")
            order, times = order[perm], times[perm]
            if (np.diff(times) == 0).any():
                # CHOICE: two on-grid rows with one time are refused, not merged: the loader already merges identical
                # duplicates and refuses conflicting ones, so a duplicate here would double count a row in a window.
                raise ValueError("duplicate metrics rows on the 5-minute grid")
        if len(times):
            cutoffs = metrics_cutoffs(days)
            hi = np.searchsorted(times, cutoffs, side="right")
            lo = np.searchsorted(times, cutoffs - DAY_MS, side="right")
            last = hi - 1
            safe = np.maximum(last, 0)
            fresh = (last >= 0) & ((cutoffs - times[safe]) <= decl.METRICS_MAX_AGE_HOURS * HOUR_MS)
            open_interest = np.asarray(frame[OI_COLUMN], dtype=np.float64)[order]
            oi = np.where(fresh, open_interest[safe], np.nan)
            for column in RATIO_COLUMNS:
                ratio = np.asarray(frame[column], dtype=np.float64)[order]
                valid = np.isfinite(ratio) & (ratio > 0.0)
                logged = np.log(np.where(valid, ratio, 1.0))
                for j in range(t_len):
                    lnsum[column][j] = logged[lo[j] : hi[j]].sum()
                    lncount[column][j] = int(valid[lo[j] : hi[j]].sum())
    # CHOICE: a day of a named missing file has no open interest and no ratio rows in its own window (zero sum, zero
    # count), even if the frame handed in holds rows of that day. Windows of other days are not edited.
    oi = np.where(missing, np.nan, oi)
    for column in RATIO_COLUMNS:
        lnsum[column][missing] = 0.0
        lncount[column][missing] = 0
    return CoinDaily(oi, MappingProxyType(lnsum), MappingProxyType(lncount)), counts


def assemble_daily_metrics(
    symbols: Sequence[str], coins: Mapping[str, CoinDaily], panel_days: np.ndarray, missing: np.ndarray
) -> DailyMetrics:
    """Stack per-coin daily values into (T, N) arrays. A symbol without an entry has no open interest and no rows."""
    days = _check_days(panel_days)
    t_len, n = len(days), len(symbols)
    if missing.shape != (t_len, n) or missing.dtype != bool:
        raise ValueError("missing must be a boolean (T, N) array")
    oi = np.full((t_len, n), np.nan, dtype=np.float64)
    lnsum = {c: np.zeros((t_len, n), dtype=np.float64) for c in RATIO_COLUMNS}
    lncount = {c: np.zeros((t_len, n), dtype=np.int64) for c in RATIO_COLUMNS}
    for i, symbol in enumerate(symbols):
        coin = coins.get(symbol)
        if coin is None:
            continue
        oi[:, i] = coin.oi
        for column in RATIO_COLUMNS:
            lnsum[column][:, i] = coin.lnsum[column]
            lncount[column][:, i] = coin.lncount[column]
    return DailyMetrics(tuple(symbols), oi, MappingProxyType(lnsum), MappingProxyType(lncount), missing.copy())


def daily_metrics(
    frames: Mapping[str, pd.DataFrame],
    symbols: Sequence[str],
    panel_days: np.ndarray,
    missing_pairs: Sequence[tuple[str, str]] = LOCKED_METRICS_FILES,
) -> tuple[DailyMetrics, dict[str, dict[str, int]]]:
    """Layer 1 for several coins: each coin's frame is read once, in `symbols` order, and only daily values are kept.

    Returns the daily values and, per coin, the counts of `coin_daily_metrics`. A symbol without a frame has no
    metrics (all days empty, counts of zero rows).
    """
    mask = locked_metrics_days(missing_pairs, symbols, panel_days)
    coins: dict[str, CoinDaily] = {}
    counts: dict[str, dict[str, int]] = {}
    for i, symbol in enumerate(symbols):
        frame = frames.get(symbol)
        if frame is None:
            counts[symbol] = {"rows": 0, "offGridRows": 0, "lockedDays": int(mask[:, i].sum())}
            continue
        coins[symbol], counts[symbol] = coin_daily_metrics(frame, panel_days, missing=mask[:, i])
    return assemble_daily_metrics(symbols, coins, panel_days, mask), counts


# 5. The daily inputs of layer 2


@dataclass(frozen=True, eq=False)
class DailyInputs:
    """Everything layer 2 reads, as daily arrays (T days, N coins, columns in `panel.symbols` order).

    - `panel`: the perp daily bars (its `days` are the panel days, its closes feed the basis and the return sign).
    - `spot_close`: (T, N) the paired spot symbol's close, NaN where there is none.
    - `multiplier`: (N,) the multiplier m of each perp, NaN for a perp without a pair.
    - `oi`: (T, N) the open interest at T(j), NaN where there is none.
    - `lnsum`, `lncount`: per ratio column (T, N), the sum of ln(ratio) and the count of rows with a positive finite
      ratio over the rows in (T(j) less 1 day, T(j)]. `lncount` is an integer array, 288 on a full day.
    - `funding_sum`: (T, N) the sum of the rates of the settlements whose rounded time is in UTC day j.
    - `funding_ok`: (T, N) true where no funding gap meets day j. The window of fund_L(t) is [D(t) - L days, D(t)),
      which is the days t - L + 1 to t, because D(t) - L days is a day boundary. So daily sums and a daily flag give
      the window exactly, and a settlement stamped at D(t) falls in day t + 1 and is not used by day t.
    """

    panel: book.Panel
    spot_close: np.ndarray
    multiplier: np.ndarray
    oi: np.ndarray
    lnsum: Mapping[str, np.ndarray]
    lncount: Mapping[str, np.ndarray]
    funding_sum: np.ndarray
    funding_ok: np.ndarray

    def __post_init__(self) -> None:
        _check_days(self.panel.days)
        t_len, n = self.panel.open.shape
        shape = (t_len, n)
        for name in ("spot_close", "oi", "funding_sum"):
            arr = getattr(self, name)
            if not isinstance(arr, np.ndarray) or arr.dtype != np.float64 or arr.shape != shape:
                raise ValueError(f"{name} must be a float64 array of shape {shape}")
        if not isinstance(self.multiplier, np.ndarray) or self.multiplier.dtype != np.float64:
            raise ValueError("multiplier must be a float64 array")
        if self.multiplier.shape != (n,):
            raise ValueError(f"multiplier must have shape {(n,)}")
        paired = self.multiplier[np.isfinite(self.multiplier)]
        if (paired <= 0.0).any() or np.isinf(self.multiplier).any():
            raise ValueError("a multiplier must be positive and finite, or NaN")
        if not np.isfinite(self.funding_sum).all():
            raise ValueError("funding_sum must be finite")
        if (
            not isinstance(self.funding_ok, np.ndarray)
            or self.funding_ok.dtype != bool
            or self.funding_ok.shape != shape
        ):
            raise ValueError(f"funding_ok must be a boolean array of shape {shape}")
        for name in ("lnsum", "lncount"):
            mapping = getattr(self, name)
            if set(mapping) != set(RATIO_COLUMNS):
                raise ValueError(f"{name} must hold exactly the columns {RATIO_COLUMNS}")
        for column in RATIO_COLUMNS:
            s, c = self.lnsum[column], self.lncount[column]
            if s.dtype != np.float64 or s.shape != shape or not np.isfinite(s).all():
                raise ValueError(f"lnsum[{column}] must be a finite float64 array of shape {shape}")
            if not np.issubdtype(c.dtype, np.integer) or c.shape != shape or (c < 0).any():
                raise ValueError(f"lncount[{column}] must be a non-negative integer array of shape {shape}")
        object.__setattr__(self, "lnsum", MappingProxyType(dict(self.lnsum)))
        object.__setattr__(self, "lncount", MappingProxyType(dict(self.lncount)))


def daily_inputs(
    panel: book.Panel,
    spot_close: np.ndarray,
    multiplier: np.ndarray,
    metrics: DailyMetrics,
    funding: FundingDaily,
) -> DailyInputs:
    """Put the pieces of the three loaders together. The symbols of the metrics must be the panel's."""
    if metrics.symbols != panel.symbols:
        raise ValueError("the metrics symbols differ from the panel's")
    return DailyInputs(
        panel=panel,
        spot_close=spot_close,
        multiplier=multiplier,
        oi=metrics.oi,
        lnsum=metrics.lnsum,
        lncount=metrics.lncount,
        funding_sum=funding.sums,
        funding_ok=funding.ok,
    )


# 6. Layer 2: daily values to scores


@dataclass(frozen=True, eq=False)
class Scores:
    """The score matrices by `(name, L)`, each a float64 (T, N) array with NaN where the score is missing, and the
    number of days per coin that the bound of ln 2 took out of the basis (a count, no value)."""

    matrices: Mapping[tuple[str, int], np.ndarray]
    basis_bound_days: np.ndarray


def _shift(a: np.ndarray, k: int) -> np.ndarray:
    """`out[t] = a[t - k]`, NaN for t < k."""
    out = np.full(a.shape, np.nan, dtype=np.float64)
    if k < a.shape[0]:
        out[k:] = a[: a.shape[0] - k]
    return out


def _window_sum(a: np.ndarray, length: int) -> np.ndarray:
    """The sum of `a` over rows t - length + 1 to t, NaN if any of them is NaN or before the first row."""
    acc = a.copy()
    for k in range(1, length):
        acc = acc + _shift(a, k)
    return acc


def _window_mean(a: np.ndarray, length: int) -> np.ndarray:
    """The mean of `a` over rows t - length + 1 to t, NaN if any of them is NaN or before the first row."""
    return _window_sum(a, length) / length


def _window_int_sum(a: np.ndarray, length: int) -> tuple[np.ndarray, np.ndarray]:
    """The sum of an integer array over rows t - length + 1 to t, and whether the window lies on the panel."""
    csum = np.concatenate([np.zeros((1, a.shape[1]), dtype=np.int64), np.cumsum(a, axis=0, dtype=np.int64)])
    total = np.zeros(a.shape, dtype=np.int64)
    full = np.zeros(a.shape[0], dtype=bool)
    if a.shape[0] >= length:
        total[length - 1 :] = csum[length:] - csum[: a.shape[0] - length + 1]
        full[length - 1 :] = True
    return total, full


def _fund(inputs: DailyInputs, length: int) -> np.ndarray:
    """fund_L(t) with the pre-listing rule of the research lead (stricter than the letter of Amendment 1).

    # CHOICE: fund_L(t) exists only if the coin's first perp 1d bar on the panel is on or before day t - L + 1, so the
    # whole window lies inside the coin's life. By the letter a window that reaches back before a listing would count
    # the listing days only, divided by L, and understate the level of a new coin (and push its fdelta up). The rule
    # reads the panel alone, so the registered calibration, which builds `funding_ok` itself, gets the same levels as
    # the study. A coin with no bar on the panel has no level.
    """
    has_bar = book.has_bar(inputs.panel)
    t_len, n = has_bar.shape
    first_bar = np.where(has_bar.any(axis=0), has_bar.argmax(axis=0), t_len)
    window_start = np.arange(t_len)[:, None] - length + 1
    inside_life = window_start >= first_bar[None, :]
    flagged = np.where(inputs.funding_ok, inputs.funding_sum, np.nan)
    return np.where(has_bar & inside_life, _window_mean(flagged, length), np.nan)


def _basis_days(inputs: DailyInputs) -> tuple[np.ndarray, np.ndarray]:
    """b(j) with NaN where it does not exist, and the number of days per coin the bound removed."""
    spot = np.where(inputs.spot_close > 0.0, inputs.spot_close, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        b = np.log(inputs.panel.close / (inputs.multiplier[None, :] * spot))
    present = np.isfinite(b)
    too_big = present & (np.abs(b) > decl.BASIS_BOUND)
    return np.where(too_big, np.nan, b), too_big.sum(axis=0).astype(np.int64)


def _doi(inputs: DailyInputs, length: int) -> np.ndarray:
    oi = np.where(inputs.oi > 0.0, inputs.oi, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.log(oi / _shift(oi, length))


def _ratio_mean(inputs: DailyInputs, column: str, length: int) -> np.ndarray:
    counts, full = _window_int_sum(inputs.lncount[column], length)
    logs = _window_sum(inputs.lnsum[column], length)
    enough = full[:, None] & (counts * SHARE_DENOMINATOR >= SHARE_NUMERATOR * decl.METRICS_ROWS_PER_DAY * length)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(enough, logs / np.where(enough, counts, 1), np.nan)


def scores_from_daily(
    inputs: DailyInputs,
    *,
    lookbacks: Sequence[int] | None = None,
    names: Sequence[str] | None = None,
) -> Scores:
    """Every score of the grid at each lookback, from daily arrays only.

    `lookbacks` defaults to every window of the declaration (1, 7 and 30 days), `names` to `SIGNAL_NAMES`. Each score
    at row t uses inputs at rows up to t. The definitions are those of the brief's "Common quantities":

    - `fund` L: (1 / L) times the sum of the funding rates of days t - L + 1 to t, if every one of those days is
      covered, the coin has a perp bar on day t and its first bar on the panel is on or before day t - L + 1.
    - `fdelta` L: fund L at t less fund L at t - L.
    - `basis` L: the mean of b over days t - L + 1 to t, b = ln(Cperp / (m Cspot)), needing every day, a day with
      |b| above ln 2 having none. `bchg` L: basis L at t less basis L at t - L.
    - `doi` L: ln(oi[t] / oi[t - L]). `oipx` L: doi L times the sign of the perp's summed daily log return over days
      t - L + 1 to t, which is `book.signal(panel, "ret", L, 0)` (NaN if any bar of the window is missing).
    - `lsrTop`, `lsrGlobal`, `taker` L: the sum of lnsum over days t - L + 1 to t divided by the sum of lncount, if
      the count is at least 80% of 288 L (`count * 5 >= 4 * 288 * L`).
    """
    wanted = tuple(SIGNAL_NAMES if names is None else names)
    unknown = [n for n in wanted if n not in SIGNAL_NAMES]
    if unknown:
        raise ValueError(f"unknown signal names {unknown}")
    windows = tuple(sorted({*decl.BOOK_LOOKBACKS, *decl.SINGLE_LOOKBACKS}) if lookbacks is None else lookbacks)
    for length in windows:
        if isinstance(length, bool) or not isinstance(length, (int, np.integer)) or length < 1:
            raise ValueError("a lookback must be an integer >= 1")
    matrices: dict[tuple[str, int], np.ndarray] = {}
    b, bound_days = _basis_days(inputs)
    for length in map(int, windows):
        if any(n in wanted for n in ("fund", "fdelta")):
            fund = _fund(inputs, length)
            if "fund" in wanted:
                matrices[("fund", length)] = fund
            if "fdelta" in wanted:
                matrices[("fdelta", length)] = fund - _shift(fund, length)
        if any(n in wanted for n in ("basis", "bchg")):
            basis = _window_mean(b, length)
            if "basis" in wanted:
                matrices[("basis", length)] = basis
            if "bchg" in wanted:
                matrices[("bchg", length)] = basis - _shift(basis, length)
        if any(n in wanted for n in ("doi", "oipx")):
            doi = _doi(inputs, length)
            if "doi" in wanted:
                matrices[("doi", length)] = doi
            if "oipx" in wanted:
                # CHOICE: the sign is that of the sum over the window of the daily ln(C / O), which is what
                # `book.signal(panel, "ret", L, 0)` returns (NaN unless every bar of the window exists), and not of
                # ln(C(t) / O(t - L + 1)). The two differ only where a day's open is not the previous close.
                direction = np.sign(book.signal(inputs.panel, "ret", length, 0))
                matrices[("oipx", length)] = doi * direction
        for name, column in RATIO_SIGNALS.items():
            if name in wanted:
                matrices[(name, length)] = _ratio_mean(inputs, column, length)
    return Scores(MappingProxyType(matrices), bound_days)


def signal_matrix(scores: Scores, name: str, L: int) -> np.ndarray:
    """The (T, N) matrix of a cell's signal: a book name (`fdelta`, `basis`, `bchg`, `doi`, `oipx`, `lsrTop`,
    `lsrGlobal`, `taker`) or a single-coin name (`fund`, ...) at lookback L. An unknown name or a lookback that was not
    computed raises a ValueError."""
    if name not in SIGNAL_NAMES:
        raise ValueError(f"unknown signal name {name!r}")
    try:
        return scores.matrices[(name, int(L))]
    except KeyError:
        raise ValueError(f"{name} was not computed at L = {L}") from None
