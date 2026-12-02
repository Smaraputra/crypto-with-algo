"""Bar and input readers for the sandbox. SANDBOX, exploration, no claim.

The owner opened all history to the sandbox on 2026-12-01. The export readers therefore take
`include_holdout_a` and `include_lockbox` as required keyword arguments, so every study states in its
config what it reads. With `include_holdout_a=True` the file is read without r4's holdout filter and
without its read ledger, which belongs to the closed Round 4 track.

No reader returns a row at or after `EXPLORE_END_MS`, nor a bar that closes after it: the span from there to
`HISTORY_END_MS` is sealed (owner, 2026-12-02) and is tested once by a separate package. Such rows are dropped
and counted apart from the rows at or after `HISTORY_END_MS`, which a pull must never hold:

- sealed rows (`sealed_rows()`, and the `sealed_rows` of every frame) are expected, and only their number is kept,
- refused rows (`refused_rows`, `after_end_rows`) lie at or after `HISTORY_END_MS` and are a defect of a pull.

A funding row is cut on its settlement time rounded to the nearest hour, half hours up, as `measures.trade_funding`
rounds it: a row stamped just before the end of exploration acts as the settlement of that instant, so it is a sealed
row and no value of it is parsed. Kline and metrics rows are cut on their own times.

A pull file whose period lies wholly in the sealed span is not opened at all (`sandbox.pulls`) and is counted as
a sealed file (`sealed_files`). No argument turns any of this off.
"""

from __future__ import annotations

import math
import re
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from r4 import data as r4_data
from sandbox import EXPLORE_END_MS, HISTORY_END_MS
from sandbox.series import as_ms

DAY_MS = 86_400_000
WEEK_MS = 7 * DAY_MS
MONDAY_OFFSET_MS = 4 * DAY_MS  # 1970-01-05 was a Monday
INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": DAY_MS,
    "1w": WEEK_MS,
}
# Every interval an export can hold. `resample` does not offer 3m or 3d.
_SPAN_MS = {**INTERVAL_MS, "3m": 180_000, "3d": 3 * DAY_MS}
_FUNDING_HOUR_MS = 3_600_000
_FUNDING_HALF_HOUR_MS = _FUNDING_HOUR_MS // 2
# Rows refused for the history end, by file. Kept here so a study cannot forget to report them.
_REFUSED: dict[str, int] = {}
# Rows cut at the end of exploration, by file, and files not opened because their period is sealed.
_SEALED_ROWS: dict[str, int] = {}
_SEALED_FILES: dict[str, int] = {}
BAR_COLUMNS = ("openTime", "open", "high", "low", "close", "volume", "quoteVolume", "trades", "takerBuyVolume")

_EXPORT_BAR_FLOAT_FIELDS = (
    ("o", "open"),
    ("h", "high"),
    ("l", "low"),
    ("c", "close"),
    ("v", "volume"),
    ("qv", "quoteVolume"),
    ("n", "trades"),
    ("tbv", "takerBuyVolume"),
)
_EXPORT_METRICS_FLOAT_COLUMNS = (
    "openInterest",
    "openInterestValue",
    "topTraderAccountRatio",
    "topTraderPositionRatio",
    "globalAccountRatio",
    "takerLongShortRatio",
    "depthImbalance1",
    "depthImbalance2",
    "depthImbalance5",
    "depthNotional1",
    "depthNotional5",
)
_ARCHIVE_METRICS_FLOAT_COLUMNS = (
    "openInterest",
    "openInterestValue",
    "topTraderAccountRatio",
    "topTraderPositionRatio",
    "globalAccountRatio",
    "takerLongShortRatio",
)
_VALID_MARKETS = ("spot", "perp")
_VALID_SERIES = ("klines", "premiumIndex", "markPrice")
_DIGITS_RE = re.compile(r"^\d+$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}$")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Loaded:
    """Loaded export table with its dataset-relative path and boundary row counts."""

    frame: pd.DataFrame
    path: str
    holdout_a_rows: int
    lockbox_rows: int
    after_end_rows: int
    sealed_rows: int


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool, got {type(value).__name__}")
    return value


def reset_refused_rows() -> None:
    """Forget the refused and sealed counts recorded so far. The runner calls this before a study."""
    _REFUSED.clear()
    _SEALED_ROWS.clear()
    _SEALED_FILES.clear()


