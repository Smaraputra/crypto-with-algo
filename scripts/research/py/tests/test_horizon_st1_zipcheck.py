import calendar
import contextlib
import errno
import fcntl
import hashlib
import io
import json
import os
import re
import signal
import socket
import struct
import sys
import threading
import urllib.error
import zipfile
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.st1 import zipcheck

T0 = 1_672_531_200_000  # 2023-01-01T00:00:00Z
T_2025 = 1_735_689_600_000
NAME = "BTCUSDT-aggTrades-2023-01"
HEADER = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker"
ID, PRICE, QTY, FIRST, LAST, TIME, SIDE = range(7)
TYPES = {"id": pa.int64(), "t": pa.int64(), "price": pa.float64(), "qty": pa.float64(), "buyer_maker": pa.bool_()}
EARLY = datetime(2029, 1, 1, tzinfo=UTC)
LATE = datetime(2031, 1, 1, tzinfo=UTC)
NOT_AFTER = ("--not-after", "2030-01-01T00:00:00Z")


def make_rows(count: int = 8) -> list[list[str]]:
    return [
        [
            str(1000 + i),
            f"{100 + i}.5",
            f"{i + 1}.25",
            str(10 * i),
            str(10 * i + 1),
            str(T0 + 1000 * i),
            "true" if i % 2 else "false",
        ]
        for i in range(count)
    ]


def changed(rows: list[list[str]], at: int, column: int, text: str) -> list[list[str]]:
    copy = [list(row) for row in rows]
    copy[at][column] = text
    return copy


def csv_text(rows: list[list[str]], header: bool = True, eol: str = "\n", last_end: bool = True) -> str:
    lines = ([HEADER] if header else []) + [",".join(row) for row in rows]
    return eol.join(lines) + (eol if last_end else "")


