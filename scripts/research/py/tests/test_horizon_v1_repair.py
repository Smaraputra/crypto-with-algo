"""Tests for horizon/v1/repair.py: the E2Xr repair of the archive hole of 2024-10-28, on a hand-made world only.

The world is a small export in the exporter's format (gzip JSON lines and a manifest.json by the exporter's hash rule)
for two coins (`coins` is passed as a keyword): three days of 5m bars around 2024-10-28, their 1h and 1d aggregates, a
funding file, a REST file and one aggTrades zip per coin, all written by the test. On the day, the 16 gap bars are what
the archive holds (a truncated 19:55 row, 14 flat rows, a partial 21:10 row), the 1h rows of 20:00 and 21:00 are
partial and equal the REST rows, and the two bars of the real pause (16:25 and 16:30) have no trade. Every pin is
passed as an argument. The tests that refuse check that nothing was written: no output folder and no log.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import io
import json
import os
import shutil
import stat
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from horizon.v1 import lock, repair, run, trust

MS_5M, MS_1H, MS_1D = 300_000, 3_600_000, 86_400_000
DAY = 1_730_073_600_000  # 2024-10-28 00:00 UTC
GAP = tuple(1_730_145_300_000 + 300_000 * k for k in range(16))  # 19:55 to 21:10
PARTIAL = (1_730_145_300_000, 1_730_149_800_000)
FLAT = tuple(1_730_145_600_000 + 300_000 * k for k in range(14))  # 20:00 to 21:05
HOURS = (1_730_142_000_000, 1_730_145_600_000, 1_730_149_200_000)  # 19:00, 20:00, 21:00
PAUSE_BARS = (197, 198)  # 16:25 and 16:30
COINS = ("BTCUSDT", "ETHUSDT")
FIELDS = ("o", "h", "l", "c", "v", "qv", "n", "tbv")
COMMIT = "0123456789abcdef0123456789abcdef01234567"
FIXED_GIT = {"head": COMMIT, "clean": True, "how": "git"}
HEADER = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker"


@pytest.fixture(autouse=True)
def fixed_git_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commit of the log and of the manifest is a fixed value, so no test runs git."""
    monkeypatch.setattr(run, "git_state", lambda *args, **kwargs: dict(FIXED_GIT))


@pytest.fixture
def unlock() -> Iterator[list[Path]]:
    """A successful run leaves its output read-only: give the folders their write bit back for the cleanup."""
    paths: list[Path] = []
    yield paths
    for root in paths:
        if root.exists():
            for folder, _directories, _files in os.walk(root):
                os.chmod(folder, 0o755)


# ---------------------------------------------------------------------------
# The world
# ---------------------------------------------------------------------------


def price_text(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def qty_text(milli: int) -> str:
    return f"{milli // 1000}.{milli % 1000:03d}"


def make_trades(
    index: int,
    *,
    drop_bars: tuple[int, ...] = (),
    extra: tuple[tuple[int, int, int], ...] = (),
    jump: tuple[int, int] | None = None,
) -> list[list[str]]:
    """The aggTrades rows (CSV fields) of one coin for the day: three trades in each bar but the two pause bars.

    `drop_bars` leaves bars without a trade (the ids stay contiguous), `extra` adds a trade (bar, cents, milli) to a
    bar, `jump` = (bar, amount) leaves a hole in the agg_trade_id before that bar.
    """
    rows: list[list[str]] = []
    counter = 5_000_000 + 100_000 * index
    for k in range(288):
        if jump is not None and k == jump[0]:
            counter += jump[1]
        trades: list[tuple[int, int]] = []
        if k not in PAUSE_BARS and k not in drop_bars:
            for j in range(3):
                cents = 10_000 + 5_000 * index + 50 * (k % 11) + (0, 25 if k % 2 else -25, 10)[j]
                trades.append((cents, 100 * (1 + (3 * k + j) % 7)))
        trades.extend((cents, milli) for bar, cents, milli in extra if bar == k)
        for j, (cents, milli) in enumerate(trades):
            counter += 1
            moment = DAY + k * MS_5M + 10_000 * (j + 1)
            rows.append(
                [
                    str(counter),
                    price_text(cents),
                    qty_text(milli),
                    str(10 * counter),
                    str(10 * counter + counter % 3),
                    str(moment),
                    "true" if counter % 2 == 0 else "false",
                ]
            )
    return rows


def expected_bars(rows: list[list[str]]) -> dict[int, dict[str, Any]]:
    """The 5m bars of aggTrades rows, written out again here: exact Decimal sums, (time, id) order inside a bar."""
    grouped: dict[int, list[list[str]]] = {}
    for row in rows:
        grouped.setdefault(int(row[5]) // MS_5M * MS_5M, []).append(row)
    bars: dict[int, dict[str, Any]] = {}
    for t, group in grouped.items():
        group.sort(key=lambda row: (int(row[5]), int(row[0])))
        prices = [Decimal(row[1]) for row in group]
        bars[t] = {
            "o": prices[0],
            "h": max(prices),
            "l": min(prices),
            "c": prices[-1],
            "v": sum(Decimal(row[2]) for row in group),
            "qv": sum(Decimal(row[1]) * Decimal(row[2]) for row in group),
            "n": sum(int(row[4]) - int(row[3]) + 1 for row in group),
            "tbv": sum(Decimal(row[2]) for row in group if row[6] == "false"),
        }
    return bars


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "o": rows[0]["o"],
        "h": max(row["h"] for row in rows),
        "l": min(row["l"] for row in rows),
        "c": rows[-1]["c"],
        "v": sum(row["v"] for row in rows),
        "qv": sum(row["qv"] for row in rows),
        "n": sum(row["n"] for row in rows),
        "tbv": sum(row["tbv"] for row in rows),
    }


def filler(i: int) -> dict[str, Any]:
    o = Decimal(100 + i % 5)
    v = Decimal(10 + i % 7)
    return {
        "o": o,
        "h": o + 1,
        "l": o - 1,
        "c": o + Decimal("0.5"),
        "v": v,
        "qv": v * o,
        "n": 5 + i % 4,
        "tbv": Decimal(i % 5),
    }


def line_of(t: int, values: dict[str, Any]) -> bytes:
    """A kline line as the exporter writes it, a None as null."""

    def cell(key: str) -> str:
        value = values[key]
        if value is None:
            return "null"
        return str(value) if key == "n" else repair.js_number(value)

    body = ",".join([f'"t":{t}'] + [f'"{key}":{cell(key)}' for key in FIELDS])
    return ("{" + body + "}\n").encode()


def gz(lines: list[bytes]) -> bytes:
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, compresslevel=1, mtime=0) as handle:
        handle.write(b"".join(lines))
    return buffer.getvalue()


