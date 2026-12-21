"""Tests for horizon/v1/repair2.py: the E2Xr2 repair of 23 5m bars from archive trades, on a hand-made world only.

The world is a small export in the exporter's format (gzip JSON lines and a manifest.json by the exporter's hash rule)
for two coins (`coins` is passed as a keyword) and three coin-days, every pin passed as an argument:

- coin A (BTCUSDT): one coin-day with a headered zip. Four 5m bars hold volume zero in E2Xr and the trades fill them (a
  run), one more bar is partial (volume and close differ). Two pinned 1h rows (one comes out byte-identical to its
  E2Xr row, one changes) and the pinned 1d row (changes).
- coin B (XRPUSDT): two ADJACENT coin-days that share B's 5m, 1h and 1d files, each with a header-less zip, whose pinned
  bars differ in close, volume or open (the shape of the real XRP bars). Two pinned 1h rows (one changes, one comes
  out byte-identical) and two pinned 1d rows (one changes, one comes out byte-identical). Two bars of each day have no
  trade and volume zero in E2Xr (they are on neither side of the scope test).

The tests that refuse check that nothing was written: no output folder and no log.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import decimal
import gzip
import hashlib
import io
import json
import os
import platform
import shutil
import stat
import zipfile
import zlib
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from horizon.v1 import lock, repair, repair2, run, trust

MS_5M, MS_1H, MS_1D = 300_000, 3_600_000, 86_400_000
DAY_A = 1_699_574_400_000  # 2023-11-10 00:00 UTC
DAY_B1 = 1_579_132_800_000  # 2020-01-16 00:00 UTC
DAY_B2 = DAY_B1 + MS_1D  # 2020-01-17, adjacent to DAY_B1
COIN_A, COIN_B = "BTCUSDT", "XRPUSDT"
COINS = (COIN_A, COIN_B)
A_ZERO = (106, 107, 108, 109)  # the bars of coin A with volume zero in E2Xr
A_PARTIAL = 110  # the bar of coin A that E2Xr holds in part
PAUSE_BARS = (200, 201)  # coin B: no trade, volume zero in E2Xr, on neither side of the scope test
FIELDS = ("o", "h", "l", "c", "v", "qv", "n", "tbv")
COMMIT = "0123456789abcdef0123456789abcdef01234567"
FIXED_GIT = {"head": COMMIT, "clean": True, "how": "git"}
HEADER = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker"


def at(day: int, k: int) -> int:
    """The open time of bar k (5m) of a day."""
    return day + k * MS_5M


# The pinned rows of each coin-day (the shape of brief 08, on the small world).
PINNED: dict[tuple[str, int], dict[str, tuple[int, ...]]] = {
    (COIN_A, DAY_A): {
        "5m": tuple(at(DAY_A, k) for k in (*A_ZERO, A_PARTIAL)),
        "1h": (DAY_A + 8 * MS_1H, DAY_A + 9 * MS_1H),
        "1d": (DAY_A,),
    },
    (COIN_B, DAY_B1): {"5m": (at(DAY_B1, 286),), "1h": (DAY_B1 + 23 * MS_1H,), "1d": (DAY_B1,)},
    (COIN_B, DAY_B2): {"5m": (at(DAY_B2, 1), at(DAY_B2, 2)), "1h": (DAY_B2,), "1d": (DAY_B2,)},
}
# The pinned 1h and 1d rows whose E2Xr row is the trade aggregate plus a little volume (they change). The others are
# the trade aggregate itself, so they come out of the repair byte for byte as they were.
PERTURBED = {
    (COIN_A, "1h", DAY_A + 9 * MS_1H),
    (COIN_A, "1d", DAY_A),
    (COIN_B, "1h", DAY_B1 + 23 * MS_1H),
    (COIN_B, "1d", DAY_B1),
}
UNCHANGED: dict[str, set[int]] = {"1h": {DAY_A + 8 * MS_1H, DAY_B2}, "1d": {DAY_B2}}


def pinned_times(coin: str, kind: str) -> list[int]:
    return sorted(t for (c, _day), pin in PINNED.items() if c == coin for t in pin[kind])


def changed_times(coin: str, kind: str) -> list[int]:
    times = pinned_times(coin, kind)
    return times if kind == "5m" else [t for t in times if t not in UNCHANGED[kind]]


def date_of(day_ms: int) -> str:
    return dt.datetime.fromtimestamp(day_ms / 1000, dt.UTC).strftime("%Y-%m-%d")


def zip_name(coin: str, day_ms: int) -> str:
    return f"{coin}-aggTrades-{date_of(day_ms)}.zip"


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
    day_ms: int,
    *,
    pause_bars: tuple[int, ...] = (),
    drop_bars: tuple[int, ...] = (),
    jump: tuple[int, int] | None = None,
) -> list[list[str]]:
    """The aggTrades rows (CSV fields) of one coin-day: three trades in each bar but the pause and the dropped bars.

    `jump` = (bar, amount) leaves a hole in the agg_trade_id before that bar. The ids stay contiguous otherwise.
    """
    rows: list[list[str]] = []
    counter = 5_000_000 + 100_000 * index
    for k in range(288):
        if jump is not None and k == jump[0]:
            counter += jump[1]
        trades: list[tuple[int, int]] = []
        if k not in pause_bars and k not in drop_bars:
            for j in range(3):
                cents = 10_000 + 5_000 * index + 50 * (k % 11) + (0, 25 if k % 2 else -25, 10)[j]
                trades.append((cents, 100 * (1 + (3 * k + j) % 7)))
        for j, (cents, milli) in enumerate(trades):
            counter += 1
            moment = day_ms + k * MS_5M + 10_000 * (j + 1)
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


def zip_of(
    rows: list[list[str]],
    *,
    header: bool = True,
    extra_member: bool = False,
    member: str = "data-aggTrades.csv",
) -> bytes:
    """A zip with one CSV (LF line ends, a final newline), the header line only when `header`."""
    lines = [HEADER] if header else []
    lines.extend(",".join(row) for row in rows)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member, "\n".join(lines) + "\n")
        if extra_member:
            archive.writestr("second.csv", "x\n")
    return buffer.getvalue()


def exporter_hash(shas: list[str]) -> str:
    """The exporter's rule, written out again here: sorted, joined by a newline, no trailing newline."""
    return hashlib.sha256("\n".join(sorted(shas)).encode()).hexdigest()