def zip_bytes(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry, text in entries.items():
            archive.writestr(entry, text.encode())
    return buffer.getvalue()


def columns_of(rows: list[list[str]]) -> dict[str, list]:
    """What a right reducer writes: by id, each id once, the first of its rows."""
    by_id: dict[int, list[str]] = {}
    for row in rows:
        by_id.setdefault(int(row[ID]), row)
    ordered = [by_id[key] for key in sorted(by_id)]
    return {
        "id": [int(row[ID]) for row in ordered],
        "t": [int(row[TIME]) for row in ordered],
        "price": [float(row[PRICE]) for row in ordered],
        "qty": [float(row[QTY]) for row in ordered],
        "buyer_maker": [row[SIDE].lower() == "true" for row in ordered],
    }


def write_parquet(path: Path, columns: dict[str, list], types: dict | None = None) -> str:
    types = types or TYPES
    table = pa.table({name: pa.array(values, type=types[name]) for name, values in columns.items()})
    pq.write_table(table, path, row_group_size=3)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compare(
    folder: Path,
    rows: list[list[str]],
    columns: dict[str, list] | None = None,
    *,
    name: str = NAME,
    types: dict | None = None,
    output_sha256: str | None = None,
    **text_options,
) -> zipcheck.Outcome:
    packed = folder / "packed.zip"
    packed.write_bytes(zip_bytes({f"{name}.csv": csv_text(rows, **text_options)}))
    parquet = folder / f"{name}.parquet"
    real = write_parquet(parquet, columns_of(rows) if columns is None else columns, types)
    return zipcheck.compare_files(packed, parquet, name, output_sha256 or real)


# 1. Equal


@pytest.mark.parametrize("header", [True, False])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize("last_end", [True, False])
def test_equal(tmp_path, header, eol, last_end):
    outcome = compare(tmp_path, make_rows(), header=header, eol=eol, last_end=last_end)
    assert (outcome.result, outcome.kinds, outcome.rows_zip, outcome.repeats, outcome.sorted) == (
        "equal",
        {},
        8,
        0,
        False,
    )


def test_equal_with_other_ways_of_writing(tmp_path):
    rows = make_rows(6)
    for at, text in enumerate(["1.2345678E7", "1e7", "12.50", "1234567.89012345", "5E-8", "2.5e+3"]):
        rows[at][PRICE] = text
        rows[at][QTY] = text
    rows[0][SIDE] = "TRUE"
    rows[1][SIDE] = "False"
    rows[2][QTY] = "0.100000000000"
    rows[3][TIME] = str(T0 + 5)  # goes back
    rows[4][ID] = "1010"  # a gap
    rows[5][ID] = "1011"
    assert compare(tmp_path, rows).result == "equal"


def test_equal_with_a_time_of_the_next_day(tmp_path):
    name = "BTCUSDT-aggTrades-2023-01-05"
    rows = changed(make_rows(), 7, TIME, str(T0 + 5 * 86_400_000 + 1))
    assert compare(tmp_path, rows, name=name).result == "equal"


# 2. Faults in the Parquet file


def exchange(name):
    def fault(columns):
        columns[name][0], columns[name][1] = columns[name][1], columns[name][0]

    return fault


def lose(at):
    def fault(columns):
        for values in columns.values():
            del values[at]

    return fault


def one_more(columns):
    for name, values in columns.items():
        values.append(values[-1] + 1 if name == "id" else values[-1])


def turn_side(columns):
    columns["buyer_maker"][3] = not columns["buyer_maker"][3]


def last_bit(name):
    def fault(columns):
        columns[name][3] = float(np.nextafter(columns[name][3], np.inf))

    return fault


def small_step(columns):
    columns["price"][3] += 0.00000001


@pytest.mark.parametrize(
    ("fault", "kinds", "first_id"),
    [
        (exchange("price"), {"price": 2}, 1000),
        (exchange("qty"), {"quantity": 2}, 1000),
        (exchange("buyer_maker"), {"side": 2}, 1000),
        (exchange("t"), {"time": 2}, 1000),
        (turn_side, {"side": 1}, 1003),
        (lose(0), {"ids": 1}, 1000),
        (lose(4), {"ids": 1}, 1004),
        (lose(-1), {"ids": 1}, 1007),
        (one_more, {"ids": 1}, 1008),
        (last_bit("price"), {"price": 1}, 1003),
        (last_bit("qty"), {"quantity": 1}, 1003),
        (small_step, {"price": 1}, 1003),
    ],
)
def test_fault_in_parquet(tmp_path, fault, kinds, first_id):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    columns = columns_of(rows)
    fault(columns)
    outcome = compare(tmp_path, rows, columns)
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", kinds, first_id)


def test_column_of_another_type(tmp_path):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    outcome = compare(tmp_path, rows, types={**TYPES, "id": pa.int32()})
    assert (outcome.result, outcome.kinds) == ("differs", {"columns": 1})


@pytest.mark.parametrize(
    ("one", "other", "kinds", "first_id"),
    [
        ("price", "qty", {"price": 8, "quantity": 8}, 1000),
        # With other ids from the first row on, no further column is compared.
        ("id", "t", {"ids": 1}, 1000),
    ],
)
def test_two_columns_changed_over(tmp_path, one, other, kinds, first_id):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    columns = columns_of(rows)
    columns[one], columns[other] = columns[other], columns[one]
    outcome = compare(tmp_path, rows, columns)
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", kinds, first_id)


@pytest.mark.parametrize("column", list(TYPES))
def test_null_in_parquet(tmp_path, column):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    columns = columns_of(rows)
    columns[column][3] = None
    outcome = compare(tmp_path, rows, columns)
    assert (outcome.result, outcome.kinds) == ("differs", {"columns": 1})


def test_not_the_file_of_its_hash(tmp_path):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    outcome = compare(tmp_path, rows, output_sha256="0" * 64)
    assert (outcome.result, outcome.kinds) == ("differs", {"parquet-hash": 1})


# 3. Faults in the zip


@pytest.mark.parametrize("place", [3, 8])
def test_exact_repeat_counts_once(tmp_path, place):
    rows = make_rows()
    rows.insert(place, list(rows[2]))
    outcome = compare(tmp_path, rows)
    assert (outcome.result, outcome.rows_zip, outcome.rows, outcome.repeats, outcome.sorted) == (
        "equal",
        9,
        8,
        1,
        True,
    )


def test_conflict(tmp_path):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    other = list(rows[2])
    other[FIRST] = "999"
    outcome = compare(tmp_path, [*rows, other])
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", {"conflict": 1}, 1002)


def test_rows_out_of_order(tmp_path):
    rows = make_rows()[::-1]
    outcome = compare(tmp_path, rows)
    assert (outcome.result, outcome.sorted, outcome.repeats) == ("equal", True, 0)
    columns = columns_of(rows)
    columns["price"][5] += 1
    outcome = compare(tmp_path, rows, columns)
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", {"price": 1}, 1005)


@pytest.mark.parametrize("moment", [T_2025, T0 - 1])
def test_outside(tmp_path, moment):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    outcome = compare(tmp_path, changed(rows, 7, TIME, str(moment)))
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", {"outside": 1}, 1007)


def test_too_many_rows_out_of_order(tmp_path, monkeypatch):
    rows = make_rows()[::-1]
    assert compare(tmp_path, rows).result == "equal"
    monkeypatch.setattr(zipcheck, "MAX_SORT_ROWS", 7)
    outcome = compare(tmp_path, rows)
    assert (outcome.result, outcome.reason) == ("unread", "too many rows out of order")


# The stand-in for the network and a full data folder


class Response:
    def __init__(self, body: bytes, length: int | None = None, hook=None):
        self.status = 200
        self.headers = {"Content-Length": str(len(body) if length is None else length)}
        self._body = io.BytesIO(body)
        self._hook = hook

    def read(self, size: int = -1) -> bytes:
        if self._hook:
            self._hook()
        return self._body.read(size)

    def close(self) -> None:
        self._body.close()


def answer(status: int):
    def act(url):
        raise urllib.error.HTTPError(url, status, "no", {}, None)

    return act


def cut(url):
    raise ConnectionResetError


class Net:
    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.asked: list[str] = []
        self.script: dict[str, list] = {}
        self.hooks: dict[str, object] = {}

    def __call__(self, url: str) -> Response:
        self.asked.append(url)
        if self.script.get(url):
            return self.script[url].pop(0)(url)
        if url not in self.files:
            answer(404)(url)
        return Response(self.files[url], hook=self.hooks.get(url))


class World:
    """All 240 coin months under their names; only the ones put here have content."""

    def __init__(self, root: Path, daily: tuple[str, str] | None = None):
        self.data = root / "data"
        self.work = root / "work"
        self.work.mkdir(parents=True)
        self.net = Net()
        self.slept: list[float] = []
        self.count = 0
        for symbol in zipcheck.SYMBOLS:
            (self.data / symbol).mkdir(parents=True)
            for year in (2023, 2024):
                for month in range(1, 13):
                    period = f"{year}-{month:02d}"
                    if (symbol, period) == daily:
                        for day in range(1, calendar.monthrange(year, month)[1] + 1):
                            self.placeholder(symbol, f"{period}-{day:02d}")
                    else:
                        self.placeholder(symbol, period)

    def parquet(self, symbol: str, period: str) -> Path:
        return self.data / symbol / f"{symbol}-aggTrades-{period}.parquet"

    def placeholder(self, symbol: str, period: str) -> None:
        path = self.parquet(symbol, period)
        path.write_bytes(b"")
        path.with_suffix(".json").write_text(json.dumps({"source_sha256": "0" * 64, "output_sha256": "0" * 64}))
        self.count += 1

    def url(self, period: str, symbol: str = "BTCUSDT") -> str:
        folder = "monthly" if len(period) == 7 else "daily"
        name = f"{symbol}-aggTrades-{period}"
        return f"https://data.binance.vision/data/futures/um/{folder}/aggTrades/{symbol}/{name}.zip"

    def serve(self, period: str, packed: bytes) -> None:
        url = self.url(period)
        name = url.rsplit("/", 1)[1]
        self.net.files[url] = packed
        self.net.files[url + ".CHECKSUM"] = f"{hashlib.sha256(packed).hexdigest()}  {name}\n".encode()

    def put(
        self,
        period: str = "2023-01",
        rows: list[list[str]] | None = None,
        columns: dict | None = None,
        source_sha256: str | None = None,
    ) -> None:
        rows = make_rows() if rows is None else rows
        packed = zip_bytes({f"BTCUSDT-aggTrades-{period}.csv": csv_text(rows)})
        self.serve(period, packed)
        path = self.parquet("BTCUSDT", period)
        output = write_parquet(path, columns_of(rows) if columns is None else columns)
        hashes = {"source_sha256": source_sha256 or hashlib.sha256(packed).hexdigest(), "output_sha256": output}
        path.with_suffix(".json").write_text(json.dumps(hashes))

    def run(
        self,
        *extra: str,
        only: str | None = "BTCUSDT:2023-01",
        expect: int | None = None,
        min_free: int = 0,
        clock=None,
    ) -> int:
        argv = ["--data", str(self.data), "--work", str(self.work), "--min-free-bytes", str(min_free)]
        argv += ["--expect-files", str(self.count if expect is None else expect)]
        if only:
            argv += ["--only", only]
        return zipcheck.main([*argv, *extra], opener=self.net, sleep=self.slept.append, clock=clock or (lambda: EARLY))

    def fresh_work(self) -> None:
        self.work = self.work.parent / f"{self.work.name}-again"
        self.work.mkdir()
        self.net.asked.clear()

    def log(self) -> list[dict]:
        path = self.work / "compared.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def assert_nothing_packed_left(self) -> None:
        assert set(os.listdir(self.work)) <= {"compared.jsonl", "lock"}


@pytest.fixture
def world(tmp_path) -> World:
    made = World(tmp_path)
    made.put()
    return made


def daily_world(tmp_path: Path, days: int = 28) -> World:
    made = World(tmp_path, daily=("BTCUSDT", "2023-02"))
    for day in range(1, days + 1):
        made.put(f"2023-02-{day:02d}")
    return made


# 4. Unread, and no text of a line anywhere

SECRET = "98765.4321"


def secret_rows() -> list[list[str]]:
    rows = make_rows()
    rows[3][PRICE] = SECRET
    return rows


def one_entry(text: str) -> bytes:
    return zip_bytes({f"{NAME}.csv": text})


def with_field(column: int, text: str) -> bytes:
    return one_entry(csv_text(changed(secret_rows(), 3, column, text)))


def six_and_eight() -> bytes:
    rows = secret_rows()
    rows[4].append(rows[3].pop())
    return one_entry(csv_text(rows))


def empty_line() -> bytes:
    lines = csv_text(secret_rows()).split("\n")
    lines.insert(4, "")
    return one_entry("\n".join(lines))


def broken_zip() -> bytes:
    packed = one_entry(csv_text(secret_rows()))
    return packed[: len(packed) // 2]


UNREAD_CASES = [
    (six_and_eight(), "not seven fields line 5"),
    (with_field(PRICE, "+" + SECRET), "price number form line 5"),
    (with_field(PRICE, "nan"), "price number form line 5"),
    (with_field(PRICE, "1_000"), "price number form line 5"),
    (with_field(PRICE, " " + SECRET), "price number form line 5"),
    (with_field(QTY, "0.000"), "quantity not above zero line 5"),
    (with_field(PRICE, "1234567.890123456"), "price more than 15 digits line 5"),
    (with_field(PRICE, "1.123456789"), "price not a whole number of 0.00000001 line 5"),
    (with_field(ID, "-5"), "id not a whole number line 5"),
    (with_field(SIDE, "maybe"), "side not true or false line 5"),
    (empty_line(), "empty line line 5"),
    (zip_bytes({f"{NAME}.csv": csv_text(secret_rows()), "more.csv": "1"}), "not exactly one entry in the zip"),
    (broken_zip(), "broken zip"),
    (zip_bytes({"other.csv": csv_text(secret_rows())}), "entry of another name"),
    (one_entry(HEADER + "\n"), "no row of trades"),
    # 16 digits with seven places; 0.000000125.
    (with_field(PRICE, "123456789.1234567"), "price more than 15 digits line 5"),
    (with_field(PRICE, "12.5E-8"), "price not a whole number of 0.00000001 line 5"),
    (with_field(ID, "9223372036854775808"), "id too large line 5"),
    (with_field(ID, "1" * 5000), "id too large line 5"),
    (with_field(PRICE, "1\r5"), "carriage return inside a line line 5"),
    (one_entry(csv_text(secret_rows(), last_end=False) + "\r"), "carriage return without line end at the end"),
]


def test_every_reason_is_plain(tmp_path, monkeypatch):
    """The script on the server shows only lines of this form."""
    packed = tmp_path / "packed.zip"
    parquet = tmp_path / f"{NAME}.parquet"
    output = write_parquet(parquet, columns_of(secret_rows()))
    reasons = []
    for content, expected in UNREAD_CASES:
        packed.write_bytes(content)
        reasons.append(zipcheck.compare_files(packed, parquet, NAME, output).reason)
        assert reasons[-1] == expected
    # The reasons of the other tests: the border of the pieces, the rows out of order, and no Parquet file.
    reasons.append(compare(tmp_path, changed(make_rows(), 4, SIDE, "maybe"), columns_of(make_rows())).reason)
    monkeypatch.setattr(zipcheck, "MAX_SORT_ROWS", 7)
    reasons.append(compare(tmp_path, make_rows()[::-1]).reason)
    parquet.write_bytes(b"no parquet")
    reasons.append(zipcheck.compare_files(packed, parquet, NAME, output).reason)
    assert reasons[-3:] == ["side not true or false line 6", "too many rows out of order", "parquet cannot be read"]
    monkeypatch.setattr(zipcheck, "MAX_LINE_BYTES", 100)
    reasons.append(compare(tmp_path, changed(make_rows(), 3, QTY, "1." + "0" * 200)).reason)
    assert reasons[-1] == "line too long"
    for reason in reasons:
        assert re.fullmatch(r"[a-z0-9 .]+", reason), reason


@pytest.mark.parametrize(("packed", "reason"), UNREAD_CASES)
def test_unread(world, capsys, packed, reason):
    world.put(rows=secret_rows())
    assert world.run() == 0
    world.fresh_work()
    capsys.readouterr()
    world.serve("2023-01", packed)
    assert world.run() == 1
    [record] = world.log()
    assert (record["result"], record["reason"]) == ("unread", reason)
    shown = capsys.readouterr()
    everything = shown.out + shown.err + (world.work / "compared.jsonl").read_text()
    assert f" unread {reason} " in shown.out
    for text in (SECRET, "maybe", "1234567.890123456", "1.123456789", "1_000", "123456789.1234567", "12.5E-8"):
        assert text not in everything
    assert "9223372036854775808" not in everything
    world.assert_nothing_packed_left()


# 5. The border of the pieces


def border_sizes() -> list[int]:
    """Sizes that put a border on the end of a row, between \\r and \\n, and inside a row."""
    text = csv_text(make_rows(), eol="\r\n")
    end = 0
    for _ in range(5):
        end = text.index("\n", end) + 1
    return [1, 2, 3, 7, end - 2, end - 1, end, end + 1]


@pytest.mark.parametrize("size", border_sizes())
def test_piece_size_changes_nothing(tmp_path, monkeypatch, size):
    rows = make_rows()
    columns = columns_of(rows)
    # Lines 5 and 6 of the text are rows 3 and 4: the exchange goes over the border.
    columns["price"][3], columns["price"][4] = columns["price"][4], columns["price"][3]
    bad = changed(rows, 4, SIDE, "maybe")

    def answers():
        found = [
            compare(tmp_path, rows, eol="\r\n"),
            compare(tmp_path, rows, eol="\r\n", last_end=False),
            compare(tmp_path, rows, columns, eol="\r\n"),
            compare(tmp_path, bad, columns_of(rows), eol="\r\n"),
        ]
        return [(o.result, o.kinds, o.first_id, o.reason, o.rows_zip) for o in found]

    normal = answers()
    assert [answer_[0] for answer_ in normal] == ["equal", "equal", "differs", "unread"]
    assert normal[2][1] == {"price": 2}
    monkeypatch.setattr(zipcheck, "PIECE_BYTES", size)
    monkeypatch.setattr(zipcheck, "BATCH_ROWS", 4)
    assert answers() == normal


# 6. The names


def refused(world: World, **options) -> None:
    world.fresh_work()
    assert world.run(**options) == 2
    assert world.net.asked == []


def month_missing(world):
    world.parquet("ETHUSDT", "2024-03").unlink()
    world.count -= 1


def one_too_many(world, period):
    """The run is told the right number, as the real one is: only the name is left to refuse it."""
    world.placeholder("ETHUSDT", period)
    world.count -= 1


def both_kinds(world):
    one_too_many(world, "2024-03-01")


def day_missing(world):
    world.parquet("ETHUSDT", "2024-03").unlink()
    world.count -= 1
    for day in range(1, 31):
        world.placeholder("ETHUSDT", f"2024-03-{day:02d}")


def of_2025(world):
    one_too_many(world, "2025-01")


def of_2022(world):
    one_too_many(world, "2022-12")


def folder_for_a_file(world):
    path = world.parquet("ETHUSDT", "2024-03")
    path.unlink()
    path.mkdir()


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (month_missing, "ETHUSDT 2024-03 is not complete"),
        (both_kinds, "ETHUSDT 2024-03 has a monthly file and daily files"),
        (day_missing, "ETHUSDT 2024-03 is not complete"),
        (of_2025, "a .parquet name that does not belong there: 'ETHUSDT-aggTrades-2025-01.parquet'"),
        (of_2022, "a .parquet name that does not belong there: 'ETHUSDT-aggTrades-2022-12.parquet'"),
        (folder_for_a_file, "a .parquet name that is not a file"),
    ],
)
def test_wrong_names(world, capsys, fault, reason):
    assert world.run() == 0
    fault(world)
    capsys.readouterr()
    refused(world)
    assert capsys.readouterr().err == f"ZIPCHECK REFUSED {reason}\n"