def refused_rows() -> dict[str, int]:
    """Rows refused since the last reset, by resolved file path. A file read twice counts once."""
    return dict(_REFUSED)


def sealed_rows() -> dict[str, int]:
    """Rows cut at the end of exploration since the last reset, by resolved file path. A file read twice counts once."""
    return dict(_SEALED_ROWS)


def sealed_files() -> dict[str, int]:
    """Files not opened because their period is sealed, since the last reset, by resolved path, each counted once."""
    return dict(_SEALED_FILES)


def _note_refused(path: str | Path, count: int) -> None:
    if count:
        key = str(Path(path).resolve())
        _REFUSED[key] = max(count, _REFUSED.get(key, 0))


def _note_sealed(path: str | Path, count: int) -> None:
    if count:
        key = str(Path(path).resolve())
        _SEALED_ROWS[key] = max(count, _SEALED_ROWS.get(key, 0))


def note_sealed_file(path: str | Path) -> None:
    """Record that a file was left unopened because its whole period lies in the sealed span."""
    _SEALED_FILES[str(Path(path).resolve())] = 1


def funding_settlement_hour(t_ms: int) -> int:
    """A funding time rounded to the nearest hour, half hours up: the arithmetic of `measures.trade_funding`."""
    return ((t_ms + _FUNDING_HALF_HOUR_MS) // _FUNDING_HOUR_MS) * _FUNDING_HOUR_MS


def _before_end(
    raw: pd.DataFrame, path: Path, span_ms: int = 1, *, round_to_hour: bool = False
) -> tuple[pd.DataFrame, int, int]:
    """Keep export rows that end at or before the end of exploration.

    Returns the kept rows, the number of rows at or after the history end (refused) and the number between the end
    of exploration and the history end (sealed). Only the two counts of the cut rows are kept, never their content.
    With `round_to_hour` (funding) a row is kept only when its time rounded to the hour lies before the end of
    exploration, and the refused count still rests on the raw time.
    """
    if raw.empty or "t" not in raw.columns:
        return raw, 0, 0
    times = as_ms(raw["t"], "t")
    ends = times + span_ms
    if round_to_hour:
        keep = ((times + _FUNDING_HALF_HOUR_MS) // _FUNDING_HOUR_MS) * _FUNDING_HOUR_MS < EXPLORE_END_MS
    else:
        keep = ends <= EXPLORE_END_MS
    refused = int((ends > HISTORY_END_MS).sum())
    sealed = int((~keep).sum()) - refused
    _note_refused(path, refused)
    _note_sealed(path, sealed)
    return raw[keep].copy(), refused, sealed


def _empty_bars_frame() -> pd.DataFrame:
    data: dict[str, object] = {"openTime": np.empty(0, dtype=np.int64)}
    for col in BAR_COLUMNS[1:]:
        data[col] = np.empty(0, dtype=np.float64)
    return pd.DataFrame(data)


def _empty_funding_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": np.empty(0, dtype=np.int64),
            "rate": np.empty(0, dtype=np.float64),
            "intervalHours": np.empty(0, dtype=np.float64),
        }
    )


def _empty_metrics_frame(float_columns: tuple[str, ...]) -> pd.DataFrame:
    data: dict[str, object] = {"time": np.empty(0, dtype=np.int64)}
    for col in float_columns:
        data[col] = np.empty(0, dtype=np.float64)
    return pd.DataFrame(data)


def _numeric_float64(raw: pd.DataFrame, col: str) -> np.ndarray:
    if col not in raw.columns:
        return np.full(len(raw), np.nan, dtype=np.float64)
    series = pd.to_numeric(raw[col]).astype("float64")
    return series.to_numpy(dtype=np.float64, na_value=np.nan)


