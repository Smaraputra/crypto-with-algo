"""Fetch each zip of trades once more and hold the reduced Parquet file against it, row by row.

This reading of the zips is written on its own, so that a fault of the reducing program cannot hide in it.
"""

import argparse
import calendar
import contextlib
import errno
import fcntl
import hashlib
import http.client
import json
import lzma
import math
import os
import re
import resource
import shutil
import signal
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pyarrow.parquet as pq

SYMBOLS = (
    "AAVEUSDT",
    "ADAUSDT",
    "BNBUSDT",
    "BTCUSDT",
    "DOGEUSDT",
    "ETHUSDT",
    "NEARUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ZECUSDT",
)
MONTHS = tuple(f"{year}-{month:02d}" for year in (2023, 2024) for month in range(1, 13))
DAYS = {
    month: tuple(f"{month}-{day:02d}" for day in range(1, calendar.monthrange(int(month[:4]), int(month[5:]))[1] + 1))
    for month in MONTHS
}
BASE_URL = "https://data.binance.vision/data/futures/um"
HEADER = b"agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker"
FIELDS = 7
START_MS = 1_672_531_200_000  # 2023-01-01T00:00:00Z
END_MS = 1_735_689_600_000  # 2025-01-01T00:00:00Z
INT64_MAX = 2**63 - 1

PIECE_BYTES = 16 * 1024 * 1024
BATCH_ROWS = 262_144
SLICE_ROWS = 1_000_000
MAX_SORT_ROWS = 12_000_000
MAX_LINE_BYTES = 1024 * 1024
CACHE_LIMIT = 1_000_000

DELAYS = (5, 30, 120)
NET_TIMEOUT = 30
NET_CHUNK = 1024 * 1024
MAX_CHECKSUM_BYTES = 4096

LOG_NAME = "compared.jsonl"
LOCK_NAME = "lock"

PARQUET_NAMES = ["id", "t", "price", "qty", "buyer_maker"]
PARQUET_TYPES = ["int64", "int64", "double", "double", "bool"]
PARQUET_DTYPES = (np.int64, np.int64, np.float64, np.float64, np.bool_)

SIDES = {b"true": True, b"false": False}
NUMBER = re.compile(rb"(?:([0-9]+)(?:\.([0-9]*))?|\.([0-9]+))(?:[eE]([+-]?[0-9]+))?")
HEX64 = re.compile(r"[0-9a-fA-F]{64}")


class Refused(Exception):
    """Wrong use, wrong names, wrong folder or a second start."""


class Fail(Exception):
    def __init__(self, code: int, why: str) -> None:
        super().__init__(why)
        self.code = code


class Stopped(BaseException):
    """SIGINT or SIGTERM. Not an Exception, so that no handler of faults takes it."""


class TimeUp(BaseException):
    """The time of --not-after has come."""


class Unread(Exception):
    """A file that cannot be read by the rules. Carries the rule and the line, never any text of the file."""

    def __init__(self, rule: str, line: int | None = None) -> None:
        super().__init__(rule if line is None else f"{rule} line {line}")


class _Retry(Exception):
    pass


class _OutOfOrder(Exception):
    pass


class _BadColumns(Exception):
    pass


class _BadNumber(Exception):
    def __init__(self, rule: str) -> None:
        super().__init__(rule)
        self.rule = rule


def _no_tick() -> None:
    return None


def file_sha256(path: Path, tick: Callable[[], None] = _no_tick) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(NET_CHUNK):
            digest.update(chunk)
            tick()
    return digest.hexdigest()


# Reading the lines of the zip


class Rows(NamedTuple):
    id: np.ndarray
    t: np.ndarray
    price: np.ndarray
    qty: np.ndarray
    maker: np.ndarray
    first: np.ndarray
    last: np.ndarray


