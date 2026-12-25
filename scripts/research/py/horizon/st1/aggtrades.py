"""Reducer of one Binance USDT-M aggregate trades zip to a compact Parquet table, with its checksum step.

WHAT IT DOES
One zip of the public archive (monthly or daily `<SYMBOL>-aggTrades-<period>.zip`) is checked against its `.CHECKSUM`
file, streamed out of the zip without extraction, and written as one row per aggregate trade, in `agg_trade_id` order.
Nothing of the tick path is lost: every trade keeps its id, time in milliseconds, price, quantity and aggressor side.
Dropped on purpose: `first_trade_id` and `last_trade_id` (their summed span stays in the manifest).

An earlier layout merged trades of one price, side and second into runs. On three real 2023 days that merged only
1.02 to 1.21 trades a run and hid times and volume inside a run, so it was dropped. What makes the table small is the
encoding: on those days it is about 0.27 to 0.36 of the zip.

LAYOUT OF THE OUTPUT
- `<SYMBOL>-aggTrades-<period>.parquet`: columns `TRADE_COLUMNS` (`id` int64, `t` int64 milliseconds, `price` and
  `qty` float64 as the archive prints them, `buyer_maker` bool, true when the seller crossed). zstd level 9, row
  groups of exactly `ROW_GROUP_ROWS` rows, `id` and `t` delta encoded. A row whose `id` is not the id before it plus
  one marks missing ids.
- `<SYMBOL>-aggTrades-<period>.json`: the manifest, written last. A reduced file is complete only with its manifest.
  It holds the source hash, the row count, id gaps, time reversals and the hash of the Parquet file, and no clock
  time, so the same input gives the same bytes. The bytes do not depend on the CSV block size either.

GUARDS
- Design years only: a file name whose period is not wholly inside 2023 and 2024 is refused before any file system
  call, and one row timed outside them refuses the whole file with no output. There is no override.
- The zip must pass the checksum file next to it, hold exactly one entry named after it, and every row must parse
  and be sane. Price and quantity must be plain decimals of at most 15 digits and 8 decimals, the range in which
  the float64 columns give the archive's text back exactly. The zip is opened once: the hashed bytes are the
  parsed bytes.
- Rows must come in strictly rising id order. A file that breaks this is sorted in memory when it has at most
  `SORT_LIMIT_ROWS` rows (exact duplicate rows dropped and counted, conflicting ones refused), and refused as
  `UnorderedInput` when it is larger: such a month is rebuilt from its daily files.
- An existing output is never replaced (staging files are created exclusively and published by hard link), and no
  staging file is left behind on an error. The manifest is published last and marks the output complete: a Parquet
  file without its manifest is refused by `read_trades` and blocks a new reduction until it is removed by hand. That
  state can remain only when the roll-back of a failed publication fails too, or when the process is killed between
  the two publications. The error then names the file.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

REDUCER_VERSION = 2
CSV_COLUMNS = (
    "agg_trade_id",
    "price",
    "quantity",
    "first_trade_id",
    "last_trade_id",
    "transact_time",
    "is_buyer_maker",
)
TRADE_COLUMNS = ("id", "t", "price", "qty", "buyer_maker")
DESIGN_FIRST_MS = 1672531200000  # 2023-01-01T00:00:00Z
DESIGN_END_MS = 1735689600000  # 2025-01-01T00:00:00Z, exclusive
SORT_LIMIT_ROWS = 10_000_000
GAP_LIST_LIMIT = 1000
ROW_GROUP_ROWS = 1_000_000
DEFAULT_BLOCK_BYTES = 16 * 1024 * 1024

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_CHUNK_BYTES = 1024 * 1024
_HEADER_READ_LIMIT = 4096
_MAX_DIGITS = 15  # a decimal text of up to 15 digits and its float64 give each other back exactly
_DECIMAL_PATTERN = r"^[0-9]+(\.[0-9]{1,8})?$"
_EXPONENT_PATTERN = r"^[1-9]\.[0-9]+E[1-9][0-9]?$"  # the archive writes sizes from ten million up like 1.2345678E7
_NAME_RE = re.compile(r"([A-Z0-9]{1,20}USDT)-aggTrades-(\d{4})-(\d{2})(?:-(\d{2}))?\.zip", re.ASCII)
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
_CSV_DTYPES = (pa.int64(), pa.string(), pa.string(), pa.int64(), pa.int64(), pa.int64(), pa.bool_())
_CSV_TYPES = dict(zip(CSV_COLUMNS, _CSV_DTYPES, strict=True))
_TRADE_DTYPES = (pa.int64(), pa.int64(), pa.float64(), pa.float64(), pa.bool_())
_TRADE_SCHEMA = pa.schema(list(zip(TRADE_COLUMNS, _TRADE_DTYPES, strict=True)))
_DELTA_COLUMNS = ("id", "t")
_DICTIONARY_COLUMNS = ("price", "qty")
_CLI_KEYS = ("source_name", "rows", "id_gaps", "time_reversals", "path_taken", "output_name", "output_sha256")


class ReduceError(Exception):
    """Base error for refused or invalid aggregate trades reductions."""


class RefusedName(ReduceError):
    """Invalid source archive name or resolved target path."""


class RefusedPeriod(ReduceError):
    """Source period or row time outside the design years."""


class ChecksumError(ReduceError):
    """Missing, malformed or mismatching checksum file."""


class FormatError(ReduceError):
    """Invalid zip, CSV header, types, row values or manifest."""


class UnorderedInput(ReduceError):
    """Unordered input with more rows than the in-memory sort allows."""


class OutputExists(ReduceError):
    """The Parquet file or the manifest already exists."""


class InternalCheckError(ReduceError):
    """A check of the written table against the rows read failed."""


_EXIT_CODES: dict[type[ReduceError], int] = {
    RefusedName: 2,
    RefusedPeriod: 2,
    UnorderedInput: 3,
    ChecksumError: 4,
    FormatError: 5,
    OutputExists: 6,
    InternalCheckError: 7,
}


class _OutOfOrderSignal(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SourceName:
    """Parsed Binance USDT-M aggregate trades archive name and its UTC millisecond span (end exclusive)."""

    symbol: str
    cadence: str
    period: str
    start_ms: int
    end_ms: int


def parse_source_name(name: str) -> SourceName:
    """Parse and check an archive file name. Opens nothing."""
    match = _NAME_RE.fullmatch(name)
    if match is None:
        raise RefusedName(f"Invalid source name: {name}")
    symbol, year_s, month_s, day_s = match.groups()
    year, month = int(year_s), int(month_s)
    try:
        if day_s is not None:
            start_dt = datetime(year, month, int(day_s), tzinfo=UTC)
            end_dt = start_dt + timedelta(days=1)
            cadence, period = "daily", f"{year:04d}-{month:02d}-{int(day_s):02d}"
        else:
            start_dt = datetime(year, month, 1, tzinfo=UTC)
            end_dt = datetime(year + 1, 1, 1, tzinfo=UTC) if month == 12 else datetime(year, month + 1, 1, tzinfo=UTC)
            cadence, period = "monthly", f"{year:04d}-{month:02d}"
    except ValueError as exc:
        raise RefusedName(f"Invalid calendar date in source name: {name}") from exc

    ms = timedelta(milliseconds=1)
    start_ms, end_ms = int((start_dt - _EPOCH_UTC) // ms), int((end_dt - _EPOCH_UTC) // ms)
    if start_ms < DESIGN_FIRST_MS or end_ms > DESIGN_END_MS:
        raise RefusedPeriod(f"Source period outside design years 2023-2024: {name}")
    return SourceName(symbol=symbol, cadence=cadence, period=period, start_ms=start_ms, end_ms=end_ms)


def _sha256_stream(fh: BinaryIO) -> str:
    """Hash an open binary file from its start. The position is left at the end."""
    fh.seek(0)
    digest = hashlib.sha256()
    while chunk := fh.read(_CHUNK_BYTES):
        digest.update(chunk)
    return digest.hexdigest()


def _read_sidecar(zip_path: Path) -> str:
    """Return the digest that `<zip name>.CHECKSUM`, next to the zip, states for it."""
    cpath = zip_path.with_name(f"{zip_path.name}.CHECKSUM")
    try:
        text = cpath.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ChecksumError(f"Cannot read checksum file {cpath}: {exc}") from exc
    lines = text.splitlines()
    if len(lines) != 1 or not lines[0].strip():
        raise ChecksumError(f"Checksum file must contain exactly one non-empty line: {cpath}")
    parts = lines[0].split()
    if len(parts) != 2:
        raise ChecksumError(f"Checksum line must have two fields: {cpath}")
    expected_digest, target_name = parts
    if _SHA256_RE.fullmatch(expected_digest) is None:
        raise ChecksumError(f"Invalid sha256 digest in checksum file: {cpath}")
    if target_name != zip_path.name:
        raise ChecksumError(f"Checksum file names {target_name!r}, expected {zip_path.name!r}")
    return expected_digest


def verify_checksum(zip_path: Path) -> str:
    """Check a design-year zip against the `.CHECKSUM` file next to it and return the hex digest."""
    parse_source_name(zip_path.name)
    expected_digest = _read_sidecar(zip_path)
    try:
        with zip_path.open("rb") as fh:
            actual_digest = _sha256_stream(fh)
    except OSError as exc:
        raise ChecksumError(f"Cannot hash zip file {zip_path}: {exc}") from exc
    if actual_digest != expected_digest:
        raise ChecksumError(f"Checksum mismatch for {zip_path.name}")
    return expected_digest


def _decimal_to_e8(value: Decimal) -> int:
    """Exact count of 1e-8 units in a non-negative decimal with at most 8 decimals."""
    sign, digits, exponent = value.as_tuple()
    if sign or not isinstance(exponent, int) or exponent < -8:
        raise InternalCheckError("Quantity is not a non-negative decimal with at most 8 decimals")
    return int("".join(map(str, digits)) or "0") * 10 ** (exponent + 8)


def _digits(col: pa.Array) -> pa.Array:
    return pc.subtract(pc.utf8_length(col), pc.count_substring(col, pattern="."))


def _plain_decimal(col: pa.Array) -> bool:
    """True when every text is digits with at most 8 decimals and at most 15 digits in all.

    Fifteen digits is the length up to which a decimal text and its float64 give each other back exactly, so the
    table holds the archive's prices and quantities without loss.
    """
    plain = pc.match_substring_regex(col, _DECIMAL_PATTERN)
    return bool(pc.all(pc.and_(plain, pc.less_equal(_digits(col), _MAX_DIGITS))).as_py())


def _plain_sizes(col: pa.Array) -> tuple[pa.Array, np.ndarray] | None:
    """The sizes as plain decimals and a mask of the rows that held an exponent, None when a text is not allowed.

    Two forms are written another way, both without a change of the number. The one form of `_EXPONENT_PATTERN` is
    written out. A plain decimal of more than 15 digits, such as 12345678.00000000 in the quote files, loses the zeros
    at the end of its decimals. The result has to pass the rule of every other number, `_plain_decimal`.
    """
    if _plain_decimal(col):
        return col, np.zeros(len(col), dtype=np.bool_)
    exponent = pc.match_substring_regex(col, _EXPONENT_PATTERN)
    if pc.any(exponent).as_py():
        texts = [format(Decimal(text), "f") for text in col.filter(exponent).to_pylist()]
        col = pc.replace_with_mask(col, exponent, pa.array(texts, type=pa.string()))
    long = pc.and_(pc.match_substring_regex(col, _DECIMAL_PATTERN), pc.greater(_digits(col), _MAX_DIGITS))
    if pc.any(long).as_py():
        cut = pc.replace_substring_regex(col.filter(long), pattern=r"(\.[0-9]*?)0+$", replacement=r"\1")
        col = pc.replace_with_mask(col, long, pc.replace_substring_regex(cut, pattern=r"\.$", replacement=""))
    return (col, exponent.to_numpy(zero_copy_only=False)) if _plain_decimal(col) else None


def _validate_and_extract_batch(batch: pa.RecordBatch) -> tuple[tuple[np.ndarray, ...], int, int]:
    """Check one CSV batch.

    Returns its seven columns as numpy arrays, its exact quantity total in 1e-8 units and the rows whose quantity held
    an exponent.
    """
    if any(col.null_count > 0 for col in batch.columns):
        raise FormatError("CSV contains null values")
    price_text, sizes = batch.column(1), _plain_sizes(batch.column(2))
    if sizes is None or not _plain_decimal(price_text):
        raise FormatError("Price or quantity is not a plain decimal of at most 15 digits and 8 decimals")
    qty_text, exponent_mask = sizes
    qty_e8 = _decimal_to_e8(pc.sum(pc.cast(qty_text, pa.decimal128(38, 8))).as_py())

    def numbers(index: int) -> np.ndarray:
        col = batch.column(index)
        if index in (1, 2):
            col = pc.cast(price_text if index == 1 else qty_text, pa.float64())
        return col.to_numpy(zero_copy_only=False)

    cols = tuple(numbers(i) for i in range(7))
    agg_id, price, qty, first_tid, last_tid, t_ms, _maker = cols
    if np.any(agg_id < 0) or np.any(first_tid < 0) or np.any(last_tid < first_tid):
        raise FormatError("Invalid id bounds in CSV row")
    if not np.all((price > 0.0) & (qty > 0.0)):
        raise FormatError("Non-positive price or quantity")
    if np.any((t_ms < DESIGN_FIRST_MS) | (t_ms >= DESIGN_END_MS)):
        raise RefusedPeriod("Row transact_time outside design years 2023-2024")
    return cols, qty_e8, int(np.count_nonzero(exponent_mask))


def _split_sum(values: np.ndarray) -> int:
    """Exact sum of non-negative int64 values as a Python int (no int64 overflow)."""
    hi = int(np.sum(values >> 32, dtype=np.int64))
    lo = int(np.sum(values & 0xFFFFFFFF, dtype=np.int64))
    return (hi << 32) + lo


@dataclass(slots=True)
class _Accumulator:
    """Totals over the rows fed in id order, and the buffer that writes them in fixed row groups."""

    writer: pq.ParquetWriter
    period_start_ms: int
    period_end_ms: int
    gap_list_limit: int
    rows: int = 0
    rows_written: int = 0
    first_id: int = 0
    last_id: int = 0
    t_min_ms: int = 0
    t_max_ms: int = 0
    time_reversals: int = 0
    id_gaps: int = 0
    ids_missing: int = 0
    id_gap_list: list[list[int]] = field(default_factory=list)
    id_gap_list_truncated: bool = False
    rows_outside_period: int = 0
    trade_ids_sum: int = 0
    qty_e8_sum: int = 0
    exponent_rows: int = 0  # rows read whose quantity held an exponent, dropped duplicates included
    prev_id: int | None = None
    prev_t: int | None = None
    _buf: list[tuple[np.ndarray, ...]] = field(default_factory=list)
    _buf_len: int = 0

    def _append_gap(self, id_a: int, id_b: int, t_a: int, t_b: int) -> None:
        self.id_gaps += 1
        self.ids_missing += id_b - id_a - 1
        if len(self.id_gap_list) < self.gap_list_limit:
            self.id_gap_list.append([id_a, id_b, t_a, t_b])
        else:
            self.id_gap_list_truncated = True

    def _record_totals(self, arrays: tuple[np.ndarray, ...], qty_e8: int) -> None:
        agg_id, _price, _qty, first_tid, last_tid, t_ms, _maker = arrays
        n = int(len(agg_id))
        b_min, b_max = int(np.min(t_ms)), int(np.max(t_ms))
        if self.rows == 0:
            self.first_id, self.t_min_ms, self.t_max_ms = int(agg_id[0]), b_min, b_max
        else:
            self.t_min_ms, self.t_max_ms = min(self.t_min_ms, b_min), max(self.t_max_ms, b_max)
        self.rows += n
        self.last_id = int(agg_id[-1])
        self.rows_outside_period += int(np.count_nonzero((t_ms < self.period_start_ms) | (t_ms >= self.period_end_ms)))
        self.trade_ids_sum += _split_sum(last_tid - first_tid) + n
        self.qty_e8_sum += qty_e8

        if self.prev_id is not None and self.prev_t is not None:
            if int(agg_id[0]) <= self.prev_id:
                raise InternalCheckError("Rows fed out of id order")
            if int(t_ms[0]) < self.prev_t:
                self.time_reversals += 1
            if int(agg_id[0]) != self.prev_id + 1:
                self._append_gap(self.prev_id, int(agg_id[0]), self.prev_t, int(t_ms[0]))
        if n > 1:
            if np.any(agg_id[1:] <= agg_id[:-1]):
                raise InternalCheckError("Rows fed out of id order")
            self.time_reversals += int(np.count_nonzero(t_ms[1:] < t_ms[:-1]))
            for k in np.flatnonzero(agg_id[1:] != (agg_id[:-1] + 1)):
                idx = int(k)
                self._append_gap(int(agg_id[idx]), int(agg_id[idx + 1]), int(t_ms[idx]), int(t_ms[idx + 1]))
        self.prev_id, self.prev_t = int(agg_id[-1]), int(t_ms[-1])

    def _flush(self, *, final: bool) -> None:
        while self._buf_len >= ROW_GROUP_ROWS or (final and self._buf_len > 0):
            merged = (
                self._buf[0]
                if len(self._buf) == 1
                else tuple(np.concatenate([c[i] for c in self._buf]) for i in range(len(TRADE_COLUMNS)))
            )
            self._buf.clear()
            take = min(ROW_GROUP_ROWS, len(merged[0]))
            table = pa.Table.from_arrays([arr[:take] for arr in merged], schema=_TRADE_SCHEMA)
            self.writer.write_table(table, row_group_size=ROW_GROUP_ROWS)
            self.rows_written += take
            rem = len(merged[0]) - take
            if rem > 0:
                self._buf.append(tuple(arr[take:].copy() for arr in merged))
            self._buf_len = rem

    def feed(self, arrays: tuple[np.ndarray, ...], qty_e8: int) -> None:
        """Take one batch of CSV columns, in id order after the rows fed before, with its exact quantity total."""
        self._record_totals(arrays, qty_e8)
        agg_id, price, qty, _first_tid, _last_tid, t_ms, maker = arrays
        self._buf.append((agg_id, t_ms, price, qty, maker))
        self._buf_len += int(len(agg_id))
        if self._buf_len >= ROW_GROUP_ROWS:
            self._flush(final=False)

    def finish(self) -> None:
        self._flush(final=True)

    def verify_checks(self) -> None:
        if self.rows_written != self.rows:
            raise InternalCheckError(f"Rows written {self.rows_written} != rows read {self.rows}")


def _inspect_entry_header(zf: zipfile.ZipFile, entry_name: str) -> bool:
    """True when the entry starts with the exact header line. Any other line that starts with a letter is refused."""
    try:
        with zf.open(entry_name, "r") as stream:
            first_line = stream.readline(_HEADER_READ_LIMIT)
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
        raise FormatError(f"Cannot read entry {entry_name}: {exc}") from exc
    if not first_line:
        raise FormatError("CSV entry is empty")
    if len(first_line) >= _HEADER_READ_LIMIT and not first_line.endswith(b"\n"):
        raise FormatError("CSV first line is too long")
    try:
        line_str = first_line.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError as exc:
        raise FormatError(f"CSV first line is not valid UTF-8: {exc}") from exc
    if line_str and ("A" <= line_str[0] <= "Z" or "a" <= line_str[0] <= "z"):
        if line_str != ",".join(CSV_COLUMNS):
            raise FormatError(f"Unexpected CSV header: {line_str!r}")
        return True
    return False


def _iter_csv_batches(
    zf: zipfile.ZipFile, entry_name: str, *, header_present: bool, block_bytes: int
) -> Iterator[tuple[tuple[np.ndarray, ...], int, int]]:
    read_opts = pacsv.ReadOptions(
        column_names=list(CSV_COLUMNS), skip_rows=1 if header_present else 0, block_size=block_bytes
    )
    conv_opts = pacsv.ConvertOptions(column_types=_CSV_TYPES, null_values=[""], strings_can_be_null=False)
    try:
        with zf.open(entry_name, "r") as stream:
            for batch in pacsv.open_csv(stream, read_options=read_opts, convert_options=conv_opts):
                if batch.num_rows > 0:
                    yield _validate_and_extract_batch(batch)
    except (pa.ArrowException, zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
        raise FormatError(f"CSV read error in {entry_name}: {exc}") from exc


def _quiet_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _drive_writer(
    tmp_parquet: Path, source: SourceName, gap_list_limit: int, feed_fn: Callable[[_Accumulator], None]
) -> _Accumulator:
    """Write the staging Parquet file, created exclusively, synced and closed. Removed again on any error."""
    try:
        fh = tmp_parquet.open("xb")
    except FileExistsError as exc:
        raise OutputExists(f"Staging file already exists: {tmp_parquet}") from exc
    try:
        writer = pq.ParquetWriter(
            fh,
            _TRADE_SCHEMA,
            compression="zstd",
            compression_level=9,
            use_dictionary=list(_DICTIONARY_COLUMNS),
            column_encoding={name: "DELTA_BINARY_PACKED" for name in _DELTA_COLUMNS},
        )
        acc = _Accumulator(writer, source.start_ms, source.end_ms, gap_list_limit)
        try:
            feed_fn(acc)
            if acc.rows == 0:
                raise FormatError("CSV entry has no data rows")
            acc.finish()
        finally:
            writer.close()
        acc.verify_checks()
        if fh.closed:
            with tmp_parquet.open("r+b") as again:
                os.fsync(again.fileno())
        else:
            fh.flush()
            os.fsync(fh.fileno())
            fh.close()
        return acc
    except BaseException:
        try:
            fh.close()
        except OSError:
            pass
        _quiet_unlink(tmp_parquet)
        raise


def _load_sorted_cols(
    zf: zipfile.ZipFile, entry_name: str, *, header_present: bool, block_bytes: int, sort_limit_rows: int
) -> tuple[tuple[np.ndarray, ...], int, int, int, int]:
    cols: list[list[np.ndarray]] = [[] for _ in range(7)]
    rows_in = exponent_rows = 0
    batches = _iter_csv_batches(zf, entry_name, header_present=header_present, block_bytes=block_bytes)
    for arrays, _qty_e8, n_exponent in batches:
        rows_in += len(arrays[0])
        exponent_rows += n_exponent
        if rows_in > sort_limit_rows:
            raise UnorderedInput(f"Unordered input exceeds sort_limit_rows={sort_limit_rows}")
        for idx, arr in enumerate(arrays):
            cols[idx].append(arr)
    if rows_in == 0:
        raise FormatError("CSV entry has no data rows")

    merged = tuple(c[0] if len(c) == 1 else np.concatenate(c) for c in cols)
    # Adjacent pairs in file order whose id does not rise, ties included.
    rows_ooo = int(np.count_nonzero(merged[0][1:] <= merged[0][:-1])) if rows_in > 1 else 0
    order = np.argsort(merged[0], kind="mergesort")
    sorted_cols = tuple(arr[order] for arr in merged)
    agg_id, price, qty, first_tid, last_tid, t_ms, maker = sorted_cols

    dups_dropped = 0
    same_id = agg_id[1:] == agg_id[:-1] if rows_in > 1 else np.empty(0, dtype=np.bool_)
    if np.any(same_id):
        dup_idx = np.flatnonzero(same_id) + 1
        same_all = (
            (price[dup_idx] == price[dup_idx - 1])
            & (qty[dup_idx] == qty[dup_idx - 1])
            & (first_tid[dup_idx] == first_tid[dup_idx - 1])
            & (last_tid[dup_idx] == last_tid[dup_idx - 1])
            & (t_ms[dup_idx] == t_ms[dup_idx - 1])
            & (maker[dup_idx] == maker[dup_idx - 1])
        )
        if not np.all(same_all):
            raise FormatError("Duplicate agg_trade_id with conflicting field values")
        keep = np.ones(rows_in, dtype=np.bool_)
        keep[dup_idx] = False
        dups_dropped = int(len(dup_idx))
        sorted_cols = tuple(arr[keep] for arr in sorted_cols)
    return sorted_cols, rows_in, rows_ooo, dups_dropped, exponent_rows


def _same_file(staged: Path, final: Path) -> bool | None:
    """True when `final` is the staged file under its final name, False when it is not, None when that is unknown."""
    try:
        return final.exists() and os.path.samefile(staged, final)
    except OSError:
        return None


def _sync_dir(folder: Path) -> None:
    """Make the names in `folder` durable, so a power loss cannot keep one name of a pair and lose the other."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(staged: Path, final: Path) -> None:
    """Give a staged file its final name without ever replacing an existing file. The staged name stays.

    A link that took effect although the call reported an error (seen on network file systems) counts as made.
    """
    try:
        os.link(staged, final)
    except OSError as exc:
        if _same_file(staged, final):
            return
        if isinstance(exc, FileExistsError):
            raise OutputExists(f"Output already exists: {final}") from exc
        raise