class World:
    """The export, the aggTrades zips of the test, rewritten by `write` after an edit.

    `rows` holds the rows of every kline file by path. A 1h and 1d row that is not pinned is the aggregate of the 5m
    rows (`rebuild`, called by `edit_5m`), so an edit of a 5m row keeps the export consistent for T8. A pinned 1h or
    1d row is the aggregate of the repaired 5m rows (the trade bars where a pinned 5m row stands), plus a little
    volume for the rows of PERTURBED.
    """

    def __init__(self, root: Path) -> None:
        root.mkdir()
        self.root = root
        self.e2xr, self.agg = root / "e2xr", root / "agg"
        self.agg.mkdir()
        self.trades = {
            key: make_trades(index, key[1], pause_bars=PAUSE_BARS if key[0] == COIN_B else ())
            for index, key in enumerate(PINNED)
        }
        self.truth = {key: expected_bars(rows) for key, rows in self.trades.items()}
        self.zip_overrides: dict[tuple[str, int], bytes] = {}
        self.header = {key: key[0] == COIN_A for key in PINNED}  # whether the zip written has a header line
        self.repair_object: dict[str, Any] | None = {
            "of": repair.E2X_DATASET_HASH,
            "script": repair.SCRIPT_NAME,
            "commit": COMMIT,
        }
        self.repair2_object: dict[str, Any] | None = None
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.funding: dict[str, list[bytes]] = {}
        for coin in COINS:
            self.build_coin(coin)
        self.entries: list[dict[str, Any]] = []
        self.agg_sha: dict[tuple[str, int], str] = {}
        self.manifest_sha = ""
        self.dataset_hash = ""
        self.write()

    def e2xr_values(self, coin: str, day: int, k: int, t: int, last_close: Decimal) -> dict[str, Any]:
        """E2Xr's 5m row of bar k of a coin-day: the trade bar, but for the pinned bars (and the pause bars)."""
        truth = self.truth[(coin, day)].get(t)
        flat = {"o": last_close, "h": last_close, "l": last_close, "c": last_close, "v": 0, "qv": 0, "n": 0, "tbv": 0}
        if truth is None or (coin == COIN_A and k in A_ZERO):
            return flat
        if coin == COIN_A and k == A_PARTIAL:
            scale = Decimal("0.6")
            return {**truth, "v": truth["v"] * scale, "qv": truth["qv"] * scale, "c": truth["c"] + Decimal("0.5")}
        if (day, k) == (DAY_B1, 286):
            return {**truth, "v": truth["v"] * Decimal("1.1"), "c": truth["c"] * Decimal("1.01")}
        if (day, k) == (DAY_B2, 1):
            return {**truth, "v": truth["v"] * Decimal("1.1")}
        if (day, k) == (DAY_B2, 2):
            return {**truth, "o": truth["o"] * Decimal("1.01")}
        return truth

    def build_coin(self, coin: str) -> None:
        days = sorted(day for c, day in PINNED if c == coin)
        five: list[dict[str, Any]] = []
        last_close = Decimal(100)
        for position, t in enumerate(range(days[0] - MS_1D, days[-1] + 2 * MS_1D, MS_5M)):
            day = next((d for d in days if d <= t < d + MS_1D), None)
            values = filler(position) if day is None else self.e2xr_values(coin, day, (t - day) // MS_5M, t, last_close)
            five.append({"t": t, **values})
            last_close = values["c"]
        self.rows[lock.perp_path(coin, "5m")] = five
        self.funding[coin] = [
            json.dumps(
                {"t": days[0] + k * 8 * MS_1H, "rate": 0.0001, "intervalHours": 8}, separators=(",", ":")
            ).encode()
            + b"\n"
            for k in range(3)
        ]
        self.rebuild(coin)

    def post_values(self, coin: str, row: dict[str, Any]) -> dict[str, Any]:
        """The 5m row as it is after the repair: the trade bar for a pinned time, E2Xr's row for any other."""
        if row["t"] in pinned_times(coin, "5m"):
            day = row["t"] // MS_1D * MS_1D
            return {"t": row["t"], **self.truth[(coin, day)][row["t"]]}
        return row

    def rebuild(self, coin: str) -> None:
        """The 1h and 1d rows of a coin from its 5m rows (pinned rows from the repaired 5m rows, plus perturbation)."""
        five = self.rows[lock.perp_path(coin, "5m")]
        post = [self.post_values(coin, row) for row in five]
        for kind, size in (("1h", 12), ("1d", 288)):
            pinned = set(pinned_times(coin, kind))
            out: list[dict[str, Any]] = []
            for start in range(0, len(five), size):
                t = five[start]["t"]
                values = aggregate((post if t in pinned else five)[start : start + size])
                if (coin, kind, t) in PERTURBED:
                    values = {**values, "v": values["v"] + Decimal("0.5"), "qv": values["qv"] + Decimal("50")}
                out.append({"t": t, **values})
            self.rows[lock.perp_path(coin, kind)] = out

    def row(self, relative: str, t: int) -> dict[str, Any]:
        for row in self.rows[relative]:
            if row["t"] == t:
                return row
        raise AssertionError(f"no row at {t} in {relative}")

    def edit_row(self, relative: str, t: int, **changes: Any) -> None:
        self.row(relative, t).update(changes)

    def edit_5m(self, coin: str, t: int, **changes: Any) -> None:
        """Change a 5m row of E2Xr and keep the 1h and 1d rows that are not pinned consistent with it."""
        self.edit_row(lock.perp_path(coin, "5m"), t, **changes)
        self.rebuild(coin)

    def put(self, relative: str, lines: list[bytes], first: int, last: int) -> None:
        payload = gz(lines)
        path = self.e2xr / relative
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
        manifest: dict[str, Any] = {
            "version": 1,
            "generatedAt": "2026-12-18T10:13:00.000Z",
            "commit": "test",
            "label": "déjà vu",
            "holdoutA": {"perpIntradayEnd": "2022-01-01T00:00:00.000Z", "perpDailyEnd": "2020-01-01T00:00:00.000Z"},
            "files": entries,
            "datasetHash": exporter_hash([entry["sha256"] for entry in entries]),
        }
        if self.repair_object is not None:
            manifest["repair"] = self.repair_object
        if self.repair2_object is not None:
            manifest["repair2"] = self.repair2_object
        raw = (json.dumps(manifest, indent=indent, ensure_ascii=False) + "\n").encode("utf-8")
        (self.e2xr / "manifest.json").write_bytes(raw)
        self.manifest_sha = hashlib.sha256(raw).hexdigest()
        self.dataset_hash = manifest["datasetHash"]

    def write(self) -> None:
        if self.e2xr.exists():
            shutil.rmtree(self.e2xr)
        self.entries = []
        for coin in COINS:
            for interval in ("5m", "1h", "1d"):
                relative = lock.perp_path(coin, interval)
                rows = self.rows[relative]
                self.put(relative, [line_of(row["t"], row) for row in rows], rows[0]["t"], rows[-1]["t"])
            lines = self.funding[coin]
            self.put(lock.funding_path(coin), lines, json.loads(lines[0])["t"], json.loads(lines[-1])["t"])
        self.write_manifest()
        for key in PINNED:
            payload = self.zip_overrides.get(key) or zip_of(self.trades[key], header=self.header[key])
            (self.agg / zip_name(*key)).write_bytes(payload)
            self.agg_sha[key] = hashlib.sha256(payload).hexdigest()

    def coin_days(self) -> list[repair2.CoinDay]:
        return [
            repair2.CoinDay(
                coin,
                day,
                zip_name(coin, day),
                self.agg_sha[(coin, day)],
                self.header[(coin, day)],
                pin["5m"],
                pin["1h"],
                pin["1d"],
            )
            for (coin, day), pin in PINNED.items()
        ]

    def pins(self) -> dict[str, Any]:
        return {
            "coins": COINS,
            "e2xr_dataset_hash": self.dataset_hash,
            "e2xr_manifest_sha256": self.manifest_sha,
            "coin_days": self.coin_days(),
            "full_volume_days": ((COIN_A, DAY_A),),
        }


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path / "world")


