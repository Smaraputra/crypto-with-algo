"""E2Xr2: the second repair of the E2Xr export, 23 5m bars rebuilt from the archive trades (brief 08, draft 3).

    python -m horizon.v1.repair2 --e2xr DIR --aggtrades DIR --out DIR --log FILE --commit SHA

The T8 trades check of 2026-12-18 (rule 9605acec...) read NOT EXPLAINED: on three coin-days, BTCUSDT 2023-11-10 and
XRPUSDT 2020-01-16 and 2020-01-17, E2Xr's 5m bars disagree with Binance's own archive trades. The owner ruled "Repair
both from trades". This script reads E2Xr and the three daily aggTrades zips and writes a new export E2Xr2 in which
exactly the 5m bars over the floor of that rule change (the pinned 23: BTCUSDT 20, XRPUSDT 3), rebuilt from the
trades by `repair.build_bars`, and the 1h and 1d rows they feed (4 and 3, pinned) are rewritten as the T8 aggregate of
their 5m bars. Every other line of every file keeps its original bytes, the other files are copied byte for byte, and
manifest.json is E2Xr's with the sha256 values of the six rewritten files replaced, the new datasetHash, the `repair`
object unchanged and one added key, `repair2`. The scope is mechanical: the script computes the set of 5m bars over the
floor on the three coin-days itself and refuses unless it equals the pinned set, so a pin cannot widen the rule.

The script sits in horizon/v1/ on purpose: `lock.lock_digest` hashes horizon/v1/*.py, so this code is bound into the
lock digest that the owner signs. It imports only the standard library, numpy and horizon.v1 modules, and reuses the
functions of `horizon.v1.repair` that made E2Xr (it never edits that file: a test pins its sha256). Once the run has
made E2Xr2, no later brief edits this file.

Every number is a `decimal.Decimal` parsed from its text, and all Decimal arithmetic runs with prec 60 and the Inexact
trap set (`repair._exact`), so a rounding is a refusal. The scope test is written as a product, never as a quotient, so
it is exact: a bar is over the floor when exactly one side has volume, or both do and, for one of o, h, l, c,
`|trade - E2Xr| > 0.0005 x |E2Xr|`, or for v, `|trade - E2Xr| > 0.005 x |E2Xr|`.

Exit code: 0 done, 2 a refusal (a reason on stderr, nothing written, no log). Any failure after --out was created
removes the folder this run created and writes no log.
"""

from __future__ import annotations

import argparse
import datetime as dt
import decimal
import hashlib
import io
import json
import os
import platform
import sys
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np

from horizon.v1 import lock, repair, run, trust

__all__ = [
    "COIN_DAYS",
    "E2XR_DATASET_HASH",
    "E2XR_MANIFEST_SHA256",
    "EXIT_DONE",
    "EXIT_REFUSED",
    "FIRST_REPAIR",
    "FULL_VOLUME_DAYS",
    "PRICE_FLOOR",
    "REPAIR_SHA256",
    "RULE_SHA256",
    "SCRIPT_NAME",
    "VOLUME_FLOOR",
    "CoinDay",
    "RepairRefusal",
    "build_parser",
    "main",
    "repair2",
    "scope_bar",
]

EXIT_DONE = repair.EXIT_DONE
EXIT_REFUSED = repair.EXIT_REFUSED
RepairRefusal = repair.RepairRefusal

# E2Xr's datasetHash (the export of trust run 2, brief 08 draft 3, section Pins).
E2XR_DATASET_HASH = "bab0b5761958716518609717920c232f20d1d86cbe4f65258af2bfce6cca901a"
# The sha256 of E2Xr's manifest.json file (brief 08 draft 3, section Pins).
E2XR_MANIFEST_SHA256 = "7bebc6d15ddebcd8b1122c8593bd0527ed14494c944b3dec78cbe4f76d135f62"
# E2Xr's manifest must hold a `repair` object with these two values, its `commit` is recorded and not judged
# (brief 08 draft 3, section Pins: repair.E2X_DATASET_HASH and repair.SCRIPT_NAME).
FIRST_REPAIR: dict[str, str] = {"of": repair.E2X_DATASET_HASH, "script": repair.SCRIPT_NAME}
# The floors of rule 9605acec (the T8 trades check plan, brief 08 draft 3): price 0.0005 for o, h, l, c, volume 0.005.
PRICE_FLOOR = Decimal("0.0005")
VOLUME_FLOOR = Decimal("0.005")
# The sha256 of the T8 trades check rule, fixed before any trades file was opened (brief 08 draft 3, section Why).
RULE_SHA256 = "9605acec16df28e475f096dd151430d30ffc2cf8a39be33cc5b34de43b67d6f9"
# The name this script is recorded under in E2Xr2's manifest (the `repair2` object) and in the log.
SCRIPT_NAME = "horizon/v1/repair2.py"
# The sha256 of repair.py at 55bf4f0a (brief 08 draft 3, section Files and placement): held by a test and not read at
# run time, so an accidental edit of the code that made E2Xr fails the tests.
REPAIR_SHA256 = "593099af9ea149ab0d8d52b8ee687d02d8e104556689bdecfbc39a4d1cb29027"

MS_5M = trust.MS_5M
MS_1H = trust.MS_1H
MS_1D = trust.MS_1D
_KEYS = ("o", "h", "l", "c", "v")
_PRICE_KEYS = ("o", "h", "l", "c")
_KINDS = ("5m", "1h", "1d")