def load_export_bars(
    directory: str | Path,
    symbol: str,
    interval: str,
    *,
    market: str,
    include_holdout_a: bool,
    include_lockbox: bool,
    series: str = "klines",
) -> Loaded:
    """Load spot or perpetual bars from a research dataset export."""
    if market not in _VALID_MARKETS:
        raise ValueError(f"Unknown market: {market}")
    if interval not in r4_data.KNOWN_INTERVALS:
        raise ValueError(f"Unknown interval: {interval}")
    if series not in _VALID_SERIES:
        raise ValueError(f"Unknown series: {series}")
    if market == "spot" and series != "klines":
        raise ValueError(f"spot market only supports series='klines', got {series!r}")
    _require_bool(include_holdout_a, "include_holdout_a")
    _require_bool(include_lockbox, "include_lockbox")

    if market == "spot":
        rel_path = f"candles/{symbol}/{interval}.jsonl.gz"
    elif series == "klines":
        rel_path = f"perp/{symbol}/{interval}.jsonl.gz"
    else:
        rel_path = f"perp/{symbol}/{interval}.{series}.jsonl.gz"

    file_path = Path(directory) / rel_path
    if not file_path.exists():
        raise FileNotFoundError(str(file_path))

    if not include_holdout_a:
        if market == "spot":
            raw = r4_data.load_candles(directory, symbol, interval, allow_lockbox=include_lockbox, cache_dir=None).rows
        else:
            raw = r4_data.load_perp(
                directory, symbol, interval, series=series, allow_lockbox=include_lockbox, cache_dir=None
            ).rows
    else:
        raw = r4_data._read_jsonl_gz(file_path)
        if not include_lockbox and not raw.empty and "t" in raw.columns:
            raw = raw[raw["t"] < r4_data.LOCKBOX_START].copy()

    raw, after_end_rows, sealed_rows_cut = _before_end(raw, file_path, _SPAN_MS[interval])
    if raw.empty:
        return Loaded(
            frame=_empty_bars_frame(),
            path=rel_path,
            holdout_a_rows=0,
            lockbox_rows=0,
            after_end_rows=after_end_rows,
            sealed_rows=sealed_rows_cut,
        )
    if "t" not in raw.columns:
        raise ValueError(f"missing 't' column in {rel_path}")

    data: dict[str, object] = {"openTime": as_ms(raw["t"], "openTime")}
    for src, dst in _EXPORT_BAR_FLOAT_FIELDS:
        data[dst] = _numeric_float64(raw, src)

    frame = pd.DataFrame(data)
    if frame["openTime"].duplicated().any():
        raise ValueError(f"duplicate openTime in {rel_path}")
    frame = frame.sort_values("openTime", kind="mergesort").reset_index(drop=True)

    holdout_end = r4_data.holdout_a_end(market, interval)
    holdout_a_rows = int((frame["openTime"] < holdout_end).sum())
    lockbox_rows = int((frame["openTime"] >= r4_data.LOCKBOX_START).sum())
    return Loaded(
        frame=frame,
        path=rel_path,
        holdout_a_rows=holdout_a_rows,
        lockbox_rows=lockbox_rows,
        after_end_rows=after_end_rows,
        sealed_rows=sealed_rows_cut,
    )


def load_export_funding(directory: str | Path, symbol: str, *, include_lockbox: bool) -> Loaded:
    """Load funding settlements from a research dataset export."""
    _require_bool(include_lockbox, "include_lockbox")
    rel_path = f"funding/{symbol}/settlements.jsonl.gz"
    file_path = Path(directory) / rel_path
    if not file_path.exists():
        raise FileNotFoundError(str(file_path))

    raw = r4_data.load_funding(directory, symbol, allow_lockbox=include_lockbox, cache_dir=None).rows
    raw, after_end_rows, sealed_rows_cut = _before_end(raw, file_path, round_to_hour=True)
    if raw.empty:
        return Loaded(
            frame=_empty_funding_frame(),
            path=rel_path,
            holdout_a_rows=0,
            lockbox_rows=0,
            after_end_rows=after_end_rows,
            sealed_rows=sealed_rows_cut,
        )
    if "t" not in raw.columns:
        raise ValueError(f"missing 't' column in {rel_path}")

    frame = pd.DataFrame(
        {
            "time": as_ms(raw["t"], "time"),
            "rate": _numeric_float64(raw, "rate"),
            "intervalHours": _numeric_float64(raw, "intervalHours"),
        }
    )
    if frame["time"].duplicated().any():
        raise ValueError(f"duplicate time in {rel_path}")
    frame = frame.sort_values("time", kind="mergesort").reset_index(drop=True)

    lockbox_rows = int((frame["time"] >= r4_data.LOCKBOX_START).sum())
    return Loaded(
        frame=frame,
        path=rel_path,
        holdout_a_rows=0,
        lockbox_rows=lockbox_rows,
        after_end_rows=after_end_rows,
        sealed_rows=sealed_rows_cut,
    )