def reduce_zip(
    zip_path: Path,
    out_dir: Path,
    *,
    block_bytes: int = DEFAULT_BLOCK_BYTES,
    sort_limit_rows: int = SORT_LIMIT_ROWS,
    gap_list_limit: int = GAP_LIST_LIMIT,
    _force_sorted: bool = False,
) -> dict[str, Any]:
    """Check and reduce one aggregate trades zip to a Parquet file and its manifest. Returns the manifest.

    The checksum file is `<zip name>.CHECKSUM` next to the zip. The zip is opened once: the bytes that are hashed
    are the bytes that are parsed. `_force_sorted` is for tests. It changes `path_taken` in the manifest and
    nothing in the Parquet file.
    """
    source = parse_source_name(zip_path.name)
    try:
        resolved = zip_path.resolve(strict=True)
    except OSError as exc:
        raise RefusedName(f"Cannot resolve source zip {zip_path}: {exc}") from exc
    if not resolved.is_file() or resolved.name != zip_path.name:
        raise RefusedName(f"Source path must be a regular file named {zip_path.name}")
    if not out_dir.is_dir():
        raise FormatError(f"Output directory does not exist: {out_dir}")

    parquet_name = f"{source.symbol}-aggTrades-{source.period}.parquet"
    manifest_name = f"{source.symbol}-aggTrades-{source.period}.json"
    parquet_path, manifest_path = out_dir / parquet_name, out_dir / manifest_name
    if parquet_path.exists() or parquet_path.is_symlink() or manifest_path.exists() or manifest_path.is_symlink():
        raise OutputExists(f"Output already exists in {out_dir} for {source.symbol} {source.period}")

    expected_sha256 = _read_sidecar(zip_path)
    try:
        src = resolved.open("rb")
    except OSError as exc:
        raise RefusedName(f"Cannot open source zip {zip_path}: {exc}") from exc
    tmp_parquet, tmp_manifest = out_dir / f".{parquet_name}.tmp", out_dir / f".{manifest_name}.tmp"
    staged: list[Path] = []
    try:
        with src:
            if _sha256_stream(src) != expected_sha256:
                raise ChecksumError(f"Checksum mismatch for {zip_path.name}")
            source_bytes = src.tell()
            src.seek(0)
            try:
                zf = zipfile.ZipFile(src, "r")
            except (zipfile.BadZipFile, OSError) as exc:
                raise FormatError(f"Invalid zip archive {zip_path}: {exc}") from exc
            with zf:
                names, expected_entry = zf.namelist(), f"{zip_path.stem}.csv"
                if len(names) != 1 or names[0] != expected_entry:
                    raise FormatError(f"Zip must hold exactly one entry named {expected_entry!r}")
                header_present = _inspect_entry_header(zf, expected_entry)

                acc: _Accumulator | None = None
                path_taken, rows_in, rows_ooo, dups_dropped = "streamed", 0, 0, 0

                def _feed_streamed(target: _Accumulator) -> None:
                    batches = _iter_csv_batches(
                        zf, expected_entry, header_present=header_present, block_bytes=block_bytes
                    )
                    for arrays, qty_e8, n_exponent in batches:
                        agg_id = arrays[0]
                        if (target.prev_id is not None and int(agg_id[0]) <= target.prev_id) or (
                            len(agg_id) > 1 and np.any(agg_id[1:] <= agg_id[:-1])
                        ):
                            raise _OutOfOrderSignal
                        target.feed(arrays, qty_e8)
                        target.exponent_rows += n_exponent

                if not _force_sorted:
                    try:
                        acc = _drive_writer(tmp_parquet, source, gap_list_limit, _feed_streamed)
                        rows_in = acc.rows
                    except _OutOfOrderSignal:
                        acc = None

                if acc is None:
                    path_taken = "sorted"
                    sorted_cols, rows_in, rows_ooo, dups_dropped, exponent_rows = _load_sorted_cols(
                        zf,
                        expected_entry,
                        header_present=header_present,
                        block_bytes=block_bytes,
                        sort_limit_rows=sort_limit_rows,
                    )

                    def _feed_sorted(target: _Accumulator) -> None:
                        total = len(sorted_cols[0])
                        for start in range(0, total, ROW_GROUP_ROWS):
                            part = tuple(arr[start : min(start + ROW_GROUP_ROWS, total)] for arr in sorted_cols)
                            qty_e8 = sum(_decimal_to_e8(Decimal(repr(float(q)))) for q in part[2])
                            target.feed(part, qty_e8)

                    acc = _drive_writer(tmp_parquet, source, gap_list_limit, _feed_sorted)
                    acc.exponent_rows = exponent_rows
                staged.append(tmp_parquet)

        with tmp_parquet.open("rb") as staged_fh:
            output_sha256 = _sha256_stream(staged_fh)
            output_bytes = staged_fh.tell()
        manifest: dict[str, Any] = {
            "reducer_version": REDUCER_VERSION,
            "pyarrow_version": pa.__version__,
            "source_name": zip_path.name,
            "source_sha256": expected_sha256,
            "source_bytes": source_bytes,
            "checksum_verified": True,
            "symbol": source.symbol,
            "cadence": source.cadence,
            "period": source.period,
            "period_start_ms": source.start_ms,
            "period_end_ms": source.end_ms,
            "header_present": header_present,
            "path_taken": path_taken,
            "rows_in": rows_in,
            "duplicate_rows_dropped": dups_dropped,
            "rows": acc.rows,
            "rows_out_of_order": rows_ooo,
            "first_id": acc.first_id,
            "last_id": acc.last_id,
            "t_min_ms": acc.t_min_ms,
            "t_max_ms": acc.t_max_ms,
            "time_reversals": acc.time_reversals,
            "id_gaps": acc.id_gaps,
            "ids_missing": acc.ids_missing,
            "id_gap_list": acc.id_gap_list,
            "id_gap_list_truncated": acc.id_gap_list_truncated,
            "rows_outside_period": acc.rows_outside_period,
            "qty_e8_sum": acc.qty_e8_sum,
            "exponent_rows": acc.exponent_rows,
            "trade_ids_sum": acc.trade_ids_sum,
            "columns": list(TRADE_COLUMNS),
            "output_name": parquet_name,
            "output_sha256": output_sha256,
            "output_bytes": output_bytes,
        }
        payload = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")
        try:
            manifest_fh = tmp_manifest.open("xb")
        except FileExistsError as exc:
            raise OutputExists(f"Staging file already exists: {tmp_manifest}") from exc
        staged.append(tmp_manifest)
        with manifest_fh:
            manifest_fh.write(payload)
            manifest_fh.flush()
            os.fsync(manifest_fh.fileno())

        _publish(tmp_parquet, parquet_path)
        _sync_dir(out_dir)
        _publish(tmp_manifest, manifest_path)
        _sync_dir(out_dir)
    except BaseException as exc:
        # What to undo is read from the folder, not from flags: an interrupt can arrive between a link and a flag.
        parquet_ours = _same_file(tmp_parquet, parquet_path) if tmp_parquet in staged else False
        manifest_ours = _same_file(tmp_manifest, manifest_path) if tmp_manifest in staged else False
        if parquet_ours is None or manifest_ours is None:
            exc.add_note(f"State of the output unknown, check by hand: {parquet_path}, {manifest_path}")
            raise
        if parquet_ours and not manifest_ours:
            try:
                parquet_path.unlink()
            except OSError:
                # The roll-back itself failed. The Parquet file stays without a manifest, which every reader refuses.
                exc.add_note(f"Incomplete output left behind, remove by hand: {parquet_path}")
        # With both names published the pair is complete and stays, whatever raised.
        for path in staged:
            _quiet_unlink(path)
        raise
    # Both final names exist. A staging name that cannot be removed is harmless: it only blocks a later run.
    for path in staged:
        _quiet_unlink(path)
    return manifest