@dataclass(frozen=True)
class CoinDay:
    """One coin-day: the day's trades zip and the rows of that day that the repair changes (open times in ms)."""

    coin: str
    day_ms: int
    zip_name: str
    zip_sha256: str
    header: bool  # whether the zip's CSV has the header line of repair.AGG_HEADER
    five_ms: tuple[int, ...]
    hours_ms: tuple[int, ...]
    days_ms: tuple[int, ...]


# The three coin-days (brief 08 draft 3, sections "The rows that change" and Pins). The two XRP days are adjacent and
# share XRP's 5m, 1h and 1d files. The XRP files of 2020 have no header line, the BTC file has one.
COIN_DAYS: tuple[CoinDay, ...] = (
    CoinDay(
        "BTCUSDT",
        1_699_574_400_000,
        "BTCUSDT-aggTrades-2023-11-10.zip",
        "eac0d7949e670fd1a2a3630cb896a4ecf658d23e1fa8660391918ca34df1a54f",
        True,
        tuple(1_699_628_700_000 + 300_000 * k for k in range(20)),
        (1_699_628_400_000, 1_699_632_000_000),
        (1_699_574_400_000,),
    ),
    CoinDay(
        "XRPUSDT",
        1_579_132_800_000,
        "XRPUSDT-aggTrades-2020-01-16.zip",
        "f6e8cc252522d4f7bd4d9b112ba9fa2f54a93ab340cad17fa1d92c4cb775a0bb",
        False,
        (1_579_218_300_000,),
        (1_579_215_600_000,),
        (1_579_132_800_000,),
    ),
    CoinDay(
        "XRPUSDT",
        1_579_219_200_000,
        "XRPUSDT-aggTrades-2020-01-17.zip",
        "1f33c2d7f64615fbefce90b5cc5be9aee076eedc53417eb8ff7e2d27710c14ed",
        False,
        (1_579_220_100_000, 1_579_220_700_000),
        (1_579_219_200_000,),
        (1_579_219_200_000,),
    ),
)
# The coin-days whose 288 5m rows must all have volume above zero after the repair (brief 08 draft 3, checks after
# writing): BTCUSDT 2023-11-10.
FULL_VOLUME_DAYS: tuple[tuple[str, int], ...] = (("BTCUSDT", 1_699_574_400_000),)


@dataclass(frozen=True)
class _Pins:
    coins: tuple[str, ...]
    e2xr_dataset_hash: str
    e2xr_manifest_sha256: str
    first_repair: Mapping[str, str]
    coin_days: tuple[CoinDay, ...]
    full_volume_days: tuple[tuple[str, int], ...]
    price_floor: Decimal
    volume_floor: Decimal


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _date(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.UTC).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# The scope rule
# ---------------------------------------------------------------------------


def _bar_values(bar: repair.Bar) -> dict[str, Decimal | int]:
    return {"o": bar.o, "h": bar.h, "l": bar.l, "c": bar.c, "v": bar.v, "qv": bar.qv, "n": bar.n, "tbv": bar.tbv}


def scope_bar(
    trade: Mapping[str, Decimal | int] | None,
    e2xr: Mapping[str, Decimal | int] | None,
    price_floor: Decimal = PRICE_FLOOR,
    volume_floor: Decimal = VOLUME_FLOOR,
) -> dict[str, Any]:
    """The scope test of one 5m bar: `trade` is the bar built from the trades, `e2xr` E2Xr's row (None when absent).

    A missing side counts as volume zero. The bar is over the floor of rule 9605acec when exactly one side has volume
    above zero (`one_side` is "trades" or "e2xr"), or both do and, for at least one of o, h, l, c,
    `|trade - E2Xr| > price_floor x |E2Xr|`, or for v, `|trade - E2Xr| > volume_floor x |E2Xr|`. A bar where both
    sides have volume zero is not over. The test is a product, never a quotient, so it is exact in Decimal (a ratio
    such as 0.0006 / 0.2286 does not terminate and would raise Inexact). `measures` (two-sided bars only) holds, per
    field, the two sides of the product test as Decimal text (`abs_diff` and `bound`), whether that field is over,
    and the float relative difference `|trade - E2Xr| / |E2Xr|` (`repair._relative`).
    """
    trade_volume = trade["v"] if trade is not None else 0
    e2xr_volume = e2xr["v"] if e2xr is not None else 0
    has_trades = trade_volume > 0
    has_e2xr = e2xr_volume > 0
    result: dict[str, Any] = {
        "has_trades": has_trades,
        "has_e2xr": has_e2xr,
        "one_side": None,
        "over": False,
        "measures": {},
    }
    if has_trades != has_e2xr:
        result["one_side"] = "trades" if has_trades else "e2xr"
        result["over"] = True
        return result
    if not has_trades or trade is None or e2xr is None:
        return result
    with repair._exact():
        for key in _KEYS:
            floor = volume_floor if key == "v" else price_floor
            difference = abs(trade[key] - e2xr[key])
            bound = floor * abs(e2xr[key])
            over = difference > bound
            result["measures"][key] = {
                "abs_diff": format(difference, "f"),
                "bound": format(bound, "f"),
                "over": bool(over),
                "relative": repair._relative(trade[key], e2xr[key]),
            }
            result["over"] = result["over"] or bool(over)
    return result