def decimal_value(text: bytes) -> float:
    """The float64 nearest to a price or quantity that keeps to the rules."""
    if len(text) <= 15:
        whole, _, fraction = text.partition(b".")
        if whole.isdigit() and (not fraction or (fraction.isdigit() and len(fraction) <= 8)):
            value = float(text)
            if value > 0:
                return value
    match = NUMBER.fullmatch(text)
    if match is None:
        raise _BadNumber("number form")
    whole, fraction, bare_fraction, exponent = match.groups()
    fraction = fraction or bare_fraction or b""
    digits = ((whole or b"") + fraction).lstrip(b"0")
    if not digits:
        raise _BadNumber("not above zero")
    significant = digits.rstrip(b"0")
    if len(significant) > 15:
        raise _BadNumber("more than 15 digits")
    try:
        power = int(exponent or b"0")
    except ValueError:
        raise _BadNumber("exponent too long") from None
    if power - len(fraction) + len(digits) - len(significant) < -8:
        raise _BadNumber("not a whole number of 0.00000001")
    value = float(text)
    if not math.isfinite(value):
        raise _BadNumber("too large")
    return value


def _fits_int64(text: bytes) -> bool:
    try:
        return int(text) <= INT64_MAX
    except ValueError:
        return False


def _whole_column(texts: list[bytes], column: str, line: int) -> np.ndarray:
    if b"" in texts or not b"".join(texts).isdigit():
        at = next(i for i, text in enumerate(texts) if not text.isdigit())
        raise Unread(f"{column} not a whole number", line + at)
    try:
        return np.fromiter(map(int, texts), np.int64, len(texts))
    except (ValueError, OverflowError):
        at = next(i for i, text in enumerate(texts) if not _fits_int64(text))
        raise Unread(f"{column} too large", line + at) from None


def _decimal_column(texts: list[bytes], column: str, line: int, cache: dict[bytes, float]) -> np.ndarray:
    missing = set(texts).difference(cache)
    if len(cache) + len(missing) > CACHE_LIMIT:
        cache.clear()
        missing = set(texts)
    try:
        for text in missing:
            cache[text] = decimal_value(text)
    except _BadNumber:
        for at, text in enumerate(texts):
            try:
                decimal_value(text)
            except _BadNumber as bad:
                raise Unread(f"{column} {bad.rule}", line + at) from None
        raise
    return np.fromiter(map(cache.__getitem__, texts), np.float64, len(texts))


def _side_column(texts: list[bytes], line: int) -> np.ndarray:
    lowered = [text.lower() for text in texts]
    try:
        return np.fromiter(map(SIDES.__getitem__, lowered), np.bool_, len(lowered))
    except KeyError:
        at = next(i for i, text in enumerate(lowered) if text not in SIDES)
        raise Unread("side not true or false", line + at) from None


def _parse_block(block: bytes, line: int, prices: dict[bytes, float], quantities: dict[bytes, float]) -> Rows:
    """Whole lines, each with its end. `line` is the number of the first of them."""
    if b"\r" in block:
        block = block.replace(b"\r\n", b"\n")
        at = block.find(b"\r")
        if at >= 0:
            raise Unread("carriage return inside a line", line + block.count(b"\n", 0, at))
    if block.startswith(b"\n"):
        raise Unread("empty line", line)
    at = block.find(b"\n\n")
    if at >= 0:
        raise Unread("empty line", line + block.count(b"\n", 0, at) + 1)
    raw = np.frombuffer(block, np.uint8)
    ends = np.flatnonzero(raw == ord("\n"))
    if np.diff(ends, prepend=-1).max() - 1 > MAX_LINE_BYTES:
        raise Unread("line too long")
    commas = np.flatnonzero(raw == ord(","))
    per_line = np.diff(np.searchsorted(commas, ends), prepend=0)
    wrong = np.flatnonzero(per_line != FIELDS - 1)
    if wrong.size:
        raise Unread("not seven fields", line + int(wrong[0]))
    pieces = block.replace(b"\n", b",").split(b",")
    del pieces[-1]
    return Rows(
        id=_whole_column(pieces[0::FIELDS], "id", line),
        price=_decimal_column(pieces[1::FIELDS], "price", line, prices),
        qty=_decimal_column(pieces[2::FIELDS], "quantity", line, quantities),
        first=_whole_column(pieces[3::FIELDS], "first trade id", line),
        last=_whole_column(pieces[4::FIELDS], "last trade id", line),
        t=_whole_column(pieces[5::FIELDS], "time", line),
        maker=_side_column(pieces[6::FIELDS], line),
    )


