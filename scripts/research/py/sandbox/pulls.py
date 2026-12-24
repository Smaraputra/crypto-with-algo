"""Readers for a folder written by `scripts/ops/sandbox-pull-binance.ts`. SANDBOX, exploration, no claim.

The file list comes from the pull's manifest. A monthly row wins over a daily row of the same time, as in
the pull's own gap report. Rows at or after the end of history are dropped and counted by `sandbox.bars`. In a
pulled folder any such row is a defect of the pull, so the count travels with every frame.

The span from `EXPLORE_END` to the end of history is sealed (owner, 2026-12-02). A file whose manifest period lies
wholly in it is never opened and is counted as a sealed file. A file that may reach across the end of exploration
is read and cut row by row, and the cut rows are counted as sealed rows. A file whose period starts at or after the
end of history is read as before, and all its rows are refused.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, HISTORY_END, HISTORY_END_MS
from sandbox.bars import BAR_COLUMNS, note_sealed_file, read_funding_file, read_kline_file, read_metrics_file

_KLINE_DATASETS = frozenset({"spot-1d", "spot-1d-btc", "spot-1h", "um-1d", "um-1h", "um-5m", "um-1m", "um-premium-1h"})
_DAILY_DATASETS = frozenset({"spot-1d", "spot-1d-btc", "um-1d"})
_DATASET_KINDS: dict[str, str] = {
    **{ds: "klines" for ds in _KLINE_DATASETS},
    "um-funding": "funding",
    "um-metrics": "metrics",
}

_FUNDING_COLUMNS = ("time", "rate", "intervalHours")
_METRICS_COLUMNS = (
    "time",
    "openInterest",
    "openInterestValue",
    "topTraderAccountRatio",
    "topTraderPositionRatio",
    "globalAccountRatio",
    "takerLongShortRatio",
)

_MONTH_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_DAY_PERIOD_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Pull:
    """Validated metadata and manifest file index for a pulled Binance archive directory."""

    directory: Path
    dataset: str
    flags: dict[str, tuple[str, ...]]
    files: dict[str, tuple[tuple[str, str], ...]]


def _period_rank(period: str) -> int:
    if _MONTH_PERIOD_RE.fullmatch(period):
        return 0
    if _DAY_PERIOD_RE.fullmatch(period):
        try:
            datetime.strptime(period, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"invalid calendar date period in manifest: {period!r}") from exc
        return 1
    raise ValueError(f"invalid period shape in manifest: {period!r}")


def _period_start_ms(period: str) -> int:
    """The first millisecond of a manifest period, `YYYY-MM` or `YYYY-MM-DD`, in UTC."""
    shape = "%Y-%m" if _period_rank(period) == 0 else "%Y-%m-%d"
    return int(datetime.strptime(period, shape).replace(tzinfo=UTC).timestamp() * 1000)


def _is_sealed_period(period: str) -> bool:
    """True when the whole period lies from `EXPLORE_END_MS` up to `HISTORY_END_MS`, so its file is left unopened.

    A month or a day cannot reach across either end, because both ends are midnight at the start of a month.
    """
    return EXPLORE_END_MS <= _period_start_ms(period) < HISTORY_END_MS


def _validate_manifest_key(key: str) -> None:
    if not key or "\\" in key or key.startswith("/"):
        raise ValueError(f"invalid manifest key: {key!r}")
    if PurePosixPath(key).is_absolute() or (len(key) >= 2 and key[1] == ":" and key[0].isalpha()):
        raise ValueError(f"manifest key must be relative: {key!r}")
    if ".." in key or any(part in ("", ".", "..") for part in key.split("/")):
        raise ValueError(f"manifest key contains unsafe path segment: {key!r}")


def _zip_path(directory: Path, key: str) -> Path:
    return directory.joinpath("zips", *key.split("/"))


def open_pull(directory: str | Path) -> Pull:
    """Open and validate a pulled archive directory from its `plan.json` and `manifest.jsonl`."""
    root = Path(directory)
    plan_path = root / "plan.json"
    manifest_path = root / "manifest.jsonl"
    if not plan_path.is_file():
        raise FileNotFoundError(str(plan_path))
    if not manifest_path.is_file():
        raise FileNotFoundError(str(manifest_path))

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        raise ValueError("plan.json must be a JSON object")

    dataset = plan.get("dataset")
    if not isinstance(dataset, str) or dataset not in _DATASET_KINDS:
        raise ValueError(f"unknown dataset in plan.json: {dataset!r}")

    history_end = plan.get("historyEnd")
    if history_end != HISTORY_END:
        raise ValueError(f"plan.json historyEnd must equal {HISTORY_END!r}, got {history_end!r}")

    raw_symbols = plan.get("symbols")
    if not isinstance(raw_symbols, list):
        raise ValueError("plan.json 'symbols' must be a list")

    flags: dict[str, tuple[str, ...]] = {}
    for entry in raw_symbols:
        if not isinstance(entry, dict):
            raise ValueError("plan.json symbol entry must be an object")
        sym = entry.get("symbol")
        if not isinstance(sym, str) or not sym:
            raise ValueError(f"invalid symbol in plan.json: {sym!r}")
        raw_flags = entry.get("flags", [])
        if not isinstance(raw_flags, list) or not all(isinstance(flag, str) for flag in raw_flags):
            raise ValueError(f"invalid flags for symbol {sym!r} in plan.json")
        flags[sym] = tuple(raw_flags)

    grouped: dict[str, list[tuple[int, str, str]]] = {}
    for line_no, raw_line in enumerate(manifest_path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        item = json.loads(stripped)
        if not isinstance(item, dict):
            raise ValueError(f"manifest.jsonl line {line_no} must be a JSON object")

        key = item.get("key")
        sym = item.get("symbol")
        period = item.get("period")
        if not isinstance(key, str) or not key:
            raise ValueError(f"manifest.jsonl line {line_no} missing 'key'")
        if not isinstance(sym, str) or not sym:
            raise ValueError(f"manifest.jsonl line {line_no} missing 'symbol'")
        if not isinstance(period, str) or not period:
            raise ValueError(f"manifest.jsonl line {line_no} missing 'period'")

        rank = _period_rank(period)
        _validate_manifest_key(key)
        zip_file = _zip_path(root, key)
        if not zip_file.is_file():
            raise ValueError(f"missing zip listed in manifest: {zip_file}")

        grouped.setdefault(sym, []).append((rank, period, key))

    files: dict[str, tuple[tuple[str, str], ...]] = {}
    for sym, entries in grouped.items():
        entries.sort(key=lambda row: (row[0], row[1], row[2]))
        files[sym] = tuple((period, key) for _rank, period, key in entries)

    return Pull(directory=root, dataset=dataset, flags=flags, files=files)


def _require_kind(pull: Pull, expected_kind: str) -> None:
    actual_kind = _DATASET_KINDS.get(pull.dataset)
    if actual_kind != expected_kind:
        raise ValueError(f"dataset {pull.dataset!r} is {actual_kind!r}, expected {expected_kind!r}")


def _symbol_keys(pull: Pull, symbol: str) -> tuple[tuple[str, str], ...]:
    pairs = pull.files.get(symbol)
    if not pairs:
        raise KeyError(symbol)
    return pairs


def _empty_frame(time_col: str, float_cols: tuple[str, ...]) -> pd.DataFrame:
    data: dict[str, object] = {time_col: np.empty(0, dtype=np.int64)}
    for col in float_cols:
        data[col] = np.empty(0, dtype=np.float64)
    return pd.DataFrame(data)


def _load_and_merge(
    pull: Pull,
    symbol: str,
    reader: Callable[[Path], pd.DataFrame],
    time_col: str,
    float_cols: tuple[str, ...],
    *,
    track_dropped: bool,
    raise_on_conflict: bool,
    kind_label: str,
) -> pd.DataFrame:
    pairs = _symbol_keys(pull, symbol)
    frames: list[pd.DataFrame] = []
    total_dropped = 0
    total_after_end = 0
    total_sealed_rows = 0
    total_sealed_files = 0

    for period, key in pairs:
        file = _zip_path(pull.directory, key)
        if _is_sealed_period(period):
            note_sealed_file(file)
            total_sealed_files += 1
            continue
        df = reader(file)
        if track_dropped:
            total_dropped += int(df.attrs.get("dropped_rows", 0))
        total_after_end += int(df.attrs.get("after_end_rows", 0))
        total_sealed_rows += int(df.attrs.get("sealed_rows", 0))
        if not df.empty:
            frames.append(df)

    if not frames:
        out = _empty_frame(time_col, float_cols)
        if track_dropped:
            out.attrs["dropped_rows"] = total_dropped
        out.attrs["after_end_rows"] = total_after_end
        out.attrs["sealed_rows"] = total_sealed_rows
        out.attrs["sealed_files"] = total_sealed_files
        out.attrs["duplicate_rows"] = 0
        if not raise_on_conflict:
            out.attrs["conflicts"] = 0
        return out

    combined = pd.concat(frames, ignore_index=True)
    # Stable sort preserves manifest file order so monthly rows precede daily rows at identical timestamps.
    combined = combined.sort_values(time_col, kind="mergesort").reset_index(drop=True)

    times = combined[time_col].to_numpy(dtype=np.int64)
    is_first = np.empty(len(times), dtype=bool)
    is_first[0] = True
    is_first[1:] = times[1:] != times[:-1]
    is_dup = ~is_first

    duplicate_rows = int(is_dup.sum())
    conflicts = 0
    if duplicate_rows > 0:
        kept_idx = np.maximum.accumulate(np.where(is_first, np.arange(len(times)), 0))
        vals = combined[list(float_cols)].to_numpy(dtype=np.float64)
        dup_rows = vals[is_dup]
        kept_rows = vals[kept_idx[is_dup]]
        same_vals = np.all((dup_rows == kept_rows) | (np.isnan(dup_rows) & np.isnan(kept_rows)), axis=1)
        if not same_vals.all():
            if raise_on_conflict:
                first_bad = int(np.flatnonzero(is_dup)[np.flatnonzero(~same_vals)[0]])
                raise ValueError(f"conflicting duplicate {kind_label} rows for {symbol} at {int(times[first_bad])}")
            conflicts = int((~same_vals).sum())
        combined = combined.loc[is_first].reset_index(drop=True)

    if track_dropped:
        combined.attrs["dropped_rows"] = total_dropped
    combined.attrs["after_end_rows"] = total_after_end
    combined.attrs["sealed_rows"] = total_sealed_rows
    combined.attrs["sealed_files"] = total_sealed_files
    combined.attrs["duplicate_rows"] = duplicate_rows
    if not raise_on_conflict:
        combined.attrs["conflicts"] = conflicts
    return combined


def load_bars(pull: Pull, symbol: str) -> pd.DataFrame:
    """Load and merge kline bars for `symbol`, letting monthly rows override conflicting daily rows."""
    _require_kind(pull, "klines")
    return _load_and_merge(
        pull,
        symbol,
        read_kline_file,
        "openTime",
        BAR_COLUMNS[1:],
        track_dropped=True,
        raise_on_conflict=False,
        kind_label="kline",
    )


def load_funding(pull: Pull, symbol: str) -> pd.DataFrame:
    """Load funding settlements for `symbol`, refusing conflicting duplicate timestamps."""
    _require_kind(pull, "funding")
    return _load_and_merge(
        pull,
        symbol,
        read_funding_file,
        "time",
        _FUNDING_COLUMNS[1:],
        track_dropped=True,
        raise_on_conflict=True,
        kind_label="funding",
    )


def load_metrics(pull: Pull, symbol: str) -> pd.DataFrame:
    """Load 5m perp metrics for `symbol`, sorted by time and refusing conflicting duplicates."""
    _require_kind(pull, "metrics")
    return _load_and_merge(
        pull,
        symbol,
        read_metrics_file,
        "time",
        _METRICS_COLUMNS[1:],
        track_dropped=False,
        raise_on_conflict=True,
        kind_label="metrics",
    )


def daily_panel(pull: Pull) -> pd.DataFrame:
    """Build a sorted `(symbol, openTime, volume, quoteVolume)` panel from a `spot-1d` or `um-1d` pull."""
    if pull.dataset not in _DAILY_DATASETS:
        raise ValueError(f"daily_panel requires spot-1d or um-1d, got {pull.dataset!r}")

    symbols_col: list[str] = []
    ot_chunks: list[np.ndarray] = []
    vol_chunks: list[np.ndarray] = []
    qv_chunks: list[np.ndarray] = []
    total_after_end = 0
    total_sealed_rows = 0
    total_sealed_files = 0
    total_conflicts = 0

    for sym in sorted(pull.files):
        bars = load_bars(pull, sym)
        total_after_end += int(bars.attrs.get("after_end_rows", 0))
        total_sealed_rows += int(bars.attrs.get("sealed_rows", 0))
        total_sealed_files += int(bars.attrs.get("sealed_files", 0))
        total_conflicts += int(bars.attrs.get("conflicts", 0))
        if bars.empty:
            continue
        symbols_col.extend([sym] * len(bars))
        ot_chunks.append(bars["openTime"].to_numpy(dtype=np.int64))
        vol_chunks.append(bars["volume"].to_numpy(dtype=np.float64))
        qv_chunks.append(bars["quoteVolume"].to_numpy(dtype=np.float64))

    if not ot_chunks:
        out = pd.DataFrame(
            {
                "symbol": pd.Series([], dtype="str"),
                "openTime": np.empty(0, dtype=np.int64),
                "volume": np.empty(0, dtype=np.float64),
                "quoteVolume": np.empty(0, dtype=np.float64),
            }
        )
    else:
        out = pd.DataFrame(
            {
                "symbol": pd.Series(symbols_col, dtype="str"),
                "openTime": np.concatenate(ot_chunks),
                "volume": np.concatenate(vol_chunks),
                "quoteVolume": np.concatenate(qv_chunks),
            }
        )

    out.attrs["after_end_rows"] = total_after_end
    out.attrs["sealed_rows"] = total_sealed_rows
    out.attrs["sealed_files"] = total_sealed_files
    out.attrs["conflicts"] = total_conflicts
    return out