def call(world: World, out: Path, log: Path, commit: str = COMMIT, **override: Any) -> dict[str, Any]:
    return repair2.repair2(world.e2xr, world.agg, out, log, commit, **{**world.pins(), **override})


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


def rel(coin: str, kind: str) -> str:
    return lock.perp_path(coin, kind)


# ---------------------------------------------------------------------------
# The pins and the scope test
# ---------------------------------------------------------------------------


def test_the_pins_are_the_ones_of_the_brief() -> None:
    assert repair2.E2XR_DATASET_HASH == "bab0b5761958716518609717920c232f20d1d86cbe4f65258af2bfce6cca901a"
    assert repair2.E2XR_MANIFEST_SHA256 == "7bebc6d15ddebcd8b1122c8593bd0527ed14494c944b3dec78cbe4f76d135f62"
    assert repair2.FIRST_REPAIR == {"of": repair.E2X_DATASET_HASH, "script": "horizon/v1/repair.py"}
    assert repair2.PRICE_FLOOR == Decimal("0.0005") and repair2.VOLUME_FLOOR == Decimal("0.005")
    assert repair2.SCRIPT_NAME == "horizon/v1/repair2.py"
    assert repair2.RULE_SHA256 == "9605acec16df28e475f096dd151430d30ffc2cf8a39be33cc5b34de43b67d6f9"
    assert repair2.REPAIR_SHA256 == "593099af9ea149ab0d8d52b8ee687d02d8e104556689bdecfbc39a4d1cb29027"
    assert repair2.FULL_VOLUME_DAYS == (("BTCUSDT", 1699574400000),)
    assert [(d.coin, d.day_ms, d.zip_name, d.zip_sha256, d.header) for d in repair2.COIN_DAYS] == [
        (
            "BTCUSDT",
            1699574400000,
            "BTCUSDT-aggTrades-2023-11-10.zip",
            "eac0d7949e670fd1a2a3630cb896a4ecf658d23e1fa8660391918ca34df1a54f",
            True,
        ),
        (
            "XRPUSDT",
            1579132800000,
            "XRPUSDT-aggTrades-2020-01-16.zip",
            "f6e8cc252522d4f7bd4d9b112ba9fa2f54a93ab340cad17fa1d92c4cb775a0bb",
            False,
        ),
        (
            "XRPUSDT",
            1579219200000,
            "XRPUSDT-aggTrades-2020-01-17.zip",
            "1f33c2d7f64615fbefce90b5cc5be9aee076eedc53417eb8ff7e2d27710c14ed",
            False,
        ),
    ]
    btc, xrp1, xrp2 = repair2.COIN_DAYS
    assert btc.five_ms == tuple(1699628700000 + 300000 * k for k in range(20)) and btc.five_ms[-1] == 1699634400000
    assert btc.hours_ms == (1699628400000, 1699632000000) and btc.days_ms == (1699574400000,)
    assert (xrp1.five_ms, xrp1.hours_ms, xrp1.days_ms) == ((1579218300000,), (1579215600000,), (1579132800000,))
    assert (xrp2.five_ms, xrp2.hours_ms, xrp2.days_ms) == (
        (1579220100000, 1579220700000),
        (1579219200000,),
        (1579219200000,),
    )
    assert sum(len(d.five_ms) for d in repair2.COIN_DAYS) == 23
    assert sum(len(d.hours_ms) for d in repair2.COIN_DAYS) == 4
    assert sum(len(d.days_ms) for d in repair2.COIN_DAYS) == 3
    assert {t for d in repair2.COIN_DAYS for t in (*d.hours_ms, *d.days_ms)} == {
        1699628400000,
        1699632000000,
        1699574400000,
        1579215600000,
        1579219200000,
        1579132800000,
    }


def test_repair_py_is_the_file_that_made_e2xr() -> None:
    """Brief 08: `repair.py` stays byte for byte as committed (brief 07's rule), so an accidental edit fails here."""
    assert hashlib.sha256(Path(repair.__file__).read_bytes()).hexdigest() == repair2.REPAIR_SHA256


def test_repair2_py_is_part_of_the_lock_digest_package() -> None:
    assert "repair2.py" in lock.package_sha256()
    assert "repair2.py" not in lock.DRY_RUN_PACKAGE_SHA256


def bar(price: str, volume: str) -> dict[str, Any]:
    p = Decimal(price)
    return {"o": p, "h": p, "l": p, "c": p, "v": Decimal(volume), "qv": p * Decimal(volume), "n": 3, "tbv": Decimal(0)}


def test_a_bar_exactly_at_a_floor_is_not_over_it() -> None:
    """|t - e| == 0.0005 x |e| (price) and == 0.005 x |e| (volume) are within the floors, exact in Decimal."""
    e2xr = bar("200", "1000")
    at_price = {**e2xr, "o": Decimal("200.10"), "h": Decimal("200.10")}
    at_volume = {**e2xr, "v": Decimal("1005")}
    for same in (at_price, at_volume, {**at_price, "v": Decimal("1005")}, e2xr):
        info = repair2.scope_bar(same, e2xr)
        assert info["over"] is False and info["one_side"] is None
        assert not any(measure["over"] for measure in info["measures"].values())
    measures = repair2.scope_bar(at_price, e2xr)["measures"]
    assert (measures["o"]["abs_diff"], measures["o"]["bound"]) == ("0.10", "0.1000")
    measures = repair2.scope_bar(at_volume, e2xr)["measures"]
    assert (measures["v"]["abs_diff"], measures["v"]["bound"]) == ("5", "5.000")
    # one step above each floor is over it, on that measure only
    above_price = repair2.scope_bar({**e2xr, "c": Decimal("200.11")}, e2xr)
    assert above_price["over"] is True and above_price["one_side"] is None
    assert [key for key, measure in above_price["measures"].items() if measure["over"]] == ["c"]
    above_volume = repair2.scope_bar({**e2xr, "v": Decimal("1005.01")}, e2xr)
    assert above_volume["over"] is True
    assert [key for key, measure in above_volume["measures"].items() if measure["over"]] == ["v"]
    # the other direction counts the same: E2Xr is the reference, below it the same absolute difference
    below = repair2.scope_bar({**e2xr, "o": Decimal("199.90")}, e2xr)
    assert below["over"] is False and below["measures"]["o"]["abs_diff"] == "0.10"


