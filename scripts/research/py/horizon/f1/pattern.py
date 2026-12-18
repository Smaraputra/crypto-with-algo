"""The return-free row pattern of the days before the read span, for the synthetic dry run (rule 9, R9.1)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np

from horizon.f1 import data, grid, lock, synth

__all__ = [
    "PRINT_FIELDS",
    "QUOTE_FIELDS",
    "allowed_keys",
    "check_no_price",
    "extract_day",
    "load_day",
    "place",
    "save_day",
]

QUOTE_FIELDS = ("claimed", "present", "dst", "dexch", "drecv")
PRINT_FIELDS = ("t_rel", "recv_rel", "liq", "has_tfee")


def place(rows: data.PatternRows, day: dt.date) -> synth.QuotePattern:
    """Arrays of grid.N_TICKS for one stream and coin. Index of a row: (t - day_start) // 100 (data.py has kept only
    rows of the day on the grid). The FIRST row in array order claims its tick (np.unique(index, return_index=True)),
    as in grid.build_grid. claimed True there; present from the claiming row; dst = st - t; dexch = exch - t where
    the row's exch is not data.MISSING_TIME, else synth.NO_TIME; drecv the same with recv. The three offsets are
    int32, each difference first clipped to [-2_000_000_000, 2_000_000_000]. Unclaimed ticks: claimed and present
    False, dst 0, dexch and drecv synth.NO_TIME."""
    day_start = data.day_start_ms(day)
    n = grid.N_TICKS
    claimed = np.zeros(n, dtype=bool)
    present = np.zeros(n, dtype=bool)
    dst = np.zeros(n, dtype=np.int32)
    dexch = np.full(n, synth.NO_TIME, dtype=np.int32)
    drecv = np.full(n, synth.NO_TIME, dtype=np.int32)

    if len(rows.t) > 0:
        index = (rows.t - day_start) // lock.TICK_MS
        unique_idx, first_idx = np.unique(index, return_index=True)

        claimed[unique_idx] = True
        present[unique_idx] = rows.present[first_idx]

        t_first = rows.t[first_idx]
        st_first = rows.st[first_idx]
        exch_first = rows.exch[first_idx]
        recv_first = rows.recv[first_idx]

        dst[unique_idx] = np.clip(st_first - t_first, -2_000_000_000, 2_000_000_000).astype(np.int32)

        has_exch = exch_first != data.MISSING_TIME
        clipped_dexch = np.clip(exch_first - t_first, -2_000_000_000, 2_000_000_000).astype(np.int32)
        dexch[unique_idx] = np.where(has_exch, clipped_dexch, np.int32(synth.NO_TIME)).astype(np.int32)

        has_recv = recv_first != data.MISSING_TIME
        clipped_drecv = np.clip(recv_first - t_first, -2_000_000_000, 2_000_000_000).astype(np.int32)
        drecv[unique_idx] = np.where(has_recv, clipped_drecv, np.int32(synth.NO_TIME)).astype(np.int32)

    return synth.QuotePattern(
        claimed=claimed,
        present=present,
        dst=dst,
        dexch=dexch,
        drecv=drecv,
    )


def extract_day(tape: Path, day: dt.date, gap_lines: list[dict], log: data.ReadLog) -> synth.PatternDay:
    """data.GuardError unless day < lock.READ_FIRST_DATE. lighter[coin] = place(data.read_pattern_day(tape, day,
    "lighter-100ms", log)[coin], day), binance the same with "binance-100ms". prints[coin] from
    data.read_pattern_prints(tape, day, log)[coin]: t_rel = t - day_start, recv_rel = recv - day_start (int64),
    liq, has_tfee = fee_class > 0. gaps: for every line of gap_lines whose "from" and "to" are ints or floats (not
    bools) with from <= to, to >= day_start and from < day_start + lock.DAY_MS: a COPY of the dict with "from" and
    "to" replaced by their values minus day_start, and "t" replaced the same way when it is an int or float."""
    if not (day < lock.READ_FIRST_DATE):
        raise data.GuardError(f"day {day} is not before READ_FIRST_DATE {lock.READ_FIRST_DATE}")

    day_start = data.day_start_ms(day)
    day_end = day_start + lock.DAY_MS

    lighter_data = data.read_pattern_day(tape, day, "lighter-100ms", log)
    binance_data = data.read_pattern_day(tape, day, "binance-100ms", log)
    prints_data = data.read_pattern_prints(tape, day, log)

    lighter: dict[str, synth.QuotePattern] = {}
    binance: dict[str, synth.QuotePattern] = {}
    prints: dict[str, synth.PrintPattern] = {}

    for coin in lock.COINS:
        lighter[coin] = place(lighter_data[coin], day)
        binance[coin] = place(binance_data[coin], day)
        pr = prints_data[coin]
        prints[coin] = synth.PrintPattern(
            t_rel=(pr.t - day_start).astype(np.int64),
            recv_rel=(pr.recv - day_start).astype(np.int64),
            liq=pr.liq.astype(bool),
            has_tfee=(pr.fee_class > 0).astype(bool),
        )

    gaps: list[dict] = []
    for line in gap_lines:
        f = line.get("from")
        to = line.get("to")
        if not (isinstance(f, (int, float)) and not isinstance(f, bool)):
            continue
        if not (isinstance(to, (int, float)) and not isinstance(to, bool)):
            continue
        if not (f <= to and to >= day_start and f < day_end):
            continue
        item = dict(line)
        item["from"] = f - day_start
        item["to"] = to - day_start
        t_val = item.get("t")
        if isinstance(t_val, (int, float)) and not isinstance(t_val, bool):
            item["t"] = t_val - day_start
        gaps.append(item)

    return synth.PatternDay(
        lighter=lighter,
        binance=binance,
        prints=prints,
        gaps=gaps,
    )


def save_day(path: Path, pat: synth.PatternDay) -> None:
    """np.savez_compressed at `path` (data.GuardError when it exists). Keys: f"lighter_{coin}_{field}" and
    f"binance_{coin}_{field}" for field in QUOTE_FIELDS, f"prints_{coin}_{field}" for field in PRINT_FIELDS, for each
    coin of lock.COINS, and "gaps_json" = a 0-d numpy string array holding json.dumps(pat.gaps)."""
    p = Path(path)
    target = p if p.name.endswith(".npz") else p.with_name(f"{p.name}.npz")
    if p.exists() or target.exists():
        raise data.GuardError(f"file already exists: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)

    arrays: dict[str, np.ndarray] = {}
    for coin in lock.COINS:
        q_l = pat.lighter[coin]
        for field in QUOTE_FIELDS:
            arrays[f"lighter_{coin}_{field}"] = getattr(q_l, field)
        q_b = pat.binance[coin]
        for field in QUOTE_FIELDS:
            arrays[f"binance_{coin}_{field}"] = getattr(q_b, field)
        pr = pat.prints[coin]
        for field in PRINT_FIELDS:
            arrays[f"prints_{coin}_{field}"] = getattr(pr, field)

    arrays["gaps_json"] = np.array(json.dumps(pat.gaps))
    np.savez_compressed(target, **arrays)


def allowed_keys() -> set[str]:
    """Every key save_day writes."""
    keys: set[str] = set()
    for coin in lock.COINS:
        for field in QUOTE_FIELDS:
            keys.add(f"lighter_{coin}_{field}")
            keys.add(f"binance_{coin}_{field}")
        for field in PRINT_FIELDS:
            keys.add(f"prints_{coin}_{field}")
    keys.add("gaps_json")
    return keys


def check_no_price(path: Path) -> None:
    """R9.3: data.GuardError unless the file's keys are exactly allowed_keys() and every array except "gaps_json"
    has dtype bool, int32 or int64 (a float array could hold a price or a size)."""
    p = Path(path)
    target = p if p.is_file() else (p.with_name(f"{p.name}.npz") if p.with_name(f"{p.name}.npz").is_file() else p)
    if not target.is_file():
        raise data.GuardError(f"file not found: {path}")

    expected_keys = allowed_keys()
    try:
        with np.load(target) as data_file:
            actual_keys = set(data_file.files)
            if actual_keys != expected_keys:
                raise data.GuardError(f"keys mismatch: expected {expected_keys}, got {actual_keys}")
            for key in actual_keys:
                if key == "gaps_json":
                    continue
                arr = data_file[key]
                if arr.dtype not in (np.bool_, np.int32, np.int64):
                    raise data.GuardError(f"array {key} has forbidden dtype {arr.dtype}")
    except data.GuardError:
        raise
    except Exception as exc:
        raise data.GuardError(f"failed to read pattern file {path}: {exc}") from exc


def load_day(path: Path) -> synth.PatternDay:
    """The inverse of save_day. It calls check_no_price(path) first."""
    check_no_price(path)
    p = Path(path)
    target = p if p.is_file() else (p.with_name(f"{p.name}.npz") if p.with_name(f"{p.name}.npz").is_file() else p)
    with np.load(target) as data_file:
        lighter: dict[str, synth.QuotePattern] = {}
        binance: dict[str, synth.QuotePattern] = {}
        prints: dict[str, synth.PrintPattern] = {}

        for coin in lock.COINS:
            lighter[coin] = synth.QuotePattern(
                claimed=data_file[f"lighter_{coin}_claimed"],
                present=data_file[f"lighter_{coin}_present"],
                dst=data_file[f"lighter_{coin}_dst"],
                dexch=data_file[f"lighter_{coin}_dexch"],
                drecv=data_file[f"lighter_{coin}_drecv"],
            )
            binance[coin] = synth.QuotePattern(
                claimed=data_file[f"binance_{coin}_claimed"],
                present=data_file[f"binance_{coin}_present"],
                dst=data_file[f"binance_{coin}_dst"],
                dexch=data_file[f"binance_{coin}_dexch"],
                drecv=data_file[f"binance_{coin}_drecv"],
            )
            prints[coin] = synth.PrintPattern(
                t_rel=data_file[f"prints_{coin}_t_rel"],
                recv_rel=data_file[f"prints_{coin}_recv_rel"],
                liq=data_file[f"prints_{coin}_liq"],
                has_tfee=data_file[f"prints_{coin}_has_tfee"],
            )

        gaps_raw = data_file["gaps_json"].item()
        gaps = json.loads(gaps_raw)

    return synth.PatternDay(
        lighter=lighter,
        binance=binance,
        prints=prints,
        gaps=gaps,
    )