@contextlib.contextmanager
def _zip_faults() -> Iterator[None]:
    try:
        yield
    except OSError as error:
        # With a number it is the machine that failed, and the file may be sound.
        if error.errno is not None:
            raise
        raise Unread("broken zip") from None
    except (
        zipfile.BadZipFile,
        zlib.error,
        lzma.LZMAError,
        EOFError,
        NotImplementedError,
        RuntimeError,
        ValueError,
    ) as error:
        # zipfile turns a failed read of the list of entries into BadZipFile.
        cause = error.__context__
        if isinstance(cause, OSError) and cause.errno is not None:
            raise cause from None
        raise Unread("broken zip") from None


def _blocks(zip_path: Path, name: str, tick: Callable[[], None]) -> Iterator[bytes]:
    """The unpacked entry in pieces of whole lines, a missing end of the last line added."""
    with _zip_faults():
        archive = zipfile.ZipFile(zip_path)
    with archive:
        entries = archive.infolist()
        if len(entries) != 1:
            raise Unread("not exactly one entry in the zip")
        if entries[0].filename != f"{name}.csv":
            raise Unread("entry of another name")
        with _zip_faults():
            handle = archive.open(entries[0])
        with handle:
            held = b""
            while True:
                tick()
                with _zip_faults():
                    data = handle.read(PIECE_BYTES)
                if not data:
                    break
                held += data
                cut = held.rfind(b"\n") + 1
                if cut:
                    yield held[:cut]
                    held = held[cut:]
                # One more than a line may have, for the \r of an end that is not yet whole.
                if len(held) > MAX_LINE_BYTES + 1:
                    raise Unread("line too long")
            if held:
                # A lone \r before the added end would pass for \r\n.
                if held.endswith(b"\r"):
                    raise Unread("carriage return without line end at the end")
                yield held + b"\n"


def _rows_of(zip_path: Path, name: str, tick: Callable[[], None]) -> Iterator[Rows]:
    prices: dict[bytes, float] = {}
    quantities: dict[bytes, float] = {}
    line = 1
    at_start = True
    found = False
    with contextlib.closing(_blocks(zip_path, name, tick)) as blocks:
        for block in blocks:
            if at_start:
                at_start = False
                end = block.find(b"\n") + 1
                if block[:end] in (HEADER + b"\n", HEADER + b"\r\n"):
                    block = block[end:]
                    line = 2
            if not block:
                continue
            rows = _parse_block(block, line, prices, quantities)
            line += len(rows.id)
            found = True
            yield rows
    if not found:
        raise Unread("no row of trades")


# Comparing


class _Parquet:
    """Hands out the rows of the Parquet file in the numbers asked for."""

    def __init__(self, handle: Any) -> None:
        try:
            source = pq.ParquetFile(handle)
            schema = source.schema_arrow
            self.columns_ok = list(schema.names) == PARQUET_NAMES and [str(f.type) for f in schema] == PARQUET_TYPES
            self._batches = source.iter_batches(batch_size=BATCH_ROWS, use_threads=False) if self.columns_ok else None
        except MemoryError:
            raise
        except OSError as error:
            if error.errno is not None:
                raise
            raise Unread("parquet cannot be read") from None
        except Exception:
            raise Unread("parquet cannot be read") from None
        self._held: tuple[np.ndarray, ...] | None = None
        self._at = 0

    def _next(self) -> tuple[np.ndarray, ...] | None:
        try:
            batch = next(self._batches, None)
            if batch is None:
                return None
            columns = [batch.column(i) for i in range(len(PARQUET_NAMES))]
            if any(column.null_count for column in columns):
                raise _BadColumns
            return tuple(column.to_numpy(zero_copy_only=False) for column in columns)
        except (MemoryError, _BadColumns):
            raise
        except OSError as error:
            if error.errno is not None:
                raise
            raise Unread("parquet cannot be read") from None
        except Exception:
            raise Unread("parquet cannot be read") from None

    def take(self, count: int) -> tuple[np.ndarray, ...]:
        """Exactly `count` rows, fewer only at the end of the file."""
        parts = []
        need = count
        while need:
            if self._held is None or self._at == len(self._held[0]):
                self._held = self._next()
                self._at = 0
                if self._held is None:
                    break
            part = tuple(column[self._at : self._at + need] for column in self._held)
            parts.append(part)
            self._at += len(part[0])
            need -= len(part[0])
        if not parts:
            return tuple(np.empty(0, dtype) for dtype in PARQUET_DTYPES)
        return tuple(np.concatenate(column) for column in zip(*parts, strict=True))