def test_wrong_number_of_files(world, capsys):
    assert world.run() == 0
    capsys.readouterr()
    refused(world, expect=world.count + 1)
    assert capsys.readouterr().err == "ZIPCHECK REFUSED 240 files, expected 241\n"
    world.fresh_work()
    argv = ["--data", str(world.data), "--work", str(world.work), "--min-free-bytes", "0"]
    assert zipcheck.main(argv, opener=world.net) == 2
    assert capsys.readouterr().err == "ZIPCHECK REFUSED 240 files, expected 299\n"  # 299 if not given
    assert world.net.asked == []


@pytest.mark.parametrize(
    ("symbol", "period"),
    [("BTCUSDT", "2025-01"), ("BTCUSDT", "2022-12-31"), ("BTCUSDT", "2025-01-01"), ("LTCUSDT", "2023-01")],
)
def test_no_address_of_another_period(symbol, period):
    assert zipcheck.zip_url("BTCUSDT", "2023-01").endswith("/monthly/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2023-01.zip")
    assert "/daily/" in zipcheck.zip_url("BTCUSDT", "2024-12-31")
    with pytest.raises(zipcheck.Refused):
        zipcheck.zip_url(symbol, period)


def test_only_of_another_period_is_refused(world):
    assert world.run() == 0
    refused(world, only="BTCUSDT:2025-01")


