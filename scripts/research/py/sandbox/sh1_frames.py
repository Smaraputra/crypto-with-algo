"""The 5-minute frame of a coin as study SH1 scores it. SANDBOX, exploration, no claim.

The frame is the pull's 5-minute bars of one of the ten signal coins, cut at the end of exploration, with every bar that
Stage 0 listed as treated as missing removed (study brief SH1, sections "Data" and "Bad bars", brief 57b). The list is
`treated-missing.json` of Stage 0: a file with a pinned sha256 whose lists the loader ties to the bars it reads, so a
list made from other files is refused.

Nothing here scores a cell, reads funding, charges a cost or draws a number. The one file the module reads is the list
(`read_treated_missing`), and it reads bars only through `sandbox.pulls`, which leaves sealed files unopened. Every
refusal is a `FramesError` whose message names the step, the coin and the reason and holds no open time and no price.
"""

from __future__ import annotations

import hashlib
import json
import types
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, HISTORY_END_MS, pulls, t1_bars
from sandbox.bars import BAR_COLUMNS, INTERVAL_MS

# The ten signal coins, in the order Stage 0 uses (the lead's choice: `checks/sh1_stage0.py` imports the same name and
# the two must agree, although `t1_bars.py` itself avoids study imports).
from sandbox.studies.t1_time_series import SIGNAL_COINS as COINS

DATASET_5M = "um-5m"
STEP_MS = INTERVAL_MS["5m"]
TREATED_MISSING_SCHEMA = "sh1-stage0-missing-1"
TREATED_MISSING_SHA256 = "304794f5881ed00ad80b5ba0cdb22397a95967edbcab2c0cd5e94ed91c24d31d"
REASONS = ("flatZeroVolume", "badRange", "knownDefectHour", "hourDiffers")
MARKING = "SANDBOX, exploration, no claim"
_TOP_KEYS = frozenset({"coins", "marking", "perCoin", "schema"})
_ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

__all__ = [
    "COINS",
    "DATASET_5M",
    "MARKING",
    "REASONS",
    "STEP_MS",
    "TREATED_MISSING_SCHEMA",
    "TREATED_MISSING_SHA256",
    "CoinFrame",
    "FramesError",
    "TreatedMissing",
    "counts_of",
    "load_coin_frame",
    "load_frames",
    "prepare_frame",
    "read_treated_missing",
]


class FramesError(ValueError):
    """The one error of this module. Its message holds no open time, no price and no path."""


def _check_symbol(symbol: object) -> str:
    if not isinstance(symbol, str) or symbol not in COINS:
        raise FramesError("the symbol is not one of the ten signal coins")
    return symbol


# 1. The list file


@dataclass(frozen=True, eq=False)
class TreatedMissing:
    """The list of Stage 0: for each coin and each reason the open times (int64, increasing, read only) and the sha256
    of the bytes they were read from.

    # CHOICE: `eq=False` on this dataclass and on `CoinFrame`, because their fields hold arrays and a frame, whose
    # generated `==` would be ambiguous. Both are still frozen.
    """

    sha256: str
    per_coin: Mapping[str, Mapping[str, np.ndarray]]

    def union(self, symbol: str) -> np.ndarray:
        """The sorted unique open times of the coin over the four reasons, as int64."""
        _check_symbol(symbol)
        parts = [self.per_coin[symbol][reason] for reason in REASONS]
        return np.unique(np.concatenate(parts))


def _times_of(coin: str, reason: str, values: object) -> np.ndarray:
    where = f"{coin} {reason}"
    if not isinstance(values, list):
        raise FramesError(f"the list of {where} is not a list")
    if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
        raise FramesError(f"the list of {where} holds a time that is not an integer")
    try:
        times = np.array(values, dtype=np.int64)
    except OverflowError:
        raise FramesError(f"the list of {where} holds a time out of range") from None
    if times.size > 1 and (np.diff(times) <= 0).any():
        raise FramesError(f"the list of {where} is not in strictly increasing order")
    if (times % STEP_MS != 0).any():
        raise FramesError(f"the list of {where} holds a time off the 5-minute grid")
    if (times >= EXPLORE_END_MS).any():
        raise FramesError(f"the list of {where} holds a time at or after the end of exploration")
    times.flags.writeable = False
    return times