def test_a_relative_difference_that_does_not_terminate_is_judged_without_inexact() -> None:
    """0.0006 on 0.2286 is 0.002624671..., no finite decimal: a quotient would raise Inexact, the product does not."""
    e2xr = bar("0.2286", "5000")
    trade = {**e2xr, "o": Decimal("0.2292"), "h": Decimal("0.2292")}
    with repair._exact():
        with pytest.raises(decimal.Inexact):
            Decimal("0.0006") / Decimal("0.2286")
        info = repair2.scope_bar(trade, e2xr)
    assert info["over"] is True
    assert info["measures"]["o"] == {
        "abs_diff": "0.0006",
        "bound": "0.00011430",
        "over": True,
        "relative": pytest.approx(0.0006 / 0.2286),
    }
    assert [key for key, measure in info["measures"].items() if measure["over"]] == ["o", "h"]


def test_a_bar_with_volume_on_one_side_only_is_over_and_a_bar_with_none_is_not() -> None:
    trade, e2xr = bar("100", "5"), bar("100", "0")
    assert repair2.scope_bar(trade, e2xr)["one_side"] == "trades"
    assert repair2.scope_bar(trade, None)["one_side"] == "trades"  # a missing E2Xr row counts as volume zero
    assert repair2.scope_bar(None, e2xr)["over"] is False  # no volume on either side
    only_e2xr = repair2.scope_bar(bar("100", "0"), bar("100", "5"))
    assert only_e2xr["one_side"] == "e2xr" and only_e2xr["over"] is True
    assert repair2.scope_bar(None, None)["over"] is False
    assert repair2.scope_bar(None, bar("100", "5"))["one_side"] == "e2xr"


# ---------------------------------------------------------------------------
# Header handling
# ---------------------------------------------------------------------------


def test_a_header_less_zip_gives_the_same_bars_as_the_same_csv_with_the_header_line() -> None:
    rows = make_trades(1, DAY_B1)
    headered = repair.build_bars(zip_of(rows, header=True), day_ms=DAY_B1)
    rebuilt = repair2._with_header(zip_of(rows, header=False, member="XRPUSDT-aggTrades-2020-01-16.csv"), "plain")
    plain = repair.build_bars(rebuilt, day_ms=DAY_B1)
    assert plain.bars == headered.bars and plain.trades == headered.trades == len(rows)
    with zipfile.ZipFile(io.BytesIO(rebuilt)) as archive:
        (member,) = archive.infolist()
        assert member.filename == "XRPUSDT-aggTrades-2020-01-16.csv" and member.compress_type == zipfile.ZIP_STORED
        text = archive.read(member).decode()
    assert text.startswith(HEADER + "\n" + ",".join(rows[0]) + "\n") and text.endswith("\n")
    assert text == "\n".join([HEADER, *(",".join(row) for row in rows)]) + "\n"


def test_a_header_less_zip_pinned_as_headered_and_the_reverse_are_refused() -> None:
    rows = make_trades(1, DAY_B1)
    with pytest.raises(repair.RepairRefusal, match="header"):
        repair.build_bars(zip_of(rows, header=False), day_ms=DAY_B1)
    with pytest.raises(repair.RepairRefusal, match="has a header line but is pinned as having none"):
        repair2._with_header(zip_of(rows, header=True), "headered")
    broken = [["abc", *rows[0][1:]], *rows[1:]]
    with pytest.raises(repair.RepairRefusal, match="not an agg_trade_id"):
        repair2._with_header(zip_of(broken, header=False), "broken")
    with pytest.raises(repair.RepairRefusal, match="not an agg_trade_id"):
        repair2._with_header(zip_of([], header=False), "empty")
    with pytest.raises(repair.RepairRefusal, match="exactly one file"):
        repair2._with_header(zip_of(rows, header=False, extra_member=True), "two members")
    with pytest.raises(repair.RepairRefusal, match="not readable"):
        repair2._with_header(b"not a zip", "garbage")


def test_a_pin_that_gets_the_header_wrong_is_refused_in_the_run(world: World, tmp_path: Path) -> None:
    flipped = [dataclasses.replace(cd, header=not cd.header) for cd in world.coin_days()]
    days = world.coin_days()
    refuse(world, tmp_path, "has a header line but is pinned as having none", coin_days=[flipped[0], *days[1:]])
    refuse(world, tmp_path, "header", coin_days=[days[0], flipped[1], days[2]])


# ---------------------------------------------------------------------------
# The repair
# ---------------------------------------------------------------------------