# 7. The run


def test_equal_run(world, capsys):
    assert world.run() == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "ZIPCHECK START files 1 done 0"
    assert out[1].startswith(f"FILE 1 of 1 {NAME} equal rows 8 repeats 0 same-zip fetch ")
    assert out[2] == "ZIPCHECK END files 1 equal 1 differs 0 unread 0 other-zip 0 rows 8"
    world.assert_nothing_packed_left()


def test_differs_run(world, capsys):
    columns = columns_of(make_rows())
    columns["price"][2] += 1
    world.put(columns=columns)
    assert world.run() == 1
    assert f"{NAME} differs price 1 first-id 1002 same-zip" in capsys.readouterr().out
    world.assert_nothing_packed_left()


def short_body(url):
    return Response(b"short", length=500)


def long_body(url):
    return Response(b"long", length=1)


@pytest.mark.parametrize(
    ("suffix", "first_try"),
    [
        ("", cut),
        ("", answer(429)),
        ("", answer(503)),
        ("", short_body),
        ("", long_body),
        (".CHECKSUM", short_body),
        (".CHECKSUM", long_body),
    ],
)
def test_second_try_is_good(world, suffix, first_try):
    world.net.script[world.url("2023-01") + suffix] = [first_try]
    assert world.run() == 0
    assert world.slept == [5]


def test_short_zip_body_is_tried_again(world):
    url = world.url("2023-01")
    packed = world.net.files[url]
    world.net.script[url] = [lambda _: Response(packed[:10], length=len(packed))]
    assert world.run() == 0
    assert world.slept == [5]
    world.assert_nothing_packed_left()


@pytest.mark.parametrize(("wrong", "code", "lines"), [(3, 0, 1), (4, 5, 0)])
def test_wrong_checksum(world, wrong, code, lines):
    url = world.url("2023-01") + ".CHECKSUM"
    body = f"{'0' * 64}  {NAME}.zip\n".encode()
    world.net.script[url] = [lambda _: Response(body)] * wrong
    assert world.run() == code
    assert world.slept == [5, 30, 120]
    assert len(world.log()) == lines
    world.assert_nothing_packed_left()


@pytest.mark.parametrize("status", [404, 403, 302])
def test_other_answer(world, status):
    world.net.script[world.url("2023-01")] = [answer(status)]
    assert world.run() == 3
    assert world.slept == []
    world.assert_nothing_packed_left()


def test_too_little_disk(world, capsys):
    assert world.run(min_free=10**18) == 4
    assert os.listdir(world.work) == ["lock"]
    assert "ZIPCHECK END files 0 " in capsys.readouterr().out