def read_treated_missing(path: str | Path) -> TreatedMissing:
    """Read `treated-missing.json` as `checks/sh1_stage0` writes it and refuse anything else.

    The bytes are read once. The refusals come in this order: a sha256 that is not `TREATED_MISSING_SHA256` (the message
    holds the two hashes and nothing of the content), text that is not JSON or not an object, a set of top-level keys
    that is not exactly `coins`, `marking`, `perCoin` and `schema`, another schema, another marking, a `coins` value
    that is not the ten in order, a `perCoin` whose keys are not the ten, a coin whose keys are not the four reasons,
    and a reason that is not a list of integers (a bool is not one) in strictly increasing order, each a whole multiple
    of the 5-minute step and before the end of exploration. The keys of `perCoin` and of each coin are compared as
    sets, because the writer sorts them. The `coins` list alone is compared in order.

    # CHOICE: a path of a wrong type and an `OSError` of the read are a `FramesError` that names the step only.
    # CHOICE: a negative time is not refused (the brief lists no such refusal).
    """
    try:
        data = Path(path).read_bytes()
    except (OSError, TypeError):
        raise FramesError("the treated-missing list cannot be read") from None
    digest = hashlib.sha256(data).hexdigest()
    if digest != TREATED_MISSING_SHA256:
        raise FramesError(f"the treated-missing list has the sha256 {digest}, the brief fixes {TREATED_MISSING_SHA256}")
    try:
        document = json.loads(data.decode("utf-8"))
    except ValueError:
        raise FramesError("the treated-missing list is not JSON") from None
    if not isinstance(document, dict):
        raise FramesError("the treated-missing list is not a JSON object")
    if set(document) != _TOP_KEYS:
        raise FramesError("the treated-missing list has another set of top-level keys")
    if document["schema"] != TREATED_MISSING_SCHEMA:
        raise FramesError("the treated-missing list has another schema")
    if document["marking"] != MARKING:
        raise FramesError("the treated-missing list has another marking")
    if document["coins"] != list(COINS):
        raise FramesError("the coins of the treated-missing list are not the ten in order")
    listed = document["perCoin"]
    if not isinstance(listed, dict) or set(listed) != set(COINS):
        raise FramesError("the perCoin keys of the treated-missing list are not the ten coins")
    per_coin: dict[str, Mapping[str, np.ndarray]] = {}
    for coin in COINS:
        entry = listed[coin]
        if not isinstance(entry, dict) or set(entry) != set(REASONS):
            raise FramesError(f"the keys of {coin} in the treated-missing list are not the four reasons")
        per_coin[coin] = types.MappingProxyType({reason: _times_of(coin, reason, entry[reason]) for reason in REASONS})
    return TreatedMissing(sha256=digest, per_coin=types.MappingProxyType(per_coin))


# 2. The frame of a coin


@dataclass(frozen=True, eq=False)
class CoinFrame:
    """One coin's bars as the study scores them, and the counts that Stage 0's tables are compared with.

    `frame` holds the columns of `BAR_COLUMNS` in that order, `openTime` as int64, the value columns with the dtypes of
    the input, a fresh `RangeIndex` and no `attrs`. `dropped` maps each reason to the rows removed that carry it (a row
    with two reasons counts under both), `dropped_rows` counts the rows removed once each. `first_open` and
    `last_open` are the first and last open time of the frame. The coin's segment starts at the first and ends at the
    last, and the reference times of funding coverage are `first_open` and `last_open + STEP_MS`.
    """

    symbol: str
    frame: pd.DataFrame
    raw_rows: int
    cut_rows: int
    dropped: Mapping[str, int]
    dropped_rows: int
    missing_steps: int
    first_open: int
    last_open: int


def _same_times(symbol: str, reason: str, listed: np.ndarray, found: np.ndarray) -> None:
    if not np.array_equal(listed, found):
        raise FramesError(
            f"{symbol}: the {reason} list does not match the bars, listed {listed.size}, found {found.size}"
        )


def _inside(symbol: str, reason: str, listed: np.ndarray, times: np.ndarray) -> None:
    found = int(np.isin(listed, times).sum())
    if found != listed.size:
        raise FramesError(
            f"{symbol}: the {reason} list holds a time that is no bar, listed {listed.size}, found {found}"
        )