class _Comparer:
    def __init__(self, parquet: _Parquet) -> None:
        self.kinds: dict[str, int] = {}
        self.first_id: int | None = None
        self._parquet = parquet
        self._done = False
        if not parquet.columns_ok:
            self._bad_columns()

    def note(self, kind: str, count: int, first_id: int | None = None) -> None:
        self.kinds[kind] = self.kinds.get(kind, 0) + int(count)
        if first_id is not None and (self.first_id is None or first_id < self.first_id):
            self.first_id = int(first_id)

    def _bad_columns(self) -> None:
        self.kinds["columns"] = 1
        self._done = True

    def add(self, rows: Rows) -> None:
        if self._done:
            return
        try:
            ids, times, prices, quantities, makers = self._parquet.take(len(rows.id))
        except _BadColumns:
            self._bad_columns()
            return
        held = len(ids)
        unequal = np.flatnonzero(rows.id[:held] != ids)
        same = int(unequal[0]) if unequal.size else held
        for kind, ours, theirs in (
            ("time", rows.t, times),
            ("price", rows.price, prices),
            ("quantity", rows.qty, quantities),
            ("side", rows.maker, makers),
        ):
            wrong = np.flatnonzero(ours[:same] != theirs[:same])
            if wrong.size:
                self.note(kind, wrong.size, int(rows.id[wrong[0]]))
        if same < len(rows.id):
            at = int(rows.id[same])
            if unequal.size:
                at = min(at, int(ids[same]))
            self.note("ids", 1, at)
            self._done = True

    def finish(self) -> None:
        """The zip has ended: the Parquet file has to end here too."""
        if self._done:
            return
        try:
            ids = self._parquet.take(1)[0]
        except _BadColumns:
            self._bad_columns()
            return
        if len(ids):
            self.note("ids", 1, int(ids[0]))


@dataclass
class Outcome:
    result: str
    parquet_sha256: str
    kinds: dict[str, int] = field(default_factory=dict)
    first_id: int | None = None
    reason: str | None = None
    rows_zip: int | None = None
    rows: int | None = None
    repeats: int | None = None
    sorted: bool = False


def _note_outside(comparer: _Comparer, rows: Rows) -> None:
    outside = (rows.t < START_MS) | (rows.t >= END_MS)
    if outside.any():
        comparer.note("outside", np.count_nonzero(outside), int(rows.id[outside].min()))


def _compare_in_order(zip_path: Path, name: str, comparer: _Comparer, tick: Callable[[], None]) -> tuple[int, int]:
    total = 0
    previous = -1
    with contextlib.closing(_rows_of(zip_path, name, tick)) as pieces:
        for rows in pieces:
            if rows.id[0] <= previous or np.any(rows.id[1:] <= rows.id[:-1]):
                raise _OutOfOrder
            previous = int(rows.id[-1])
            total += len(rows.id)
            _note_outside(comparer, rows)
            comparer.add(rows)
    return total, total


def _whole_file(zip_path: Path, name: str, tick: Callable[[], None]) -> Rows:
    pieces: list[Rows] = []
    total = 0
    with contextlib.closing(_rows_of(zip_path, name, tick)) as source:
        for rows in source:
            total += len(rows.id)
            if total > MAX_SORT_ROWS:
                raise Unread("too many rows out of order")
            pieces.append(rows)
    return Rows(*(np.concatenate(column) for column in zip(*pieces, strict=True)))


def _count_repeats(rows: Rows, tick: Callable[[], None]) -> int:
    """Rows that are the same as another one in all seven fields, beyond the first of them."""
    order = np.lexsort((rows.maker, rows.t, rows.last, rows.first, rows.qty, rows.price, rows.id))
    tick()
    same = np.ones(len(order) - 1, np.bool_)
    for column in rows:
        ordered = column[order]
        same &= ordered[1:] == ordered[:-1]
        tick()
    return int(np.count_nonzero(same))