def load_export_metrics(directory: str | Path, symbol: str, *, include_lockbox: bool) -> Loaded:
    """Load 5m perp metrics from a research dataset export."""
    _require_bool(include_lockbox, "include_lockbox")
    rel_path = f"metrics/{symbol}/5m.jsonl.gz"
    file_path = Path(directory) / rel_path
    if not file_path.exists():
        raise FileNotFoundError(str(file_path))

    raw = r4_data.load_metrics(directory, symbol, allow_lockbox=include_lockbox, cache_dir=None).rows
    raw, after_end_rows, sealed_rows_cut = _before_end(raw, file_path)
    if raw.empty:
        return Loaded(
            frame=_empty_metrics_frame(_EXPORT_METRICS_FLOAT_COLUMNS),
            path=rel_path,
            holdout_a_rows=0,
            lockbox_rows=0,
            after_end_rows=after_end_rows,
            sealed_rows=sealed_rows_cut,
        )
    if "t" not in raw.columns:
        raise ValueError(f"missing 't' column in {rel_path}")

    data: dict[str, object] = {"time": as_ms(raw["t"], "time")}
    for col in _EXPORT_METRICS_FLOAT_COLUMNS:
        data[col] = _numeric_float64(raw, col)

    frame = pd.DataFrame(data)
    if frame["time"].duplicated().any():
        raise ValueError(f"duplicate time in {rel_path}")
    frame = frame.sort_values("time", kind="mergesort").reset_index(drop=True)

    lockbox_rows = int((frame["time"] >= r4_data.LOCKBOX_START).sum())
    return Loaded(
        frame=frame,
        path=rel_path,
        holdout_a_rows=0,
        lockbox_rows=lockbox_rows,
        after_end_rows=after_end_rows,
        sealed_rows=sealed_rows_cut,
    )


