"""The bar treatment of study T1: one loader for the study and, later, the scan's reader. SANDBOX, exploration, no
claim.

A coin's perp bars at 1h, 4h or 1d are built as the study brief says ("Data", `briefs/T1-time-series-exits-draft4.md`):

1. the pulled perp 1h or 1d bars (`um-1h`, `um-1d`), with the repaired bars of the export `research-p3c` laid over them
   wherever the export has the same coin, timeframe and open time (M1 clarification 26),
2. for 4h, the overlaid 1h bars resampled by `bars.resample` (an incomplete 4h bucket is dropped there, as in M1),
3. every bar that opens so that it closes after `EXPLORE_END_MS` removed (the readers below it cut already, this is the
   last guard, and a pull file whose whole period is sealed is never opened, see `pulls.load_bars`),
4. every bar with zero volume and open = high = low = close DROPPED from the final frame of the timeframe (the "bad
   bars" rule), so before the real pass and before every surrogate.

The functions here read the pulls and the export through the sandbox readers only and compute no return, no signal
and no
position. The counts that the preflight and the report print travel with the frame.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS
from sandbox.bars import (
    BAR_COLUMNS,
    DAY_MS,
    INTERVAL_MS,
    funding_settlement_hour,
    load_export_bars,
    resample,
)
from sandbox.pulls import Pull, load_bars, load_funding

TIMEFRAMES = ("1h", "4h", "1d")
# The pull a timeframe is read from: 4h is built from the hourly bars.
BASE_TIMEFRAME = {"1h": "1h", "4h": "1h", "1d": "1d"}
BASE_DATASET = {"1h": "um-1h", "1d": "um-1d"}
FUNDING_DATASET = "um-funding"
FUNDING_COLUMNS = ("time", "rate", "intervalHours")
SETTLEMENT_COLUMNS = ("settleTime", "rate", "intervalHours")
COMPARED_COLUMNS = ["open", "high", "low", "close", "volume"]

__all__ = [
    "BASE_DATASET",
    "BASE_TIMEFRAME",
    "FUNDING_COLUMNS",
    "FUNDING_DATASET",
    "SETTLEMENT_COLUMNS",
    "TIMEFRAMES",
    "CoinBars",
    "OverlayCounts",
    "bad_range_mask",
    "flat_zero_volume_mask",
    "load_coin_bars",
    "load_funding_rows",
    "missing_step_times",
    "off_grid_settlements",
    "overlaid",
    "settlements",
]


@dataclass(frozen=True)
class OverlayCounts:
    """One coin's perp series: pulled bars, how many have a bar at the same time in the export, how many differ.

    # CHOICE: a copy of `m1_atlas.OverlayCounts` (same fields), so that this module does not import a study module. A
    # test ties the counts to M1's own for the same inputs.
    """

    pulled: int
    replaced: int
    differ: int


@dataclass(frozen=True)
class CoinBars:
    """The bars of one coin and timeframe as the study scores them, with the counts that the preflight prints.

    `frame` holds the `BAR_COLUMNS`, strictly increasing in `openTime`, all closing at or before `EXPLORE_END_MS`, with
    no flat zero-volume bar. `overlay` is for the series that was read from a pull and the export: the 1h series for 4h.
    `dropped_flat` is the number of flat zero-volume bars removed from the final frame of this timeframe.
    `missing_steps` is the number of bar times missing between the first and the last open of the final frame, and
    `missing_days` the number of UTC days that hold at least one of them. `bad_bars` is the number of bars of the final
    frame that the cell engine would refuse (see `bad_range_mask`).
    """

    frame: pd.DataFrame
    overlay: OverlayCounts
    dropped_flat: int
    missing_steps: int
    missing_days: int
    bad_bars: int


def flat_zero_volume_mask(frame: pd.DataFrame) -> np.ndarray:
    """True on every bar with volume 0 and open = high = low = close. A NaN volume is not 0."""
    flat = (frame["open"] == frame["high"]) & (frame["high"] == frame["low"]) & (frame["low"] == frame["close"])
    return ((frame["volume"] == 0) & flat).to_numpy(dtype=bool)


def bad_range_mask(frame: pd.DataFrame) -> np.ndarray:
    """True on every bar that the cell engine refuses: an open, high, low or close that is not finite or not above 0, a
    high below the low, a high below the larger of open and close, or a low above the smaller of open and close.

    # CHOICE: a copy of the tests of `t1_cells._prices` and `t1_cells._prepare` (private, so not imported), tied to the
    # engine by a test on hand-built bars. The engine refuses a whole run on one such bar, so the study counts them
    # before it charges anything.
    """
    o, h, lo, c = (frame[name].to_numpy(dtype=np.float64) for name in ("open", "high", "low", "close"))
    with np.errstate(invalid="ignore"):
        usable = np.isfinite(o) & np.isfinite(h) & np.isfinite(lo) & np.isfinite(c)
        usable &= (o > 0.0) & (h > 0.0) & (lo > 0.0) & (c > 0.0)
        torn = (h < lo) | (h < np.maximum(o, c)) | (lo > np.minimum(o, c))
    return ~usable | torn


def missing_step_times(frame: pd.DataFrame, step: int) -> np.ndarray:
    """The open times missing between the first and the last open of a frame, on the grid of `step`, in order."""
    if frame.empty:
        return np.empty(0, dtype=np.int64)
    times = frame["openTime"].to_numpy(dtype=np.int64)
    expected = np.arange(int(times[0]), int(times[-1]) + 1, step, dtype=np.int64)
    return np.setdiff1d(expected, times, assume_unique=True)


def overlaid(pulled: pd.DataFrame, exported: pd.DataFrame | None) -> tuple[pd.DataFrame, OverlayCounts]:
    """The pulled bars with the export's bar wherever it has one for the same time, and the three counts.

    Rows only in one source are kept. A pulled bar and an export bar differ when any of open, high, low, close and
    volume is not close to the other (relative 1e-9, a NaN equals a NaN).

    # CHOICE: a copy of `m1_atlas._overlaid` (a private name, so not imported), tied to M1's loader by a test.
    """
    base = pulled[list(BAR_COLUMNS)]
    if exported is None or exported.empty:
        return base.reset_index(drop=True), OverlayCounts(pulled=len(base), replaced=0, differ=0)
    repaired = exported[list(BAR_COLUMNS)]
    shared = base["openTime"].isin(repaired["openTime"])
    replaced = int(shared.sum())
    differ = 0
    if replaced:
        mine = base[shared].set_index("openTime")[COMPARED_COLUMNS].to_numpy(dtype=np.float64)
        theirs = repaired.set_index("openTime").loc[base.loc[shared, "openTime"], COMPARED_COLUMNS]
        same = np.isclose(mine, theirs.to_numpy(dtype=np.float64), rtol=1e-9, atol=0.0, equal_nan=True)
        differ = int((~same.all(axis=1)).sum())
    kept = [frame for frame in (base[~shared], repaired) if len(frame)]
    merged = pd.concat(kept, ignore_index=True).sort_values("openTime", kind="mergesort").reset_index(drop=True)
    return merged, OverlayCounts(pulled=len(base), replaced=replaced, differ=differ)


def _perp_overlaid(
    pull: Pull, export_dir: str | Path, symbol: str, timeframe: str
) -> tuple[pd.DataFrame, OverlayCounts]:
    """A coin's perp bars at 1h or 1d: the pulled bars, the export's repaired bars winning.

    # CHOICE: a copy of `m1_atlas._perp_bars` (private, so not imported), tied to M1's loader by a test.
    """
    try:
        pulled = load_bars(pull, symbol)
    except KeyError:
        raise ValueError(f"{symbol}: no perp {timeframe} bars in the pull {pull.directory}") from None
    if pulled.empty:
        raise ValueError(f"{symbol}: the pulled perp {timeframe} bars hold no bar")
    try:
        exported: pd.DataFrame | None = load_export_bars(
            export_dir, symbol, timeframe, market="perp", include_holdout_a=True, include_lockbox=True
        ).frame
    except FileNotFoundError:
        exported = None  # the pulls alone then give this coin's bars
    return overlaid(pulled, exported)


def load_coin_bars(pull: Pull, export_dir: str | Path, symbol: str, timeframe: str) -> CoinBars:
    """One coin's bars at `timeframe` as the study scores them.

    `pull` is the opened `um-1h` pull for 1h and 4h and the opened `um-1d` pull for 1d (a pull of another dataset is
    refused). `export_dir` is the folder of the export `research-p3c`. The frame is the overlaid bar series (4h built
    from
    the overlaid 1h bars), cut at the end of exploration, then stripped of flat zero-volume bars.

    # CHOICE: the flat bars are dropped from the FINAL frame of the timeframe, after the 4h resample. The brief says
    # that the overlay comes first, that the 4h bars are built after it, and that a flat bar is dropped "before the
    # real pass and before the surrogates". Dropping hourly flat bars before the resample would make `resample` throw
    # away every 4h bucket that held one (it keeps complete buckets only), which would remove a 4h bar that has real
    # volume. A test shows the two orders differ on such a bucket.
    # CHOICE: the name and arguments of this function are mine: the opened pull and the export folder, one coin and one
    # timeframe.
    """
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {list(TIMEFRAMES)}, got {timeframe!r}")
    base = BASE_TIMEFRAME[timeframe]
    if pull.dataset != BASE_DATASET[base]:
        raise ValueError(
            f"{timeframe} bars are read from the pull {BASE_DATASET[base]!r}, the pull given holds {pull.dataset!r}"
        )
    series, counts = _perp_overlaid(pull, export_dir, symbol, base)
    if timeframe == "4h":
        series = resample(series, "1h", "4h")[0]
        if series.empty:
            raise ValueError(f"{symbol}: the perp 1h bars hold no complete 4h bar")
    step = INTERVAL_MS[timeframe]
    # The last guard: nothing that closes after the end of exploration. The readers cut it already.
    series = series[series["openTime"] + step <= EXPLORE_END_MS]
    flat = flat_zero_volume_mask(series)
    frame = series[~flat].reset_index(drop=True)
    missing = missing_step_times(frame, step)
    return CoinBars(
        frame=frame,
        overlay=counts,
        dropped_flat=int(flat.sum()),
        missing_steps=len(missing),
        missing_days=len(np.unique(missing // DAY_MS)),
        bad_bars=int(bad_range_mask(frame).sum()),
    )


def load_funding_rows(pull: Pull, symbol: str) -> pd.DataFrame:
    """A coin's funding rows from the `um-funding` pull: `time`, `rate`, `intervalHours`, as M1 reads them.

    A pull that holds no funding row for the coin, or does not hold the coin, is refused.

    # CHOICE: a copy of the funding read of `m1_atlas._load_coin`, tied to M1's loader by a test.
    """
    if pull.dataset != FUNDING_DATASET:
        raise ValueError(f"funding is read from the pull {FUNDING_DATASET!r}, the pull given holds {pull.dataset!r}")
    try:
        funding: pd.DataFrame | None = load_funding(pull, symbol)
    except KeyError:
        funding = None
    if funding is None or funding.empty:
        raise ValueError(f"{symbol}: no funding rows in the pull {pull.directory}")
    return funding[list(FUNDING_COLUMNS)].reset_index(drop=True)


def settlements(funding: pd.DataFrame) -> pd.DataFrame:
    """The funding settlements of a coin: the time rounded to the hour as `measures.trade_funding` rounds it, the rate
    and the interval, sorted by time. A pure function of the funding rows."""
    missing = [name for name in FUNDING_COLUMNS if name not in funding.columns]
    if missing:
        raise ValueError(f"funding is missing the columns {missing}")
    times = funding["time"].to_numpy(dtype=np.int64)
    rounded = np.array([funding_settlement_hour(int(t)) for t in times], dtype=np.int64)
    out = pd.DataFrame(
        {
            "settleTime": rounded,
            "rate": funding["rate"].to_numpy(dtype=np.float64),
            "intervalHours": funding["intervalHours"].to_numpy(dtype=np.float64),
        }
    )
    return out.sort_values("settleTime", kind="mergesort").reset_index(drop=True)


def off_grid_settlements(funding: pd.DataFrame) -> int:
    """The settlements whose rounded time is not a 4h bar open (not a multiple of four hours). A count, no rate."""
    rounded = settlements(funding)["settleTime"].to_numpy(dtype=np.int64)
    return int((rounded % INTERVAL_MS["4h"] != 0).sum())
