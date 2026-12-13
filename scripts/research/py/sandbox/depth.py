"""Reader for the pulled `um-bookdepth` files of DR1. SANDBOX, exploration, no claim.

The module scores nothing, computes no return and reads no price. It turns the pulled depth files of one coin into
5-minute slot values of the depth imbalance and gives the reading of a bar. It reads `plan.json` and `manifest.jsonl`
itself, because `sandbox.pulls.open_pull` refuses this dataset by design. Both the manifest and the rows are checked
against the end of exploration: a file whose manifest `lastTime` reaches `EXPLORE_END_MS` is never opened, and a file
that holds a row at or after `EXPLORE_END_MS` has none of its values parsed. Both are counted and both stop the study.

The ends are the constants of `sandbox/__init__.py` and of this module, nothing else.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, HISTORY_END, HISTORY_END_MS
from sandbox.bars import (
    DAY_MS,
    _is_header_first_field,
    _note_refused,
    _note_sealed,
    _read_archive_text_lines,
    note_sealed_file,
    parse_archive_time,
)
from sandbox.pulls import _validate_manifest_key, _zip_path

DATASET = "um-bookdepth"
FIRST_DAY = "2023-01-01"
LAST_DAY = "2024-12-30"
SLOT_MS = 300_000
SPILL_MS = 600_000  # a file named D may hold rows up to, not including, D+1 00:10 UTC
BANDS = (1, 5)
KEY_PREFIX = "data/futures/um/daily/bookDepth/"

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_STOP_COUNTS = ("unopenedSealedFiles", "afterEndRows", "sealedRows", "outOfDayRows")


class DepthError(ValueError):
    """A refusal about the content or the layout of the depth pull."""


@dataclass(frozen=True)
class DepthFile:
    """One manifest line: a daily depth zip of one symbol."""

    symbol: str
    day: str
    key: str
    path: Path
    first_time: int | None
    last_time: int | None


@dataclass(frozen=True)
class DepthPull:
    """The validated manifest of a depth pull, files by symbol and sorted by day."""

    directory: Path
    files: dict[str, tuple[DepthFile, ...]]


@dataclass(frozen=True)
class FileRows:
    """The kept rows of one depth file, in file order, with the counts of the rows that were not kept."""

    day: str
    time: np.ndarray
    percentage: np.ndarray
    notional: np.ndarray
    rows: int
    after_end_rows: int
    sealed_rows: int
    out_of_day_rows: int
    bad_rows: int
    opened: bool


@dataclass(frozen=True)
class Snapshots:
    """Snapshots of one coin by stamp, with the notional at each band on the bid and the ask side."""

    time: np.ndarray
    bid: dict[int, np.ndarray]
    ask: dict[int, np.ndarray]
    cross_file_snapshots: int
    duplicate_snapshots: int


@dataclass(frozen=True)
class CoinSlots:
    """The 5-minute slots of one coin that hold at least one snapshot."""

    start: np.ndarray
    snapshots: np.ndarray
    value: dict[int, np.ndarray]
    kept: dict[int, np.ndarray]


@dataclass(frozen=True)
class CoinDepth:
    symbol: str
    slots: CoinSlots
    report: dict


def _empty_int() -> np.ndarray:
    return np.empty(0, dtype=np.int64)


def _empty_float() -> np.ndarray:
    return np.empty(0, dtype=np.float64)


def _day_start_ms(day: str) -> int:
    dt = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
    return (dt - _EPOCH_UTC) // timedelta(milliseconds=1)


def _next_day(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def _all_days() -> list[str]:
    first = date.fromisoformat(FIRST_DAY)
    last = date.fromisoformat(LAST_DAY)
    return [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]


def _optional_time(value: object, name: str, line_no: int) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise DepthError(f"manifest.jsonl line {line_no}: {name} must be an int or null, got {value!r}")
    return value


def open_depth_pull(directory: str | Path) -> DepthPull:
    """Open the pull from `plan.json` and `manifest.jsonl` only. No zip is opened."""
    root = Path(directory)
    plan_path = root / "plan.json"
    manifest_path = root / "manifest.jsonl"
    if not plan_path.is_file():
        raise FileNotFoundError(str(plan_path))
    if not manifest_path.is_file():
        raise FileNotFoundError(str(manifest_path))

    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DepthError(f"plan.json is not valid JSON: {exc}") from exc
    if not isinstance(plan, dict):
        raise DepthError("plan.json must be a JSON object")
    if plan.get("dataset") != DATASET:
        raise DepthError(f"plan.json dataset must be {DATASET!r}, got {plan.get('dataset')!r}")
    if plan.get("historyEnd") != HISTORY_END:
        raise DepthError(f"plan.json historyEnd must equal {HISTORY_END!r}, got {plan.get('historyEnd')!r}")
    if plan.get("dayRange") != {"first": FIRST_DAY, "last": LAST_DAY}:
        raise DepthError(
            f"plan.json dayRange must equal first {FIRST_DAY!r} and last {LAST_DAY!r}, got {plan.get('dayRange')!r}"
        )

    grouped: dict[str, list[DepthFile]] = {}
    seen: set[tuple[str, str]] = set()
    listed_keys: set[str] = set()
    for line_no, raw_line in enumerate(manifest_path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise DepthError(f"manifest.jsonl line {line_no} is not valid JSON: {exc}") from exc
        if not isinstance(item, dict):
            raise DepthError(f"manifest.jsonl line {line_no} must be a JSON object")
        key = item.get("key")
        symbol = item.get("symbol")
        period = item.get("period")
        for name, value in (("key", key), ("symbol", symbol), ("period", period)):
            if not isinstance(value, str) or not value:
                raise DepthError(f"manifest.jsonl line {line_no} missing {name!r}")
        assert isinstance(key, str) and isinstance(symbol, str) and isinstance(period, str)

        try:
            _validate_manifest_key(key)
        except ValueError as exc:
            raise DepthError(f"manifest.jsonl line {line_no}: {exc}") from exc
        expected_key = f"{KEY_PREFIX}{symbol}/{symbol}-bookDepth-{period}.zip"
        if key != expected_key:
            raise DepthError(f"manifest.jsonl line {line_no}: key {key!r} must equal {expected_key!r}")

        if not _DAY_RE.fullmatch(period):
            raise DepthError(f"manifest.jsonl line {line_no}: period must be YYYY-MM-DD, got {period!r}")
        try:
            datetime.strptime(period, "%Y-%m-%d")
        except ValueError as exc:
            raise DepthError(f"manifest.jsonl line {line_no}: period is not a calendar day: {period!r}") from exc
        if not FIRST_DAY <= period <= LAST_DAY:
            raise DepthError(f"manifest.jsonl line {line_no}: period {period!r} lies outside {FIRST_DAY} to {LAST_DAY}")
        if (symbol, period) in seen:
            raise DepthError(f"manifest.jsonl line {line_no}: {symbol} {period} is listed twice")
        seen.add((symbol, period))

        first_time = _optional_time(item.get("firstTime"), "firstTime", line_no)
        last_time = _optional_time(item.get("lastTime"), "lastTime", line_no)
        zip_file = _zip_path(root, key)
        if not zip_file.is_file():
            raise DepthError(f"manifest.jsonl line {line_no}: missing zip listed in manifest: {zip_file}")
        listed_keys.add(key)
        grouped.setdefault(symbol, []).append(
            DepthFile(
                symbol=symbol,
                day=period,
                key=key,
                path=zip_file,
                first_time=first_time,
                last_time=last_time,
            )
        )

    # By name only: a zip on disk that no manifest line lists is refused, and no zip is opened to find out.
    zips_dir = root / "zips"
    if zips_dir.is_dir():
        for candidate in sorted(zips_dir.rglob("*")):
            if candidate.is_file() and candidate.name.endswith(".zip"):
                rel = candidate.relative_to(zips_dir).as_posix()
                if rel not in listed_keys:
                    raise DepthError(f"zip on disk is not listed in the manifest: {rel}")

    files = {symbol: tuple(sorted(entries, key=lambda f: f.day)) for symbol, entries in grouped.items()}
    return DepthPull(directory=root, files=files)


def listing(pull: DepthPull, symbols: Sequence[str]) -> dict[str, dict]:
    """Per symbol asked: the count of files, the first and last day and every missing day of the 730."""
    all_days = _all_days()
    out: dict[str, dict] = {}
    for symbol in symbols:
        days = sorted(f.day for f in pull.files.get(symbol, ()))
        present = set(days)
        out[symbol] = {
            "files": len(days),
            "firstDay": days[0] if days else None,
            "lastDay": days[-1] if days else None,
            "missingDays": [d for d in all_days if d not in present],
        }
    return out


def _empty_rows(day: str, *, rows: int = 0, after_end: int = 0, sealed: int = 0, opened: bool) -> FileRows:
    return FileRows(
        day=day,
        time=_empty_int(),
        percentage=_empty_float(),
        notional=_empty_float(),
        rows=rows,
        after_end_rows=after_end,
        sealed_rows=sealed,
        out_of_day_rows=0,
        bad_rows=0,
        opened=opened,
    )


def read_depth_file(file: DepthFile) -> FileRows:
    """Read one daily depth zip. Rows outside the day window are dropped and counted, never used."""
    # Step 1: the manifest gate, before the zip is opened.
    if file.last_time is not None and file.last_time >= EXPLORE_END_MS:
        note_sealed_file(file.path)
        return _empty_rows(file.day, opened=False)

    # Step 2: the lines, with their own numbers for the error text.
    numbered: list[tuple[int, str]] = []
    for line_no, raw_line in enumerate(_read_archive_text_lines(file.path), start=1):
        stripped = raw_line.strip()
        if stripped:
            numbered.append((line_no, stripped))
    if numbered and _is_header_first_field(numbered[0][1].split(",", 1)[0]):
        numbered = numbered[1:]
    n_rows = len(numbered)
    if n_rows == 0:
        return _empty_rows(file.day, opened=True)

    # Step 3: the time pass touches the first field of each line only.
    stamps = [line.split(",", 1)[0] for _line_no, line in numbered]
    parsed = {stamp: parse_archive_time(stamp) for stamp in dict.fromkeys(stamps)}
    times = np.fromiter((parsed[stamp] for stamp in stamps), dtype=np.int64, count=n_rows)

    # Step 4: a row at or after the end of exploration stops the read before any value is converted.
    after_end_rows = int((times >= HISTORY_END_MS).sum())
    sealed_rows = int(((times >= EXPLORE_END_MS) & (times < HISTORY_END_MS)).sum())
    _note_refused(file.path, after_end_rows)
    _note_sealed(file.path, sealed_rows)
    if after_end_rows or sealed_rows:
        return _empty_rows(file.day, rows=n_rows, after_end=after_end_rows, sealed=sealed_rows, opened=True)

    # Step 5: the values. Field 2 (depth, the quantity) is not parsed.
    pct_text: list[str] = []
    notional_text: list[str] = []
    for line_no, line in numbered:
        fields = line.split(",")
        if len(fields) < 4:
            raise ValueError(f"{file.path.name} line {line_no}: expected at least 4 fields, got {len(fields)}")
        pct_text.append(fields[1].strip())
        notional_text.append(fields[3].strip())
    percentage = pd.to_numeric(pd.Series(pct_text, dtype=object), errors="coerce").to_numpy(dtype=np.float64)
    notional = pd.to_numeric(pd.Series(notional_text, dtype=object), errors="coerce").to_numpy(dtype=np.float64)

    # Step 6: the day window.
    day_start = _day_start_ms(file.day)
    in_day = (times >= day_start) & (times < day_start + DAY_MS + SPILL_MS)
    out_of_day_rows = int((~in_day).sum())

    # Step 7: bad rows among the rows of the day.
    bad = ~np.isfinite(percentage) | ~np.isfinite(notional) | (notional < 0)
    bad_rows = int((in_day & bad).sum())

    keep = in_day & ~bad
    return FileRows(
        day=file.day,
        time=times[keep],
        percentage=percentage[keep],
        notional=notional[keep],
        rows=n_rows,
        after_end_rows=0,
        sealed_rows=0,
        out_of_day_rows=out_of_day_rows,
        bad_rows=bad_rows,
        opened=True,
    )


def snapshots(files: Sequence[FileRows]) -> Snapshots:
    """Snapshots of one coin from its files, with the cross-file rule applied before the duplicate rule."""
    ordered = sorted(files, key=lambda f: f.day)
    for earlier, later in zip(ordered, ordered[1:], strict=False):
        if earlier.day == later.day:
            raise DepthError(f"day {earlier.day} occurs twice in the files of one coin")
    by_day = {f.day: f for f in ordered}

    cross_file = 0
    duplicate = 0
    time_parts: list[np.ndarray] = []
    pct_parts: list[np.ndarray] = []
    notional_parts: list[np.ndarray] = []
    stamps_by_file: list[np.ndarray] = []
    for f in ordered:
        t, p, n = f.time, f.percentage, f.notional
        keep = np.ones(len(t), dtype=bool)

        # Cross-file rule: the spill stamps of file D that the kept rows of file D+1 also hold are dropped from D.
        following = by_day.get(_next_day(f.day))
        if following is not None and len(t) and len(following.time):
            spill = t >= _day_start_ms(f.day) + DAY_MS
            shared = spill & np.isin(t, following.time)
            cross_file += len(np.unique(t[shared]))
            keep &= ~shared

        # Duplicate rule: a stamp of this file with two rows at one percentage is left out whole.
        t_kept, p_kept = t[keep], p[keep]
        if len(t_kept) > 1:
            order = np.lexsort((p_kept, t_kept))
            t_sorted, p_sorted = t_kept[order], p_kept[order]
            same = (t_sorted[1:] == t_sorted[:-1]) & (p_sorted[1:] == p_sorted[:-1])
            duplicated = np.unique(t_sorted[1:][same])
            if len(duplicated):
                duplicate += len(duplicated)
                keep &= ~np.isin(t, duplicated)

        time_parts.append(t[keep])
        pct_parts.append(p[keep])
        notional_parts.append(n[keep])
        stamps_by_file.append(np.unique(t[keep]))

    all_stamps = np.concatenate(stamps_by_file) if stamps_by_file else _empty_int()
    if len(np.unique(all_stamps)) != len(all_stamps):
        raise DepthError("a stamp still occurs in two files after the cross-file and duplicate rules")

    time_all = np.concatenate(time_parts).astype(np.int64) if time_parts else _empty_int()
    pct_all = np.concatenate(pct_parts).astype(np.float64) if pct_parts else _empty_float()
    notional_all = np.concatenate(notional_parts).astype(np.float64) if notional_parts else _empty_float()
    stamps, inverse = np.unique(time_all, return_inverse=True)
    inverse = inverse.reshape(-1)

    bid: dict[int, np.ndarray] = {}
    ask: dict[int, np.ndarray] = {}
    for band in BANDS:
        bid_values = np.full(len(stamps), np.nan, dtype=np.float64)
        ask_values = np.full(len(stamps), np.nan, dtype=np.float64)
        bid_mask = pct_all == float(-band)
        ask_mask = pct_all == float(band)
        bid_values[inverse[bid_mask]] = notional_all[bid_mask]
        ask_values[inverse[ask_mask]] = notional_all[ask_mask]
        bid[band] = bid_values
        ask[band] = ask_values
    return Snapshots(
        time=stamps.astype(np.int64),
        bid=bid,
        ask=ask,
        cross_file_snapshots=cross_file,
        duplicate_snapshots=duplicate,
    )


def _empty_slots() -> CoinSlots:
    return CoinSlots(
        start=_empty_int(),
        snapshots=_empty_int(),
        value={band: _empty_float() for band in BANDS},
        kept={band: _empty_int() for band in BANDS},
    )


def slots(snaps: Snapshots) -> CoinSlots:
    """Group snapshots into 5-minute slots by their own stamp. The value is the mean imbalance of kept snapshots."""
    if len(snaps.time) == 0:
        return _empty_slots()
    snap_start = snaps.time // SLOT_MS * SLOT_MS
    starts, inverse = np.unique(snap_start, return_inverse=True)
    inverse = inverse.reshape(-1)
    n_slots = len(starts)
    counts = np.bincount(inverse, minlength=n_slots).astype(np.int64)
    value: dict[int, np.ndarray] = {}
    kept: dict[int, np.ndarray] = {}
    for band in BANDS:
        bid = snaps.bid[band]
        ask = snaps.ask[band]
        total = bid + ask
        ok = np.isfinite(bid) & np.isfinite(ask) & (total > 0)
        imbalance = np.zeros(len(bid), dtype=np.float64)
        np.divide(bid - ask, total, out=imbalance, where=ok)
        kept_count = np.bincount(inverse[ok], minlength=n_slots).astype(np.int64)
        sums = np.bincount(inverse[ok], weights=imbalance[ok], minlength=n_slots)
        mean = np.full(n_slots, np.nan, dtype=np.float64)
        has = kept_count > 0
        mean[has] = sums[has] / kept_count[has]
        value[band] = mean
        kept[band] = kept_count
    return CoinSlots(start=starts.astype(np.int64), snapshots=counts, value=value, kept=kept)


def readings(coin: CoinSlots, band: int, open_ms: np.ndarray, length_ms: int) -> np.ndarray:
    """The reading of each bar: the value of the latest slot that starts in [t, t + length - 5 minutes]."""
    if band not in BANDS:
        raise ValueError(f"band must be one of {BANDS}, got {band!r}")
    if isinstance(length_ms, bool) or not isinstance(length_ms, int | np.integer) or length_ms <= 0:
        raise ValueError(f"length_ms must be a positive multiple of {SLOT_MS}, got {length_ms!r}")
    if length_ms % SLOT_MS != 0:
        raise ValueError(f"length_ms must be a positive multiple of {SLOT_MS}, got {length_ms!r}")
    opens = np.asarray(open_ms, dtype=np.int64)
    if (opens % SLOT_MS != 0).any():
        raise ValueError(f"open_ms must be a multiple of {SLOT_MS}")
    out = np.full(opens.shape, np.nan, dtype=np.float64)
    if len(coin.start) == 0 or opens.size == 0:
        return out
    idx = np.searchsorted(coin.start, opens + length_ms - SLOT_MS, side="right") - 1
    clipped = np.clip(idx, 0, len(coin.start) - 1)
    valid = (idx >= 0) & (coin.start[clipped] >= opens)
    out[valid] = coin.value[band][clipped[valid]]
    return out


def load_coin(pull: DepthPull, symbol: str) -> CoinDepth:
    """Read every file of one symbol, build its snapshots and slots, and report the counts."""
    files = pull.files.get(symbol, ())
    read = [read_depth_file(f) for f in files]
    snaps = snapshots(read)
    coin = slots(snaps)
    report: dict = {
        "files": len(files),
        "unopenedSealedFiles": sum(1 for r in read if not r.opened),
        "rows": sum(r.rows for r in read),
        "afterEndRows": sum(r.after_end_rows for r in read),
        "sealedRows": sum(r.sealed_rows for r in read),
        "outOfDayRows": sum(r.out_of_day_rows for r in read),
        "badRows": sum(r.bad_rows for r in read),
        "crossFileSnapshots": snaps.cross_file_snapshots,
        "duplicateSnapshots": snaps.duplicate_snapshots,
        "snapshots": len(snaps.time),
        "slots": len(coin.start),
    }
    for band in BANDS:
        report[f"slotsWithoutBand{band}"] = int((coin.kept[band] == 0).sum())
    return CoinDepth(symbol=symbol, slots=coin, report=report)


def stop_reasons(reports: Mapping[str, dict]) -> list[str]:
    """One line per symbol and count that stops the study. The study raises when this list is not empty."""
    lines: list[str] = []
    for symbol, report in reports.items():
        for name in _STOP_COUNTS:
            value = report.get(name, 0)
            if value > 0:
                lines.append(f"{symbol}: {name} {value}")
    return lines