def _compare_sorted(zip_path: Path, name: str, comparer: _Comparer, tick: Callable[[], None]) -> tuple[int, int]:
    rows = _whole_file(zip_path, name, tick)
    total = len(rows.id)
    _note_outside(comparer, rows)
    repeats = _count_repeats(rows, tick)

    by_id = np.argsort(rows.id, kind="stable")
    ids = rows.id[by_id]
    head = np.concatenate((np.ones(1, np.bool_), ids[1:] != ids[:-1]))
    first_rows = by_id[head]
    group = np.cumsum(head) - 1
    tick()
    differs = np.zeros(total, np.bool_)
    for column in rows:
        differs |= column[by_id] != column[first_rows][group]
        tick()
    conflicts = np.unique(ids[differs])
    if conflicts.size:
        comparer.note("conflict", conflicts.size, int(conflicts[0]))

    for start in range(0, len(first_rows), SLICE_ROWS):
        take = first_rows[start : start + SLICE_ROWS]
        comparer.add(Rows(*(column[take] for column in rows)))
        tick()
    return total, total - repeats


def compare_files(
    zip_path: Path, parquet_path: Path, name: str, output_sha256: str, tick: Callable[[], None] = _no_tick
) -> Outcome:
    """Hold one Parquet file against the packed file it was made from. `name` is that of the period."""
    parquet_sha = file_sha256(parquet_path, tick)
    in_order = True

    def attempt() -> tuple[_Comparer, int, int]:
        with open(parquet_path, "rb") as handle:
            comparer = _Comparer(_Parquet(handle))
            if parquet_sha != output_sha256.lower():
                comparer.note("parquet-hash", 1)
            compare = _compare_in_order if in_order else _compare_sorted
            total, kept = compare(zip_path, name, comparer, tick)
            comparer.finish()
        return comparer, total, kept

    try:
        try:
            comparer, total, kept = attempt()
        except _OutOfOrder:
            in_order = False
            comparer, total, kept = attempt()
    except Unread as unread:
        return Outcome("unread", parquet_sha, reason=str(unread), sorted=not in_order)
    return Outcome(
        "differs" if comparer.kinds else "equal",
        parquet_sha,
        kinds=comparer.kinds,
        first_id=comparer.first_id,
        rows_zip=total,
        rows=kept,
        repeats=total - kept,
        sorted=not in_order,
    )


# The names


@dataclass(frozen=True)
class Item:
    symbol: str
    month: str
    period: str
    parquet: Path
    source_sha256: str
    output_sha256: str

    @property
    def name(self) -> str:
        return f"{self.symbol}-aggTrades-{self.period}"


def zip_url(symbol: str, period: str) -> str:
    if symbol not in SYMBOLS:
        raise Refused("a symbol that is not in the list")
    if period in MONTHS:
        folder = "monthly"
    elif period in DAYS.get(period[:7], ()):
        folder = "daily"
    else:
        raise Refused("a period outside of 2023-01 to 2024-12")
    return f"{BASE_URL}/{folder}/aggTrades/{symbol}/{symbol}-aggTrades-{period}.zip"


def _parquet_entries(data: Path) -> Iterator[Path]:
    seen: set[str] = set()
    folders = [str(data)]
    while folders:
        folder = folders.pop()
        real = os.path.realpath(folder)
        if real in seen:
            continue
        seen.add(real)
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.lower().endswith(".parquet"):
                    yield Path(entry.path)
                elif entry.is_dir():
                    folders.append(entry.path)


def _read_hashes(parquet: Path) -> tuple[str, str]:
    beside = parquet.with_suffix(".json")
    try:
        content = json.loads(beside.read_bytes())
        hashes = (content["source_sha256"], content["output_sha256"])
        if not all(isinstance(value, str) and HEX64.fullmatch(value) for value in hashes):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused(f"no usable {beside.name}") from None
    return hashes[0].lower(), hashes[1].lower()


def list_files(data: Path, expect_files: int) -> list[Item]:
    """Every file that has to be there, in the order of work. Anything else under a .parquet name is refused."""
    if not data.is_dir():
        raise Refused("--data is not a folder")
    found = set(_parquet_entries(data))
    chosen: list[tuple[str, str, str, Path]] = []
    for symbol in SYMBOLS:
        for month in MONTHS:
            paths = {period: data / symbol / f"{symbol}-aggTrades-{period}.parquet" for period in (month, *DAYS[month])}
            days = [period for period in DAYS[month] if paths[period] in found]
            if paths[month] in found:
                if days:
                    raise Refused(f"{symbol} {month} has a monthly file and daily files")
                periods = [month]
            elif len(days) == len(DAYS[month]):
                periods = days
            else:
                raise Refused(f"{symbol} {month} is not complete")
            chosen.extend((symbol, month, period, paths[period]) for period in periods)
    extra = found - {path for *_, path in chosen}
    if extra:
        raise Refused(f"a .parquet name that does not belong there: {ascii(min(extra).name)}")
    if not all(path.is_file() for *_, path in chosen):
        raise Refused("a .parquet name that is not a file")
    if len(chosen) != expect_files:
        raise Refused(f"{len(chosen)} files, expected {expect_files}")
    return [Item(symbol, month, period, path, *_read_hashes(path)) for symbol, month, period, path in chosen]


