"""Guarded JSONL.gz data reader for horizon-v1 (rule 1)."""

from __future__ import annotations

import datetime as dt
import gzip
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

import numpy as np

SIGNAL_COINS: tuple[str, ...] = (  # Rule 1: the ten signal coins
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "DOGEUSDT",
    "AVAXUSDT",
    "DOTUSDT",
    "LINKUSDT",
)
MS_PER_DAY: int = 86_400_000  # Rule 3: 24 h in milliseconds
HARD_END_MS: int = int(  # Rule 1: 2026-07-01T00:00:00Z
    dt.datetime(2026, 7, 1, 0, 0, tzinfo=dt.UTC).timestamp() * 1000
)


class DataError(RuntimeError):
    """Raised when an input file is missing, malformed or violates the hard date guard."""


@dataclass(frozen=True)
class Bars:
    """5-minute OHLCV bar arrays, sorted ascending by open time t with duplicate t deduplicated."""

    t: np.ndarray  # int64 epoch ms
    o: np.ndarray  # float64
    h: np.ndarray  # float64
    l: np.ndarray  # float64
    c: np.ndarray  # float64
    v: np.ndarray  # float64

    def __len__(self) -> int:
        return len(self.t)

    @classmethod
    def empty(cls) -> Bars:
        return cls(
            t=np.array([], dtype=np.int64),
            o=np.array([], dtype=np.float64),
            h=np.array([], dtype=np.float64),
            l=np.array([], dtype=np.float64),
            c=np.array([], dtype=np.float64),
            v=np.array([], dtype=np.float64),
        )


@dataclass(frozen=True)
class Settlements:
    """Funding settlement arrays, sorted ascending by t with duplicate t deduplicated."""

    t: np.ndarray  # int64 epoch ms
    rate: np.ndarray  # float64
    interval_hours: np.ndarray  # float64, NaN when intervalHours is null

    def __len__(self) -> int:
        return len(self.t)

    @classmethod
    def empty(cls) -> Settlements:
        return cls(
            t=np.array([], dtype=np.int64),
            rate=np.array([], dtype=np.float64),
            interval_hours=np.array([], dtype=np.float64),
        )


def _reject_json_constant(token: str) -> NoReturn:
    raise ValueError(f"non-standard JSON constant: {token}")


def _read_jsonl_gz(path: Path) -> list[tuple[int, dict[str, object]]]:
    if not path.is_file():
        raise DataError(f"missing file: {path}")

    rows: list[tuple[int, dict[str, object]]] = []
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line_no, raw_line in enumerate(fh, start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped, parse_constant=_reject_json_constant)
                except ValueError as exc:
                    raise DataError(f"malformed JSON in {path} line {line_no}: {exc}") from exc
                if not isinstance(obj, dict):
                    raise DataError(f"expected JSON object in {path} line {line_no}")
                rows.append((line_no, obj))
    except DataError:
        raise
    except (OSError, EOFError, UnicodeDecodeError) as exc:
        raise DataError(f"failed to read gzip JSONL {path}: {exc}") from exc

    return rows


def _require_epoch_ms(obj: dict[str, object], path: Path, line_no: int) -> int:
    if "t" not in obj:
        raise DataError(f"missing key 't' in {path} line {line_no}")
    val = obj["t"]
    if isinstance(val, bool) or not isinstance(val, int):
        raise DataError(f"invalid 't' in {path} line {line_no}: {val!r}")
    if val >= HARD_END_MS:
        raise DataError(f"hard guard: t={val} >= {HARD_END_MS} in {path} line {line_no}")
    return val


def _require_float(obj: dict[str, object], key: str, path: Path, line_no: int) -> float:
    if key not in obj:
        raise DataError(f"missing key '{key}' in {path} line {line_no}")
    val = obj[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise DataError(f"invalid '{key}' in {path} line {line_no}: {val!r}")
    fval = float(val)
    if not math.isfinite(fval):
        raise DataError(f"non-finite '{key}' in {path} line {line_no}: {val!r}")
    return fval


def _optional_float(obj: dict[str, object], key: str, path: Path, line_no: int) -> float:
    if key not in obj:
        raise DataError(f"missing key '{key}' in {path} line {line_no}")
    val = obj[key]
    if val is None:
        return float("nan")
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise DataError(f"invalid '{key}' in {path} line {line_no}: {val!r}")
    fval = float(val)
    if not math.isfinite(fval):
        raise DataError(f"non-finite '{key}' in {path} line {line_no}: {val!r}")
    return fval


def _sort_and_dedup_indices(ts: np.ndarray) -> np.ndarray:
    order = np.argsort(ts, kind="stable")
    ts_sorted = ts[order]
    keep = np.empty(len(ts_sorted), dtype=bool)
    keep[0] = True
    keep[1:] = ts_sorted[1:] != ts_sorted[:-1]
    return order[keep]


def load_bars(path: str | Path) -> Bars:
    """Load 5m bars from a perp/<SYMBOL>/5m.jsonl.gz file (rule 1)."""
    file_path = Path(path)
    rows = _read_jsonl_gz(file_path)
    # CHOICE: An empty file (zero JSON lines) returns an empty Bars rather than raising DataError.
    if not rows:
        return Bars.empty()

    t_list: list[int] = []
    o_list: list[float] = []
    h_list: list[float] = []
    l_list: list[float] = []
    c_list: list[float] = []
    v_list: list[float] = []

    for line_no, obj in rows:
        t_list.append(_require_epoch_ms(obj, file_path, line_no))
        o_list.append(_require_float(obj, "o", file_path, line_no))
        h_list.append(_require_float(obj, "h", file_path, line_no))
        l_list.append(_require_float(obj, "l", file_path, line_no))
        c_list.append(_require_float(obj, "c", file_path, line_no))
        v_list.append(_require_float(obj, "v", file_path, line_no))

    t_arr = np.array(t_list, dtype=np.int64)
    idx = _sort_and_dedup_indices(t_arr)

    return Bars(
        t=t_arr[idx],
        o=np.array(o_list, dtype=np.float64)[idx],
        h=np.array(h_list, dtype=np.float64)[idx],
        l=np.array(l_list, dtype=np.float64)[idx],
        c=np.array(c_list, dtype=np.float64)[idx],
        v=np.array(v_list, dtype=np.float64)[idx],
    )


def load_settlements(path: str | Path) -> Settlements:
    """Load funding settlements from a funding/<SYMBOL>/settlements.jsonl.gz file (rule 1)."""
    file_path = Path(path)
    rows = _read_jsonl_gz(file_path)
    # CHOICE: An empty file (zero JSON lines) returns an empty Settlements rather than raising DataError.
    if not rows:
        return Settlements.empty()

    t_list: list[int] = []
    rate_list: list[float] = []
    interval_list: list[float] = []

    for line_no, obj in rows:
        t_list.append(_require_epoch_ms(obj, file_path, line_no))
        rate_list.append(_require_float(obj, "rate", file_path, line_no))
        interval_list.append(_optional_float(obj, "intervalHours", file_path, line_no))

    t_arr = np.array(t_list, dtype=np.int64)
    idx = _sort_and_dedup_indices(t_arr)

    return Settlements(
        t=t_arr[idx],
        rate=np.array(rate_list, dtype=np.float64)[idx],
        interval_hours=np.array(interval_list, dtype=np.float64)[idx],
    )