@pytest.mark.parametrize(("act", "code"), [("stop", 10), ("interrupt", 10), ("error", 3)])
def test_packed_file_gone_after_stop_and_error(world, act, code):
    def hook():
        assert (world.work / f"{NAME}.zip.part").exists()
        if act == "error":
            raise ValueError
        signal.raise_signal(signal.SIGTERM if act == "stop" else signal.SIGINT)

    world.net.hooks[world.url("2023-01")] = hook
    assert world.run() == code
    assert world.log() == []
    world.assert_nothing_packed_left()


def test_going_on_after_a_stop(tmp_path, capsys):
    world = daily_world(tmp_path)
    third = world.url("2023-02-03")
    world.net.hooks[third] = lambda: signal.raise_signal(signal.SIGTERM)
    assert world.run(only="BTCUSDT:2023-02") == 10
    assert [record["name"][-2:] for record in world.log()] == ["01", "02"]
    assert "ZIPCHECK END files 2 equal 2 " in capsys.readouterr().out
    del world.net.hooks[third]
    world.net.asked.clear()
    assert world.run(only="BTCUSDT:2023-02") == 0
    assert world.url("2023-02-01") not in world.net.asked
    assert world.url("2023-02-02") not in world.net.asked
    assert "ZIPCHECK START files 28 done 2" in capsys.readouterr().out
    assert len(world.log()) == 28


def test_changed_parquet_is_done_again(world):
    assert world.run() == 0
    world.net.asked.clear()
    assert world.run() == 0
    assert world.net.asked == []
    columns = columns_of(make_rows())
    columns["qty"][1] += 1
    world.put(columns=columns)
    assert world.run() == 1
    assert world.url("2023-01") in world.net.asked
    assert [record["result"] for record in world.log()] == ["equal", "differs"]


def test_second_start_is_refused(world):
    assert world.run() == 0
    world.net.asked.clear()
    with open(world.work / "lock", "r+b") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert world.run() == 2
    assert world.net.asked == []


def test_foreign_file_in_work_is_refused(world):
    assert world.run() == 0
    (world.work / "notes.txt").write_text("x")
    world.net.asked.clear()
    assert world.run() == 2
    assert world.net.asked == []


def test_time_before_the_first_file(world):
    assert world.run(*NOT_AFTER, clock=lambda: LATE) == 11
    assert world.net.asked == []
    assert world.log() == []
    assert world.run(*NOT_AFTER) == 0


def test_time_between_two_files(tmp_path):
    world = daily_world(tmp_path)

    def clock():
        return LATE if (world.work / "compared.jsonl").exists() else EARLY

    assert world.run(*NOT_AFTER, only="BTCUSDT:2023-02", clock=clock) == 11
    assert len(world.log()) == 1
    assert world.url("2023-02-02") not in world.net.asked
    world.assert_nothing_packed_left()


def test_time_inside_a_file(world):
    now = [EARLY]
    world.net.hooks[world.url("2023-01")] = lambda: now.__setitem__(0, LATE)
    assert world.run(*NOT_AFTER, clock=lambda: now[0]) == 11
    assert world.url("2023-01") in world.net.asked
    assert world.log() == []
    world.assert_nothing_packed_left()


def test_stop_while_the_line_of_the_log_is_written(world, capsys, monkeypatch):
    real = os.fsync
    raised = []

    def fsync(descriptor):
        if not raised:
            raised.append(True)
            signal.raise_signal(signal.SIGTERM)
        real(descriptor)

    monkeypatch.setattr(os, "fsync", fsync)
    assert world.run() == 10
    assert raised
    # The line was taken into what the run knows before the stop was acted on.
    assert "ZIPCHECK END files 1 equal 1 " in capsys.readouterr().out
    [record] = world.log()
    assert (record["name"], record["result"]) == (NAME, "equal")
    assert (world.work / "compared.jsonl").read_bytes().endswith(b"\n")
    world.assert_nothing_packed_left()
    world.net.asked.clear()
    capsys.readouterr()
    assert world.run() == 0
    assert world.net.asked == []
    assert "ZIPCHECK START files 1 done 1" in capsys.readouterr().out


# The real opening of an address, against a server on this machine only

