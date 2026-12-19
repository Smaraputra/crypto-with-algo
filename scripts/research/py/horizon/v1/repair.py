"""E2Xr: the repair of the E2X export for the archive hole of 2024-10-28 (brief 06, draft 3).

    python -m horizon.v1.repair --e2x DIR --aggtrades DIR --rest FILE --out DIR --log FILE --commit SHA

Binance's archive lacks the trades from about 19:59:11 to 21:13 UTC on 2024-10-28 on every coin, and E2X's 5m rows
equal the archive. The daily aggTrades files of the archive hold those trades. This script reads E2X and the ten
aggTrades zips and writes a new export E2Xr in which exactly 20 rows per coin change (200 in all): the 16 5m bars from
19:55 to 21:10 are rebuilt from the coin's aggTrades, and the three 1h bars (19:00, 20:00, 21:00) and the 1d bar of the
day are the T8 aggregate of the repaired 5m bars. Every other line of every file keeps its original bytes, the ten
funding files are copied byte for byte, and manifest.json is E2X's with the 30 changed sha256 values, the new
datasetHash and one added key, `repair`. The Binance REST klines of the same hours are read only as a comparison
and for one pre-repair assertion, never as a repaired value.

The script sits in horizon/v1/ on purpose: `lock.lock_digest` hashes horizon/v1/*.py, so this code is bound into the
lock digest that the owner signs. It imports only the standard library, numpy and horizon.v1 modules.

Every number is a `decimal.Decimal` parsed from its text, and all Decimal arithmetic runs with prec 60 and the Inexact
trap set, so a rounding is a refusal. `js_number` writes a number as the exporter did (JavaScript JSON.stringify of a
double).

Exit code: 0 done, 2 a refusal (a reason on stderr, nothing written, no log). Any failure after --out was created
removes the folder this run created and writes no log.
"""

from __future__ import annotations

import argparse
import array
import csv
import datetime as dt
import decimal
import gzip
import hashlib
import io
import itertools
import json
import math
import os
import shutil
import stat
import sys
import zipfile
import zlib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np

from horizon.v1 import lock, run, trust

__all__ = [
    "AGGTRADES_SHA256",
    "AGG_HEADER",
    "AggBars",
    "Bar",
    "CALIBRATION_BARS",
    "DAY_MS",
    "E2X_DATASET_HASH",
    "E2X_MANIFEST_SHA256",
    "EXIT_DONE",
    "EXIT_REFUSED",
    "FLAT_5M_MS",
    "GAP_5M_MS",
    "HOURS_MS",
    "PARTIAL_5M_MS",
    "REST_SHA256",
    "RepairRefusal",
    "build_bars",
    "build_parser",
    "js_number",
    "main",
    "render_manifest",
    "repair",
]

EXIT_DONE = 0
EXIT_REFUSED = 2

# E2X's datasetHash (export E2X ended 2026-12-18 10:13Z, brief 06 draft 3, section Pins).
E2X_DATASET_HASH = "281ddad23113b5b196443e2479be8042adf113b696b5ecc221b013223f68975e"
# The sha256 of E2X's manifest.json file (brief 06 draft 3, section Pins).
E2X_MANIFEST_SHA256 = "156ec294d016ead41a79e1f07f5b638f4a4281b54579fa570ebc9424f1d7c6d8"
# The sha256 of each `<COIN>-aggTrades-2024-10-28.zip` of data.binance.vision (brief 06 draft 3, section Pins).
AGGTRADES_SHA256: dict[str, str] = {
    "BTCUSDT": "2911e8337d4203f706ae5fddb8ed9064c129cc7c6c11360cde22a6e6b23b6f6a",
    "ETHUSDT": "9f95f244817952a0f97358f6d62876ad07567a37e73f78d8e8c4341aec8485ce",
    "BNBUSDT": "a90345e81844b6dc8618755607a74d69fa37c12a54cbe846f3cedc04b1eb3924",
    "SOLUSDT": "5a0d9626ae2d6ecf4cd0caf941a43af2aefd00872b9765f15e15d361200d12b0",
    "XRPUSDT": "5c1f9e0642455d276b9dd5df8ce510e14e0de6dc23ab728cbf63415b03e52fd9",
    "ADAUSDT": "f9c4c2bab80689d368c86ca8efb1d8164d8a49d3bfa464f942d0a02e692fdf3e",
    "DOGEUSDT": "fa7952a81a5dae2a36a8f6909a063b96481f47eb9ae7505b67a1a274d0dd96af",
    "AVAXUSDT": "e5dd028e8bf52404ffbb154fa9b06140be14c56d56c7d3958d913307164f9aeb",
    "DOTUSDT": "702a6107b1a1760c2999e014f78ad722fad7bd0b501f9ec9217573ac194f5289",
    "LINKUSDT": "77e2cff8064e931d1f26e87cd99b4ad00fe4e82c1fab53c474e43f92727233a4",
}
# The sha256 of the REST read of 2026-12-18 13:10Z: one line `<COIN> <5m|1h> <JSON array of Binance kline arrays>`.
REST_SHA256 = "d58b0aa4f2bf0e330aea5b2b56962d01dafd4bcb81ed1b23c12d139b01655e25"

# The 16 5m bars rebuilt from aggTrades, 19:55 to 21:10 UTC of 2024-10-28 (the hole from 19:59:11 to about 21:13).
GAP_5M_MS: tuple[int, ...] = tuple(1_730_145_300_000 + 300_000 * k for k in range(16))
# The two gap bars that hold part of their trades in the archive: 19:55 (before 19:59:11) and 21:10 (after 21:13).
PARTIAL_5M_MS: tuple[int, ...] = (1_730_145_300_000, 1_730_149_800_000)
# The 14 flat bars of volume 0, 20:00 to 21:05 (in E2X from the archive).
FLAT_5M_MS: tuple[int, ...] = tuple(1_730_145_600_000 + 300_000 * k for k in range(14))
# The three 1h bars that contain the gap: 19:00, 20:00, 21:00.
HOURS_MS: tuple[int, ...] = (1_730_142_000_000, 1_730_145_600_000, 1_730_149_200_000)
# 2024-10-28 00:00 UTC, the day of the hole and of its 1d bar.
DAY_MS = 1_730_073_600_000
# 288 bars of the day, less the 16 gap bars, less the 2 bars of the real pause 16:20:43 to 16:35:13 (volume 0).
CALIBRATION_BARS = 270