def prepare_frame(symbol: str, raw: pd.DataFrame, missing: TreatedMissing) -> CoinFrame:
    """The frame of one coin from its raw bars: the cut, the tie to Stage 0's list, the drop. A pure function.

    Steps, in order: (1) refuse a symbol outside the ten, a frame without the columns of `BAR_COLUMNS`, an `openTime`
    that is not of integer dtype and an empty frame. (2) The cut, the last guard: keep the rows with
    `openTime + STEP_MS <= EXPLORE_END_MS`. (3) Refuse an `openTime` that is not strictly increasing or off the grid.
    (4) The tie to Stage 0 before anything is dropped: the open times of the flat rows must equal the coin's
    `flatZeroVolume` list, those of the bad-range rows (counted on the rows that are not flat, as
    `checks/sh1_stage0.frame_facts` forms them) its `badRange` list, and every time of `knownDefectHour` and
    `hourDiffers` must be an open time of the frame. (5) The drop: every row whose open time is in
    `missing.union(symbol)`, whatever its reason, so a dropped bar is a missing bar for every rule below. (6) No row
    that the engine refuses may be left. (6a) The first and the last open time are the same before and after the drop.
    (7) At least 2 rows are left.

    # CHOICE: a raw frame or a list of a wrong type is a `FramesError`.
    # CHOICE: a frame with no row left after the cut is a `FramesError` before step 3.
    """
    _check_symbol(symbol)
    if not isinstance(raw, pd.DataFrame):
        raise FramesError(f"{symbol}: the bars are not a frame")
    if not isinstance(missing, TreatedMissing):
        raise FramesError(f"{symbol}: the list of treated-missing bars is not a TreatedMissing")
    absent = [column for column in BAR_COLUMNS if column not in raw.columns]
    if absent:
        raise FramesError(f"{symbol}: the bars lack the columns {absent}")
    if not pd.api.types.is_integer_dtype(raw["openTime"].dtype):
        raise FramesError(f"{symbol}: openTime is not of integer dtype")
    if len(raw) == 0:
        raise FramesError(f"{symbol}: the bars hold no row")

    try:
        raw_times = raw["openTime"].to_numpy(dtype=np.int64)
    except (TypeError, ValueError):
        raise FramesError(f"{symbol}: openTime cannot be read as integers") from None
    inside = raw_times + STEP_MS <= EXPLORE_END_MS
    cut = raw[inside]
    times = raw_times[inside]
    cut_rows = len(raw) - len(cut)
    if times.size == 0:
        raise FramesError(f"{symbol}: no bar is left after the cut at the end of exploration")
    if times.size > 1 and (np.diff(times) <= 0).any():
        raise FramesError(f"{symbol}: openTime is not strictly increasing")
    if (times % STEP_MS != 0).any():
        raise FramesError(f"{symbol}: openTime holds a time off the 5-minute grid")

    try:
        flat = t1_bars.flat_zero_volume_mask(cut)
        live = cut[~flat]
        bad = t1_bars.bad_range_mask(live)
    except (TypeError, ValueError):
        raise FramesError(f"{symbol}: the value columns cannot be tested for flat or refused bars") from None
    listed = missing.per_coin[symbol]
    _same_times(symbol, "flatZeroVolume", listed["flatZeroVolume"], times[flat])
    _same_times(symbol, "badRange", listed["badRange"], times[~flat][bad])
    _inside(symbol, "knownDefectHour", listed["knownDefectHour"], times)
    _inside(symbol, "hourDiffers", listed["hourDiffers"], times)

    gone = np.isin(times, missing.union(symbol))
    dropped = types.MappingProxyType({reason: int(np.isin(times, listed[reason]).sum()) for reason in REASONS})
    frame = cut.loc[~gone, list(BAR_COLUMNS)].reset_index(drop=True).astype({"openTime": np.int64})
    frame.attrs = {}

    try:
        refused = int(t1_bars.bad_range_mask(frame).sum())
    except (TypeError, ValueError):
        raise FramesError(f"{symbol}: the value columns cannot be tested after the drop") from None
    if refused:
        raise FramesError(f"{symbol}: {refused} bars are still refused by range after the drop")
    if (
        len(frame) == 0
        or int(frame["openTime"].iloc[0]) != int(times[0])
        or int(frame["openTime"].iloc[-1]) != int(times[-1])
    ):
        raise FramesError(f"{symbol}: the drop removed the first or the last bar of the segment")
    if len(frame) < 2:
        raise FramesError(f"{symbol}: fewer than 2 bars are left after the drop")

    return CoinFrame(
        symbol=symbol,
        frame=frame,
        raw_rows=len(raw),
        cut_rows=cut_rows,
        dropped=dropped,
        dropped_rows=int(gone.sum()),
        missing_steps=len(t1_bars.missing_step_times(frame, STEP_MS)),
        first_open=int(times[0]),
        last_open=int(times[-1]),
    )