WHOLE = bytes(range(256)) * (3 * zipcheck.NET_CHUNK // 256) + b"end"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("User-Agent")))
        status, headers, body = {
            "/whole": (200, {"Content-Length": str(len(WHOLE))}, WHOLE),
            "/short": (200, {"Content-Length": "1000"}, b"only ten b"),
            "/moved": (302, {"Location": f"http://127.0.0.1:{self.server.server_port}/elsewhere"}, b""),
            "/elsewhere": (200, {"Content-Length": "2"}, b"ok"),
            "/busy": (503, {"Content-Length": "0"}, b""),
            "/nolength": (200, {}, b"some bytes"),
        }.get(self.path, (404, {"Content-Length": "0"}, b""))
        if self.path == "/reset":
            self.break_off()
            return
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def break_off(self):
        """Ten bytes of a thousand, then a reset of the connection once the test has the headers."""
        self.send_response(200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        self.wfile.write(b"only ten b")
        self.server.go.wait(5)
        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        os.close(self.connection.detach())

    def log_message(self, format, *args):
        return None


@pytest.fixture
def server(monkeypatch):
    # A proxy of the machine must not stand between the test and its own server.
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    made = HTTPServer(("127.0.0.1", 0), Handler)
    made.seen = []
    made.go = threading.Event()
    thread = threading.Thread(target=made.serve_forever, daemon=True)
    thread.start()
    yield made
    made.shutdown()
    made.server_close()
    thread.join()


def ask(server: HTTPServer, path: str) -> bytes:
    response, length = zipcheck._open(zipcheck.open_url, f"http://127.0.0.1:{server.server_port}{path}")
    received = bytearray()
    with contextlib.closing(response):
        zipcheck._body(response, length, received.extend, lambda: None)
    return bytes(received)


def test_real_whole_body(server):
    assert len(WHOLE) > zipcheck.NET_CHUNK
    assert ask(server, "/whole") == WHOLE
    assert server.seen == [("/whole", "curl")]


@pytest.mark.parametrize("path", ["/short", "/busy"])
def test_real_answer_to_try_again(server, path):
    with pytest.raises(zipcheck._Retry):
        ask(server, path)


@pytest.mark.parametrize("path", ["/moved", "/missing", "/nolength"])
def test_real_answer_that_ends_the_run(server, path):
    with pytest.raises(zipcheck.Fail) as failed:
        ask(server, path)
    assert failed.value.code == 3
    # A redirect is not followed.
    assert [seen for seen, _ in server.seen] == [path]


def test_real_connection_that_breaks_off(server):
    response, length = zipcheck._open(zipcheck.open_url, f"http://127.0.0.1:{server.server_port}/reset")
    server.go.set()
    with contextlib.closing(response), pytest.raises(zipcheck._Retry) as failed:
        zipcheck._body(response, length, bytearray().extend, lambda: None)
    # It was the read that failed, not only the count of the bytes.
    assert isinstance(failed.value.__context__, OSError)


# 9. Conflicts, numbers, columns, the memory of texts, slices and borders


@pytest.mark.parametrize(
    ("column", "text"),
    [
        (PRICE, "7.5"),
        (QTY, "7.5"),
        (FIRST, "999"),
        (LAST, "999"),
        (TIME, str(T0 + 7)),
        (SIDE, "true"),
    ],
)
def test_conflict_in_every_field(tmp_path, column, text):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    other = list(rows[2])
    other[column] = text
    outcome = compare(tmp_path, [*rows, other])
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", {"conflict": 1}, 1002)
    assert outcome.repeats == 0


def test_repeat_and_conflict_together(tmp_path):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    other = list(rows[2])
    other[FIRST] = "999"
    outcome = compare(tmp_path, [*rows, other, list(rows[2])])
    assert (outcome.kinds, outcome.rows_zip, outcome.rows, outcome.repeats) == ({"conflict": 1}, 10, 9, 1)


def test_exponent_that_brings_places_back(tmp_path):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    # 12345678.91: nine places before the exponent, two after it.
    assert compare(tmp_path, changed(rows, 3, PRICE, "1.234567891E7")).result == "equal"


@pytest.mark.parametrize(
    ("text", "value"),
    [
        (b".5", 0.5),
        (b"5.", 5.0),
        (b"00012.5", 12.5),
        (b"0.000000010", 0.00000001),
        (b"1E-8", 0.00000001),
        (b"100000000000000000", 100000000000000000.0),
    ],
)
def test_number_with_a_value(text, value):
    assert zipcheck.decimal_value(text) == value


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        (b"1E-9", "not a whole number of 0.00000001"),
        (b"1e400", "too large"),
        (b"1e-400", "not a whole number of 0.00000001"),
        (b"1e" + b"1" * 5000, "exponent too long"),
        (b"", "number form"),
        (b".", "number form"),
        (b"1,5", "number form"),
        (b"0x10", "number form"),
        (b"infinity", "number form"),
        ("\u0661\u0662".encode(), "number form"),
        ("\uff11".encode(), "number form"),
    ],
)
def test_number_without_a_value(text, rule):
    with pytest.raises(zipcheck._BadNumber) as failed:
        zipcheck.decimal_value(text)
    assert failed.value.rule == rule


def test_columns_in_another_order(tmp_path):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    right = columns_of(rows)
    moved = {name: right[name] for name in ("id", "t", "qty", "price", "buyer_maker")}
    outcome = compare(tmp_path, rows, moved)
    assert (outcome.result, outcome.kinds) == ("differs", {"columns": 1})


def even_rows() -> list[list[str]]:
    """Eight rows with lines of one length. Prices and quantities go A B A C A D B C."""
    return [
        [
            str(1000 + i),
            f"10{pick}.5",
            f"{pick}.25",
            str(100 + i),
            str(200 + i),
            str(T0 + 1000 * i),
            "true",
        ]
        for i, pick in enumerate([1, 2, 1, 3, 1, 4, 2, 3])
    ]


def test_full_memory_of_texts(tmp_path, monkeypatch):
    rows = even_rows()
    text = csv_text(rows, header=False)
    assert {len(line) for line in text.splitlines()} == {42}
    monkeypatch.setattr(zipcheck, "CACHE_LIMIT", 3)
    # Two rows in each piece. At the third, A is in the memory and in the piece when the memory is emptied.
    monkeypatch.setattr(zipcheck, "PIECE_BYTES", 2 * 43)
    assert compare(tmp_path, rows, header=False).result == "equal"
    columns = columns_of(rows)
    columns["price"][5], columns["price"][6] = columns["price"][6], columns["price"][5]
    outcome = compare(tmp_path, rows, columns, header=False)
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", {"price": 2}, 1005)


def test_memory_of_texts_stays_small(monkeypatch):
    monkeypatch.setattr(zipcheck, "CACHE_LIMIT", 3)
    cache: dict[bytes, float] = {}
    for texts, values in [
        ([b"1", b"2"], [1.0, 2.0]),
        ([b"1", b"3"], [1.0, 3.0]),
        ([b"1", b"4"], [1.0, 4.0]),
        ([b"2", b"3"], [2.0, 3.0]),
    ]:
        assert zipcheck._decimal_column(texts, "price", 1, cache).tolist() == values
        assert len(cache) <= 3


def test_sorted_way_in_slices(tmp_path, monkeypatch):
    monkeypatch.setattr(zipcheck, "SLICE_ROWS", 3)
    rows = make_rows()[::-1]
    outcome = compare(tmp_path, rows)
    assert (outcome.result, outcome.sorted) == ("equal", True)
    columns = columns_of(rows)
    columns["price"][7] += 1
    outcome = compare(tmp_path, rows, columns)
    assert (outcome.kinds, outcome.first_id) == ({"price": 1}, 1007)
    columns = columns_of(rows)
    lose(-1)(columns)
    outcome = compare(tmp_path, rows, columns)
    assert (outcome.kinds, outcome.first_id) == ({"ids": 1}, 1007)


@pytest.mark.parametrize(
    ("order", "repeats"),
    [
        ([0, 1, 2, 2, 3, 4, 5, 6, 7], 1),
        ([0, 1, 2, 4, 3, 5, 6, 7], 0),
    ],
)
def test_out_of_order_at_the_border_of_a_piece(tmp_path, monkeypatch, order, repeats):
    monkeypatch.setattr(zipcheck, "PIECE_BYTES", 1)
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    outcome = compare(tmp_path, [rows[at] for at in order])
    assert (outcome.result, outcome.sorted, outcome.repeats) == ("equal", True, repeats)


def test_one_row_too_many_in_a_gap(tmp_path):
    rows = make_rows()
    for at in range(4, 8):
        rows[at][ID] = str(1010 + at)
    assert compare(tmp_path, rows).result == "equal"
    columns = columns_of(rows)
    for name, values in columns.items():
        values.insert(4, 1005 if name == "id" else values[3])
    outcome = compare(tmp_path, rows, columns)
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", {"ids": 1}, 1005)