def _measure_text(info: Mapping[str, Any]) -> str:
    """One line for a refusal: both readings of every measure (the exact product test as text, and the float)."""
    if info["one_side"] is not None:
        return f"volume on one side only, {info['one_side']} has volume"
    if not info["measures"]:
        return "no volume on either side"
    parts = []
    for key in _KEYS:
        measure = info["measures"][key]
        parts.append(
            f"{key}: |trade - E2Xr| {measure['abs_diff']} against floor x |E2Xr| {measure['bound']}, "
            f"float relative {measure['relative']:.6g}, {'over' if measure['over'] else 'within'}"
        )
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _check_paths(e2xr: Path, aggtrades: Path, out: Path, log: Path) -> None:
    """Check 1: --out and --log are new, in an existing folder, and outside the inputs; --log is outside --out."""
    for label, path in (("--out", out), ("--log", log)):
        if os.path.lexists(path):
            raise RepairRefusal(f"{label} exists: {path}")
        if not path.parent.is_dir():
            raise RepairRefusal(f"the folder of {label} does not exist: {path.parent}")
    resolved_out, resolved_log = out.resolve(), log.resolve()
    for label, path in (("--out", resolved_out), ("--log", resolved_log)):
        for input_label, folder in (("--e2xr", e2xr), ("--aggtrades", aggtrades)):
            if repair._inside(path, folder.resolve()):
                raise RepairRefusal(f"{label} is inside {input_label}")
    if repair._inside(resolved_log, resolved_out):
        raise RepairRefusal("--log is inside --out")


def _check_pins(pins: _Pins) -> None:
    """The pins themselves: each coin-day names a coin of the run, rows of its own day on their grid, once."""
    seen: set[tuple[str, int]] = set()
    for coin_day in pins.coin_days:
        key = (coin_day.coin, coin_day.day_ms)
        if coin_day.coin not in pins.coins:
            raise RepairRefusal(f"the pinned coin-day {coin_day.zip_name} is of a coin that is not in the run")
        if key in seen:
            raise RepairRefusal(f"the coin-day {coin_day.zip_name} is pinned twice")
        seen.add(key)
        for times, step in ((coin_day.five_ms, MS_5M), (coin_day.hours_ms, MS_1H), (coin_day.days_ms, MS_1D)):
            if not times or len(set(times)) != len(times):
                raise RepairRefusal(f"the pinned times of {coin_day.zip_name} are empty or repeat a time")
            for t in times:
                if not coin_day.day_ms <= t < coin_day.day_ms + MS_1D or (t - coin_day.day_ms) % step != 0:
                    raise RepairRefusal(f"the pinned time {t} is not a bar of the day of {coin_day.zip_name}")
    for coin, day_ms in pins.full_volume_days:
        if coin not in pins.coins:
            raise RepairRefusal(f"the full-volume day of {coin} is of a coin that is not in the run")
        if day_ms % MS_1D != 0:
            raise RepairRefusal(f"the full-volume day {day_ms} of {coin} is not a UTC day")