AGGTRADES_NAME = "{coin}-aggTrades-2024-10-28.zip"
AGG_HEADER = (
    "agg_trade_id",
    "price",
    "quantity",
    "first_trade_id",
    "last_trade_id",
    "transact_time",
    "is_buyer_maker",
)
# The blind lines of the cross-check plan (hashed 8119d504 before any aggTrades file was opened): the relative volume
# difference and the largest relative price difference of a calibration bar, at the 99th percentile and for every bar.
VOLUME_BOUND = 0.05
PRICE_BOUND = 0.005
PERCENTILE = 99
PRECISION = 60  # the Decimal context's digits: a sum of these inputs is exact, anything else is a refusal
SCRIPT_NAME = "horizon/v1/repair.py"
CHANGED_ROWS_PER_COIN = 20

MS_5M = trust.MS_5M
MS_1H = trust.MS_1H
MS_1D = trust.MS_1D
# Binance kline array positions of the eight fields (open, high, low, close, volume, quote volume, count, taker buy).
_REST_INDEX = {"o": 1, "h": 2, "l": 3, "c": 4, "v": 5, "qv": 7, "n": 8, "tbv": 9}
_REST_INTERVALS = ("5m", "1h")


class RepairRefusal(Exception):
    """A precondition or a check fails: exit 2 with this one-line reason on stderr, nothing written, no log."""


@contextmanager
def _exact() -> Iterator[None]:
    """prec 60 and the Inexact trap: a Decimal operation that would round raises decimal.Inexact."""
    with decimal.localcontext() as context:
        context.prec = PRECISION
        context.traps[decimal.Inexact] = True
        yield


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


# ---------------------------------------------------------------------------
# Numbers and lines, as the exporter wrote them
# ---------------------------------------------------------------------------