def test_the_repair_changes_exactly_the_pinned_rows(world: World, tmp_path: Path, unlock: list[Path]) -> None:
    out, log = tmp_path / "e2xr2", tmp_path / "repair2-log.json"
    record = call(world, out, log)
    unlock.append(out)
    # pinned: coin A 5 + 2 + 1, B's first day 1 + 1 + 1, B's second day 2 + 1 + 1. Changed: all eight 5m rows, two 1h
    # rows and two 1d rows (the other three rows of 1h and 1d come out byte for byte as they were).
    assert record["pinned_rows_total"] == 8 + 3 + 4
    assert record["rows_changed_total"] == 8 + 2 + 2
    export_in = trust.load_export(world.e2xr, "E2Xr")
    export_out = trust.load_export(out, "E2Xr2", dataset_hash=record["output"]["dataset_hash"])
    for relative in export_out.entries:
        trust.read_table(export_out, relative, ())
    for coin in COINS:
        for kind in ("5m", "1h", "1d"):
            relative = rel(coin, kind)
            before, after = read_lines(world.e2xr / relative), read_lines(out / relative)
            assert len(before) == len(after)
            differing = [json.loads(b)["t"] for b, a in zip(before, after, strict=True) if b != a]
            assert differing == changed_times(coin, kind), (coin, kind)  # every other line keeps its original bytes
        funding = lock.funding_path(coin)
        assert (out / funding).read_bytes() == (world.e2xr / funding).read_bytes()
        # the 5m rows are the trade bars, the 1h and 1d rows their aggregates as written
        out_lines = read_lines(out / rel(coin, "5m"))
        five = {json.loads(line)["t"]: parse(line) for line in out_lines}
        first_t = min(d for c, d in PINNED if c == coin) - MS_1D  # the first row of the coin's 5m file
        for (c, day), pin in PINNED.items():
            if c != coin:
                continue
            for t in pin["5m"]:
                position = (t - first_t) // MS_5M
                assert out_lines[position] == line_of(t, world.truth[(c, day)][t])
            for hour in pin["1h"]:
                wanted = aggregate([five[hour + k * MS_5M] for k in range(12)])
                line = next(ln for ln in read_lines(out / rel(coin, "1h")) if json.loads(ln)["t"] == hour)
                assert {key: parse(line)[key] for key in FIELDS} == wanted
            wanted_day = aggregate([five[day + k * MS_5M] for k in range(288)])
            line = next(ln for ln in read_lines(out / rel(coin, "1d")) if json.loads(ln)["t"] == day)
            assert {key: parse(line)[key] for key in FIELDS} == wanted_day
        # T8 held the pinned 1h and 1d disagreements before the repair and none after it
        before_tables, after_tables = tables(export_in, coin), tables(export_out, coin)
        assert sorted(trust.aggregate_disagreements(before_tables["5m"], before_tables["1h"], MS_1H)) == pinned_times(
            coin, "1h"
        )
        assert sorted(trust.aggregate_disagreements(before_tables["5m"], before_tables["1d"], MS_1D)) == pinned_times(
            coin, "1d"
        )
        assert trust.aggregate_disagreements(after_tables["5m"], after_tables["1h"], MS_1H) == {}
        assert trust.aggregate_disagreements(after_tables["5m"], after_tables["1d"], MS_1D) == {}
    # coin B's two adjacent days were applied to the one rewrite of each of its files
    assert len({t // MS_1D for t in pinned_times(COIN_B, "5m")}) == 2
    assert [row["t"] for row in record["coins"][COIN_B]["changed_rows"]["1d"]] == [DAY_B1, DAY_B2]
    assert [day["day_ms"] for day in record["coins"][COIN_B]["days"]] == [DAY_B1, DAY_B2]
    # BTCUSDT 2023-11-10 (the full-volume day) has volume in every 5m bar after the repair
    after_five = trust.dedupe(trust.read_table(export_out, rel(COIN_A, "5m"), ("v",)))
    day_volumes = after_five.cols["v"][(after_five.t >= DAY_A) & (after_five.t < DAY_A + MS_1D)]
    assert len(day_volumes) == 288 and bool(np.all(day_volumes > 0))
    # the manifest: 6 changed hashes, the rest as it was, the new hash by the exporter's rule, `repair` kept and
    # `repair2` last
    manifest_in = json.loads((world.e2xr / "manifest.json").read_text(encoding="utf-8"))
    manifest_out = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert list(manifest_out)[-2:] == ["repair", "repair2"]
    assert manifest_out["repair"] == manifest_in["repair"]
    assert manifest_out["repair2"] == {"of": world.dataset_hash, "script": "horizon/v1/repair2.py", "commit": COMMIT}
    assert {key: value for key, value in manifest_out.items() if key not in ("files", "datasetHash", "repair2")} == {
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


def test_the_log_holds_the_inputs_the_rows_the_files_and_the_expected_differences(
    world: World, tmp_path: Path, unlock: list[Path]
) -> None:
    out, log = tmp_path / "e2xr2", tmp_path / "repair2-log.json"
    record = call(world, out, log)
    unlock.append(out)
    assert json.loads(log.read_text(encoding="utf-8")) == record
    assert log.read_text(encoding="utf-8") == run.dumps(record) + "\n"
    assert stat.S_IMODE(log.stat().st_mode) == 0o444
    for path in [out, *out.rglob("*")]:
        assert not stat.S_IMODE(path.stat().st_mode) & 0o222, path
    assert record["script"] == "horizon/v1/repair2.py"
    assert record["commit"] == COMMIT and record["git_how"] == "git" and record["tree_clean"] is True
    banner = record["banner"]
    assert banner == run.make_banner("repair2", FIXED_GIT)
    assert banner["command"] == "repair2" and banner["lock_digest"] == lock.lock_digest()
    assert banner["git_commit"] == COMMIT and banner["numpy"] == np.__version__ and banner["pandas"] == pd.__version__
    assert record["package_sha256"] == lock.package_sha256() and "repair2.py" in record["package_sha256"]
    assert record["python"] == platform.python_version() and record["zlib"] == zlib.ZLIB_RUNTIME_VERSION
    started = dt.datetime.fromisoformat(record["started_utc"])
    assert started.tzinfo is not None and started <= dt.datetime.fromisoformat(record["ended_utc"])
    inputs = record["inputs"]
    assert inputs["e2xr_dataset_hash"] == world.dataset_hash and inputs["e2xr_manifest_sha256"] == world.manifest_sha
    assert inputs["first_repair"] == repair2.FIRST_REPAIR and inputs["rule_sha256"] == repair2.RULE_SHA256
    assert inputs["aggtrades"] == [
        {
            "coin": coin,
            "day_ms": day,
            "zip": zip_name(coin, day),
            "sha256": world.agg_sha[(coin, day)],
            "had_header": coin == COIN_A,
        }
        for coin, day in PINNED
    ]
    # per coin-day: trade counts, duplicates, the scope measures of every bar of the set, the outside figures
    for coin, day in PINNED:
        entry = next(d for d in record["coins"][coin]["days"] if d["day_ms"] == day)
        assert entry["trades"] == len(world.trades[(coin, day)]) and entry["duplicate_rows_dropped"] == 0
        assert [bar_["t"] for bar_ in entry["scope_bars"]] == list(PINNED[(coin, day)]["5m"])
        assert entry["largest_rp_outside_the_set"] == 0.0 and entry["largest_rv_outside_the_set"] == 0.0
        zero_pause = len(PAUSE_BARS) if coin == COIN_B else 0
        pinned_bars = len(PINNED[(coin, day)]["5m"])
        assert entry["bars_outside_the_set_with_volume_on_both_sides"] == 288 - zero_pause - pinned_bars
        assert entry["trades_in_the_repair_window"] > 0
    a_bars = {bar_["t"]: bar_ for bar_ in record["coins"][COIN_A]["days"][0]["scope_bars"]}
    for k in A_ZERO:
        assert a_bars[at(DAY_A, k)]["one_side"] == "trades" and a_bars[at(DAY_A, k)]["rv"] == 1.0
    partial = a_bars[at(DAY_A, A_PARTIAL)]
    assert partial["one_side"] is None and partial["over_by_rc"] is True and partial["over_by_ro"] is False
    assert partial["rv"] == pytest.approx(0.4 / 0.6)
    b_bars = {bar_["t"]: bar_ for day_ in record["coins"][COIN_B]["days"] for bar_ in day_["scope_bars"]}
    assert b_bars[at(DAY_B1, 286)]["rc"] == pytest.approx(0.01 / 1.01) and b_bars[at(DAY_B1, 286)]["over_by_rc"] is True
    assert b_bars[at(DAY_B2, 1)]["rv"] == pytest.approx(0.1 / 1.1) and b_bars[at(DAY_B2, 1)]["over_by_rc"] is False
    assert b_bars[at(DAY_B2, 2)]["ro"] == pytest.approx(0.01 / 1.01) and b_bars[at(DAY_B2, 2)]["over_by_ro"] is True
    # per pinned row: before and after as line text, whether the row bytes changed, the difference to the trades
    for coin in COINS:
        rows = record["coins"][coin]["changed_rows"]
        assert [row["t"] for row in rows["5m"]] == pinned_times(coin, "5m")
        originals = {json.loads(line)["t"]: line for line in read_lines(world.e2xr / rel(coin, "5m"))}
        for row in rows["5m"]:
            assert row["before"] == originals[row["t"]].decode().rstrip("\n")
            assert isinstance(row["after"], str) and row["after"].startswith(f'{{"t":{row["t"]},')
        for kind in ("1h", "1d"):
            assert [row["t"] for row in rows[kind]] == pinned_times(coin, kind)
            for row in rows[kind]:
                assert row["row_bytes_changed"] is (row["before"] != row["after"])
                assert row["row_bytes_changed"] is (row["t"] in changed_times(coin, kind))
                differences = row["relative_difference_to_trade_aggregate"]
                assert set(differences) == set(FIELDS)
                assert all(value == pytest.approx(0.0, abs=1e-12) for value in differences.values())
    # per file: whether its row bytes changed and whether its sha256 changed, the output file hashes
    assert len(record["files"]) == 8
    for coin in COINS:
        for kind in ("5m", "1h", "1d"):
            entry = record["files"][rel(coin, kind)]
            assert entry["rewritten"] is True and entry["row_bytes_changed"] is True and entry["sha256_changed"] is True
            assert entry["sha256_after"] == record["output"]["file_sha256"][rel(coin, kind)]
        funding = record["files"][lock.funding_path(coin)]
        assert funding["rewritten"] is False and funding["row_bytes_changed"] is False
        assert funding["sha256_changed"] is False and funding["sha256_before"] == funding["sha256_after"]
    # the expected T6 and T6b rows: H holds 5m rows before 2022, D 5m, 1h and 1d rows from 2022, p3c the 1h and 1d rows
    row_of = {
        (coin, kind): [(coin, rel(coin, kind), t) for t in changed_times(coin, kind)]
        for coin in COINS
        for kind in ("5m", "1h", "1d")
    }
    expected_h = row_of[(COIN_B, "5m")]
    expected_d = [*row_of[(COIN_A, "5m")], *row_of[(COIN_A, "1h")], *row_of[(COIN_A, "1d")]]
    expected_p3c = [*row_of[(COIN_A, "1h")], *row_of[(COIN_A, "1d")], *row_of[(COIN_B, "1h")], *row_of[(COIN_B, "1d")]]

    def listed(rows: list[dict[str, Any]]) -> list[tuple[str, str, int]]:
        return [(row["coin"], row["file"], row["t"]) for row in rows]

    assert listed(record["expected_t6_differing_rows"]["H"]) == expected_h
    assert listed(record["expected_t6_differing_rows"]["D"]) == expected_d
    assert listed(record["expected_t6b_differing_rows"]) == expected_p3c
    assert all(t < trust.H_END_MS for _c, _f, t in expected_h) and all(t >= trust.H_END_MS for _c, _f, t in expected_d)


def test_a_pinned_1h_or_1d_row_that_comes_out_byte_identical_is_allowed_and_logged_as_unchanged(
    world: World, tmp_path: Path, unlock: list[Path]
) -> None:
    out = tmp_path / "e2xr2"
    record = call(world, out, tmp_path / "log.json")
    unlock.append(out)
    unchanged = {
        kind: {
            row["t"]
            for coin in COINS
            for row in record["coins"][coin]["changed_rows"][kind]
            if row["row_bytes_changed"] is False
        }
        for kind in ("1h", "1d")
    }
    assert unchanged == UNCHANGED
    assert unchanged["1h"] == {DAY_A + 8 * MS_1H, DAY_B2} and unchanged["1d"] == {DAY_B2}
    # the line of such a row is the line E2Xr had, and it is not an expected difference of T6 or T6b
    listed_p3c = {(row["coin"], row["file"], row["t"]) for row in record["expected_t6b_differing_rows"]}
    listed_d = {(row["coin"], row["file"], row["t"]) for row in record["expected_t6_differing_rows"]["D"]}
    for coin, kind, t in ((COIN_A, "1h", DAY_A + 8 * MS_1H), (COIN_B, "1h", DAY_B2), (COIN_B, "1d", DAY_B2)):
        before = next(line for line in read_lines(world.e2xr / rel(coin, kind)) if json.loads(line)["t"] == t)
        after = next(line for line in read_lines(out / rel(coin, kind)) if json.loads(line)["t"] == t)
        assert before == after
        assert (coin, rel(coin, kind), t) not in listed_p3c
        assert (coin, rel(coin, kind), t) not in listed_d
    # and a pinned row that did change is listed
    assert (COIN_A, rel(COIN_A, "1h"), DAY_A + 9 * MS_1H) in listed_p3c | listed_d


def test_an_equal_duplicate_row_is_logged_and_the_repair_goes_on(
    world: World, tmp_path: Path, unlock: list[Path]
) -> None:
    rows = world.trades[(COIN_A, DAY_A)]
    world.trades[(COIN_A, DAY_A)] = [*rows, list(rows[400])]
    world.write()
    out = tmp_path / "e2xr2"
    record = call(world, out, tmp_path / "log.json")
    unlock.append(out)
    assert record["coins"][COIN_A]["days"][0]["duplicate_rows_dropped"] == 1
    assert all(day["duplicate_rows_dropped"] == 0 for day in record["coins"][COIN_B]["days"])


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
    for path in sorted(first.rglob("*.gz")):
        raw = path.read_bytes()
        assert raw[:2] == b"\x1f\x8b" and raw[4:8] == b"\x00\x00\x00\x00", path  # the gzip MTIME field is zero


# ---------------------------------------------------------------------------
# The scope rule, in a run
# ---------------------------------------------------------------------------


def test_a_pinned_bar_within_the_floors_is_refused(world: World, tmp_path: Path) -> None:
    t = at(DAY_A, A_PARTIAL)
    world.edit_5m(COIN_A, t, **world.truth[(COIN_A, DAY_A)][t])
    world.write()
    refuse(world, tmp_path, f"the 5m bar at t {t} is in the pinned set but is not over the floor of rule 9605acec")


def test_a_bar_over_the_floor_that_is_not_pinned_is_refused_with_both_readings(world: World, tmp_path: Path) -> None:
    t = at(DAY_A, 50)
    row = world.row(rel(COIN_A, "5m"), t)
    world.edit_5m(COIN_A, t, c=row["c"] + Decimal("0.07"))  # 0.07 / 103.17 does not terminate in decimal
    world.write()
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    with pytest.raises(repair.RepairRefusal) as caught:
        call(world, out, log)
    message = str(caught.value)
    assert f"the 5m bar at t {t} is over the floor of rule 9605acec but is not in the pinned set" in message
    assert "c: |trade - E2Xr| 0.07 against floor x |E2Xr|" in message  # the exact reading, two sides of the product
    assert "float relative 0.000678" in message  # the float reading
    assert "rounded" not in message and "\n" not in message
    assert sorted(path.name for path in tmp_path.iterdir()) == ["world"]


def test_a_bar_where_e2xr_has_volume_and_the_trades_have_none_is_refused(world: World, tmp_path: Path) -> None:
    t = at(DAY_A, 50)
    world.trades[(COIN_A, DAY_A)] = make_trades(0, DAY_A, drop_bars=(50,))
    world.write()
    refuse(world, tmp_path, f"the 5m bar at t {t} has volume in E2Xr and none in the trades")


def test_a_pinned_one_sided_row_whose_e2xr_row_has_a_moving_price_is_refused(world: World, tmp_path: Path) -> None:
    t = at(DAY_A, A_ZERO[0])
    row = world.row(rel(COIN_A, "5m"), t)
    assert row["v"] == 0
    world.edit_5m(COIN_A, t, h=row["h"] + 1)
    world.write()
    refuse(world, tmp_path, f"the 5m row at t {t} has volume zero but a moving price")


def test_a_pre_repair_t8_set_unlike_the_pinned_1h_and_1d_times_is_refused(world: World, tmp_path: Path) -> None:
    relative = rel(COIN_A, "1h")
    extra = DAY_A + 3 * MS_1H
    world.edit_row(relative, extra, v=world.row(relative, extra)["v"] + 1)
    world.write()
    refuse(world, tmp_path, "that disagree with their 5m bars \\(T8\\) are not the pinned ones")
    # a pinned row that does not disagree is as wrong
    world.edit_row(relative, extra, v=world.row(relative, extra)["v"] - 1)
    pinned_hour = DAY_A + 9 * MS_1H
    hour_rows = world.rows[rel(COIN_A, "5m")][288 + 9 * 12 : 288 + 10 * 12]  # the file starts one day before DAY_A
    world.edit_row(relative, pinned_hour, **aggregate(hour_rows))
    world.write()
    refuse(world, tmp_path, "that disagree with their 5m bars \\(T8\\) are not the pinned ones")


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
    with pytest.raises(repair.RepairRefusal, match="--out is inside --e2xr"):
        call(world, world.e2xr / "e2xr2", log)
    with pytest.raises(repair.RepairRefusal, match="--out is inside --aggtrades"):
        call(world, world.agg / "e2xr2", log)
    with pytest.raises(repair.RepairRefusal, match="--log is inside --e2xr"):
        call(world, tmp_path / "out", world.e2xr / "log.json")
    with pytest.raises(repair.RepairRefusal, match="--log is inside --aggtrades"):
        call(world, tmp_path / "out", world.agg / "log.json")
    created = [
        world.e2xr / "e2xr2",
        world.agg / "e2xr2",
        tmp_path / "out",
        world.e2xr / "log.json",
        world.agg / "log.json",
    ]
    assert not any(path.exists() for path in created) and not log.exists()


def test_a_log_inside_the_output_folder_is_refused(world: World, tmp_path: Path) -> None:
    # --log equal to --out: both are new in an existing folder, so the call reaches the "--log is inside --out" check
    # (gate 201 finding 1: out / "log.json" was refused earlier, for a missing folder of --log).
    out = tmp_path / "out"
    with pytest.raises(repair.RepairRefusal, match="--log is inside --out"):
        call(world, out, out)
    assert not out.exists()


def test_an_output_whose_parent_folder_is_missing_is_refused(world: World, tmp_path: Path) -> None:
    with pytest.raises(repair.RepairRefusal, match="the folder of --out does not exist"):
        call(world, tmp_path / "missing" / "out", tmp_path / "out.log.json")
    assert not (tmp_path / "missing").exists()


def test_a_manifest_pin_mismatch_is_refused(world: World, tmp_path: Path) -> None:
    refuse(world, tmp_path, "sha256 of manifest.json is not the one on record", e2xr_manifest_sha256="0" * 64)
    refuse(world, tmp_path, "datasetHash is not the one on record", e2xr_dataset_hash="0" * 64)


def test_a_data_file_with_another_hash_than_its_manifest_is_refused(world: World, tmp_path: Path) -> None:
    (world.e2xr / rel(COIN_A, "1h")).write_bytes(gz([b'{"t":1}\n']))
    refuse(world, tmp_path, "sha256 its manifest")


def test_manifest_paths_unlike_the_file_set_are_refused(world: World, tmp_path: Path) -> None:
    world.write_manifest(drop=lock.funding_path(COIN_B))
    refuse(world, tmp_path, "manifest's paths")


def test_a_manifest_the_writer_cannot_reproduce_is_refused(world: World, tmp_path: Path) -> None:
    world.write_manifest(indent=4)
    refuse(world, tmp_path, "manifest writer")


def test_a_manifest_without_the_repair_object_or_with_a_wrong_one_is_refused(world: World, tmp_path: Path) -> None:
    world.repair_object = None
    world.write()
    refuse(world, tmp_path, "holds no repair object as pinned")
    world.repair_object = {"of": "0" * 64, "script": repair.SCRIPT_NAME, "commit": COMMIT}
    world.write()
    refuse(world, tmp_path, "holds no repair object as pinned")
    world.repair_object = {"of": repair.E2X_DATASET_HASH, "script": "horizon/v1/run.py", "commit": COMMIT}
    world.write()
    refuse(world, tmp_path, "holds no repair object as pinned")
    world.repair_object = "a repair"  # type: ignore[assignment]
    world.write()
    refuse(world, tmp_path, "holds no repair object as pinned")


def test_a_manifest_that_already_has_a_repair2_key_is_refused(world: World, tmp_path: Path) -> None:
    world.repair2_object = {"of": world.dataset_hash, "script": repair2.SCRIPT_NAME, "commit": COMMIT}
    world.write()
    refuse(world, tmp_path, "already has a repair2 key")


def test_a_zip_with_another_hash_than_its_pin_is_refused(world: World, tmp_path: Path) -> None:
    days = world.coin_days()
    first = dataclasses.replace(days[0], zip_sha256="0" * 64)
    last = dataclasses.replace(days[2], zip_sha256="0" * 64)
    refuse(world, tmp_path, "does not have its pinned sha256", coin_days=[first, *days[1:]])
    refuse(world, tmp_path, "does not have its pinned sha256", coin_days=[*days[:2], last])


def test_a_missing_zip_is_refused(world: World, tmp_path: Path) -> None:
    (world.agg / zip_name(COIN_B, DAY_B2)).unlink()
    refuse(world, tmp_path, "XRPUSDT-aggTrades-2020-01-17.zip is missing")


def test_a_zip_with_two_members_is_refused(world: World, tmp_path: Path) -> None:
    world.zip_overrides[(COIN_A, DAY_A)] = zip_of(world.trades[(COIN_A, DAY_A)], extra_member=True)
    world.write()
    refuse(world, tmp_path, "exactly one file")
    world.zip_overrides.clear()
    world.zip_overrides[(COIN_B, DAY_B1)] = zip_of(world.trades[(COIN_B, DAY_B1)], header=False, extra_member=True)
    world.write()
    refuse(world, tmp_path, "exactly one file")


def test_a_duplicate_id_with_different_fields_and_a_bad_field_are_refused(world: World, tmp_path: Path) -> None:
    rows = world.trades[(COIN_A, DAY_A)]
    world.trades[(COIN_A, DAY_A)] = [*rows, [rows[10][0], "999.99", *rows[10][2:]]]
    world.write()
    refuse(world, tmp_path, "occurs twice with different fields")
    world.trades[(COIN_A, DAY_A)] = rows
    world.trades[(COIN_A, DAY_A)][10] = [*rows[10][:6], "maybe"]
    world.write()
    refuse(world, tmp_path, "is_buyer_maker")


def test_a_trade_outside_the_coin_day_is_refused(world: World, tmp_path: Path) -> None:
    rows = world.trades[(COIN_B, DAY_B2)]
    world.trades[(COIN_B, DAY_B2)] = [*rows[:-1], [*rows[-1][:5], str(DAY_B2 + MS_1D), rows[-1][6]]]
    world.write()
    refuse(world, tmp_path, "outside the day")


def test_a_null_field_in_the_coin_day_is_refused(world: World, tmp_path: Path) -> None:
    world.edit_row(rel(COIN_A, "5m"), at(DAY_A, 10), qv=None)
    world.write()
    refuse(world, tmp_path, "null or non-numeric qv")


def test_a_missing_5m_row_in_the_coin_day_is_refused(world: World, tmp_path: Path) -> None:
    relative = rel(COIN_B, "5m")
    world.rows[relative] = [row for row in world.rows[relative] if row["t"] != at(DAY_B2, 50)]
    world.write()
    refuse(world, tmp_path, "the 5m file does not hold every bar of 2020-01-17 exactly once")


def test_a_gap_in_the_agg_trade_id_over_the_window_is_refused(world: World, tmp_path: Path) -> None:
    world.trades[(COIN_A, DAY_A)] = make_trades(0, DAY_A, jump=(108, 5))
    world.write()
    refuse(world, tmp_path, "not contiguous")


def test_a_gap_in_the_agg_trade_id_after_the_window_is_not_a_defect(
    world: World, tmp_path: Path, unlock: list[Path]
) -> None:
    """The window of coin A's day is bars 106 to 110: a hole in the ids before bar 111 lies outside it."""
    world.trades[(COIN_A, DAY_A)] = make_trades(0, DAY_A, jump=(111, 5))
    world.write()
    out = tmp_path / "out"
    record = call(world, out, tmp_path / "out.log.json")
    unlock.append(out)
    assert record["rows_changed_total"] == 8 + 2 + 2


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


def test_pins_that_do_not_fit_are_refused(world: World, tmp_path: Path) -> None:
    days = world.coin_days()
    outside = dataclasses.replace(days[0], five_ms=(days[0].day_ms + MS_1D,))
    refuse(world, tmp_path, "is not a bar of the day", coin_days=[outside, *days[1:]])
    off_grid = dataclasses.replace(days[0], hours_ms=(days[0].day_ms + MS_5M,))
    refuse(world, tmp_path, "is not a bar of the day", coin_days=[off_grid, *days[1:]])
    refuse(world, tmp_path, "is pinned twice", coin_days=[*days, days[0]])
    refuse(world, tmp_path, "not in the run", coin_days=days, coins=(COIN_A,))
    refuse(world, tmp_path, "empty or repeat", coin_days=[dataclasses.replace(days[0], days_ms=()), *days[1:]])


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

    monkeypatch.setattr(repair2, "_post_write_checks", forced)
    with pytest.raises(repair.RepairRefusal, match="forced"):
        call(world, out, log)
    assert seen == [True]  # the folder was written when the check ran
    assert not out.exists() and not log.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["world"]


def test_a_day_that_is_not_full_of_volume_after_the_repair_removes_the_output(world: World, tmp_path: Path) -> None:
    """Coin B's day has two pause bars with volume zero: as a full-volume day it fails the check after the writing."""
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    with pytest.raises(repair.RepairRefusal, match="not every 5m bar of 2020-01-16 has volume above zero"):
        call(world, out, log, full_volume_days=((COIN_B, DAY_B1),))
    assert not out.exists() and not log.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["world"]


def test_a_real_defect_in_the_written_output_is_caught_and_removed(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, log = tmp_path / "out", tmp_path / "out.log.json"
    original = repair2._write_output

    def corrupting(path: Path, results: Any, manifest_text: str) -> None:
        original(path, results, manifest_text)
        funding = path / lock.funding_path(COIN_A)
        funding.write_bytes(funding.read_bytes() + b"x")

    monkeypatch.setattr(repair2, "_write_output", corrupting)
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

    monkeypatch.setattr(repair2, "_write_output", failing)
    with pytest.raises(OSError, match="disk full"):
        call(world, out, log)
    assert not out.exists() and not log.exists()


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def argv(world: World, out: Path, log: Path) -> list[str]:
    return [
        "--e2xr",
        str(world.e2xr),
        "--aggtrades",
        str(world.agg),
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
    # the world's manifest is not the pinned E2Xr: the real pins refuse it
    assert repair2.main(argv(world, out, log)) == repair2.EXIT_REFUSED == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("refused: ") and captured.err.count("\n") == 1
    assert captured.out == ""
    assert not out.exists() and not log.exists()


def test_main_without_arguments_exits_2() -> None:
    assert repair2.main([]) == 2


def test_main_reports_a_success_and_an_unexpected_error(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = {
        "commit": COMMIT,
        "git_how": "git",
        "output": {"dataset_hash": "d" * 64, "manifest_sha256": "m" * 64},
        "pinned_rows_total": 30,
        "rows_changed_total": 28,
    }
    monkeypatch.setattr(repair2, "repair2", lambda *args, **kwargs: record)
    assert repair2.main(argv(world, tmp_path / "out", tmp_path / "log.json")) == repair2.EXIT_DONE == 0
    shown = capsys.readouterr().out
    assert f"git commit {COMMIT} (git)" in shown
    assert "d" * 64 in shown and "m" * 64 in shown and "pinned rows 30, rows changed 28" in shown

    def broken(*args: object, **kwargs: object) -> dict[str, Any]:
        raise OSError("secret path /x")

    monkeypatch.setattr(repair2, "repair2", broken)
    assert repair2.main(argv(world, tmp_path / "out", tmp_path / "log.json")) == 2
    assert capsys.readouterr().err == "error: OSError\n"