@pytest.mark.parametrize("price", [float("nan"), float("inf"), 0.0, -0.0])
def test_price_that_is_no_price(tmp_path, price):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    columns = columns_of(rows)
    columns["price"][3] = price
    outcome = compare(tmp_path, rows, columns)
    assert (outcome.result, outcome.kinds, outcome.first_id) == ("differs", {"price": 1}, 1003)


def test_last_ms_of_2024_is_inside(tmp_path):
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    assert compare(tmp_path, changed(rows, 7, TIME, str(T_2025 - 1))).result == "equal"


def test_leap_days():
    url = zipcheck.zip_url("BTCUSDT", "2024-02-29")
    assert url.endswith("/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2024-02-29.zip")
    with pytest.raises(zipcheck.Refused):
        zipcheck.zip_url("BTCUSDT", "2023-02-29")


# 10. Long lines, damaged zips, a second line of names


@pytest.mark.parametrize("size", [16 * 1024 * 1024, 7])
def test_line_too_long(tmp_path, monkeypatch, size):
    monkeypatch.setattr(zipcheck, "PIECE_BYTES", size)
    monkeypatch.setattr(zipcheck, "MAX_LINE_BYTES", 100)
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    outcome = compare(tmp_path, changed(rows, 3, QTY, "1." + "0" * 200))
    assert (outcome.result, outcome.reason) == ("unread", "line too long")


def test_long_line_is_not_held_to_its_end(tmp_path, monkeypatch):
    monkeypatch.setattr(zipcheck, "PIECE_BYTES", 10)
    monkeypatch.setattr(zipcheck, "MAX_LINE_BYTES", 100)
    rows = changed(make_rows(), 0, QTY, "1." + "0" * 5000)
    packed = tmp_path / "packed.zip"
    packed.write_bytes(zip_bytes({f"{NAME}.csv": csv_text(rows, header=False)}))
    parquet = tmp_path / f"{NAME}.parquet"
    output = write_parquet(parquet, columns_of(rows))
    calls = []
    outcome = zipcheck.compare_files(packed, parquet, NAME, output, lambda: calls.append(1))
    assert outcome.reason == "line too long"
    # About a dozen pieces reach the limit; the whole line would take 500.
    assert len(calls) < 30


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_zip_damaged_inside(world, compression):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        archive.writestr(f"{NAME}.csv", csv_text(secret_rows()))
    whole = buffer.getvalue()
    if compression == zipfile.ZIP_STORED:
        damaged = whole.replace(SECRET.encode(), b"98765.4322", 1)
    else:
        start = 30 + int.from_bytes(whole[26:28], "little") + int.from_bytes(whole[28:30], "little")
        # A block of the reserved type.
        damaged = whole[:start] + b"\x07" + whole[start + 1 :]
    assert damaged != whole
    world.put(rows=secret_rows())
    world.serve("2023-01", whole)
    assert world.run() == 0
    world.fresh_work()
    world.serve("2023-01", damaged)
    assert world.run() == 1
    [record] = world.log()
    assert (record["result"], record["reason"]) == ("unread", "broken zip")


@pytest.mark.parametrize("size", [16 * 1024 * 1024, 1])
def test_line_of_names_a_second_time(tmp_path, monkeypatch, size):
    monkeypatch.setattr(zipcheck, "PIECE_BYTES", size)
    rows = make_rows()
    assert compare(tmp_path, rows).result == "equal"
    outcome = compare(tmp_path, [*rows[:3], HEADER.split(","), *rows[3:]], columns_of(rows))
    assert (outcome.result, outcome.reason) == ("unread", "id not a whole number line 5")


# 11. Errors of the machine, one request, the disk, memory, the clock


def machine_error(*args):
    def fail(*_args, **_kwargs):
        raise OSError(*args)

    return fail


def break_reading(monkeypatch, place: str, fail) -> None:
    real = pq.ParquetFile

    class RowsFail:
        def __init__(self, handle):
            self.schema_arrow = real(handle).schema_arrow

        def iter_batches(self, **_kwargs):
            fail()
            yield

    if place == "zip list":
        monkeypatch.setattr(zipfile, "_EndRecData", fail)
    elif place == "zip text":
        monkeypatch.setattr(zipfile.ZipExtFile, "read", fail)
    elif place == "parquet open":
        monkeypatch.setattr(pq, "ParquetFile", fail)
    else:
        monkeypatch.setattr(pq, "ParquetFile", RowsFail)


@pytest.mark.parametrize("place", ["zip list", "zip text", "parquet open", "parquet rows"])
def test_error_of_the_machine_while_reading(world, monkeypatch, place):
    assert world.run() == 0
    world.fresh_work()
    break_reading(monkeypatch, place, machine_error(errno.EIO, "read failed"))
    assert world.run() == 3
    assert world.log() == []
    world.assert_nothing_packed_left()


@pytest.mark.parametrize(
    ("place", "reason"),
    [
        ("zip text", "broken zip"),
        ("parquet open", "parquet cannot be read"),
        ("parquet rows", "parquet cannot be read"),
    ],
)
def test_error_without_a_number_is_the_file(world, monkeypatch, place, reason):
    assert world.run() == 0
    world.fresh_work()
    break_reading(monkeypatch, place, machine_error("bad data"))
    assert world.run() == 1
    [record] = world.log()
    assert (record["result"], record["reason"]) == ("unread", reason)


def test_disk_full_while_the_zip_is_written(world, monkeypatch):
    class Full:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        write = staticmethod(machine_error(errno.ENOSPC, "no space"))

    def fake_open(path, mode="r", *args, **kwargs):
        handle = open(path, mode, *args, **kwargs)
        if str(path).endswith(".zip.part") and mode == "wb":
            handle.close()
            return Full()
        return handle

    monkeypatch.setattr(zipcheck, "open", fake_open, raising=False)
    assert world.run() == 4
    assert world.log() == []
    world.assert_nothing_packed_left()


def test_one_request_for_each_address(world):
    assert world.run() == 0
    url = world.url("2023-01")
    assert world.net.asked == [url + ".CHECKSUM", url]


def test_room_for_the_file_itself(world, monkeypatch):
    length = len(world.net.files[world.url("2023-01")])
    free = [1000 + length - 1]
    parts_at_the_look = []

    def disk_usage(path):
        parts_at_the_look.extend(Path(path).glob("*.part"))
        return SimpleNamespace(free=free[0])

    monkeypatch.setattr(zipcheck.shutil, "disk_usage", disk_usage)
    assert world.run(min_free=1000) == 4
    assert os.listdir(world.work) == ["lock"]
    free[0] = 1000 + length
    assert world.run(min_free=1000) == 0
    assert parts_at_the_look == []