def js_number(value: Decimal | int | float) -> str:
    """A number as JavaScript's JSON.stringify writes a double.

    x = float(value). Zero is "0". Otherwise the shortest round-trip digits of x (Python's repr) are put in the form of
    ECMAScript Number::toString with k digits and the decimal point at n: digits followed by zeros when k <= n <= 21
    (so 2**60 is 1152921504606847000), fixed notation when 0 < n <= 21 or -6 < n <= 0 (0.00001, 0.000055), else the
    exponent form (1e+21, 1e-7, 1.5e-7).
    """
    x = float(value)
    if not math.isfinite(x):
        raise ValueError("a non-finite number has no JSON form")
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    _, digit_tuple, exponent = Decimal(repr(abs(x))).as_tuple()
    digits = "".join(str(digit) for digit in digit_tuple)
    stripped = digits.rstrip("0")
    exp = int(exponent) + len(digits) - len(stripped)
    k = len(stripped)
    n = k + exp
    if k <= n <= 21:
        body = stripped + "0" * (n - k)
    elif 0 < n <= 21:
        body = stripped[:n] + "." + stripped[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + stripped
    else:
        mantissa = stripped[0] + ("." + stripped[1:] if k > 1 else "")
        power = n - 1
        body = f"{mantissa}e{'+' if power >= 0 else '-'}{abs(power)}"
    return sign + body


def _line_text(t: int, values: Mapping[str, Decimal | int]) -> bytes:
    """One kline line without its newline: {"t":T,"o":O,"h":H,"l":L,"c":C,"v":V,"qv":QV,"n":N,"tbv":TBV}."""
    count = values["n"]
    if not _is_int(count):
        raise RepairRefusal(f"the count of the row at t {t} is not an integer")
    parts = [f'"t":{t}']
    for key in ("o", "h", "l", "c", "v", "qv"):
        parts.append(f'"{key}":{js_number(values[key])}')
    parts.append(f'"n":{int(count)}')
    parts.append(f'"tbv":{js_number(values["tbv"])}')
    return ("{" + ",".join(parts) + "}").encode("ascii")


def render_manifest(manifest: Mapping[str, Any]) -> str:
    """The exporter's manifest text: JSON.stringify(manifest, null, 2) plus a newline."""
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {token}")


def _lines(raw: bytes) -> Iterator[bytes]:
    """The lines of a gzip file, each with its newline."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as handle:
            yield from handle
    except (OSError, EOFError, zlib.error) as exc:
        raise RepairRefusal("a data file is not readable gzip") from exc


def _line_t(line: bytes) -> int:
    try:
        obj = json.loads(line, parse_constant=_reject_constant)
    except ValueError as exc:
        raise RepairRefusal("a line of a data file is not valid JSON") from exc
    t = obj.get("t") if isinstance(obj, dict) else None
    if not _is_int(t):
        raise RepairRefusal("a line of a data file has no integer t")
    return int(t)


def _row_values(line: bytes, where: str) -> dict[str, Decimal | int]:
    """The eight fields of a kline line as Decimal (a fraction) or int. A null or non-numeric field is a refusal."""
    try:
        obj = json.loads(line, parse_float=Decimal, parse_constant=_reject_constant)
    except ValueError as exc:
        raise RepairRefusal(f"{where}: a line is not valid JSON") from exc
    if not isinstance(obj, dict) or not _is_int(obj.get("t")):
        raise RepairRefusal(f"{where}: a line has no integer t")
    values: dict[str, Decimal | int] = {}
    for key in trust.KLINE_FIELDS:
        value = obj.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
            raise RepairRefusal(f"{where}: a null or non-numeric {key} at t {obj['t']}")
        values[key] = value
    if not _is_int(values["n"]):
        raise RepairRefusal(f"{where}: the count n at t {obj['t']} is not an integer")
    return values


@dataclass(frozen=True)
class _Row:
    text: str
    values: dict[str, Decimal | int]


def _scan_day(raw: bytes, lo: int, hi: int, where: str) -> dict[int, _Row]:
    """The rows of the day [lo, hi) of one kline file, each with its line text. A t twice is a refusal."""
    rows: dict[int, _Row] = {}
    for line in _lines(raw):
        if not line.strip():
            continue
        t = _line_t(line)
        if lo <= t < hi:
            if t in rows:
                raise RepairRefusal(f"{where}: t {t} occurs twice")
            rows[t] = _Row(line.rstrip(b"\r\n").decode("utf-8"), _row_values(line, where))
    return rows


def _aggregate(rows: Sequence[Mapping[str, Decimal | int]]) -> dict[str, Decimal | int]:
    """The T8 aggregate: open of the first, highest high, lowest low, close of the last, summed v, qv, n and tbv."""
    return {
        "o": rows[0]["o"],
        "h": max(row["h"] for row in rows),
        "l": min(row["l"] for row in rows),
        "c": rows[-1]["c"],
        "v": sum(row["v"] for row in rows),
        "qv": sum(row["qv"] for row in rows),
        "n": sum(int(row["n"]) for row in rows),
        "tbv": sum(row["tbv"] for row in rows),
    }


def _members(
    rows: Mapping[int, Mapping[str, Decimal | int]], start: int, count: int
) -> list[Mapping[str, Decimal | int]]:
    wanted = [start + k * MS_5M for k in range(count)]
    if any(t not in rows for t in wanted):
        raise RepairRefusal(f"the 5m bars from t {start} are not all present")
    return [rows[t] for t in wanted]


# ---------------------------------------------------------------------------
# The 5m bars from aggTrades
# ---------------------------------------------------------------------------


@dataclass
class Bar:
    """One 5m bar built from aggTrades, exact Decimal sums. The two keys are (transact_time, agg_trade_id)."""

    t: int
    o: Decimal
    h: Decimal
    l: Decimal
    c: Decimal
    v: Decimal
    qv: Decimal
    n: int
    tbv: Decimal
    first_key: tuple[int, int]
    last_key: tuple[int, int]


@dataclass
class AggBars:
    """The bars of one aggTrades file by t, the duplicate rows dropped, and the counts that go in the log."""

    bars: dict[int, Bar]
    duplicates: int
    trades: int
    window_trades: int


def _digits(text: str, name: str) -> int:
    if not (text.isascii() and text.isdigit()):
        raise RepairRefusal(f"{name}: a field that must be a whole number is not")
    return int(text)


def _csv_rows(raw: bytes, name: str) -> Iterator[list[str]]:
    """The data rows of the zip's one CSV. The header must be AGG_HEADER, the zip must hold exactly one member."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) != 1 or members[0].is_dir():
                raise RepairRefusal(f"{name}: the zip does not hold exactly one file")
            with archive.open(members[0]) as binary:
                reader = csv.reader(io.TextIOWrapper(binary, encoding="utf-8", newline=""))
                header = next(reader, None)
                if header is None or tuple(header) != AGG_HEADER:
                    raise RepairRefusal(f"{name}: the CSV header is not the aggTrades header")
                yield from reader
    except (zipfile.BadZipFile, UnicodeDecodeError, csv.Error, zlib.error, EOFError) as exc:
        raise RepairRefusal(f"{name}: the zip is not readable") from exc


def build_bars(
    raw: bytes,
    *,
    name: str = "aggTrades",
    day_ms: int = DAY_MS,
    window: tuple[int, int] | None = None,
) -> AggBars:
    """The 5m bars of one aggTrades zip (bytes already hashed by the caller), in two passes over the same buffer.

    Pass 1 reads the ids and finds the duplicated ones. Pass 2 drops an equal duplicate row (counted), refuses a
    duplicate id with any differing field, and sums each trade into the bar `transact_time // 300000 * 300000` while
    it reads, so no trade list is held. In a bar the trades are ordered by (transact_time, agg_trade_id): o is the
    first price, c the last, h the largest, l the smallest, v the sum of quantity, qv the sum of price * quantity,
    n the sum of last_trade_id - first_trade_id + 1 and tbv the sum of quantity over the rows with is_buyer_maker
    false. A transact_time outside the day is a refusal. With a `window` (start inclusive, end exclusive, in ms) the
    agg_trade_id of the trades inside it must be contiguous.
    """
    ids = array.array("q")
    for row in _csv_rows(raw, name):
        if len(row) != len(AGG_HEADER):
            raise RepairRefusal(f"{name}: a row does not have {len(AGG_HEADER)} fields")
        ids.append(_digits(row[0], name))
    if len(ids) == 0:
        raise RepairRefusal(f"{name}: the file holds no trades")
    values, counts = np.unique(np.frombuffer(ids, dtype=np.int64), return_counts=True)
    duplicated = {int(value) for value in values[counts > 1]}
    duplicates = 0
    first_seen: dict[int, tuple[str, ...]] = {}
    bars: dict[int, Bar] = {}
    window_ids: list[int] = []
    trades = 0
    with _exact():
        try:
            for row in _csv_rows(raw, name):
                identifier = int(row[0])
                if identifier in duplicated:
                    key_row = tuple(row)
                    seen = first_seen.get(identifier)
                    if seen is not None:
                        if seen != key_row:
                            raise RepairRefusal(f"{name}: agg_trade_id {identifier} occurs twice with different fields")
                        duplicates += 1
                        continue
                    first_seen[identifier] = key_row
                try:
                    price = Decimal(row[1])
                    quantity = Decimal(row[2])
                except (decimal.InvalidOperation, ValueError) as exc:
                    raise RepairRefusal(f"{name}: a price or quantity is not a number") from exc
                if not (price.is_finite() and quantity.is_finite() and price > 0 and quantity > 0):
                    raise RepairRefusal(f"{name}: a price or quantity is not a positive finite number")
                first_id = _digits(row[3], name)
                last_id = _digits(row[4], name)
                moment = _digits(row[5], name)
                if last_id < first_id:
                    raise RepairRefusal(f"{name}: last_trade_id is below first_trade_id")
                if row[6] not in ("true", "false"):
                    raise RepairRefusal(f"{name}: is_buyer_maker is neither true nor false")
                if not day_ms <= moment < day_ms + MS_1D:
                    raise RepairRefusal(f"{name}: a transact_time is outside the day")
                trades += 1
                if window is not None and window[0] <= moment < window[1]:
                    window_ids.append(identifier)
                bar_t = moment // MS_5M * MS_5M
                key = (moment, identifier)
                taker_buy = quantity if row[6] == "false" else Decimal(0)
                bar = bars.get(bar_t)
                if bar is None:
                    bars[bar_t] = Bar(
                        bar_t,
                        price,
                        price,
                        price,
                        price,
                        quantity,
                        price * quantity,
                        last_id - first_id + 1,
                        taker_buy,
                        key,
                        key,
                    )
                    continue
                if key < bar.first_key:
                    bar.o = price
                    bar.first_key = key
                if key > bar.last_key:
                    bar.c = price
                    bar.last_key = key
                bar.h = max(bar.h, price)
                bar.l = min(bar.l, price)
                bar.v += quantity
                bar.qv += price * quantity
                bar.n += last_id - first_id + 1
                bar.tbv += taker_buy
        except decimal.Inexact as exc:
            raise RepairRefusal(f"{name}: a sum would round") from exc
    if window is not None:
        if not window_ids:
            raise RepairRefusal(f"{name}: no trade inside the window of the gap")
        ordered = np.sort(np.array(window_ids, dtype=np.int64))
        if len(ordered) > 1 and not bool(np.all(np.diff(ordered) == 1)):
            raise RepairRefusal(f"{name}: agg_trade_id is not contiguous over the gap")
    return AggBars(bars, duplicates, trades, len(window_ids))


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _check_paths(e2x: Path, aggtrades: Path, out: Path, log: Path) -> None:
    """Check 1: --out and --log are new, in an existing folder, and outside the inputs; --log is outside --out."""
    for label, path in (("--out", out), ("--log", log)):
        if os.path.lexists(path):
            raise RepairRefusal(f"{label} exists: {path}")
        if not path.parent.is_dir():
            raise RepairRefusal(f"the folder of {label} does not exist: {path.parent}")
    resolved_out, resolved_log = out.resolve(), log.resolve()
    for label, path in (("--out", resolved_out), ("--log", resolved_log)):
        for input_label, folder in (("--e2x", e2x), ("--aggtrades", aggtrades)):
            if _inside(path, folder.resolve()):
                raise RepairRefusal(f"{label} is inside {input_label}")
    if _inside(resolved_log, resolved_out):
        raise RepairRefusal("--log is inside --out")


def _check_commit(commit: str) -> dict[str, Any]:
    """Check 7: --commit is the commit of run.git_state() and the tree is clean (or attested clean by environment)."""
    git = run.git_state()
    if commit != git["head"]:
        raise RepairRefusal("--commit is not the commit of run.git_state()")
    run.require_clean(git)
    return git


def _expected_files(coins: Sequence[str]) -> tuple[str, ...]:
    return tuple(
        path
        for coin in coins
        for path in (
            lock.perp_path(coin, "5m"),
            lock.perp_path(coin, "1h"),
            lock.perp_path(coin, "1d"),
            lock.funding_path(coin),
        )
    )


def _load_e2x(root: Path, pins: _Pins) -> tuple[trust.Export, bytes]:
    """Check 2: E2X against its two pins, its paths against the file set, and the manifest writer against its bytes."""
    export = trust.load_export(
        root,
        "E2X",
        dataset_hash=pins.e2x_dataset_hash,
        manifest_sha256=pins.e2x_manifest_sha256,
    )
    raw = (root / "manifest.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != export.manifest_sha256:
        raise RepairRefusal("E2X: manifest.json changed while it was read")
    manifest = json.loads(raw)
    listed = [entry["path"] for entry in manifest["files"]]
    if len(listed) != len(set(listed)) or set(listed) != set(_expected_files(pins.coins)):
        raise RepairRefusal("E2X: the manifest's paths are not the file set of the coins given")
    if render_manifest(manifest).encode("utf-8") != raw:
        raise RepairRefusal("E2X: the manifest writer does not reproduce manifest.json byte for byte")
    return export, raw


def _read_verified(root: Path, relative: str, entry: Mapping[str, Any], name: str) -> bytes:
    """Check 3: a file read once into memory and hashed against its manifest entry."""
    path = root / relative
    if not path.is_file():
        raise RepairRefusal(f"{name}: {relative} is missing")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise RepairRefusal(f"{name}: {relative} does not have the sha256 its manifest gives it")
    return raw


def _rest_rows(payload: str, number: int) -> dict[int, dict[str, Decimal | int]]:
    try:
        klines = json.loads(payload, parse_float=Decimal, parse_constant=_reject_constant)
    except ValueError as exc:
        raise RepairRefusal(f"the REST file line {number} is not valid JSON") from exc
    if not isinstance(klines, list):
        raise RepairRefusal(f"the REST file line {number} is not a JSON array")
    rows: dict[int, dict[str, Decimal | int]] = {}
    for kline in klines:
        if not isinstance(kline, list) or len(kline) < 10 or not _is_int(kline[0]):
            raise RepairRefusal(f"the REST file line {number} holds a kline that is not a Binance kline array")
        try:
            values: dict[str, Decimal | int] = {key: Decimal(kline[position]) for key, position in _REST_INDEX.items()}
            values["n"] = int(kline[_REST_INDEX["n"]])
        except (decimal.InvalidOperation, ValueError, TypeError) as exc:
            raise RepairRefusal(f"the REST file line {number} holds a field that is not a number") from exc
        if kline[0] in rows:
            raise RepairRefusal(f"the REST file line {number} holds an open time twice")
        rows[kline[0]] = values
    return rows


def _read_rest(path: Path, pins: _Pins) -> dict[tuple[str, str], dict[int, dict[str, Decimal | int]]]:
    """Check 6: the REST file against its pin, one 5m and one 1h line for every coin."""
    if not path.is_file():
        raise RepairRefusal("the REST file is missing")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pins.rest_sha256:
        raise RepairRefusal("the REST file does not have its pinned sha256")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RepairRefusal("the REST file is not UTF-8 text") from exc
    found: dict[tuple[str, str], dict[int, dict[str, Decimal | int]]] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        parts = line.split(" ", 2)
        if len(parts) != 3 or parts[1] not in _REST_INTERVALS:
            raise RepairRefusal(f"the REST file line {number} is not `<COIN> <5m|1h> <JSON array>`")
        coin, interval, payload = parts
        if coin not in pins.coins:
            continue
        if (coin, interval) in found:
            raise RepairRefusal(f"the REST file has two {interval} lines for {coin}")
        found[(coin, interval)] = _rest_rows(payload, number)
    for coin in pins.coins:
        for interval in _REST_INTERVALS:
            if (coin, interval) not in found:
                raise RepairRefusal(f"the REST file has no {interval} line for {coin}")
    return found


# ---------------------------------------------------------------------------
# One coin
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Pins:
    coins: tuple[str, ...]
    e2x_dataset_hash: str
    e2x_manifest_sha256: str
    aggtrades_sha256: Mapping[str, str]
    rest_sha256: str
    gap_5m_ms: tuple[int, ...]
    partial_5m_ms: tuple[int, ...]
    flat_5m_ms: tuple[int, ...]
    hours_ms: tuple[int, ...]
    day_ms: int
    calibration_bars: int


@dataclass
class _CoinResult:
    files: dict[str, bytes]  # the three rewritten files and the copied funding file, by relative path
    new_sha: dict[str, str]  # the sha256 of the three rewritten files
    before_1h: dict[int, list[str]]  # T8 disagreements of the 1h file before the repair
    before_1d: dict[int, list[str]]
    log: dict[str, Any]


def _relative(value: Decimal | int, reference: Decimal | int) -> float:
    """|value - reference| / |reference| as a float. Two zeros give 0, a zero reference against a value gives 1."""
    if reference == 0:
        return 0.0 if value == 0 else 1.0
    return float(abs(value - reference)) / float(abs(reference))


def _signed_relative(value: Decimal | int, reference: Decimal | int) -> float | None:
    """(value - reference) / reference as a float, None when the reference is 0."""
    if reference == 0:
        return None
    return float(value - reference) / float(reference)


def _percentile(values: Sequence[float]) -> float:
    return float(np.percentile(np.array(values, dtype=np.float64), PERCENTILE))


def _calibrate(coin: str, rows5: Mapping[int, _Row], agg: AggBars, pins: _Pins) -> dict[str, Any]:
    """Check 5: the aggTrades bars against E2X on the 270 bars of the day outside the gap whose E2X volume is above 0.

    rv is the relative volume difference, rp the largest relative difference of o, h, l and c, both with E2X's value
    as denominator (a bar without a trade in aggTrades has both at 1). Every bar and the 99th percentile (linear) must
    be within VOLUME_BOUND and PRICE_BOUND. The bars outside the gap whose E2X volume is 0 must hold no trade. The
    figures of n, qv and tbv are logged and not judged.
    """
    gap = set(pins.gap_5m_ms)
    rv: list[float] = []
    rp: list[float] = []
    unjudged: dict[str, list[float]] = {"n": [], "qv": [], "tbv": []}
    zero_bars = 0
    for k in range(MS_1D // MS_5M):
        t = pins.day_ms + k * MS_5M
        if t in gap:
            continue
        e2x = rows5[t].values
        bar = agg.bars.get(t)
        if e2x["v"] == 0:
            if bar is not None:
                raise RepairRefusal(f"{coin}: the zero-volume bar at t {t} has trades in aggTrades")
            zero_bars += 1
            continue
        if bar is None:
            rv.append(1.0)
            rp.append(1.0)
            for key in unjudged:
                unjudged[key].append(1.0)
            continue
        rv.append(_relative(bar.v, e2x["v"]))
        rp.append(max(_relative(getattr(bar, key), e2x[key]) for key in ("o", "h", "l", "c")))
        for key in unjudged:
            unjudged[key].append(_relative(getattr(bar, key), e2x[key]))
    if len(rv) != pins.calibration_bars:
        raise RepairRefusal(f"{coin}: {len(rv)} calibration bars, expected {pins.calibration_bars}")
    expected_zero = MS_1D // MS_5M - len(gap) - pins.calibration_bars
    if zero_bars != expected_zero:
        raise RepairRefusal(f"{coin}: {zero_bars} zero-volume bars outside the gap, expected {expected_zero}")
    figures = {
        "bars": len(rv),
        "zero_volume_bars": zero_bars,
        "p99_volume_difference": _percentile(rv),
        "max_volume_difference": max(rv),
        "p99_price_difference": _percentile(rp),
        "max_price_difference": max(rp),
        "unjudged": {key: {"p99": _percentile(values), "max": max(values)} for key, values in unjudged.items()},
    }
    if (
        figures["p99_volume_difference"] > VOLUME_BOUND
        or figures["max_volume_difference"] > VOLUME_BOUND
        or figures["p99_price_difference"] > PRICE_BOUND
        or figures["max_price_difference"] > PRICE_BOUND
    ):
        raise RepairRefusal(
            f"{coin}: a calibration figure is over the screen ({VOLUME_BOUND} volume, {PRICE_BOUND} price)"
        )
    return figures


def _rest_entry(
    t: int, rest_row: Mapping[str, Decimal | int] | None, new_values: Mapping[str, Decimal | int]
) -> dict[str, Any]:
    if rest_row is None:
        return {"t": t, "rest": None, "relative_difference": None}
    return {
        "t": t,
        "rest": {key: float(rest_row[key]) for key in trust.KLINE_FIELDS},
        "relative_difference": {
            key: _signed_relative(rest_row[key], new_values[key]) for key in ("v", "o", "h", "l", "c")
        },
    }


def _rewrite(raw: bytes, replacements: Mapping[int, bytes], relative: str) -> tuple[bytes, int, int | None, int | None]:
    """The file with the lines of the changed t replaced and every other line kept byte for byte, gzipped
    deterministically. Returns the bytes, the row count, the first t and the last t."""
    sink_bytes = io.BytesIO()
    used: set[int] = set()
    count = 0
    first: int | None = None
    last: int | None = None
    with gzip.GzipFile(filename="", mode="wb", fileobj=sink_bytes, mtime=0, compresslevel=9) as sink:
        for line in _lines(raw):
            if not line.strip():
                sink.write(line)
                continue
            t = _line_t(line)
            if t in replacements:
                if t in used:
                    raise RepairRefusal(f"{relative}: t {t} occurs twice")
                used.add(t)
                sink.write(replacements[t] + b"\n")
            else:
                sink.write(line)
            count += 1
            if first is None:
                first = t
            last = t
    if used != set(replacements):
        raise RepairRefusal(f"{relative}: a changed row is missing")
    return sink_bytes.getvalue(), count, first, last


def _process_coin(
    coin: str,
    e2x_root: Path,
    export: trust.Export,
    aggtrades_dir: Path,
    rest: Mapping[tuple[str, str], Mapping[int, Mapping[str, Decimal | int]]],
    pins: _Pins,
) -> _CoinResult:
    """Checks 3 to 5 for one coin, then the three rewritten files and the log entry. Nothing is written."""
    rel5 = lock.perp_path(coin, "5m")
    rel1h = lock.perp_path(coin, "1h")
    rel1d = lock.perp_path(coin, "1d")
    relf = lock.funding_path(coin)
    raws = {
        relative: _read_verified(e2x_root, relative, export.entries[relative], "E2X")
        for relative in (rel5, rel1h, rel1d, relf)
    }
    # The T8 inputs: trust.read_table hashes what it parses.
    five = trust.dedupe(trust.read_table(export, rel5, trust.KLINE_FIELDS))
    hour_table = trust.dedupe(trust.read_table(export, rel1h, trust.KLINE_FIELDS))
    day_table = trust.dedupe(trust.read_table(export, rel1d, trust.KLINE_FIELDS))
    before_1h = trust.aggregate_disagreements(five, hour_table, MS_1H)
    before_1d = trust.aggregate_disagreements(five, day_table, MS_1D)
    del five, hour_table, day_table

    day_end = pins.day_ms + MS_1D
    rows5 = _scan_day(raws[rel5], pins.day_ms, day_end, f"E2X {rel5}")
    rows1h = _scan_day(raws[rel1h], pins.day_ms, day_end, f"E2X {rel1h}")
    rows1d = _scan_day(raws[rel1d], pins.day_ms, day_end, f"E2X {rel1d}")
    for interval, rows, step in (("5m", rows5, MS_5M), ("1h", rows1h, MS_1H), ("1d", rows1d, MS_1D)):
        wanted = {pins.day_ms + k * step for k in range(MS_1D // step)}
        if set(rows) != wanted:
            raise RepairRefusal(f"{coin}: the {interval} file does not hold every bar of the day exactly once")
    for t in pins.flat_5m_ms:
        flat = rows5[t].values
        if flat["v"] != 0 or not (flat["o"] == flat["h"] == flat["l"] == flat["c"]):
            raise RepairRefusal(f"{coin}: the flat 5m row at t {t} has volume or a moving price")

    zip_path = aggtrades_dir / AGGTRADES_NAME.format(coin=coin)
    if not zip_path.is_file():
        raise RepairRefusal(f"{coin}: {zip_path.name} is missing")
    zip_bytes = zip_path.read_bytes()
    pinned = pins.aggtrades_sha256.get(coin)
    if pinned is None or hashlib.sha256(zip_bytes).hexdigest() != pinned:
        raise RepairRefusal(f"{coin}: {zip_path.name} does not have its pinned sha256")
    window = (min(pins.gap_5m_ms), max(pins.gap_5m_ms) + MS_5M)
    agg = build_bars(zip_bytes, name=f"{coin} aggTrades", day_ms=pins.day_ms, window=window)
    del zip_bytes
    for t in pins.gap_5m_ms:
        if t not in agg.bars:
            raise RepairRefusal(f"{coin}: the gap bar at t {t} has no trade in aggTrades")
    for t in pins.partial_5m_ms:
        if not 0 < rows5[t].values["v"] < agg.bars[t].v:
            raise RepairRefusal(
                f"{coin}: the 5m row at t {t} is not a partial row (volume above 0 and below aggTrades)"
            )
    rest_1h = rest[(coin, "1h")]
    rest_5m = rest[(coin, "5m")]
    for t in pins.hours_ms:
        rest_row = rest_1h.get(t)
        if rest_row is None:
            raise RepairRefusal(f"{coin}: the REST file has no 1h row at t {t}")
        for key in trust.KLINE_FIELDS:
            if rest_row[key] != rows1h[t].values[key]:
                raise RepairRefusal(f"{coin}: the 1h row at t {t} is unlike the REST row in {key}")
    calibration = _calibrate(coin, rows5, agg, pins)
    if pins.day_ms in before_1d:
        raise RepairRefusal(f"{coin}: the 1d row of the day disagrees with its 5m bars before the repair")

    new5: dict[int, bytes] = {}
    repaired: dict[int, Mapping[str, Decimal | int]] = {t: row.values for t, row in rows5.items()}
    for t in pins.gap_5m_ms:
        bar = agg.bars[t]
        text = _line_text(
            t, {"o": bar.o, "h": bar.h, "l": bar.l, "c": bar.c, "v": bar.v, "qv": bar.qv, "n": bar.n, "tbv": bar.tbv}
        )
        new5[t] = text
        repaired[t] = _row_values(text, f"{coin} repaired row")  # the aggregates read each row as written
    new1h: dict[int, bytes] = {}
    new1h_values: dict[int, dict[str, Decimal | int]] = {}
    for hour in pins.hours_ms:
        text = _line_text(hour, _aggregate(_members(repaired, hour, MS_1H // MS_5M)))
        new1h[hour] = text
        new1h_values[hour] = _row_values(text, f"{coin} repaired 1h row")
    new1d = {pins.day_ms: _line_text(pins.day_ms, _aggregate(_members(repaired, pins.day_ms, MS_1D // MS_5M)))}

    files: dict[str, bytes] = {}
    new_sha: dict[str, str] = {}
    for relative, replacements in ((rel5, new5), (rel1h, new1h), (rel1d, new1d)):
        payload, count, first, last = _rewrite(raws[relative], replacements, relative)
        entry = export.entries[relative]
        if (count, first, last) != (entry["rowCount"], entry.get("startMs"), entry.get("endMs")):
            raise RepairRefusal(f"{coin}: {relative} changes its rowCount, startMs or endMs")
        files[relative] = payload
        new_sha[relative] = hashlib.sha256(payload).hexdigest()
    files[relf] = raws[relf]

    def changed(rows: Mapping[int, _Row], new: Mapping[int, bytes]) -> list[dict[str, Any]]:
        return [{"t": t, "before": rows[t].text, "after": new[t].decode("ascii")} for t in sorted(new)]

    log = {
        "duplicate_rows_dropped": agg.duplicates,
        "trades": agg.trades,
        "trades_in_the_gap_window": agg.window_trades,
        "calibration": calibration,
        "changed_rows": {
            "5m": changed(rows5, new5),
            "1h": changed(rows1h, new1h),
            "1d": changed(rows1d, new1d),
        },
        "rest_comparison": {
            "5m": [_rest_entry(t, rest_5m.get(t), repaired[t]) for t in pins.gap_5m_ms],
            "1h": [_rest_entry(t, rest_1h.get(t), new1h_values[t]) for t in pins.hours_ms],
        },
        "expected_t6_differing_times": {
            "5m": list(pins.gap_5m_ms),
            "1h": list(pins.hours_ms),
            "1d": [pins.day_ms],
        },
        "expected_t6b_differing_times": {"1h": list(pins.hours_ms), "1d": [pins.day_ms]},
    }
    return _CoinResult(files, new_sha, before_1h, before_1d, log)


# ---------------------------------------------------------------------------
# Writing and the checks after it
# ---------------------------------------------------------------------------


def _new_manifest(
    raw: bytes, results: Mapping[str, _CoinResult], commit: str, pins: _Pins
) -> tuple[str, dict[str, Any]]:
    """E2X's manifest with the changed sha256 values, the new datasetHash and the `repair` key, and its text."""
    manifest = json.loads(raw)
    if "repair" in manifest:
        raise RepairRefusal("E2X's manifest already has a repair key")
    new_sha = {relative: sha for result in results.values() for relative, sha in result.new_sha.items()}
    replaced = 0
    for entry in manifest["files"]:
        if entry["path"] in new_sha:
            entry["sha256"] = new_sha[entry["path"]]
            replaced += 1
    if replaced != len(new_sha):
        raise RepairRefusal("a rewritten file is not in the manifest")
    manifest["datasetHash"] = run.dataset_hash([entry["sha256"] for entry in manifest["files"]])
    manifest["repair"] = {"of": pins.e2x_dataset_hash, "script": SCRIPT_NAME, "commit": commit}
    return render_manifest(manifest), manifest


def _write_output(out: Path, results: Mapping[str, _CoinResult], manifest_text: str) -> None:
    for result in results.values():
        for relative, payload in result.files.items():
            path = out / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
    (out / "manifest.json").write_bytes(manifest_text.encode("utf-8"))


def _differing_times(original: bytes, new: bytes) -> list[int]:
    """The t of every line of `original` that `new` does not have at the same place. Unequal line counts refuse."""
    differing: list[int] = []
    for before, after in itertools.zip_longest(_lines(original), _lines(new)):
        if before is None or after is None:
            raise RepairRefusal("a rewritten file has a different number of lines than its original")
        if before != after:
            t = _line_t(before)
            if _line_t(after) != t:
                raise RepairRefusal("a rewritten line has another t than its original")
            differing.append(t)
    return differing


def _post_write_checks(
    out: Path,
    e2x_root: Path,
    export: trust.Export,
    pins: _Pins,
    results: Mapping[str, _CoinResult],
    manifest_text: str,
    dataset_hash: str,
) -> None:
    """The checks after writing: the output loads and reads, T8 shows no new disagreement and none on a repaired row,
    the T9 condition holds, each changed file differs in exactly its changed lines, the funding files are identical."""
    exported = trust.load_export(out, "E2Xr", dataset_hash=dataset_hash)
    if (out / "manifest.json").read_bytes() != manifest_text.encode("utf-8"):
        raise RepairRefusal("E2Xr: manifest.json is not the text that was rendered")
    for relative in sorted(exported.entries):
        trust.read_table(exported, relative, ())
    for coin in pins.coins:
        rel5 = lock.perp_path(coin, "5m")
        rel1h = lock.perp_path(coin, "1h")
        rel1d = lock.perp_path(coin, "1d")
        relf = lock.funding_path(coin)
        five = trust.dedupe(trust.read_table(exported, rel5, trust.KLINE_FIELDS))
        hours = trust.dedupe(trust.read_table(exported, rel1h, trust.KLINE_FIELDS))
        days = trust.dedupe(trust.read_table(exported, rel1d, trust.KLINE_FIELDS))
        after_1h = trust.aggregate_disagreements(five, hours, MS_1H)
        after_1d = trust.aggregate_disagreements(five, days, MS_1D)
        expected_1h = {t: fields for t, fields in results[coin].before_1h.items() if t not in pins.hours_ms}
        expected_1d = {t: fields for t, fields in results[coin].before_1d.items() if t != pins.day_ms}
        if after_1h != expected_1h or after_1d != expected_1d:
            raise RepairRefusal(
                f"{coin}: the T8 disagreements after the repair are not the ones before it less the repaired rows"
            )
        for hour in pins.hours_ms:
            row = hours.cols["v"][hours.t == hour]
            if len(row) != 1 or not row[0] > 0 or hour in after_1h:
                raise RepairRefusal(f"{coin}: the repaired 1h bar at t {hour} has no volume or fails T8")
        for relative, changed_times in (
            (rel5, pins.gap_5m_ms),
            (rel1h, pins.hours_ms),
            (rel1d, (pins.day_ms,)),
        ):
            original = _read_verified(e2x_root, relative, export.entries[relative], "E2X")
            differing = _differing_times(original, (out / relative).read_bytes())
            if sorted(differing) != sorted(changed_times):
                raise RepairRefusal(f"{coin}: {relative} does not differ from E2X in exactly its changed lines")
        funding = _read_verified(e2x_root, relf, export.entries[relf], "E2X")
        if (out / relf).read_bytes() != funding:
            raise RepairRefusal(f"{coin}: {relf} is not byte-identical to E2X's")


def _make_read_only(root: Path) -> None:
    """chmod -R a-w."""
    for folder, directories, files in os.walk(root, topdown=False):
        for name in (*files, *directories):
            path = Path(folder) / name
            os.chmod(path, stat.S_IMODE(path.stat().st_mode) & ~0o222)
    os.chmod(root, stat.S_IMODE(root.stat().st_mode) & ~0o222)


def _remove_tree(root: Path) -> None:
    """Remove a folder this run created, read-only or not."""
    for folder, _directories, _files in os.walk(root):
        os.chmod(folder, stat.S_IMODE(os.stat(folder).st_mode) | 0o700)
    shutil.rmtree(root)


def _build_log(
    *,
    commit: str,
    git: Mapping[str, Any],
    started: str,
    pins: _Pins,
    results: Mapping[str, _CoinResult],
    manifest: Mapping[str, Any],
    manifest_text: str,
) -> dict[str, Any]:
    return {
        "script": SCRIPT_NAME,
        "banner": run.make_banner("repair", git),
        "package_sha256": lock.package_sha256(),
        "commit": commit,
        "git_how": git["how"],
        "tree_clean": git["clean"],
        "started_utc": started,
        "ended_utc": _now(),
        "inputs": {
            "e2x_dataset_hash": pins.e2x_dataset_hash,
            "e2x_manifest_sha256": pins.e2x_manifest_sha256,
            "aggtrades_sha256": {coin: pins.aggtrades_sha256[coin] for coin in pins.coins},
            "rest_sha256": pins.rest_sha256,
        },
        "bounds": {
            "volume": VOLUME_BOUND,
            "price": PRICE_BOUND,
            "percentile": PERCENTILE,
            "calibration_bars": pins.calibration_bars,
            "relative_difference": "(rest - new) / new, per field, signed",
            "note": "n, qv and tbv are logged under unjudged and are not judged",
        },
        "changed_rows_per_coin": CHANGED_ROWS_PER_COIN,
        "changed_rows_total": CHANGED_ROWS_PER_COIN * len(pins.coins),
        "coins": {coin: results[coin].log for coin in pins.coins},
        "output": {
            "manifest_sha256": hashlib.sha256(manifest_text.encode("utf-8")).hexdigest(),
            "dataset_hash": manifest["datasetHash"],
            "file_sha256": {entry["path"]: entry["sha256"] for entry in manifest["files"]},
        },
    }


def _repair(
    e2x: Path,
    aggtrades: Path,
    rest: Path,
    out: Path,
    log: Path,
    commit: str,
    pins: _Pins,
    started: str,
) -> dict[str, Any]:
    _check_paths(e2x, aggtrades, out, log)
    git = _check_commit(commit)
    export, manifest_raw = _load_e2x(e2x, pins)
    rest_rows = _read_rest(rest, pins)
    results = {coin: _process_coin(coin, e2x, export, aggtrades, rest_rows, pins) for coin in pins.coins}
    manifest_text, manifest = _new_manifest(manifest_raw, results, commit, pins)
    created = False
    log_written = False
    try:
        out.mkdir()
        created = True
        _write_output(out, results, manifest_text)
        _post_write_checks(out, e2x, export, pins, results, manifest_text, manifest["datasetHash"])
        _make_read_only(out)
        record = _build_log(
            commit=commit,
            git=git,
            started=started,
            pins=pins,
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
            _remove_tree(out)
        raise
    return record


def repair(
    e2x: Path,
    aggtrades: Path,
    rest: Path,
    out: Path,
    log: Path,
    commit: str,
    *,
    coins: Sequence[str] = lock.SIGNAL_COINS,
    e2x_dataset_hash: str = E2X_DATASET_HASH,
    e2x_manifest_sha256: str = E2X_MANIFEST_SHA256,
    aggtrades_sha256: Mapping[str, str] = AGGTRADES_SHA256,
    rest_sha256: str = REST_SHA256,
    gap_5m_ms: Sequence[int] = GAP_5M_MS,
    partial_5m_ms: Sequence[int] = PARTIAL_5M_MS,
    flat_5m_ms: Sequence[int] = FLAT_5M_MS,
    hours_ms: Sequence[int] = HOURS_MS,
    day_ms: int = DAY_MS,
    calibration_bars: int = CALIBRATION_BARS,
) -> dict[str, Any]:
    """Write E2Xr into `out` and the repair log into `log`, and return the log. Every pin is a keyword (tests pass their
    own). A refusal raises RepairRefusal with nothing written: no output folder, no log."""
    pins = _Pins(
        tuple(coins),
        e2x_dataset_hash,
        e2x_manifest_sha256,
        aggtrades_sha256,
        rest_sha256,
        tuple(gap_5m_ms),
        tuple(partial_5m_ms),
        tuple(flat_5m_ms),
        tuple(hours_ms),
        day_ms,
        calibration_bars,
    )
    started = _now()
    try:
        with _exact():
            return _repair(Path(e2x), Path(aggtrades), Path(rest), Path(out), Path(log), commit, pins, started)
    except (trust.TrustRefusal, run.Refusal) as exc:
        raise RepairRefusal(str(exc)) from exc
    except decimal.Inexact as exc:
        raise RepairRefusal("a Decimal operation would have rounded") from exc


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m horizon.v1.repair", description="Repair E2X into E2Xr (brief 06).")
    parser.add_argument("--e2x", type=Path, required=True, help="the E2X export folder")
    parser.add_argument("--aggtrades", type=Path, required=True, help="the folder of the ten aggTrades zips")
    parser.add_argument("--rest", type=Path, required=True, help="the REST file")
    parser.add_argument("--out", type=Path, required=True, help="the E2Xr folder, new")
    parser.add_argument("--log", type=Path, required=True, help="the repair log, new, outside --out")
    parser.add_argument("--commit", required=True, help="the commit of run.git_state()")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_REFUSED
    try:
        record = repair(args.e2x, args.aggtrades, args.rest, args.out, args.log, args.commit)
    except RepairRefusal as exc:
        sys.stderr.write(f"refused: {exc}\n")
        return EXIT_REFUSED
    except Exception as exc:
        # Only the class: a message can carry a number.
        sys.stderr.write(f"error: {type(exc).__name__}\n")
        return EXIT_REFUSED
    print("horizon-v1, repair")
    print(f"git commit {record['commit']} ({record['git_how']})")
    print(f"E2Xr datasetHash {record['output']['dataset_hash']}")
    print(f"E2Xr manifest sha256 {record['output']['manifest_sha256']}")
    print(f"changed rows {record['changed_rows_total']}")
    return EXIT_DONE


if __name__ == "__main__":
    raise SystemExit(main())