def read_trades(parquet_path: Path) -> pa.Table:
    """Check the manifest and the sha256 of a reduced file, then return its table from the bytes that were hashed."""
    manifest_path = parquet_path.with_suffix(".json")
    if not manifest_path.is_file():
        raise FormatError(f"Missing manifest file: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FormatError(f"Cannot parse manifest {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("source_name"), str):
        raise FormatError(f"Invalid manifest object or missing source_name: {manifest_path}")
    parse_source_name(manifest["source_name"])
    if manifest.get("output_name") != parquet_path.name:
        raise FormatError(f"Manifest output_name {manifest.get('output_name')!r} != {parquet_path.name!r}")
    try:
        with parquet_path.open("rb") as fh:
            if _sha256_stream(fh) != manifest.get("output_sha256"):
                raise FormatError(f"Parquet sha256 mismatch for {parquet_path.name}")
            fh.seek(0)
            table = pq.ParquetFile(fh).read()
    except (pa.ArrowException, OSError) as exc:
        raise FormatError(f"Cannot read Parquet table {parquet_path}: {exc}") from exc
    if table.schema != _TRADE_SCHEMA:
        raise FormatError(f"Unexpected columns in {parquet_path.name}")
    times = table.column("t")
    if times.null_count > 0:
        raise FormatError(f"Null time in {parquet_path.name}")
    if table.num_rows > 0:
        low_high = pc.min_max(times).as_py()
        if low_high["min"] < DESIGN_FIRST_MS or low_high["max"] >= DESIGN_END_MS:
            raise RefusedPeriod(f"Row time outside design years 2023-2024 in {parquet_path.name}")
    return table


def main(argv: list[str] | None = None) -> int:
    """Command line entry point: reduce one aggregate trades zip."""
    parser = argparse.ArgumentParser(prog="aggtrades")
    subparsers = parser.add_subparsers(dest="command", required=True)
    reduce_cmd = subparsers.add_parser("reduce")
    reduce_cmd.add_argument("--zip", required=True, type=Path, dest="zip_path")
    reduce_cmd.add_argument("--out", required=True, type=Path, dest="out_dir")
    args = parser.parse_args(argv)
    try:
        manifest = reduce_zip(args.zip_path, args.out_dir)
    except ReduceError as exc:
        print(f"REFUSED {type(exc).__name__}: {exc}", file=sys.stderr)
        return _EXIT_CODES.get(type(exc), 1)
    print(json.dumps({key: manifest[key] for key in _CLI_KEYS}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