@pytest.mark.parametrize(("platform", "kb"), [("linux", 987_654_321), ("darwin", 964_506)])
def test_memory_in_kb(monkeypatch, platform, kb):
    monkeypatch.setattr(zipcheck.resource, "getrusage", lambda _: SimpleNamespace(ru_maxrss=987_654_321))
    monkeypatch.setattr(sys, "platform", platform)
    assert zipcheck._peak_memory_kb() == kb


def test_memory_is_in_the_log_and_not_on_the_screen(world, capsys, monkeypatch):
    monkeypatch.setattr(zipcheck.resource, "getrusage", lambda _: SimpleNamespace(ru_maxrss=987_654_321))
    assert world.run() == 0
    [record] = world.log()
    assert record["peak_memory_kb"] == (964_506 if sys.platform == "darwin" else 987_654_321)
    shown = capsys.readouterr()
    for number in ("964506", "987654321"):
        assert number not in shown.out + shown.err


def test_at_most_one_packed_file(tmp_path):
    world = daily_world(tmp_path)
    seen = []

    def look(name):
        return lambda: seen.append((name, sorted(path.name for path in world.work.glob("*.part"))))

    for day in range(1, 29):
        name = f"BTCUSDT-aggTrades-2023-02-{day:02d}.zip"
        world.net.hooks[world.url(f"2023-02-{day:02d}")] = look(name)
    assert world.run(only="BTCUSDT:2023-02") == 0
    assert len({name for name, _ in seen}) == 28
    assert all(parts == [f"{name}.part"] for name, parts in seen)


def test_time_while_a_file_is_fetched(world, monkeypatch):
    monkeypatch.setattr(zipcheck, "NET_CHUNK", 10)
    assert world.run() == 0
    world.fresh_work()
    assert len(world.net.files[world.url("2023-01")]) > 10
    now = [EARLY]
    reads = []

    def hook():
        reads.append(1)
        now[0] = LATE

    world.net.hooks[world.url("2023-01")] = hook
    assert world.run(*NOT_AFTER, clock=lambda: now[0]) == 11
    assert len(reads) == 1
    world.assert_nothing_packed_left()


def test_time_while_a_file_is_compared(tmp_path, monkeypatch):
    rows = even_rows()
    monkeypatch.setattr(zipcheck, "PIECE_BYTES", 43)
    packed = tmp_path / "packed.zip"
    packed.write_bytes(zip_bytes({f"{NAME}.csv": csv_text(rows, header=False)}))
    parquet = tmp_path / f"{NAME}.parquet"
    output = write_parquet(parquet, columns_of(rows))
    calls = []
    zipcheck.file_sha256(parquet, lambda: calls.append(1))
    for_the_hash = len(calls)
    calls.clear()
    outcome = zipcheck.compare_files(packed, parquet, NAME, output, lambda: calls.append(1))
    assert outcome.result == "equal"
    assert len(calls) >= for_the_hash + 8
    calls.clear()

    def late():
        calls.append(1)
        if len(calls) > for_the_hash + 3:
            raise zipcheck.TimeUp

    with pytest.raises(zipcheck.TimeUp):
        zipcheck.compare_files(packed, parquet, NAME, output, late)


def test_time_while_a_finished_file_is_hashed(world):
    assert world.run() == 0
    assert world.run(*NOT_AFTER, clock=lambda: LATE) == 11


# 12. The log, files done again, refusals


def test_cut_off_line_of_the_log(world, capsys):
    world.put("2023-03")
    assert world.run() == 0
    assert world.run(only="BTCUSDT:2023-03") == 0
    log = world.work / "compared.jsonl"
    log.write_bytes(log.read_bytes()[:-10])
    world.net.asked.clear()
    assert world.run(only="BTCUSDT:2023-03") == 0
    assert world.url("2023-03") in world.net.asked
    world.net.asked.clear()
    capsys.readouterr()
    assert world.run() == 0
    assert world.run(only="BTCUSDT:2023-03") == 0
    assert world.net.asked == []
    assert capsys.readouterr().out.count("ZIPCHECK START files 1 done 1") == 2
    assert [record["name"][-7:] for record in world.log()] == ["2023-01", "2023-03"]


@pytest.mark.parametrize("line", ["hello", '{"name": "x"}', '{"name": "x", "result": "fine"}', "[1]"])
def test_line_of_another_program_in_the_log(world, line):
    assert world.run() == 0
    with open(world.work / "compared.jsonl", "a") as log:
        log.write(line + "\n")
    world.net.asked.clear()
    assert world.run() == 2
    assert world.net.asked == []


def test_file_that_differs_is_done_again(world):
    columns = columns_of(make_rows())
    columns["price"][2] += 1
    world.put(columns=columns)
    assert world.run() == 1
    world.net.asked.clear()
    assert world.run() == 1
    assert world.url("2023-01") in world.net.asked
    world.put()
    assert world.run() == 0
    assert [record["result"] for record in world.log()] == ["differs", "differs", "equal"]


def test_file_that_was_unread_is_done_again(world):
    good = world.net.files[world.url("2023-01")]
    world.serve("2023-01", broken_zip())
    assert world.run() == 1
    world.net.asked.clear()
    assert world.run() == 1
    assert world.url("2023-01") in world.net.asked
    # Only the zip is put right: the Parquet file stays as it was.
    world.serve("2023-01", good)
    assert world.run() == 0
    assert [record["result"] for record in world.log()] == ["unread", "unread", "equal"]


def test_no_json_beside_a_parquet_file(world):
    assert world.run() == 0
    world.parquet("ETHUSDT", "2024-03").with_suffix(".json").unlink()
    refused(world)


@pytest.mark.parametrize("value", ["0" * 63, "g" * 64, 5])
@pytest.mark.parametrize("key", ["source_sha256", "output_sha256"])
def test_hash_of_another_form(world, key, value):
    assert world.run() == 0
    hashes = {"source_sha256": "0" * 64, "output_sha256": "0" * 64, key: value}
    world.parquet("ETHUSDT", "2024-03").with_suffix(".json").write_text(json.dumps(hashes))
    refused(world)


def test_work_inside_data(world):
    assert world.run() == 0
    world.work = world.data / "work"
    world.work.mkdir()
    world.net.asked.clear()
    assert world.run() == 2
    assert world.net.asked == []


# 8. The other zip


def test_other_zip_with_the_same_rows(world, capsys):
    world.put(source_sha256="a" * 64)
    assert world.run() == 0
    [record] = world.log()
    assert (record["result"], record["zip"]) == ("equal", "other-zip")
    assert "other-zip 1 rows 8" in capsys.readouterr().out