def parse_archive_time(text: str) -> int:
    """Parse a Binance archive timestamp (13-digit ms, 16-digit us, or UTC datetime) into epoch ms."""
    if not isinstance(text, str):
        raise ValueError(f"invalid archive time: {text!r}")
    stripped = text.strip()
    if _DIGITS_RE.fullmatch(stripped):
        if len(stripped) == 13:
            return int(stripped)
        if len(stripped) == 16:
            return int(stripped) // 1000
        raise ValueError(f"invalid archive time: {text!r}")
    if _DATETIME_RE.fullmatch(stripped):
        normalized = f"{stripped[:10]} {stripped[11:]}"
        try:
            dt = datetime.strptime(normalized, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        except ValueError as exc:
            raise ValueError(f"invalid archive time: {text!r}") from exc
        return (dt - _EPOCH_UTC) // timedelta(milliseconds=1)
    raise ValueError(f"invalid archive time: {text!r}")


def _read_archive_text_lines(path: str | Path) -> list[str]:
    p = Path(path)
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as zf:
            names = zf.namelist()
            if len(names) != 1:
                raise ValueError(f"zip archive must contain exactly one entry, got {len(names)}: {p}")
            with zf.open(names[0]) as raw:
                return raw.read().decode("utf-8-sig").splitlines()
    with open(p, encoding="utf-8-sig") as f:
        return f.read().splitlines()


def _is_header_first_field(field: str) -> bool:
    stripped = field.strip()
    return not (_DIGITS_RE.fullmatch(stripped) or _DATETIME_RE.fullmatch(stripped))


def _iter_data_rows(path: str | Path) -> list[tuple[int, list[str]]]:
    rows: list[tuple[int, list[str]]] = []
    seen_first = False
    for line_no, raw_line in enumerate(_read_archive_text_lines(path), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        fields = [part.strip() for part in stripped.split(",")]
        if not seen_first:
            seen_first = True
            if _is_header_first_field(fields[0]):
                continue
        rows.append((line_no, fields))
    return rows


def _parse_float(text: str) -> float:
    stripped = text.strip()
    if not stripped:
        return math.nan
    try:
        val = float(stripped)
    except ValueError:
        return math.nan
    return val if math.isfinite(val) else math.nan


def read_kline_file(path: str | Path) -> pd.DataFrame:
    """Read a raw Binance archive kline file (.csv or single-entry .zip) into BAR_COLUMNS."""
    p = Path(path)
    open_times: list[int] = []
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    volumes: list[float] = []
    quote_volumes: list[float] = []
    trades_list: list[float] = []
    taker_buy_volumes: list[float] = []
    dropped_rows = 0
    after_end_rows = 0
    sealed_rows_cut = 0

    for line_no, fields in _iter_data_rows(p):
        if len(fields) < 6:
            raise ValueError(f"{p.name} line {line_no}: expected at least 6 fields, got {len(fields)}")
        t_ms = parse_archive_time(fields[0])
        # Field 6 is the close time, so a bar that opens before an end and closes after it is cut too.
        close_ms = parse_archive_time(fields[6]) if len(fields) > 6 else t_ms
        last_ms = max(t_ms, close_ms)
        if last_ms >= HISTORY_END_MS:
            after_end_rows += 1
            continue
        if last_ms >= EXPLORE_END_MS:
            sealed_rows_cut += 1
            continue
        open_val = _parse_float(fields[1])
        high_val = _parse_float(fields[2])
        low_val = _parse_float(fields[3])
        close_val = _parse_float(fields[4])
        if not (
            math.isfinite(open_val) and math.isfinite(high_val) and math.isfinite(low_val) and math.isfinite(close_val)
        ):
            dropped_rows += 1
            continue
        open_times.append(t_ms)
        opens.append(open_val)
        highs.append(high_val)
        lows.append(low_val)
        closes.append(close_val)
        volumes.append(_parse_float(fields[5]))
        quote_volumes.append(_parse_float(fields[7]) if len(fields) > 7 else math.nan)
        trades_list.append(_parse_float(fields[8]) if len(fields) > 8 else math.nan)
        taker_buy_volumes.append(_parse_float(fields[9]) if len(fields) > 9 else math.nan)

    _note_refused(p, after_end_rows)
    _note_sealed(p, sealed_rows_cut)
    if not open_times:
        frame = _empty_bars_frame()
        frame.attrs["dropped_rows"] = dropped_rows
        frame.attrs["after_end_rows"] = after_end_rows
        frame.attrs["sealed_rows"] = sealed_rows_cut
        return frame

    frame = pd.DataFrame(
        {
            "openTime": np.array(open_times, dtype=np.int64),
            "open": np.array(opens, dtype=np.float64),
            "high": np.array(highs, dtype=np.float64),
            "low": np.array(lows, dtype=np.float64),
            "close": np.array(closes, dtype=np.float64),
            "volume": np.array(volumes, dtype=np.float64),
            "quoteVolume": np.array(quote_volumes, dtype=np.float64),
            "trades": np.array(trades_list, dtype=np.float64),
            "takerBuyVolume": np.array(taker_buy_volumes, dtype=np.float64),
        }
    )
    frame.attrs["dropped_rows"] = dropped_rows
    frame.attrs["after_end_rows"] = after_end_rows
    frame.attrs["sealed_rows"] = sealed_rows_cut
    return frame


def read_kline_files(paths: Iterable[str | Path]) -> pd.DataFrame:
    """Read and merge raw Binance archive kline files, deduplicating identical overlaps."""
    frames: list[pd.DataFrame] = []
    total_dropped = 0
    total_after_end = 0
    total_sealed = 0
    for path in paths:
        df = read_kline_file(path)
        total_dropped += int(df.attrs.get("dropped_rows", 0))
        total_after_end += int(df.attrs.get("after_end_rows", 0))
        total_sealed += int(df.attrs.get("sealed_rows", 0))
        if not df.empty:
            frames.append(df)

    if not frames:
        frame = _empty_bars_frame()
        frame.attrs["dropped_rows"] = total_dropped
        frame.attrs["duplicate_rows"] = 0
        frame.attrs["after_end_rows"] = total_after_end
        frame.attrs["sealed_rows"] = total_sealed
        return frame

    combined = pd.concat(frames, ignore_index=True)
    combined = combined.sort_values("openTime", kind="mergesort").reset_index(drop=True)

    ot = combined["openTime"].to_numpy(dtype=np.int64)
    is_dup_time = np.empty(len(ot), dtype=bool)
    is_dup_time[0] = False
    is_dup_time[1:] = ot[1:] == ot[:-1]

    duplicate_rows = 0
    if is_dup_time.any():
        vals = combined[list(BAR_COLUMNS[1:])].to_numpy(dtype=np.float64)
        same_vals = np.all(
            (vals[1:] == vals[:-1]) | (np.isnan(vals[1:]) & np.isnan(vals[:-1])),
            axis=1,
        )
        conflict_mask = is_dup_time[1:] & ~same_vals
        if conflict_mask.any():
            first_idx = int(np.flatnonzero(conflict_mask)[0]) + 1
            raise ValueError(f"conflicting duplicate rows for openTime {int(ot[first_idx])}")
        duplicate_rows = int(is_dup_time.sum())
        combined = combined.loc[~is_dup_time].reset_index(drop=True)

    combined.attrs["dropped_rows"] = total_dropped
    combined.attrs["duplicate_rows"] = duplicate_rows
    combined.attrs["after_end_rows"] = total_after_end
    combined.attrs["sealed_rows"] = total_sealed
    return combined


def read_funding_file(path: str | Path) -> pd.DataFrame:
    """Read a raw Binance archive funding rate file (.csv or single-entry .zip)."""
    p = Path(path)
    times: list[int] = []
    rates: list[float] = []
    interval_hours: list[float] = []
    dropped_rows = 0
    after_end_rows = 0
    sealed_rows_cut = 0

    for line_no, fields in _iter_data_rows(p):
        if len(fields) < 3:
            raise ValueError(f"{p.name} line {line_no}: expected at least 3 fields, got {len(fields)}")
        t_ms = parse_archive_time(fields[0])
        if t_ms >= HISTORY_END_MS:
            after_end_rows += 1
            continue
        if funding_settlement_hour(t_ms) >= EXPLORE_END_MS:
            sealed_rows_cut += 1
            continue
        ih = _parse_float(fields[1])
        rate = _parse_float(fields[2])
        if not math.isfinite(rate):
            dropped_rows += 1
            continue
        times.append(t_ms)
        rates.append(rate)
        interval_hours.append(ih)

    _note_refused(p, after_end_rows)
    _note_sealed(p, sealed_rows_cut)
    if not times:
        frame = _empty_funding_frame()
        frame.attrs["dropped_rows"] = dropped_rows
        frame.attrs["after_end_rows"] = after_end_rows
        frame.attrs["sealed_rows"] = sealed_rows_cut
        return frame

    frame = pd.DataFrame(
        {
            "time": np.array(times, dtype=np.int64),
            "rate": np.array(rates, dtype=np.float64),
            "intervalHours": np.array(interval_hours, dtype=np.float64),
        }
    )
    frame = frame.sort_values("time", kind="mergesort").reset_index(drop=True)
    frame.attrs["dropped_rows"] = dropped_rows
    frame.attrs["after_end_rows"] = after_end_rows
    frame.attrs["sealed_rows"] = sealed_rows_cut
    return frame


def read_metrics_file(path: str | Path) -> pd.DataFrame:
    """Read a raw Binance archive metrics file (.csv or single-entry .zip), sorted by time.

    The archive's daily files are not always in time order. The publication delay of a metrics row is not
    in the file and must be set by the caller as a lag.
    """
    p = Path(path)
    times: list[int] = []
    cols: dict[str, list[float]] = {name: [] for name in _ARCHIVE_METRICS_FLOAT_COLUMNS}
    after_end_rows = 0
    sealed_rows_cut = 0

    for line_no, fields in _iter_data_rows(p):
        if len(fields) < 8:
            raise ValueError(f"{p.name} line {line_no}: expected at least 8 fields, got {len(fields)}")
        t_ms = parse_archive_time(fields[0])
        if t_ms >= HISTORY_END_MS:
            after_end_rows += 1
            continue
        if t_ms >= EXPLORE_END_MS:
            sealed_rows_cut += 1
            continue
        times.append(t_ms)
        for idx, name in enumerate(_ARCHIVE_METRICS_FLOAT_COLUMNS, start=2):
            cols[name].append(_parse_float(fields[idx]))

    _note_refused(p, after_end_rows)
    _note_sealed(p, sealed_rows_cut)
    if not times:
        frame = _empty_metrics_frame(_ARCHIVE_METRICS_FLOAT_COLUMNS)
    else:
        data: dict[str, object] = {"time": np.array(times, dtype=np.int64)}
        for name in _ARCHIVE_METRICS_FLOAT_COLUMNS:
            data[name] = np.array(cols[name], dtype=np.float64)
        frame = pd.DataFrame(data).sort_values("time", kind="mergesort").reset_index(drop=True)
    frame.attrs["after_end_rows"] = after_end_rows
    frame.attrs["sealed_rows"] = sealed_rows_cut
    return frame


def resample(bars: pd.DataFrame, from_interval: str, to_interval: str) -> tuple[pd.DataFrame, int]:
    """Resample complete aligned bars from a finer interval to a coarser whole-multiple interval."""
    if from_interval not in INTERVAL_MS:
        raise ValueError(f"Unknown source interval: {from_interval}")
    if to_interval not in INTERVAL_MS:
        raise ValueError(f"Unknown target interval: {to_interval}")
    from_ms = INTERVAL_MS[from_interval]
    to_ms = INTERVAL_MS[to_interval]
    if to_ms <= from_ms or to_ms % from_ms != 0:
        raise ValueError(f"target interval {to_interval} must be a larger whole multiple of {from_interval}")

    missing_cols = [col for col in BAR_COLUMNS if col not in bars.columns]
    if missing_cols:
        raise ValueError(f"bars missing required columns: {missing_cols}")

    if len(bars) == 0:
        return _empty_bars_frame(), 0

    ot_col = bars["openTime"]
    if np.issubdtype(ot_col.dtype, np.bool_) or not np.issubdtype(ot_col.dtype, np.integer):
        raise ValueError("openTime must have integer dtype")
    open_times = ot_col.to_numpy(dtype=np.int64)
    if (open_times % from_ms != 0).any():
        raise ValueError(f"openTime values must be aligned to {from_interval} ({from_ms} ms)")

    order = np.argsort(open_times, kind="mergesort")
    ot_sorted = open_times[order]
    if len(ot_sorted) > 1 and (ot_sorted[1:] == ot_sorted[:-1]).any():
        raise ValueError("duplicate openTime values are not allowed")

    ratio = to_ms // from_ms
    offset = MONDAY_OFFSET_MS if to_interval == "1w" else 0
    buckets = ot_sorted - (ot_sorted - offset) % to_ms

    # ot_sorted is strictly increasing, so buckets is monotonically non-decreasing.
    change_idx = np.flatnonzero(buckets[1:] != buckets[:-1]) + 1
    starts = np.concatenate((np.array([0], dtype=np.int64), change_idx))
    ends = np.concatenate((change_idx, np.array([len(buckets)], dtype=np.int64)))
    counts = ends - starts

    complete_mask = counts == ratio
    dropped_buckets = int((~complete_mask).sum())
    kept_starts = starts[complete_mask]
    if len(kept_starts) == 0:
        return _empty_bars_frame(), dropped_buckets

    idx_2d = kept_starts[:, None] + np.arange(ratio, dtype=np.int64)[None, :]

    def _sorted_float(col_name: str) -> np.ndarray:
        return bars[col_name].to_numpy(dtype=np.float64, na_value=np.nan)[order]

    o_arr = _sorted_float("open")
    h_arr = _sorted_float("high")
    l_arr = _sorted_float("low")
    c_arr = _sorted_float("close")
    v_arr = _sorted_float("volume")
    qv_arr = _sorted_float("quoteVolume")
    n_arr = _sorted_float("trades")
    tbv_arr = _sorted_float("takerBuyVolume")

    out = pd.DataFrame(
        {
            "openTime": buckets[kept_starts],
            "open": o_arr[kept_starts],
            "high": h_arr[idx_2d].max(axis=1),
            "low": l_arr[idx_2d].min(axis=1),
            "close": c_arr[kept_starts + ratio - 1],
            "volume": v_arr[idx_2d].sum(axis=1),
            "quoteVolume": qv_arr[idx_2d].sum(axis=1),
            "trades": n_arr[idx_2d].sum(axis=1),
            "takerBuyVolume": tbv_arr[idx_2d].sum(axis=1),
        }
    )
    return out, dropped_buckets