def _load_e2xr(root: Path, pins: _Pins) -> tuple[trust.Export, bytes]:
    """Check 2: E2Xr against its two pins, its paths against the file set, the manifest writer against its bytes, the
    first repair object as pinned and no repair2 key."""
    export = trust.load_export(
        root,
        "E2Xr",
        dataset_hash=pins.e2xr_dataset_hash,
        manifest_sha256=pins.e2xr_manifest_sha256,
    )
    raw = (root / "manifest.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != export.manifest_sha256:
        raise RepairRefusal("E2Xr: manifest.json changed while it was read")
    manifest = json.loads(raw)
    listed = [entry["path"] for entry in manifest["files"]]
    if len(listed) != len(set(listed)) or set(listed) != set(repair._expected_files(pins.coins)):
        raise RepairRefusal("E2Xr: the manifest's paths are not the file set of the coins given")
    if repair.render_manifest(manifest).encode("utf-8") != raw:
        raise RepairRefusal("E2Xr: the manifest writer does not reproduce manifest.json byte for byte")
    first = manifest.get("repair")
    if not isinstance(first, dict) or any(first.get(key) != value for key, value in pins.first_repair.items()):
        raise RepairRefusal("E2Xr: manifest.json holds no repair object as pinned")
    if "repair2" in manifest:
        raise RepairRefusal("E2Xr: manifest.json already has a repair2 key")
    return export, raw


def _with_header(raw: bytes, name: str) -> bytes:
    """A zip whose one CSV has no header line, as a new zip (stored) whose CSV has repair.AGG_HEADER first.

    The zip must hold exactly one member that is a file. Its first line must not be the header and its first field
    must be all digits. The member's bytes are kept unchanged after the header line, so the bars of every file come
    from the one bar builder (`repair.build_bars`) that made E2Xr.
    """
    header = ",".join(repair.AGG_HEADER).encode("ascii")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) != 1 or members[0].is_dir():
                raise RepairRefusal(f"{name}: the zip does not hold exactly one file")
            payload = archive.read(members[0])
            member_name = members[0].filename
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise RepairRefusal(f"{name}: the zip is not readable") from exc
    first_line = payload.split(b"\n", 1)[0].rstrip(b"\r")
    if first_line == header:
        raise RepairRefusal(f"{name}: the CSV has a header line but is pinned as having none")
    first_field = first_line.split(b",", 1)[0]
    if not (first_field.isascii() and first_field.isdigit()):
        raise RepairRefusal(f"{name}: the first field of the first line is not an agg_trade_id")
    info = zipfile.ZipInfo(member_name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_STORED
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(info, header + b"\n" + payload)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# One coin
# ---------------------------------------------------------------------------


@dataclass
class _DayResult:
    new5: dict[int, bytes]
    new1h: dict[int, bytes]
    new1d: dict[int, bytes]
    rows: dict[str, list[dict[str, Any]]]  # the log entries of the changed rows, by file kind
    changed: dict[str, list[int]]  # the pinned times of each kind whose row bytes change
    log: dict[str, Any]


@dataclass
class _CoinResult:
    files: dict[str, bytes]  # the three kline files (rewritten or copied) and the copied funding file, by path
    new_sha: dict[str, str]  # the sha256 of the rewritten files only
    before_1h: dict[int, list[str]]  # T8 disagreements of the 1h file before the repair
    before_1d: dict[int, list[str]]
    pinned: dict[str, tuple[int, ...]]  # the pinned times per kind, sorted
    changed: dict[str, list[int]]  # the pinned times per kind whose row bytes change
    log: dict[str, Any]


def _t8_sets(export: trust.Export, coin: str) -> tuple[dict[int, list[str]], dict[int, list[str]]]:
    """The T8 disagreements of the coin's 1h and 1d files with their 5m bars."""
    five = trust.dedupe(trust.read_table(export, lock.perp_path(coin, "5m"), trust.KLINE_FIELDS))
    hours = trust.dedupe(trust.read_table(export, lock.perp_path(coin, "1h"), trust.KLINE_FIELDS))
    days = trust.dedupe(trust.read_table(export, lock.perp_path(coin, "1d"), trust.KLINE_FIELDS))
    return trust.aggregate_disagreements(five, hours, MS_1H), trust.aggregate_disagreements(five, days, MS_1D)


def _trade_aggregate(bars: Mapping[int, repair.Bar], start: int, count: int) -> dict[str, Decimal | int] | None:
    """The T8 aggregate of the trade bars over a span (the bars the trades have, no bar is invented), or None."""
    members = [_bar_values(bars[t]) for t in (start + k * MS_5M for k in range(count)) if t in bars]
    return repair._aggregate(members) if members else None


def _difference_to_aggregate(
    row: Mapping[str, Decimal | int], aggregate: Mapping[str, Decimal | int] | None
) -> dict[str, float] | None:
    """`|rebuilt - trade aggregate| / |trade aggregate|` per field, as floats (gate 199 note 13)."""
    if aggregate is None:
        return None
    return {key: repair._relative(row[key], aggregate[key]) for key in trust.KLINE_FIELDS}


def _scope(
    coin: str, coin_day: CoinDay, rows5: Mapping[int, repair._Row], agg: repair.AggBars, pins: _Pins
) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    """Check 5: the set of 5m bars over the floor of the coin-day (exact, in Decimal) equals the pinned set.

    A bar where E2Xr has volume and the trades have none cannot be rebuilt from trades and is a refusal. A bar where
    both sides have volume zero is skipped. Returns the bars of the set with their measures and the figures of the
    bars outside it.
    """
    over: dict[int, dict[str, Any]] = {}
    measured: dict[int, dict[str, Any]] = {}
    largest_rp = 0.0
    largest_rv = 0.0
    outside_with_volume = 0
    for k in range(MS_1D // MS_5M):
        t = coin_day.day_ms + k * MS_5M
        e2xr = rows5[t].values
        bar = agg.bars.get(t)
        trade = _bar_values(bar) if bar is not None else None
        info = scope_bar(trade, e2xr, pins.price_floor, pins.volume_floor)
        if info["one_side"] == "e2xr":
            raise RepairRefusal(
                f"{coin}: the 5m bar at t {t} has volume in E2Xr and none in the trades, so it cannot be rebuilt "
                "from trades"
            )
        measured[t] = info
        if info["over"]:
            over[t] = info
            if trade is not None:
                info["floats"] = {f"r{key}": repair._relative(trade[key], e2xr[key]) for key in _KEYS}
        elif info["has_trades"]:
            outside_with_volume += 1
            largest_rp = max(largest_rp, *(info["measures"][key]["relative"] for key in _PRICE_KEYS))
            largest_rv = max(largest_rv, info["measures"]["v"]["relative"])
    pinned = set(coin_day.five_ms)
    mismatched = sorted(pinned ^ set(over))
    if mismatched:
        t = mismatched[0]
        if t in pinned:
            reason = f"is in the pinned set but is not over the floor of rule {RULE_SHA256[:8]}"
        else:
            reason = f"is over the floor of rule {RULE_SHA256[:8]} but is not in the pinned set"
        raise RepairRefusal(f"{coin}: the 5m bar at t {t} {reason} ({_measure_text(measured[t])})")
    for t in sorted(over):
        if over[t]["one_side"] == "trades":
            e2xr = rows5[t].values
            if e2xr["v"] != 0 or not (e2xr["o"] == e2xr["h"] == e2xr["l"] == e2xr["c"]):
                raise RepairRefusal(f"{coin}: the 5m row at t {t} has volume zero but a moving price")
    figures = {
        "bars_outside_the_set_with_volume_on_both_sides": outside_with_volume,
        "largest_rp_outside_the_set": largest_rp,
        "largest_rv_outside_the_set": largest_rv,
    }
    return over, figures


def _scope_entry(t: int, info: Mapping[str, Any], price_floor: Decimal) -> dict[str, Any]:
    floats = info.get("floats", {})
    over_by_ro = floats.get("ro", 0.0) > float(price_floor)
    over_by_rc = floats.get("rc", 0.0) > float(price_floor)
    return {
        "t": t,
        "ro": floats.get("ro"),
        "rh": floats.get("rh"),
        "rl": floats.get("rl"),
        "rc": floats.get("rc"),
        "rv": floats.get("rv"),
        "one_side": info["one_side"],
        "over_by_ro": over_by_ro,
        "over_by_rc": over_by_rc,
        "exact_measures": info["measures"],
    }


def _process_day(
    coin: str,
    coin_day: CoinDay,
    raws: Mapping[str, bytes],
    aggtrades_dir: Path,
    before_1h: Mapping[int, list[str]],
    before_1d: Mapping[int, list[str]],
    pins: _Pins,
) -> _DayResult:
    """Checks 3 to 5 for one coin-day, then its new rows and its log entry. Nothing is written."""
    rel5 = lock.perp_path(coin, "5m")
    rel1h = lock.perp_path(coin, "1h")
    rel1d = lock.perp_path(coin, "1d")
    day_end = coin_day.day_ms + MS_1D
    date = _date(coin_day.day_ms)
    rows5 = repair._scan_day(raws[rel5], coin_day.day_ms, day_end, f"E2Xr {rel5}")
    rows1h = repair._scan_day(raws[rel1h], coin_day.day_ms, day_end, f"E2Xr {rel1h}")
    rows1d = repair._scan_day(raws[rel1d], coin_day.day_ms, day_end, f"E2Xr {rel1d}")
    for interval, rows, step in (("5m", rows5, MS_5M), ("1h", rows1h, MS_1H), ("1d", rows1d, MS_1D)):
        wanted = {coin_day.day_ms + k * step for k in range(MS_1D // step)}
        if set(rows) != wanted:
            raise RepairRefusal(f"{coin}: the {interval} file does not hold every bar of {date} exactly once")
    got_1h = sorted(t for t in before_1h if coin_day.day_ms <= t < day_end)
    got_1d = sorted(t for t in before_1d if coin_day.day_ms <= t < day_end)
    if got_1h != sorted(coin_day.hours_ms) or got_1d != sorted(coin_day.days_ms):
        raise RepairRefusal(
            f"{coin}: the 1h and 1d bars of {date} that disagree with their 5m bars (T8) are not the pinned ones"
        )

    zip_path = aggtrades_dir / coin_day.zip_name
    if not zip_path.is_file():
        raise RepairRefusal(f"{coin}: {coin_day.zip_name} is missing")
    zip_bytes = zip_path.read_bytes()
    if hashlib.sha256(zip_bytes).hexdigest() != coin_day.zip_sha256:
        raise RepairRefusal(f"{coin}: {coin_day.zip_name} does not have its pinned sha256")
    label = f"{coin} {coin_day.zip_name}"
    data = zip_bytes if coin_day.header else _with_header(zip_bytes, label)
    window = (min(coin_day.five_ms), max(coin_day.five_ms) + MS_5M)
    agg = repair.build_bars(data, name=label, day_ms=coin_day.day_ms, window=window)
    del zip_bytes, data
    over, figures = _scope(coin, coin_day, rows5, agg, pins)

    repaired: dict[int, Mapping[str, Decimal | int]] = {t: row.values for t, row in rows5.items()}
    new5: dict[int, bytes] = {}
    for t in sorted(coin_day.five_ms):
        text = repair._line_text(t, _bar_values(agg.bars[t]))
        new5[t] = text
        repaired[t] = repair._row_values(text, f"{coin} repaired row")  # the aggregates read each row as written
    new1h: dict[int, bytes] = {}
    new1d: dict[int, bytes] = {}
    rows: dict[str, list[dict[str, Any]]] = {"5m": [], "1h": [], "1d": []}
    changed: dict[str, list[int]] = {"5m": sorted(new5), "1h": [], "1d": []}
    for t in sorted(new5):
        rows["5m"].append({"t": t, "before": rows5[t].text, "after": new5[t].decode("ascii")})
    for interval, times, count, old_rows, new_rows in (
        ("1h", sorted(coin_day.hours_ms), MS_1H // MS_5M, rows1h, new1h),
        ("1d", sorted(coin_day.days_ms), MS_1D // MS_5M, rows1d, new1d),
    ):
        for t in times:
            text = repair._line_text(t, repair._aggregate(repair._members(repaired, t, count)))
            new_rows[t] = text
            values = repair._row_values(text, f"{coin} repaired {interval} row")
            after = text.decode("ascii")
            bytes_changed = after != old_rows[t].text
            if bytes_changed:
                changed[interval].append(t)
            rows[interval].append(
                {
                    "t": t,
                    "before": old_rows[t].text,
                    "after": after,
                    "row_bytes_changed": bytes_changed,
                    "relative_difference_to_trade_aggregate": _difference_to_aggregate(
                        values, _trade_aggregate(agg.bars, t, count)
                    ),
                }
            )
    log = {
        "day_ms": coin_day.day_ms,
        "date": date,
        "zip": coin_day.zip_name,
        "zip_sha256": coin_day.zip_sha256,
        "had_header": coin_day.header,
        "trades": agg.trades,
        "duplicate_rows_dropped": agg.duplicates,
        "trades_in_the_repair_window": agg.window_trades,
        "repair_window": [window[0], window[1]],
        "scope_bars": [_scope_entry(t, over[t], pins.price_floor) for t in sorted(over)],
        **figures,
    }
    return _DayResult(new5, new1h, new1d, rows, changed, log)


def _process_coin(
    coin: str,
    days: Sequence[CoinDay],
    root: Path,
    export: trust.Export,
    aggtrades_dir: Path,
    pins: _Pins,
) -> _CoinResult:
    """Checks 3 to 5 for one coin, then its four files and its log entry. Nothing is written."""
    rel5 = lock.perp_path(coin, "5m")
    rel1h = lock.perp_path(coin, "1h")
    rel1d = lock.perp_path(coin, "1d")
    relf = lock.funding_path(coin)
    raws = {
        relative: repair._read_verified(root, relative, export.entries[relative], "E2Xr")
        for relative in (rel5, rel1h, rel1d, relf)
    }
    before_1h, before_1d = _t8_sets(export, coin)
    new: dict[str, dict[int, bytes]] = {"5m": {}, "1h": {}, "1d": {}}
    rows: dict[str, list[dict[str, Any]]] = {"5m": [], "1h": [], "1d": []}
    changed: dict[str, list[int]] = {"5m": [], "1h": [], "1d": []}
    day_logs: list[dict[str, Any]] = []
    for coin_day in days:
        result = _process_day(coin, coin_day, raws, aggtrades_dir, before_1h, before_1d, pins)
        for kind, replacements in (("5m", result.new5), ("1h", result.new1h), ("1d", result.new1d)):
            if set(replacements) & set(new[kind]):
                raise RepairRefusal(f"{coin}: a {kind} row is pinned twice")
            new[kind].update(replacements)
            rows[kind].extend(result.rows[kind])
            changed[kind].extend(result.changed[kind])
        day_logs.append(result.log)

    files: dict[str, bytes] = {}
    new_sha: dict[str, str] = {}
    for kind, relative in (("5m", rel5), ("1h", rel1h), ("1d", rel1d)):
        replacements = new[kind]
        if not replacements:
            files[relative] = raws[relative]
            continue
        payload, count, first, last = repair._rewrite(raws[relative], replacements, relative)
        entry = export.entries[relative]
        if (count, first, last) != (entry["rowCount"], entry.get("startMs"), entry.get("endMs")):
            raise RepairRefusal(f"{coin}: {relative} changes its rowCount, startMs or endMs")
        files[relative] = payload
        new_sha[relative] = hashlib.sha256(payload).hexdigest()
    files[relf] = raws[relf]
    log = {
        "days": day_logs,
        "changed_rows": {kind: sorted(rows[kind], key=lambda row: row["t"]) for kind in _KINDS},
    }
    return _CoinResult(
        files,
        new_sha,
        before_1h,
        before_1d,
        {kind: tuple(sorted(new[kind])) for kind in _KINDS},
        {kind: sorted(changed[kind]) for kind in _KINDS},
        log,
    )


# ---------------------------------------------------------------------------
# Writing and the checks after it
# ---------------------------------------------------------------------------


def _new_manifest(
    raw: bytes, results: Mapping[str, _CoinResult], commit: str, pins: _Pins
) -> tuple[str, dict[str, Any]]:
    """E2Xr's manifest with the changed sha256 values, the new datasetHash and the `repair2` key, and its text."""
    manifest = json.loads(raw)
    if "repair2" in manifest:
        raise RepairRefusal("E2Xr's manifest already has a repair2 key")
    new_sha = {relative: sha for result in results.values() for relative, sha in result.new_sha.items()}
    replaced = 0
    for entry in manifest["files"]:
        if entry["path"] in new_sha:
            entry["sha256"] = new_sha[entry["path"]]
            replaced += 1
    if replaced != len(new_sha):
        raise RepairRefusal("a rewritten file is not in the manifest")
    manifest["datasetHash"] = run.dataset_hash([entry["sha256"] for entry in manifest["files"]])
    manifest["repair2"] = {"of": pins.e2xr_dataset_hash, "script": SCRIPT_NAME, "commit": commit}
    return repair.render_manifest(manifest), manifest


def _write_output(out: Path, results: Mapping[str, _CoinResult], manifest_text: str) -> None:
    for result in results.values():
        for relative, payload in result.files.items():
            path = out / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
    (out / "manifest.json").write_bytes(manifest_text.encode("utf-8"))


def _post_write_checks(
    out: Path,
    root: Path,
    export: trust.Export,
    pins: _Pins,
    results: Mapping[str, _CoinResult],
    manifest_text: str,
    dataset_hash: str,
) -> None:
    """The checks after writing: the output loads and reads, T8 shows no new disagreement and none on a pinned row,
    each rewritten file differs from E2Xr in exactly its changed lines, every other file is byte-identical, and the
    full-volume days have volume in every 5m bar."""
    exported = trust.load_export(out, "E2Xr2", dataset_hash=dataset_hash)
    if (out / "manifest.json").read_bytes() != manifest_text.encode("utf-8"):
        raise RepairRefusal("E2Xr2: manifest.json is not the text that was rendered")
    for relative in sorted(exported.entries):
        trust.read_table(exported, relative, ())
    for coin in pins.coins:
        result = results[coin]
        after_1h, after_1d = _t8_sets(exported, coin)
        expected_1h = {t: fields for t, fields in result.before_1h.items() if t not in result.pinned["1h"]}
        expected_1d = {t: fields for t, fields in result.before_1d.items() if t not in result.pinned["1d"]}
        if after_1h != expected_1h or after_1d != expected_1d:
            raise RepairRefusal(
                f"{coin}: the T8 disagreements after the repair are not the ones before it less the pinned rows"
            )
        for kind in _KINDS:
            relative = lock.perp_path(coin, kind)
            original = repair._read_verified(root, relative, export.entries[relative], "E2Xr")
            written = (out / relative).read_bytes()
            if not result.pinned[kind]:
                if written != original:
                    raise RepairRefusal(f"{coin}: {relative} is not byte-identical to E2Xr's")
                continue
            differing = repair._differing_times(original, written)
            if sorted(differing) != result.changed[kind]:
                raise RepairRefusal(f"{coin}: {relative} does not differ from E2Xr in exactly its changed lines")
        relf = lock.funding_path(coin)
        if (out / relf).read_bytes() != repair._read_verified(root, relf, export.entries[relf], "E2Xr"):
            raise RepairRefusal(f"{coin}: {relf} is not byte-identical to E2Xr's")
    for coin, day_ms in pins.full_volume_days:
        table = trust.dedupe(trust.read_table(exported, lock.perp_path(coin, "5m"), ("v",)))
        volumes = table.cols["v"][(table.t >= day_ms) & (table.t < day_ms + MS_1D)]
        if len(volumes) != MS_1D // MS_5M or not bool(np.all(volumes > 0)):
            raise RepairRefusal(f"{coin}: not every 5m bar of {_date(day_ms)} has volume above zero after the repair")


def _expected_rows(
    results: Mapping[str, _CoinResult], pins: _Pins
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """The rows that T6 (against H, against D) and T6b (against research-p3c) will see differ.

    H holds 5m rows before 2022-01-01, D holds 5m, 1h and 1d rows from 2022-01-01, research-p3c holds 1h and 1d rows.
    A 1h or 1d row whose bytes did not change does not differ and is not listed.
    """
    against_h: list[dict[str, Any]] = []
    against_d: list[dict[str, Any]] = []
    against_p3c: list[dict[str, Any]] = []
    for coin in pins.coins:
        for kind in _KINDS:
            relative = lock.perp_path(coin, kind)
            for t in results[coin].changed[kind]:
                row = {"coin": coin, "file": relative, "t": t}
                if kind == "5m" and t < trust.H_END_MS:
                    against_h.append(row)
                elif t >= trust.H_END_MS:
                    against_d.append(row)
                if kind != "5m":
                    against_p3c.append(row)
    return against_h, against_d, against_p3c


def _build_log(
    *,
    commit: str,
    git: Mapping[str, Any],
    started: str,
    pins: _Pins,
    export: trust.Export,
    results: Mapping[str, _CoinResult],
    manifest: Mapping[str, Any],
    manifest_text: str,
) -> dict[str, Any]:
    against_h, against_d, against_p3c = _expected_rows(results, pins)
    files: dict[str, Any] = {}
    for coin in pins.coins:
        result = results[coin]
        for kind, relative in (*((k, lock.perp_path(coin, k)) for k in _KINDS), ("funding", lock.funding_path(coin))):
            before = export.entries[relative]["sha256"]
            after = result.new_sha.get(relative, before)
            files[relative] = {
                "rewritten": relative in result.new_sha,
                "row_bytes_changed": bool(result.changed.get(kind)),
                "sha256_changed": after != before,
                "sha256_before": before,
                "sha256_after": after,
            }
    rows_changed = sum(len(result.changed[kind]) for result in results.values() for kind in _KINDS)
    return {
        "script": SCRIPT_NAME,
        "banner": run.make_banner("repair2", git),
        "package_sha256": lock.package_sha256(),
        "python": platform.python_version(),
        "zlib": zlib.ZLIB_RUNTIME_VERSION,
        "commit": commit,
        "git_how": git["how"],
        "tree_clean": git["clean"],
        "started_utc": started,
        "ended_utc": _now(),
        "inputs": {
            "e2xr_dataset_hash": pins.e2xr_dataset_hash,
            "e2xr_manifest_sha256": pins.e2xr_manifest_sha256,
            "first_repair": dict(pins.first_repair),
            "rule_sha256": RULE_SHA256,
            "aggtrades": [
                {
                    "coin": coin_day.coin,
                    "day_ms": coin_day.day_ms,
                    "zip": coin_day.zip_name,
                    "sha256": coin_day.zip_sha256,
                    "had_header": coin_day.header,
                }
                for coin_day in pins.coin_days
            ],
        },
        "bounds": {
            "price_floor": str(pins.price_floor),
            "volume_floor": str(pins.volume_floor),
            "test": (
                "a 5m bar is over the floor when exactly one side has volume, or both do and for one of o, h, l, c "
                "|trade - E2Xr| > price_floor x |E2Xr|, or for v |trade - E2Xr| > volume_floor x |E2Xr| (exact, in "
                "Decimal, no quotient)"
            ),
            "relative_difference": "|trade - E2Xr| / |E2Xr|, floats, E2Xr as the denominator",
            "relative_difference_to_trade_aggregate": "|rebuilt row - trade aggregate| / |trade aggregate|, floats",
        },
        "pinned_rows_total": sum(
            len(coin_day.five_ms) + len(coin_day.hours_ms) + len(coin_day.days_ms) for coin_day in pins.coin_days
        ),
        "rows_changed_total": rows_changed,
        "coins": {coin: results[coin].log for coin in pins.coins},
        "files": files,
        "expected_t6_differing_rows": {"H": against_h, "D": against_d},
        "expected_t6b_differing_rows": against_p3c,
        "output": {
            "manifest_sha256": hashlib.sha256(manifest_text.encode("utf-8")).hexdigest(),
            "dataset_hash": manifest["datasetHash"],
            "file_sha256": {entry["path"]: entry["sha256"] for entry in manifest["files"]},
        },
    }


def _repair2(
    e2xr: Path,
    aggtrades: Path,
    out: Path,
    log: Path,
    commit: str,
    pins: _Pins,
    started: str,
) -> dict[str, Any]:
    _check_paths(e2xr, aggtrades, out, log)
    _check_pins(pins)
    git = repair._check_commit(commit)
    export, manifest_raw = _load_e2xr(e2xr, pins)
    results = {
        coin: _process_coin(
            coin, [coin_day for coin_day in pins.coin_days if coin_day.coin == coin], e2xr, export, aggtrades, pins
        )
        for coin in pins.coins
    }
    manifest_text, manifest = _new_manifest(manifest_raw, results, commit, pins)
    created = False
    log_written = False
    try:
        out.mkdir()
        created = True
        _write_output(out, results, manifest_text)
        _post_write_checks(out, e2xr, export, pins, results, manifest_text, manifest["datasetHash"])
        repair._make_read_only(out)
        record = _build_log(
            commit=commit,
            git=git,
            started=started,
            pins=pins,
            export=export,
            results=results,
            manifest=manifest,
            manifest_text=manifest_text,
        )
        run.write_json_exclusive(log, record)
        log_written = True
        os.chmod(log, 0o444)
    except BaseException:
        if log_written:
            log.unlink(missing_ok=True)
        if created:
            repair._remove_tree(out)
        raise
    return record


def repair2(
    e2xr: Path,
    aggtrades: Path,
    out: Path,
    log: Path,
    commit: str,
    *,
    coins: Sequence[str] = lock.SIGNAL_COINS,
    e2xr_dataset_hash: str = E2XR_DATASET_HASH,
    e2xr_manifest_sha256: str = E2XR_MANIFEST_SHA256,
    first_repair: Mapping[str, str] = FIRST_REPAIR,
    coin_days: Sequence[CoinDay] = COIN_DAYS,
    full_volume_days: Sequence[tuple[str, int]] = FULL_VOLUME_DAYS,
    price_floor: Decimal = PRICE_FLOOR,
    volume_floor: Decimal = VOLUME_FLOOR,
) -> dict[str, Any]:
    """Write E2Xr2 into `out` and the repair 2 log into `log`, and return the log. Every pin is a keyword (tests pass
    their own, the coin-days included). A refusal raises RepairRefusal with nothing written: no output folder, no
    log."""
    pins = _Pins(
        tuple(coins),
        e2xr_dataset_hash,
        e2xr_manifest_sha256,
        dict(first_repair),
        tuple(coin_days),
        tuple(full_volume_days),
        price_floor,
        volume_floor,
    )
    started = _now()
    try:
        with repair._exact():
            return _repair2(Path(e2xr), Path(aggtrades), Path(out), Path(log), commit, pins, started)
    except (trust.TrustRefusal, run.Refusal) as exc:
        raise RepairRefusal(str(exc)) from exc
    except decimal.Inexact as exc:
        raise RepairRefusal("a Decimal operation would have rounded") from exc


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m horizon.v1.repair2", description="Repair E2Xr into E2Xr2 (brief 08)."
    )
    parser.add_argument("--e2xr", type=Path, required=True, help="the E2Xr export folder")
    parser.add_argument("--aggtrades", type=Path, required=True, help="the folder of the three aggTrades zips")
    parser.add_argument("--out", type=Path, required=True, help="the E2Xr2 folder, new")
    parser.add_argument("--log", type=Path, required=True, help="the repair 2 log, new, outside --out")
    parser.add_argument("--commit", required=True, help="the commit of run.git_state()")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_REFUSED
    try:
        record = repair2(args.e2xr, args.aggtrades, args.out, args.log, args.commit)
    except RepairRefusal as exc:
        sys.stderr.write(f"refused: {exc}\n")
        return EXIT_REFUSED
    except Exception as exc:
        # Only the class: a message can carry a number.
        sys.stderr.write(f"error: {type(exc).__name__}\n")
        return EXIT_REFUSED
    print("horizon-v1, repair2")
    print(f"git commit {record['commit']} ({record['git_how']})")
    print(f"E2Xr2 datasetHash {record['output']['dataset_hash']}")
    print(f"E2Xr2 manifest sha256 {record['output']['manifest_sha256']}")
    print(f"pinned rows {record['pinned_rows_total']}, rows changed {record['rows_changed_total']}")
    return EXIT_DONE


if __name__ == "__main__":
    raise SystemExit(main())