# 3. From a pull


def load_coin_frame(pull: pulls.Pull, missing: TreatedMissing, symbol: str) -> CoinFrame:
    """One coin's frame from the `um-5m` pull.

    Refuses, in this order and before anything is read: a symbol outside the ten, a pull whose `dataset` is not
    `DATASET_5M` (the dataset name is checked, never the folder name), a symbol that the pull's `files` does not hold,
    and a symbol with a period that starts at or after the end of the sandbox's history (`pulls._is_sealed_period`
    leaves only the span from the end of exploration to that end unopened, so a later period would be opened). The
    message names no path and no period. It opens nothing itself: the bars come from `pulls.load_bars`.

    # CHOICE: a copy of the late-period test of `checks/sh1_stage0._refuse_late_periods` for the one symbol.
    # CHOICE: an `OSError`, `ValueError`, `KeyError` or `zipfile.BadZipFile` of `pulls.load_bars` is a
    # `FramesError` that names the coin. A pull without a file list, an entry that is not a (period, key) pair and a
    # period that is not text are refused as a `FramesError` too (gate 87, note 2).
    """
    _check_symbol(symbol)
    if getattr(pull, "dataset", None) != DATASET_5M:
        raise FramesError("the pull is not the 5-minute pull")
    try:
        files = pull.files
        entries = tuple(files[symbol]) if symbol in files else ()
    except (AttributeError, TypeError, KeyError):
        raise FramesError("the pull holds no file list") from None
    if not entries:
        raise FramesError(f"{symbol}: the pull holds no file of the coin")
    for entry in entries:
        try:
            period, _key = entry
            late = pulls._period_start_ms(period) >= HISTORY_END_MS
        except (TypeError, ValueError):
            raise FramesError(f"{symbol}: the manifest lists a period of a wrong shape") from None
        if late:
            raise FramesError(f"{symbol}: the manifest lists a period at or after the end of the sandbox's history")
    try:
        raw = pulls.load_bars(pull, symbol)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        raise FramesError(f"{symbol}: the bars of the coin cannot be loaded from the pull") from None
    return prepare_frame(symbol, raw, missing)


def load_frames(pull: pulls.Pull, missing: TreatedMissing) -> dict[str, CoinFrame]:
    """The frames of the ten coins, in the order of `COINS`."""
    return {symbol: load_coin_frame(pull, missing, symbol) for symbol in COINS}


# 4. The count report for the first server step


def _iso(open_ms: int) -> str:
    return datetime.fromtimestamp(open_ms // 1000, tz=UTC).strftime(_ISO_FORMAT)


def counts_of(frames: Mapping[str, CoinFrame]) -> dict[str, object]:
    """Counts only, no price, volume or return: per coin (in the order of the mapping given) `rawRows`, `cutRows`,
    `droppedRows`, `dropped` by reason, `rows` (after the drop), `missingSteps`, `firstOpen` and `lastOpen` (ISO
    times), and the pooled sums of the integer fields, `dropped` pooled reason by reason.

    # CHOICE: the report has two keys, `perCoin` and `pooled`.
    """
    per_coin: dict[str, dict[str, object]] = {}
    pooled_numbers = {"rawRows": 0, "cutRows": 0, "droppedRows": 0, "rows": 0, "missingSteps": 0}
    pooled_dropped = dict.fromkeys(REASONS, 0)
    for symbol, coin in frames.items():
        numbers = {
            "rawRows": int(coin.raw_rows),
            "cutRows": int(coin.cut_rows),
            "droppedRows": int(coin.dropped_rows),
            "rows": int(len(coin.frame)),
            "missingSteps": int(coin.missing_steps),
        }
        per_coin[symbol] = {
            **numbers,
            "dropped": {reason: int(coin.dropped[reason]) for reason in REASONS},
            "firstOpen": _iso(int(coin.first_open)),
            "lastOpen": _iso(int(coin.last_open)),
        }
        for key, value in numbers.items():
            pooled_numbers[key] += value
        for reason in REASONS:
            pooled_dropped[reason] += int(coin.dropped[reason])
    return {"perCoin": per_coin, "pooled": {**pooled_numbers, "dropped": pooled_dropped}}