def read_lines(source: Path | bytes) -> list[bytes]:
    raw = source if isinstance(source, bytes) else source.read_bytes()
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as handle:
        return handle.readlines()


def parse(line: bytes) -> dict[str, Any]:
    return json.loads(line, parse_float=Decimal)


def zip_of(rows: list[list[str]], *, header: str = HEADER, extra_member: bool = False) -> bytes:
    text = header + "\n" + "".join(",".join(row) + "\n" for row in rows)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("data-aggTrades-2024-10-28.csv", text)
        if extra_member:
            archive.writestr("second.csv", "x\n")
    return buffer.getvalue()


def exporter_hash(shas: list[str]) -> str:
    """The exporter's rule, written out again here: sorted, joined by a newline, no trailing newline."""
    return hashlib.sha256("\n".join(sorted(shas)).encode()).hexdigest()


def fmt(value: Any) -> str:
    return format(Decimal(value), ".6f")


def kline(t: int, values: dict[str, Any], step: int) -> list[Any]:
    """A Binance kline array with its numbers as strings, padded with zeros."""
    return [
        t,
        fmt(values["o"]),
        fmt(values["h"]),
        fmt(values["l"]),
        fmt(values["c"]),
        fmt(values["v"]),
        t + step - 1,
        fmt(values["qv"]),
        int(values["n"]),
        fmt(values["tbv"]),
        "0",
        "0",
    ]