# Network


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_url(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "curl"})
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=NET_TIMEOUT)


def _status_fault(status: int) -> Exception:
    if status == 429 or 500 <= status < 600:
        return _Retry()
    return Fail(3, f"HTTP answer {int(status)}")


def _open(opener: Callable[[str], Any], url: str) -> tuple[Any, int]:
    """The answer and the length it gives for its body."""
    try:
        response = opener(url)
    except urllib.error.HTTPError as error:
        with contextlib.suppress(Exception):
            error.close()
        raise _status_fault(error.code) from None
    except (OSError, http.client.HTTPException):
        raise _Retry from None
    status = getattr(response, "status", 200)
    if status != 200:
        response.close()
        raise _status_fault(status)
    length = response.headers.get("Content-Length")
    if length is None or not (length.isascii() and length.isdigit()):
        response.close()
        raise Fail(3, "an answer without a usable length")
    return response, int(length)


def _body(response: Any, length: int, sink: Callable[[bytes], object], tick: Callable[[], None]) -> None:
    # read1 returns what has arrived, so that the clock is looked at on a slow line too.
    read = getattr(response, "read1", response.read)
    received = 0
    while True:
        tick()
        try:
            chunk = read(NET_CHUNK)
        except (OSError, http.client.HTTPException):
            raise _Retry from None
        if not chunk:
            break
        received += len(chunk)
        if received > length:
            raise _Retry
        sink(chunk)
    if received != length:
        raise _Retry


# The run


def _peak_memory_kb() -> int:
    """The largest resident memory of the process so far. macOS counts it in bytes, Linux in kB."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak // 1024 if sys.platform == "darwin" else peak


@contextlib.contextmanager
def _signals_held() -> Iterator[None]:
    """A stop that comes inside is acted on after the block, so that no line of the log is cut."""
    came: list[int] = []
    numbers = (signal.SIGINT, signal.SIGTERM)
    before = {number: signal.signal(number, lambda got, frame: came.append(got)) for number in numbers}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
        if came:
            signal.raise_signal(came[0])


@dataclass
class _Run:
    work: Path
    min_free: int
    not_after: datetime | None
    opener: Callable[[str], Any]
    sleep: Callable[[float], None]
    clock: Callable[[], datetime]
    selected: list[Item] = field(default_factory=list)
    records: dict[str, dict] = field(default_factory=dict)
    part_names: set[str] = field(default_factory=set)
    lock: int | None = None

    def tick(self) -> None:
        if self.not_after is not None and self.clock() >= self.not_after:
            raise TimeUp

    def enter_work(self) -> None:
        if not self.work.is_dir():
            raise Refused("--work is not a folder")
        with os.scandir(self.work) as scan:
            entries = {entry.name: entry.is_file(follow_symlinks=False) for entry in scan}
        for name, is_file in entries.items():
            known = name in (LOG_NAME, LOCK_NAME) or (name in self.part_names and LOCK_NAME in entries)
            # A running program may delete its packed file while we look.
            if not known or (not is_file and os.path.lexists(self.work / name)):
                raise Refused("--work holds something that is not of this program")
        descriptor = os.open(self.work / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            raise Refused("another run is using --work") from None
        self.lock = descriptor
        self.remove_parts()

    def remove_parts(self) -> None:
        with os.scandir(self.work) as scan:
            left = [entry.path for entry in scan if entry.name in self.part_names]
        for path in left:
            Path(path).unlink(missing_ok=True)

    def leave_work(self) -> None:
        if self.lock is None:
            return
        try:
            self.remove_parts()
        finally:
            os.close(self.lock)
            self.lock = None

    def load_log(self) -> None:
        path = self.work / LOG_NAME
        if not path.exists():
            return
        content = path.read_bytes()
        whole = content.rfind(b"\n") + 1
        if whole != len(content):
            # A line cut off by a hard end of the program: it never counted.
            os.truncate(path, whole)
        for line in content[:whole].splitlines():
            try:
                record = json.loads(line)
                if record["result"] not in ("equal", "differs", "unread"):
                    raise ValueError
                self.records[record["name"]] = record
            except (ValueError, KeyError, TypeError):
                raise Refused(f"{LOG_NAME} has a line that is not of this program") from None

    def write_log(self, record: dict) -> None:
        line = (json.dumps(record, ensure_ascii=True) + "\n").encode("ascii")
        with _signals_held(), open(self.work / LOG_NAME, "ab") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
            folder = os.open(self.work, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
            self.records[record["name"]] = record

    def is_done(self, item: Item) -> bool:
        record = self.records.get(item.name)
        if record is None or record["result"] != "equal":
            return False
        return record.get("parquet_sha256") == file_sha256(item.parquet, self.tick)

    def check_disk(self, length: int) -> None:
        if shutil.disk_usage(self.work).free - length < self.min_free:
            raise Fail(4, "not enough free disk for the next packed file")

    def fetch_once(self, item: Item, part: Path) -> str:
        url = zip_url(item.symbol, item.period)
        response, length = _open(self.opener, url + ".CHECKSUM")
        with contextlib.closing(response):
            if length > MAX_CHECKSUM_BYTES:
                raise Fail(3, "a checksum file that is too long")
            text = bytearray()
            _body(response, length, text.extend, self.tick)
        wanted = re.fullmatch(rb"([0-9a-fA-F]{64})  " + re.escape(f"{item.name}.zip".encode()) + rb"(?:\r?\n)?", text)
        if wanted is None:
            raise Fail(3, "a checksum file of another form")

        digest = hashlib.sha256()
        response, length = _open(self.opener, url)
        with contextlib.closing(response):
            self.check_disk(length)
            with open(part, "wb") as handle:

                def keep(chunk: bytes) -> None:
                    handle.write(chunk)
                    digest.update(chunk)

                _body(response, length, keep, self.tick)
        if digest.hexdigest() != wanted.group(1).decode().lower():
            raise _Retry
        return digest.hexdigest()

    def fetch(self, item: Item, part: Path) -> str:
        for delay in (0, *DELAYS):
            if delay:
                self.tick()
                self.sleep(delay)
            self.tick()
            try:
                return self.fetch_once(item, part)
            except _Retry:
                part.unlink(missing_ok=True)
        raise Fail(5, "the connection failed four times")

    def check_file(self, item: Item, number: int) -> None:
        part = self.work / f"{item.name}.zip.part"
        started = time.monotonic()
        try:
            zip_sha = self.fetch(item, part)
            fetched = time.monotonic()
            outcome = compare_files(part, item.parquet, item.name, item.output_sha256, self.tick)
            compared = time.monotonic()
        finally:
            part.unlink(missing_ok=True)
        record = {
            "name": item.name,
            "result": outcome.result,
            "kinds": outcome.kinds,
            "reason": outcome.reason,
            "first_id": outcome.first_id,
            "zip": "same-zip" if zip_sha == item.source_sha256 else "other-zip",
            "rows_zip": outcome.rows_zip,
            "rows": outcome.rows,
            "repeats": outcome.repeats,
            "sorted": outcome.sorted,
            "zip_sha256": zip_sha,
            "parquet_sha256": outcome.parquet_sha256,
            "fetch_seconds": round(fetched - started, 3),
            "compare_seconds": round(compared - fetched, 3),
            "peak_memory_kb": _peak_memory_kb(),
        }
        self.write_log(record)
        _say(_file_line(record, number, len(self.selected)))

    def work_through(self) -> int:
        done = {item.name for item in self.selected if self.is_done(item)}
        _say(f"ZIPCHECK START files {len(self.selected)} done {len(done)}")
        for number, item in enumerate(self.selected, start=1):
            if item.name not in done:
                self.tick()
                self.check_file(item, number)
        return 0 if all(self.records[item.name]["result"] == "equal" for item in self.selected) else 1

    def end_line(self) -> str:
        held = [self.records[item.name] for item in self.selected if item.name in self.records]
        results = [record["result"] for record in held]
        other = sum(record.get("zip") == "other-zip" for record in held)
        rows = sum(record.get("rows_zip") or 0 for record in held)
        return (
            f"ZIPCHECK END files {len(held)} equal {results.count('equal')} differs {results.count('differs')} "
            f"unread {results.count('unread')} other-zip {other} rows {rows}"
        )


def _say(line: str) -> None:
    print(line, flush=True)


def _complain(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _file_line(record: dict, number: int, count: int) -> str:
    if record["result"] == "equal":
        middle = f"equal rows {record['rows_zip']} repeats {record['repeats']}"
    elif record["result"] == "differs":
        kinds = " ".join(f"{kind} {amount}" for kind, amount in record["kinds"].items())
        first = "none" if record["first_id"] is None else record["first_id"]
        middle = f"differs {kinds} first-id {first}"
    else:
        middle = f"unread {record['reason']}"
    return (
        f"FILE {number} of {count} {record['name']} {middle} {record['zip']} "
        f"fetch {record['fetch_seconds']:.1f} compare {record['compare_seconds']:.1f}"
    )


def _count(text: str) -> int:
    if not (text.isascii() and text.isdigit()):
        raise argparse.ArgumentTypeError("a whole number from zero on")
    return int(text)


def _moment(text: str) -> datetime:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", text):
        raise argparse.ArgumentTypeError("YYYY-MM-DDTHH:MM:SSZ")
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        raise argparse.ArgumentTypeError("not a time") from None


def _one_month(text: str) -> tuple[str, str]:
    symbol, _, month = text.partition(":")
    if symbol not in SYMBOLS or month not in MONTHS:
        raise argparse.ArgumentTypeError("SYMBOL:YYYY-MM of the list, 2023-01 to 2024-12")
    return symbol, month


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="zipcheck", allow_abbrev=False)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--min-free-bytes", type=_count, required=True)
    parser.add_argument("--not-after", type=_moment)
    parser.add_argument("--expect-files", type=_count, default=299)
    parser.add_argument("--only", type=_one_month)
    return parser.parse_args(argv)


def _guarded(run: _Run, args: argparse.Namespace) -> int:
    try:
        items = list_files(args.data, args.expect_files)
        data, work = args.data.resolve(), args.work.resolve()
        if work == data or data in work.parents:
            raise Refused("--work lies inside --data")
        run.selected = [item for item in items if args.only in (None, (item.symbol, item.month))]
        run.part_names = {f"{item.name}.zip.part" for item in items}
        run.enter_work()
        run.load_log()
        return run.work_through()
    except Refused as refused:
        _complain(f"ZIPCHECK REFUSED {refused}")
        return 2
    except TimeUp:
        _complain("ZIPCHECK TIME the time of --not-after has come")
        return 11
    except Fail as fail:
        _complain(f"ZIPCHECK FAIL {fail}")
        return fail.code
    except OSError as error:
        # Only the number of the error: its text may hold anything.
        _complain(f"ZIPCHECK ERROR {type(error).__name__} errno {error.errno}")
        return 4 if error.errno in (errno.ENOSPC, errno.EDQUOT) else 3
    except Exception as error:
        _complain(f"ZIPCHECK ERROR unexpected {type(error).__name__}")
        return 3


def main(
    argv: list[str] | None = None,
    *,
    opener: Callable[[str], Any] = open_url,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    try:
        args = _arguments(argv)
    except SystemExit:
        return 2
    run = _Run(args.work, args.min_free_bytes, args.not_after, opener, sleep, clock)
    armed = True

    def stop(signum: int, frame: object) -> None:
        nonlocal armed
        # Once only, so that a second signal cannot break off the clearing up.
        if armed:
            armed = False
            raise Stopped

    before = {number: signal.signal(number, stop) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        try:
            code = _guarded(run, args)
            armed = False
        except Stopped:
            _complain("ZIPCHECK STOPPED")
            code = 10
        try:
            run.leave_work()
        except OSError as error:
            _complain(f"ZIPCHECK ERROR {type(error).__name__} errno {error.errno}")
            code = 3
        if code in (0, 1, 4, 5, 10, 11):
            _say(run.end_line())
        return code
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    sys.exit(main())