class World:
    """The export, the aggTrades zips and the REST file of the test, rewritten by `write` after an edit."""

    def __init__(self, root: Path) -> None:
        root.mkdir()
        self.root = root
        self.e2x, self.agg, self.rest = root / "e2x", root / "agg", root / "rest.txt"
        self.agg.mkdir()
        self.trades = {coin: make_trades(index) for index, coin in enumerate(COINS)}
        self.zip_overrides: dict[str, bytes] = {}
        self.rest_skip: set[tuple[str, str]] = set()
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.funding: dict[str, list[bytes]] = {}
        self.rest5: dict[str, dict[int, dict[str, Any]]] = {}
        self.rest1h: dict[str, dict[int, dict[str, Any]]] = {}
        self.truth: dict[str, dict[int, dict[str, Any]]] = {}
        for coin in COINS:
            self.truth[coin] = expected_bars(self.trades[coin])
            self.build_coin(coin)
        self.entries: list[dict[str, Any]] = []
        self.agg_sha: dict[str, str] = {}
        self.manifest_sha = ""
        self.dataset_hash = ""
        self.rest_sha = ""
        self.write()

    def build_coin(self, coin: str) -> None:
        truth = self.truth[coin]
        by_bar: dict[int, list[list[str]]] = {}
        for row in self.trades[coin]:
            by_bar.setdefault(int(row[5]) // MS_5M * MS_5M, []).append(row)
        for group in by_bar.values():
            group.sort(key=lambda row: (int(row[5]), int(row[0])))
        partial_first = expected_bars([by_bar[GAP[0]][0]])[GAP[0]]  # the trades before 19:59:11 only
        partial_last = expected_bars([by_bar[GAP[-1]][-1]])[GAP[-1]]  # the trades after 21:13 only
        price = partial_first["c"]
        flat = {"o": price, "h": price, "l": price, "c": price, "v": 0, "qv": 0, "n": 0, "tbv": 0}
        five: list[dict[str, Any]] = []
        last_close = Decimal(0)
        for position, t in enumerate(range(DAY - MS_1D, DAY + 2 * MS_1D, MS_5M)):
            if not DAY <= t < DAY + MS_1D:
                values = filler(position)
            elif t == GAP[0]:
                values = partial_first
            elif t == GAP[-1]:
                values = partial_last
            elif t in FLAT:
                values = flat
            elif t in truth:
                values = truth[t]
            else:
                values = {
                    "o": last_close,
                    "h": last_close,
                    "l": last_close,
                    "c": last_close,
                    "v": 0,
                    "qv": 0,
                    "n": 0,
                    "tbv": 0,
                }
            five.append({"t": t, **values})
            last_close = values["c"]
        hours: list[dict[str, Any]] = []
        for start in range(0, len(five), 12):
            group = five[start : start + 12]
            values = aggregate(group)
            if group[0]["t"] in HOURS[1:]:  # the partial 1h rows of the archive hole
                values = {**values, "v": values["v"] + Decimal("12.5"), "qv": values["qv"] + Decimal("1250.5")}
            hours.append({"t": group[0]["t"], **values})
        days = [{"t": five[start]["t"], **aggregate(five[start : start + 288])} for start in range(0, len(five), 288)]
        self.rows[lock.perp_path(coin, "5m")] = five
        self.rows[lock.perp_path(coin, "1h")] = hours
        self.rows[lock.perp_path(coin, "1d")] = days
        self.funding[coin] = [
            json.dumps({"t": DAY + k * 8 * MS_1H, "rate": 0.0001, "intervalHours": 8}, separators=(",", ":")).encode()
            + b"\n"
            for k in range(3)
        ]
        by_t = {row["t"]: row for row in five}
        self.rest5[coin] = {}
        for i in range(24):  # 19:45 to 21:40
            t = GAP[0] - 2 * MS_5M + i * MS_5M
            if t in GAP:
                bar = truth[t]
                scaled = {key: bar[key] * Decimal("0.9") for key in ("v", "qv", "tbv")}
                self.rest5[coin][t] = {**bar, **scaled, "n": bar["n"] * 9 // 10}
            else:
                self.rest5[coin][t] = {key: by_t[t][key] for key in FIELDS}
        self.rest1h[coin] = {
            row["t"]: {key: row[key] for key in FIELDS}
            for row in hours
            if DAY + 18 * MS_1H <= row["t"] <= DAY + 22 * MS_1H
        }

    def edit_row(self, relative: str, t: int, **changes: Any) -> None:
        for row in self.rows[relative]:
            if row["t"] == t:
                row.update(changes)
                return
        raise AssertionError(f"no row at {t} in {relative}")

    def put(self, relative: str, lines: list[bytes], first: int, last: int) -> None:
        payload = gz(lines)
        path = self.e2x / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        kind, symbol, name = relative.split("/")
        self.entries.append(
            {
                "path": relative,
                "kind": kind,
                "symbol": symbol,
                "interval": name.split(".")[0],
                "rowCount": len(lines),
                "startMs": first,
                "endMs": last,
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )

    def write_manifest(self, *, indent: int = 2, drop: str | None = None) -> None:
        entries = [entry for entry in self.entries if entry["path"] != drop]
        manifest = {
            "version": 1,
            "generatedAt": "2026-12-18T10:13:00.000Z",
            "commit": "test",
            "label": "déjà vu",
            "holdoutA": {"perpIntradayEnd": "2022-01-01T00:00:00.000Z", "perpDailyEnd": "2020-01-01T00:00:00.000Z"},
            "files": entries,
            "datasetHash": exporter_hash([entry["sha256"] for entry in entries]),
        }
        raw = (json.dumps(manifest, indent=indent, ensure_ascii=False) + "\n").encode("utf-8")
        (self.e2x / "manifest.json").write_bytes(raw)
        self.manifest_sha = hashlib.sha256(raw).hexdigest()
        self.dataset_hash = manifest["datasetHash"]

    def write(self) -> None:
        if self.e2x.exists():
            shutil.rmtree(self.e2x)
        self.entries = []
        for coin in COINS:
            for interval in ("5m", "1h", "1d"):
                relative = lock.perp_path(coin, interval)
                rows = self.rows[relative]
                self.put(relative, [line_of(row["t"], row) for row in rows], rows[0]["t"], rows[-1]["t"])
            lines = self.funding[coin]
            self.put(lock.funding_path(coin), lines, json.loads(lines[0])["t"], json.loads(lines[-1])["t"])
        self.write_manifest()
        for coin in COINS:
            payload = self.zip_overrides.get(coin) or zip_of(self.trades[coin])
            (self.agg / repair.AGGTRADES_NAME.format(coin=coin)).write_bytes(payload)
            self.agg_sha[coin] = hashlib.sha256(payload).hexdigest()
        lines_text = []
        for coin in COINS:
            for interval, source, step in (("5m", self.rest5[coin], MS_5M), ("1h", self.rest1h[coin], MS_1H)):
                if (coin, interval) in self.rest_skip:
                    continue
                klines = [kline(t, values, step) for t, values in sorted(source.items())]
                lines_text.append(f"{coin} {interval} {json.dumps(klines)}")
        raw = ("\n".join(lines_text) + "\n").encode()
        self.rest.write_bytes(raw)
        self.rest_sha = hashlib.sha256(raw).hexdigest()

    def pins(self) -> dict[str, Any]:
        return {
            "coins": COINS,
            "e2x_dataset_hash": self.dataset_hash,
            "e2x_manifest_sha256": self.manifest_sha,
            "aggtrades_sha256": dict(self.agg_sha),
            "rest_sha256": self.rest_sha,
        }


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path / "world")


def call(world: World, out: Path, log: Path, commit: str = COMMIT, **override: Any) -> dict[str, Any]:
    return repair.repair(world.e2x, world.agg, world.rest, out, log, commit, **{**world.pins(), **override})


def refuse(world: World, tmp_path: Path, match: str, **override: Any) -> None:
    """The run refuses with `match`, and nothing was written beside the world: no output folder, no log."""
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    with pytest.raises(repair.RepairRefusal, match=match):
        call(world, out, log, **override)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["world"]


def tables(export: trust.Export, coin: str) -> dict[str, trust.Table]:
    return {
        interval: trust.dedupe(trust.read_table(export, lock.perp_path(coin, interval), trust.KLINE_FIELDS))
        for interval in ("5m", "1h", "1d")
    }


# ---------------------------------------------------------------------------
# The pins, js_number, the bars, the manifest writer
# ---------------------------------------------------------------------------


def test_the_pins_are_the_ones_of_the_brief() -> None:
    assert repair.E2X_DATASET_HASH == "281ddad23113b5b196443e2479be8042adf113b696b5ecc221b013223f68975e"
    assert repair.E2X_MANIFEST_SHA256 == "156ec294d016ead41a79e1f07f5b638f4a4281b54579fa570ebc9424f1d7c6d8"
    assert repair.REST_SHA256 == "d58b0aa4f2bf0e330aea5b2b56962d01dafd4bcb81ed1b23c12d139b01655e25"
    assert list(repair.AGGTRADES_SHA256) == list(lock.SIGNAL_COINS)
    assert repair.AGGTRADES_SHA256["BTCUSDT"] == "2911e8337d4203f706ae5fddb8ed9064c129cc7c6c11360cde22a6e6b23b6f6a"
    assert repair.AGGTRADES_SHA256["XRPUSDT"] == "5c1f9e0642455d276b9dd5df8ce510e14e0de6dc23ab728cbf63415b03e52fd9"
    assert repair.AGGTRADES_SHA256["LINKUSDT"] == "77e2cff8064e931d1f26e87cd99b4ad00fe4e82c1fab53c474e43f92727233a4"
    assert all(len(sha) == 64 for sha in repair.AGGTRADES_SHA256.values())
    assert len(repair.GAP_5M_MS) == 16
    assert repair.GAP_5M_MS[0] == 1730145300000
    assert repair.GAP_5M_MS[-1] == 1730149800000
    assert repair.PARTIAL_5M_MS == (1730145300000, 1730149800000)
    assert len(repair.FLAT_5M_MS) == 14
    assert repair.FLAT_5M_MS[0] == 1730145600000
    assert repair.FLAT_5M_MS[-1] == 1730149500000
    assert repair.HOURS_MS == (1730142000000, 1730145600000, 1730149200000)
    assert repair.DAY_MS == 1730073600000
    assert repair.CALIBRATION_BARS == 270 == 288 - 16 - 2
    assert repair.GAP_5M_MS == GAP and repair.FLAT_5M_MS == FLAT


JS_NUMBERS = [
    (69389, "69389"),
    (0, "0"),
    (-0.0, "0"),
    (2**60, "1152921504606847000"),
    (0.1, "0.1"),
    (Decimal("384850459.0395"), "384850459.0395"),
    (Decimal("0.00001"), "0.00001"),
    (Decimal("0.000055"), "0.000055"),
    (Decimal("0.000001"), "0.000001"),
    (Decimal("1E-7"), "1e-7"),
    (Decimal("1.5E-7"), "1.5e-7"),
    (1e21, "1e+21"),
    (1.5e300, "1.5e+300"),
    (123456789012345680000.0, "123456789012345680000"),
    (-2.5, "-2.5"),
    (Decimal("69605.80"), "69605.8"),
    (5.0, "5"),
]


@pytest.mark.parametrize(("value", "text"), JS_NUMBERS)
def test_js_number_writes_a_double_as_javascript_does(value: Any, text: str) -> None:
    assert repair.js_number(value) == text


def test_js_number_refuses_a_non_finite_number() -> None:
    with pytest.raises(ValueError, match="non-finite"):
        repair.js_number(float("nan"))
    with pytest.raises(ValueError, match="non-finite"):
        repair.js_number(float("inf"))


REAL_LINES = (
    '{"t":1730145600000,"o":69605.8,"h":69691.1,"l":69389,"c":69500,"v":5536.706,'
    '"qv":384850459.0395,"n":77957,"tbv":2912.252}',
    '{"t":1730149800000,"o":69650,"h":69656.2,"l":69640.7,"c":69650,"v":32.637,"qv":2273137.0407,"n":625,"tbv":7.234}',
    '{"t":1730145600000,"o":2505.93,"h":2516.49,"l":2504.13,"c":2516.41,"v":47283.244,'
    '"qv":118707131.60361,"n":61637,"tbv":30567.553}',
    '{"t":1730145600000,"o":596.57,"h":599.26,"l":596.46,"c":598.17,"v":25872.69,'
    '"qv":15465466.351,"n":25774,"tbv":12479.11}',
    '{"t":1730145600000,"o":176.35,"h":176.55,"l":175.63,"c":176.31,"v":281143,'
    '"qv":49498217.883,"n":30107,"tbv":131539}',
    '{"t":1730145600000,"o":0.5174,"h":0.5192,"l":0.517,"c":0.5185,"v":9686296.5,'
    '"qv":5018035.81503,"n":11086,"tbv":4606808.4}',
    '{"t":1730145600000,"o":0.3422,"h":0.3437,"l":0.341,"c":0.3426,"v":8652225,'
    '"qv":2961455.8454,"n":10150,"tbv":4249564}',
    '{"t":1730149500000,"o":69566.1,"h":69566.1,"l":69566.1,"c":69566.1,"v":0,"qv":0,"n":0,"tbv":0}',
)


@pytest.mark.parametrize("text", REAL_LINES)
def test_a_real_e2x_line_is_reproduced_byte_for_byte(text: str) -> None:
    row = json.loads(text, parse_float=Decimal)
    assert repair._line_text(row["t"], row) == text.encode()


def test_bar_building_goes_by_time_then_id_with_exact_decimal_sums() -> None:
    base = DAY + 20 * MS_1H  # 20:00
    rows = [
        ["8", "100.10", "0.1", "80", "80", str(base + 1000), "false"],
        ["9", "100.20", "0.2", "81", "82", str(base + 2000), "true"],
        ["10", "100.30", "0.3", "83", "87", str(base + 299_999), "false"],
        ["11", "100.40", "0.4", "88", "88", str(base + 300_000), "true"],  # exactly 20:05:00.000
        ["12", "100.50", "0.5", "89", "90", str(base + 300_500), "false"],
        ["21", "50.5", "0.7", "300", "300", str(base + 600_000), "false"],  # a tie of transact_time, id 21 listed first
        ["20", "49.5", "0.6", "299", "299", str(base + 600_000), "true"],
    ]
    assert 0.1 + 0.2 + 0.3 != 0.6  # the case where float sums differ in the last digit
    built = repair.build_bars(zip_of(rows))
    assert sorted(built.bars) == [base, base + MS_5M, base + 2 * MS_5M]
    assert built.duplicates == 0 and built.trades == 7
    first, second, third = (built.bars[base + k * MS_5M] for k in range(3))
    assert (first.o, first.h, first.l, first.c) == (
        Decimal("100.10"),
        Decimal("100.30"),
        Decimal("100.10"),
        Decimal("100.30"),
    )
    assert first.v == Decimal("0.6") and repr(first.v) == "Decimal('0.6')"
    assert first.qv == Decimal("60.14")
    assert first.n == 1 + 2 + 5
    assert first.tbv == Decimal("0.4")  # only the false rows
    # the trade at 20:05:00.000 is in the 20:05 bar, the one at 20:04:59.999 in the 20:00 bar
    assert (second.o, second.c, second.v, second.n, second.tbv) == (
        Decimal("100.40"),
        Decimal("100.50"),
        Decimal("0.9"),
        3,
        Decimal("0.5"),
    )
    assert second.qv == Decimal("90.41")
    # the tie is ordered by id: id 20 opens, id 21 closes
    assert (third.o, third.c, third.h, third.l) == (Decimal("49.5"), Decimal("50.5"), Decimal("50.5"), Decimal("49.5"))
    assert third.v == Decimal("1.3") and third.qv == Decimal("65.05") and third.n == 2 and third.tbv == Decimal("0.7")


def test_a_later_transact_time_with_a_smaller_id_closes_the_bar() -> None:
    base = DAY + 20 * MS_1H  # 20:00
    rows = [
        ["31", "10.0", "0.1", "310", "310", str(base + 1000), "false"],  # the earliest time, the largest id
        ["30", "20.0", "0.2", "300", "300", str(base + 2000), "true"],
        ["29", "15.0", "0.3", "290", "290", str(base + 3000), "false"],  # the latest time, the smallest id
    ]
    built = repair.build_bars(zip_of(rows))
    assert sorted(built.bars) == [base]
    bar = built.bars[base]
    # time first: o is the price of the earliest time and c the price of the latest time, whatever the ids say
    assert (bar.o, bar.c) == (Decimal("10.0"), Decimal("15.0"))
    assert (bar.h, bar.l) == (Decimal("20.0"), Decimal("10.0"))
    assert bar.v == Decimal("0.6") and bar.n == 3
    reversed_built = repair.build_bars(zip_of(rows[::-1]))
    assert reversed_built.bars == built.bars


def test_an_equal_duplicate_row_counts_once() -> None:
    rows = make_trades(0)
    single = repair.build_bars(zip_of(rows))
    doubled = repair.build_bars(zip_of([*rows, list(rows[7]), list(rows[500])]))
    assert doubled.duplicates == 2
    assert doubled.trades == single.trades
    assert doubled.bars == single.bars


def test_the_agg_trade_id_must_be_contiguous_over_the_window() -> None:
    window = (GAP[0], GAP[-1] + MS_5M)
    assert repair.build_bars(zip_of(make_trades(0)), window=window).window_trades > 0
    with pytest.raises(repair.RepairRefusal, match="not contiguous"):
        repair.build_bars(zip_of(make_trades(0, jump=(245, 5))), window=window)
    with pytest.raises(repair.RepairRefusal, match="not contiguous"):  # the hole at 21:10, the last bar of the window
        repair.build_bars(zip_of(make_trades(0, jump=(254, 5))), window=window)
    with pytest.raises(repair.RepairRefusal, match="outside the day"):
        repair.build_bars(zip_of(make_trades(0)), day_ms=DAY + MS_1D)


MANIFEST_TEXT = """{
  "version": 1,
  "generatedAt": "2026-12-05T00:00:00.000Z",
  "holdoutA": {
    "perpIntradayEnd": "2022-01-01T00:00:00.000Z",
    "perpDailyEnd": "2020-01-01T00:00:00.000Z"
  },
  "symbols": [],
  "label": "Zürich, déjà vu",
  "files": [
    {
      "path": "perp/BTCUSDT/5m.jsonl.gz",
      "rowCount": 3,
      "startMs": 1,
      "endMs": 3,
      "sha256": "aa"
    }
  ],
  "datasetHash": "bb"
}
"""


def test_the_manifest_writer_reproduces_the_exporters_form() -> None:
    assert repair.render_manifest(json.loads(MANIFEST_TEXT)) == MANIFEST_TEXT
    other = json.dumps(json.loads(MANIFEST_TEXT), indent=4, ensure_ascii=False) + "\n"
    assert repair.render_manifest(json.loads(other)) == MANIFEST_TEXT != other


# ---------------------------------------------------------------------------
# The repair
# ---------------------------------------------------------------------------


def test_the_repair_changes_exactly_20_rows_per_coin(world: World, tmp_path: Path, unlock: list[Path]) -> None:
    out, log = tmp_path / "e2xr", tmp_path / "repair-log.json"
    record = call(world, out, log)
    unlock.append(out)
    assert record["changed_rows_per_coin"] == 20 and record["changed_rows_total"] == 40
    export_in = trust.load_export(world.e2x, "E2X")
    export_out = trust.load_export(out, "E2Xr", dataset_hash=record["output"]["dataset_hash"])
    for relative in export_out.entries:
        trust.read_table(export_out, relative, ())
    for coin in COINS:
        truth = world.truth[coin]
        new_lines: dict[str, dict[int, bytes]] = {}
        for interval, changed in (("5m", GAP), ("1h", HOURS), ("1d", (DAY,))):
            relative = lock.perp_path(coin, interval)
            before, after = read_lines(world.e2x / relative), read_lines(out / relative)
            assert len(before) == len(after)
            differing = [json.loads(b)["t"] for b, a in zip(before, after, strict=True) if b != a]
            assert differing == list(changed)  # every other line keeps its original bytes
            new_lines[interval] = {json.loads(line)["t"]: line for line in after}
        funding = lock.funding_path(coin)
        assert (out / funding).read_bytes() == (world.e2x / funding).read_bytes()
        # the 5m rows are the aggTrades bars, the 1h and 1d rows their aggregates as written
        for t in GAP:
            assert new_lines["5m"][t] == line_of(t, truth[t])
        five = {json.loads(line)["t"]: parse(line) for line in read_lines(out / lock.perp_path(coin, "5m"))}
        for hour in HOURS:
            wanted = aggregate([five[hour + k * MS_5M] for k in range(12)])
            assert {key: parse(new_lines["1h"][hour])[key] for key in FIELDS} == wanted
        day = aggregate([five[DAY + k * MS_5M] for k in range(288)])
        assert {key: parse(new_lines["1d"][DAY])[key] for key in FIELDS} == day
        # T8 held two disagreements before the repair and none after it, and the T9 condition holds
        before_tables, after_tables = tables(export_in, coin), tables(export_out, coin)
        assert sorted(trust.aggregate_disagreements(before_tables["5m"], before_tables["1h"], MS_1H)) == [
            HOURS[1],
            HOURS[2],
        ]
        assert trust.aggregate_disagreements(after_tables["5m"], after_tables["1h"], MS_1H) == {}
        assert trust.aggregate_disagreements(after_tables["5m"], after_tables["1d"], MS_1D) == {}
        for hour in HOURS:
            assert after_tables["1h"].cols["v"][after_tables["1h"].t == hour][0] > 0
        # T6 and T6b would report exactly the times the log lists
        expected = record["coins"][coin]["expected_t6_differing_times"]
        for interval in ("5m", "1h", "1d"):
            report = trust.compare_tables(
                after_tables[interval], before_tables[interval], window=(None, None), fields=trust.KLINE_FIELDS
            )
            assert report["differing_times"] == expected[interval]
            assert report["rows_only_export"] == 0 and report["rows_only_reference"] == 0
        assert expected == {"5m": list(GAP), "1h": list(HOURS), "1d": [DAY]}
        assert record["coins"][coin]["expected_t6b_differing_times"] == {"1h": list(HOURS), "1d": [DAY]}
    # the manifest: 6 changed hashes, the rest as it was, the new hash by the exporter's rule, `repair` last
    manifest_in = json.loads((world.e2x / "manifest.json").read_text(encoding="utf-8"))
    manifest_out = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert list(manifest_out)[-1] == "repair"
    assert manifest_out["repair"] == {"of": world.dataset_hash, "script": "horizon/v1/repair.py", "commit": COMMIT}
    assert {key: value for key, value in manifest_out.items() if key not in ("files", "datasetHash", "repair")} == {
        key: value for key, value in manifest_in.items() if key not in ("files", "datasetHash")
    }
    assert manifest_out["datasetHash"] == run.dataset_hash([entry["sha256"] for entry in manifest_out["files"]])
    assert manifest_out["datasetHash"] == exporter_hash([entry["sha256"] for entry in manifest_out["files"]])
    changed = 0
    for old, new in zip(manifest_in["files"], manifest_out["files"], strict=True):
        assert {key: value for key, value in old.items() if key != "sha256"} == {
            key: value for key, value in new.items() if key != "sha256"
        }
        changed += old["sha256"] != new["sha256"]
    assert changed == 6
    assert (out / "manifest.json").read_bytes() == repair.render_manifest(manifest_out).encode("utf-8")
    assert record["output"]["manifest_sha256"] == hashlib.sha256((out / "manifest.json").read_bytes()).hexdigest()
    assert record["output"]["file_sha256"] == {entry["path"]: entry["sha256"] for entry in manifest_out["files"]}


def test_the_log_holds_the_inputs_the_rows_and_the_comparisons(
    world: World, tmp_path: Path, unlock: list[Path]
) -> None:
    out, log = tmp_path / "e2xr", tmp_path / "repair-log.json"
    record = call(world, out, log)
    unlock.append(out)
    assert json.loads(log.read_text(encoding="utf-8")) == record
    assert log.read_text(encoding="utf-8") == run.dumps(record) + "\n"
    assert stat.S_IMODE(log.stat().st_mode) == 0o444
    for path in [out, *out.rglob("*")]:
        assert not stat.S_IMODE(path.stat().st_mode) & 0o222, path
    assert record["commit"] == COMMIT and record["git_how"] == "git" and record["tree_clean"] is True
    banner = record["banner"]
    assert banner == run.make_banner("repair", FIXED_GIT)
    assert banner["command"] == "repair"
    assert banner["lock_digest"] == lock.lock_digest()
    assert banner["git_commit"] == COMMIT and banner["git_how"] == "git" and banner["tree_clean"] is True
    assert banner["numpy"] == np.__version__ and banner["pandas"] == pd.__version__
    assert record["package_sha256"] == lock.package_sha256()
    assert "repair.py" in record["package_sha256"]
    assert record["bounds"]["relative_difference"] == "(rest - new) / new, per field, signed"
    started = dt.datetime.fromisoformat(record["started_utc"])
    assert started.tzinfo is not None and started <= dt.datetime.fromisoformat(record["ended_utc"])
    assert record["inputs"]["e2x_dataset_hash"] == world.dataset_hash
    assert record["inputs"]["e2x_manifest_sha256"] == world.manifest_sha
    assert record["inputs"]["aggtrades_sha256"] == world.agg_sha
    assert record["inputs"]["rest_sha256"] == world.rest_sha
    for coin in COINS:
        entry = record["coins"][coin]
        assert entry["duplicate_rows_dropped"] == 0
        calibration = entry["calibration"]
        assert calibration["bars"] == 270 and calibration["zero_volume_bars"] == 2
        assert calibration["max_volume_difference"] == 0.0 and calibration["max_price_difference"] == 0.0
        assert set(calibration["unjudged"]) == {"n", "qv", "tbv"}
        assert [row["t"] for row in entry["changed_rows"]["5m"]] == list(GAP)
        assert [row["t"] for row in entry["changed_rows"]["1h"]] == list(HOURS)
        assert [row["t"] for row in entry["changed_rows"]["1d"]] == [DAY]
        originals = {json.loads(line)["t"]: line for line in read_lines(world.e2x / lock.perp_path(coin, "5m"))}
        for row in entry["changed_rows"]["5m"]:
            assert row["before"] == originals[row["t"]].decode().rstrip("\n")
            assert isinstance(row["after"], str) and row["after"].startswith(f'{{"t":{row["t"]},')
        rest5 = entry["rest_comparison"]["5m"]
        assert [row["t"] for row in rest5] == list(GAP)
        assert all(row["relative_difference"]["v"] == pytest.approx(-0.1) for row in rest5)
        assert [row["t"] for row in entry["rest_comparison"]["1h"]] == list(HOURS)
        assert all(row["rest"] is not None for row in entry["rest_comparison"]["1h"])


def test_an_equal_duplicate_row_is_logged_and_the_repair_goes_on(
    world: World, tmp_path: Path, unlock: list[Path]
) -> None:
    rows = world.trades["BTCUSDT"]
    world.trades["BTCUSDT"] = [*rows, list(rows[400])]
    world.write()
    out = tmp_path / "e2xr"
    record = call(world, out, tmp_path / "log.json")
    unlock.append(out)
    assert record["coins"]["BTCUSDT"]["duplicate_rows_dropped"] == 1
    assert record["coins"]["ETHUSDT"]["duplicate_rows_dropped"] == 0


def test_two_runs_give_identical_folder_bytes(world: World, tmp_path: Path, unlock: list[Path]) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    call(world, first, tmp_path / "first.log.json")
    call(world, second, tmp_path / "second.log.json")
    unlock.extend([first, second])
    names = sorted(str(path.relative_to(first)) for path in first.rglob("*"))
    assert names == sorted(str(path.relative_to(second)) for path in second.rglob("*"))
    assert sum((first / name).is_file() for name in names) == 9  # 4 files per coin and the manifest
    for name in names:
        left, right = first / name, second / name
        assert left.is_dir() == right.is_dir()
        if left.is_file():
            assert left.read_bytes() == right.read_bytes(), name


def test_every_gzip_file_written_has_a_zero_mtime_field(world: World, tmp_path: Path, unlock: list[Path]) -> None:
    out = tmp_path / "e2xr"
    call(world, out, tmp_path / "repair-log.json")
    unlock.append(out)
    written = sorted(out.rglob("*.gz"))
    assert len(written) == 4 * len(COINS)  # 5m, 1h, 1d and funding of each coin
    for path in written:
        raw = path.read_bytes()
        assert raw[:2] == b"\x1f\x8b", path
        assert raw[4:8] == b"\x00\x00\x00\x00", path  # the gzip MTIME field


# ---------------------------------------------------------------------------
# Refusals (each one: nothing written, no log)
# ---------------------------------------------------------------------------


def test_an_output_folder_that_exists_is_refused(world: World, tmp_path: Path) -> None:
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    out.mkdir()
    with pytest.raises(repair.RepairRefusal, match="--out exists"):
        call(world, out, log)
    assert list(out.iterdir()) == [] and not log.exists()


def test_a_log_file_that_exists_is_refused(world: World, tmp_path: Path) -> None:
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    log.write_text("old")
    with pytest.raises(repair.RepairRefusal, match="--log exists"):
        call(world, out, log)
    assert not out.exists() and log.read_text() == "old"


def test_an_output_inside_an_input_folder_is_refused(world: World, tmp_path: Path) -> None:
    log = tmp_path / "out.log.json"
    with pytest.raises(repair.RepairRefusal, match="--out is inside --e2x"):
        call(world, world.e2x / "e2xr", log)
    with pytest.raises(repair.RepairRefusal, match="--out is inside --aggtrades"):
        call(world, world.agg / "e2xr", log)
    with pytest.raises(repair.RepairRefusal, match="--log is inside --e2x"):
        call(world, tmp_path / "out", world.e2x / "log.json")
    assert not (world.e2x / "e2xr").exists() and not (world.agg / "e2xr").exists() and not (tmp_path / "out").exists()
    assert not (world.e2x / "log.json").exists() and not log.exists()


def test_a_log_inside_the_output_folder_is_refused(world: World, tmp_path: Path) -> None:
    out = tmp_path / "out"
    with pytest.raises(repair.RepairRefusal, match="--log"):
        call(world, out, out / "log.json")
    assert not out.exists()


def test_a_manifest_pin_mismatch_is_refused(world: World, tmp_path: Path) -> None:
    refuse(world, tmp_path, "sha256 of manifest.json is not the one on record", e2x_manifest_sha256="0" * 64)
    refuse(world, tmp_path, "datasetHash is not the one on record", e2x_dataset_hash="0" * 64)


def test_a_data_file_with_another_hash_than_its_manifest_is_refused(world: World, tmp_path: Path) -> None:
    (world.e2x / lock.perp_path("BTCUSDT", "1h")).write_bytes(gz([b'{"t":1}\n']))
    refuse(world, tmp_path, "sha256 its manifest")


def test_manifest_paths_unlike_the_file_set_are_refused(world: World, tmp_path: Path) -> None:
    world.write_manifest(drop=lock.funding_path("ETHUSDT"))
    refuse(world, tmp_path, "manifest's paths")


def test_a_manifest_the_writer_cannot_reproduce_is_refused(world: World, tmp_path: Path) -> None:
    world.write_manifest(indent=4)
    refuse(world, tmp_path, "manifest writer")


def test_a_rest_file_with_another_hash_is_refused(world: World, tmp_path: Path) -> None:
    refuse(world, tmp_path, "REST file does not have its pinned sha256", rest_sha256="0" * 64)


def test_a_missing_rest_line_is_refused(world: World, tmp_path: Path) -> None:
    world.rest_skip = {("ETHUSDT", "1h")}
    world.write()
    refuse(world, tmp_path, "no 1h line for ETHUSDT")


def test_a_zip_with_another_hash_than_its_pin_is_refused(world: World, tmp_path: Path) -> None:
    refuse(world, tmp_path, "pinned sha256", aggtrades_sha256={**world.agg_sha, "BTCUSDT": "0" * 64})


def test_a_zip_with_two_members_is_refused(world: World, tmp_path: Path) -> None:
    world.zip_overrides["BTCUSDT"] = zip_of(world.trades["BTCUSDT"], extra_member=True)
    world.write()
    refuse(world, tmp_path, "exactly one file")


def test_a_csv_header_unlike_the_given_one_is_refused(world: World, tmp_path: Path) -> None:
    world.zip_overrides["BTCUSDT"] = zip_of(world.trades["BTCUSDT"], header=HEADER.replace(",quantity", ",qty"))
    world.write()
    refuse(world, tmp_path, "header")


def test_a_duplicate_id_with_different_fields_is_refused(world: World, tmp_path: Path) -> None:
    rows = world.trades["BTCUSDT"]
    world.trades["BTCUSDT"] = [*rows, [rows[10][0], "999.99", *rows[10][2:]]]
    world.write()
    refuse(world, tmp_path, "occurs twice with different fields")


def test_a_bad_is_buyer_maker_is_refused(world: World, tmp_path: Path) -> None:
    world.trades["BTCUSDT"][10][6] = "maybe"
    world.write()
    refuse(world, tmp_path, "is_buyer_maker")


def test_an_empty_gap_bar_is_refused(world: World, tmp_path: Path) -> None:
    world.trades["BTCUSDT"] = make_trades(0, drop_bars=(245,))
    world.write()
    refuse(world, tmp_path, "no trade in aggTrades")


def test_a_gap_in_the_agg_trade_id_is_refused(world: World, tmp_path: Path) -> None:
    world.trades["ETHUSDT"] = make_trades(1, jump=(245, 5))
    world.write()
    refuse(world, tmp_path, "not contiguous")


def test_a_gap_in_the_agg_trade_id_at_the_21_10_bar_is_refused(world: World, tmp_path: Path) -> None:
    assert DAY + 254 * MS_5M == GAP[-1]  # bar 254 of the day is 21:10, the last bar of the gap
    world.trades["BTCUSDT"] = make_trades(0, jump=(254, 5))
    world.write()
    refuse(world, tmp_path, "not contiguous")


def test_a_flat_row_with_volume_is_refused(world: World, tmp_path: Path) -> None:
    world.edit_row(lock.perp_path("BTCUSDT", "5m"), FLAT[3], v=Decimal(1))
    world.write()
    refuse(world, tmp_path, "flat 5m row")


def test_a_flat_row_with_a_moving_price_is_refused(world: World, tmp_path: Path) -> None:
    world.edit_row(lock.perp_path("BTCUSDT", "5m"), FLAT[3], h=Decimal("999.5"))
    world.write()
    refuse(world, tmp_path, "flat 5m row")


def test_a_partial_row_that_is_not_partial_is_refused(world: World, tmp_path: Path) -> None:
    world.edit_row(lock.perp_path("BTCUSDT", "5m"), PARTIAL[0], v=Decimal(1_000_000))
    world.write()
    refuse(world, tmp_path, "not a partial row")


def test_a_1h_row_unlike_rest_is_refused(world: World, tmp_path: Path) -> None:
    relative = lock.perp_path("ETHUSDT", "1h")
    row = next(row for row in world.rows[relative] if row["t"] == HOURS[1])
    world.edit_row(relative, HOURS[1], v=row["v"] + 1)
    world.write()
    refuse(world, tmp_path, "unlike the REST row in v")


def test_a_1d_row_with_a_disagreement_before_the_repair_is_refused(world: World, tmp_path: Path) -> None:
    relative = lock.perp_path("BTCUSDT", "1d")
    row = next(row for row in world.rows[relative] if row["t"] == DAY)
    world.edit_row(relative, DAY, v=row["v"] + 5)
    world.write()
    refuse(world, tmp_path, "disagrees with its 5m bars")


def test_a_null_field_in_the_day_is_refused(world: World, tmp_path: Path) -> None:
    world.edit_row(lock.perp_path("BTCUSDT", "5m"), DAY + 10 * MS_5M, qv=None)
    world.write()
    refuse(world, tmp_path, "null or non-numeric qv")


def test_a_day_without_one_of_its_rows_is_refused(world: World, tmp_path: Path) -> None:
    relative = lock.perp_path("BTCUSDT", "1h")
    world.rows[relative] = [row for row in world.rows[relative] if row["t"] != DAY + 5 * MS_1H]
    world.write()
    refuse(world, tmp_path, "every bar of the day exactly once")


def test_a_calibration_bar_over_the_screen_is_refused(world: World, tmp_path: Path) -> None:
    world.edit_row(lock.perp_path("BTCUSDT", "5m"), DAY + 10 * MS_5M, v=Decimal(1000))
    world.write()
    refuse(world, tmp_path, "over the screen")


def test_a_calibration_price_over_the_screen_is_refused(world: World, tmp_path: Path) -> None:
    relative = lock.perp_path("ETHUSDT", "5m")
    row = next(row for row in world.rows[relative] if row["t"] == DAY + 10 * MS_5M)
    world.edit_row(relative, DAY + 10 * MS_5M, h=row["h"] * Decimal("1.01"))
    world.write()
    refuse(world, tmp_path, "over the screen")


def test_a_zero_volume_bar_with_trades_is_refused(world: World, tmp_path: Path) -> None:
    world.trades["BTCUSDT"] = make_trades(0, extra=((197, 10_100, 500),))
    world.write()
    refuse(world, tmp_path, "has trades in aggTrades")


def test_a_commit_unlike_git_state_is_refused(world: World, tmp_path: Path) -> None:
    refuse(world, tmp_path, "--commit", commit="f" * 40)


def test_a_tree_that_is_not_clean_is_refused(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "git_state", lambda *args, **kwargs: {**FIXED_GIT, "clean": False})
    refuse(world, tmp_path, "not clean")
    monkeypatch.setattr(
        run, "git_state", lambda *args, **kwargs: {**FIXED_GIT, "clean": False, "how": "attested by environment"}
    )
    refuse(world, tmp_path, "HORIZON_TREE_CLEAN")


def test_a_git_state_that_cannot_be_read_is_refused(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unknown(*args: object, **kwargs: object) -> dict[str, Any]:
        raise run.Refusal("the git commit is unknown: there is no .git and HORIZON_GIT_HEAD is not set")

    monkeypatch.setattr(run, "git_state", unknown)
    refuse(world, tmp_path, "the git commit is unknown")


# ---------------------------------------------------------------------------
# A failing check after the writing
# ---------------------------------------------------------------------------


def test_a_failing_post_write_check_removes_the_output_and_writes_no_log(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    seen: list[bool] = []

    def forced(path: Path, *args: object, **kwargs: object) -> None:
        seen.append(path.is_dir() and (path / "manifest.json").is_file())
        raise repair.RepairRefusal("forced")

    monkeypatch.setattr(repair, "_post_write_checks", forced)
    with pytest.raises(repair.RepairRefusal, match="forced"):
        call(world, out, log)
    assert seen == [True]  # the folder was written when the check ran
    assert not out.exists() and not log.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["world"]


def test_a_real_defect_in_the_written_output_is_caught_and_removed(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    original = repair._write_output

    def corrupting(path: Path, results: Any, manifest_text: str) -> None:
        original(path, results, manifest_text)
        funding = path / lock.funding_path("BTCUSDT")
        funding.write_bytes(funding.read_bytes() + b"x")

    monkeypatch.setattr(repair, "_write_output", corrupting)
    with pytest.raises(repair.RepairRefusal, match="sha256 its manifest"):
        call(world, out, log)
    assert not out.exists() and not log.exists()


def test_a_failure_while_writing_removes_the_output(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, log = tmp_path / "out", tmp_path / "out.log.json"

    def failing(path: Path, results: Any, manifest_text: str) -> None:
        (path / "partial").write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(repair, "_write_output", failing)
    with pytest.raises(OSError, match="disk full"):
        call(world, out, log)
    assert not out.exists() and not log.exists()


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def argv(world: World, out: Path, log: Path) -> list[str]:
    return [
        "--e2x",
        str(world.e2x),
        "--aggtrades",
        str(world.agg),
        "--rest",
        str(world.rest),
        "--out",
        str(out),
        "--log",
        str(log),
        "--commit",
        COMMIT,
    ]


def test_main_refuses_with_exit_2_and_a_reason(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    # the world's manifest is not the pinned E2X: the real pins refuse it
    assert repair.main(argv(world, out, log)) == repair.EXIT_REFUSED == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("refused: ")
    assert captured.out == ""
    assert not out.exists() and not log.exists()


def test_main_without_arguments_exits_2() -> None:
    assert repair.main([]) == 2


def test_main_reports_a_success_and_an_unexpected_error(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = {
        "commit": COMMIT,
        "git_how": "git",
        "output": {"dataset_hash": "d" * 64, "manifest_sha256": "m" * 64},
        "changed_rows_total": 200,
    }
    monkeypatch.setattr(repair, "repair", lambda *args, **kwargs: record)
    assert repair.main(argv(world, tmp_path / "out", tmp_path / "log.json")) == repair.EXIT_DONE == 0
    shown = capsys.readouterr().out
    assert f"git commit {COMMIT} (git)" in shown
    assert "d" * 64 in shown and "m" * 64 in shown and "changed rows 200" in shown

    def broken(*args: object, **kwargs: object) -> dict[str, Any]:
        raise OSError("secret path /x")

    monkeypatch.setattr(repair, "repair", broken)
    assert repair.main(argv(world, tmp_path / "out", tmp_path / "log.json")) == 2
    error = capsys.readouterr().err
    assert error == "error: OSError\n"
