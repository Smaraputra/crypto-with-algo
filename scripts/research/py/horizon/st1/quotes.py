"""Maker fill measurement, Part B (data pass): Binance bookTicker snapshots at Part A's needed times.

WHAT IT DOES
For one coin from Part A's scored output, reads its 320 daily Binance USDT-M bookTicker zips (2023-05-16 to
2024-03-30), verifies each zip against its `.CHECKSUM`, streams (or sorts when update_id does not strictly rise)
in update_id order with a running clock across midnight, stores one immutable mode-400 daily answer file per date,
deletes each zip before asking for the next, and at the end assembles `books-<SYMBOL>.parquet`,
`mids-<SYMBOL>.parquet`, and `quotes-<SYMBOL>.json`, then removes the daily files.

GUARDS
- Only the 320 daily bookTicker zip keys and their `.CHECKSUM` keys are ever requested.
- Wrong layout (bad member, bad first line, wrong field count, empty line) stops immediately with exit 2 and writes
  the refusal file. A read error of the zip member itself is always `format`, checked by draining the member before
  declaring a wrong layout.
- Three `format` days for one coin stop the command with exit 2 and the refusal file.
- Connection cuts after retries stop with exit 5 and never make a day bookless.
- Never prints or logs mark counts, fill counts, prices, losses, exception text, or tracebacks.
"""

import json
import os
import shutil
import sys
import time
import zipfile
import zlib
from bisect import bisect_left
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from horizon.st1.aggtrades import _plain_decimal, _plain_sizes
from horizon.st1.coinlist import IntegrityAbort, RetriesExhausted, parse_checksum
from horizon.st1.fillorders import _ORDERS_SCHEMA, MARK_MINUTES, MARK_OFFSETS_MS, MAX_MARK_MS, MAX_REST_MS
from horizon.st1.fillrun import (
    _SHA256_RE,
    OBJECT_BASE,
    NotFoundError,
    RefusalError,
    SpaceError,
    _cause,
    _has_space_errno,
    _is_int,
    _json_bytes,
    _non_negative_int,
    _Parser,
    _present,
    _quiet_unlink,
    _say,
    _sha256_bytes,
    _sha256_file,
    _silence_stdout,
    _sync_dir,
    _validate_symbol,
    append_jsonl_event,
    clean_scratch,
    download_with_retries,
    read_jsonl_log,
    take_lock,
    take_over,
    write_refusal,
)

QUOTES_FIRST_DAY = date(2023, 5, 16)
QUOTES_LAST_DAY = date(2024, 3, 30)
QUOTES_NUM_DAYS = 320
QUOTES_DATES: tuple[str, ...] = tuple(
    (QUOTES_FIRST_DAY + timedelta(days=i)).isoformat() for i in range(QUOTES_NUM_DAYS)
)
_QUOTES_DATE_TO_IDX: dict[str, int] = {d: i for i, d in enumerate(QUOTES_DATES)}

DAY_MS = 86_400_000
QUOTES_FIRST_MS = int(datetime(2023, 5, 16, tzinfo=UTC).timestamp() * 1000)
QUOTES_END_MS = int(datetime(2024, 3, 31, tzinfo=UTC).timestamp() * 1000)
QUOTES_POST_LIMIT_MS = QUOTES_END_MS - MAX_REST_MS - MAX_MARK_MS

BOOK_PREFIX = "data/futures/um/daily/bookTicker/"
BOOK_STALE_MS = 5_000
SORT_LIMIT_ROWS = 60_000_000
MAX_FORMAT_DAYS = 3
DEFAULT_BLOCK_BYTES = 16 * 1024 * 1024
_HEADER_READ_LIMIT = 4096
_DRAIN_BYTES = 65_536

CSV_COLUMNS = (
    "update_id",
    "best_bid_price",
    "best_bid_qty",
    "best_ask_price",
    "best_ask_qty",
    "transaction_time",
    "event_time",
)
_CSV_TYPES = {
    "update_id": pa.int64(),
    "best_bid_price": pa.string(),
    "best_bid_qty": pa.string(),
    "best_ask_price": pa.string(),
    "best_ask_qty": pa.string(),
    "transaction_time": pa.int64(),
    "event_time": pa.int64(),
}

_BOOKS_SCHEMA = pa.schema(
    [
        ("t", pa.int64()),
        ("usable", pa.bool_()),
        ("reason", pa.string()),
        ("bid", pa.float64()),
        ("bid_qty", pa.float64()),
        ("ask", pa.float64()),
        ("ask_qty", pa.float64()),
        ("age_ms", pa.int64()),
    ]
)

_MIDS_SCHEMA = pa.schema(
    [
        ("t", pa.int64()),
        ("side", pa.string()),
        ("window_s", pa.int16()),
        ("usable_1", pa.bool_()),
        ("mid_1", pa.float64()),
        ("age_1", pa.int64()),
        ("usable_5", pa.bool_()),
        ("mid_5", pa.float64()),
        ("age_5", pa.int64()),
        ("usable_15", pa.bool_()),
        ("mid_15", pa.float64()),
        ("age_15", pa.int64()),
        ("usable_60", pa.bool_()),
        ("mid_60", pa.float64()),
        ("age_60", pa.int64()),
    ]
)

NO_BOOK_REASONS = ("missing", "checksum", "foreign_time", "format")
_ZIP_READ_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError)

_EXPECTED_BLOCK_SIDES = np.array(["buy", "buy", "buy", "sell", "sell", "sell"], dtype=object)
_EXPECTED_BLOCK_WINDOWS = np.array([10, 60, 300, 10, 60, 300], dtype=np.int16)


class _OutOfOrderSignal(Exception):
    pass


class _DayFormatSignal(Exception):
    pass


class _ForeignTimeSignal(Exception):
    pass


class _EmptyLineSignal(Exception):
    pass


@dataclass(frozen=True, slots=True)
class CarryState:
    """Replay state carried out of a day with a book into the following day."""

    last_id: int
    last_clock: int
    last_row: tuple[float, float, float, float, int]


@dataclass(frozen=True, slots=True)
class DayBook:
    """Parsed per-day book summary and answers for needed times with first_clock < x <= last_clock."""

    date_str: str
    reason: str | None
    zip_sha256: str | None
    rows: int | None
    first_clock: int | None = None
    last_clock: int | None = None
    min_id: int | None = None
    max_id: int | None = None
    continues: bool = False
    last_row: tuple[float, float, float, float, int] | None = None
    answers: dict[str, list[Any]] | None = None
    clock_raised_rows: int | None = None
    clock_raised_max_ms: int | None = None
    exponent_rows: int | None = None  # rows read with a size that held an exponent, dropped duplicates included


def quote_key(symbol: str, date_str: str) -> str:
    """Return the Binance archive key for one daily bookTicker zip."""
    return f"{BOOK_PREFIX}{symbol}/{symbol}-bookTicker-{date_str}.zip"


def all_quote_keys(symbol: str) -> tuple[str, ...]:
    """Return all 320 daily bookTicker zip keys for `symbol` in date order."""
    _validate_symbol(symbol)
    return tuple(quote_key(symbol, d) for d in QUOTES_DATES)


def _day_file_path(books_dir: Path, symbol: str, date_str: str) -> Path:
    return books_dir / f"day-{symbol}-{date_str}.json"


def _day_tmp_path(books_dir: Path, symbol: str, date_str: str) -> Path:
    return books_dir / f".day-{symbol}-{date_str}.json.tmp"


def _closing_paths(books_dir: Path, symbol: str) -> tuple[Path, Path, Path, Path, Path, Path]:
    books_path = books_dir / f"books-{symbol}.parquet"
    mids_path = books_dir / f"mids-{symbol}.parquet"
    summary_path = books_dir / f"quotes-{symbol}.json"
    return (
        books_path,
        mids_path,
        summary_path,
        books_dir / f".{books_path.name}.tmp",
        books_dir / f".{mids_path.name}.tmp",
        books_dir / f".{summary_path.name}.tmp",
    )


def _write_via_tmp(
    final_path: Path,
    tmp_path: Path,
    data: bytes,
    *,
    readonly: bool = True,
) -> None:
    """Write `data` to `tmp_path`, flush, fsync, optional chmod 400, and rename to `final_path`.

    Leaves `tmp_path` in place if interrupted so crash recovery tests observe it and restarts clean it up.
    """
    if _present(final_path):
        raise RefusalError("output_exists", final_path.name, "output file already exists")
    with tmp_path.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    if readonly:
        os.chmod(tmp_path, 0o400)
    os.replace(tmp_path, final_path)


def _load_and_check_orders_table(orders_path: Path, symbol: str) -> pa.Table:
    """Read `orders-<SYMBOL>.parquet`, verify schema and strictly rising posting times."""
    try:
        raw = orders_path.read_bytes()
    except OSError as exc:
        raise RefusalError("missing_orders_file", orders_path.name, "cannot read orders file") from exc
    return _parse_and_check_orders_bytes(raw, orders_path.name, symbol)


def _parse_and_check_orders_bytes(raw: bytes, file_name: str, symbol: str) -> pa.Table:
    try:
        table = pq.read_table(pa.BufferReader(raw))
    except (pa.ArrowException, OSError) as exc:
        raise RefusalError("bad_orders_parquet", file_name, "cannot parse orders parquet") from exc
    if table.schema != _ORDERS_SCHEMA:
        raise RefusalError("bad_orders_schema", file_name, "orders table does not match _ORDERS_SCHEMA")

    n_rows = table.num_rows
    if n_rows % 6 != 0:
        raise RefusalError("bad_orders_layout", file_name, "row count is not a multiple of 6")
    t_col = table.column("t")
    if t_col.null_count > 0:
        raise RefusalError("bad_orders_t", file_name, "null posting time")
    if n_rows > 0:
        t_arr = t_col.to_numpy(zero_copy_only=False)
        t_blocks = t_arr.reshape(-1, 6)
        if np.any(t_blocks[:, 1:] != t_blocks[:, :1]):
            raise RefusalError("bad_orders_layout", file_name, "posting time differs inside block of 6")
        t_posts = t_blocks[:, 0]
        if len(t_posts) > 1 and np.any(t_posts[1:] <= t_posts[:-1]):
            raise RefusalError("orders_t_not_rising", file_name, "posting times must strictly rise")
        side_arr = table.column("side").to_numpy(zero_copy_only=False)
        if np.any(side_arr.reshape(-1, 6) != _EXPECTED_BLOCK_SIDES):
            raise RefusalError("bad_orders_layout", file_name, "unexpected side order in block of 6")
        win_arr = table.column("window_s").to_numpy(zero_copy_only=False)
        if np.any(win_arr.reshape(-1, 6) != _EXPECTED_BLOCK_WINDOWS):
            raise RefusalError("bad_orders_layout", file_name, "unexpected window_s order in block of 6")
        status_col = table.column("status")
        if status_col.null_count > 0:
            raise RefusalError("bad_orders_status", file_name, "null status")
    return table


def extract_needed_times(table: pa.Table) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return `(post_t, fill_t, fill_side, fill_window_s, needed_x)` for section 1 of the brief."""
    if table.num_rows == 0:
        empty_i64 = np.empty(0, dtype=np.int64)
        return (
            empty_i64,
            empty_i64,
            np.empty(0, dtype=object),
            np.empty(0, dtype=np.int16),
            empty_i64,
        )

    t_arr = table.column("t").to_numpy(zero_copy_only=False)
    t_posts = t_arr.reshape(-1, 6)[:, 0]
    post_mask = (t_posts >= QUOTES_FIRST_MS) & (t_posts < QUOTES_POST_LIMIT_MS)
    post_t = t_posts[post_mask].astype(np.int64, copy=True)

    row_in_range = (t_arr >= QUOTES_FIRST_MS) & (t_arr < QUOTES_POST_LIMIT_MS)
    status_arr = table.column("status").to_numpy(zero_copy_only=False)
    fill_mask = row_in_range & (status_arr == "filled")
    fill_idx = np.flatnonzero(fill_mask)

    if len(fill_idx) == 0:
        return (
            post_t,
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=object),
            np.empty(0, dtype=np.int16),
            post_t.copy(),
        )

    fill_rt_col = table.column("fill_rt")
    if fill_rt_col.null_count > 0:
        null_mask = fill_rt_col.is_null().to_numpy(zero_copy_only=False)
        if np.any(null_mask[fill_idx]):
            raise RefusalError("bad_orders_fill_rt", "orders", "filled row has null fill_rt")
    fill_rt = fill_rt_col.fill_null(0).to_numpy(zero_copy_only=False)[fill_idx]
    fill_t = t_arr[fill_idx].astype(np.int64, copy=True)
    fill_side = table.column("side").to_numpy(zero_copy_only=False)[fill_idx]
    fill_window_s = table.column("window_s").to_numpy(zero_copy_only=False)[fill_idx].astype(np.int16, copy=True)

    parts = [post_t]
    for off_ms in MARK_OFFSETS_MS:
        parts.append(fill_rt + off_ms)
    needed_x = np.unique(np.concatenate(parts)).astype(np.int64, copy=False)
    return (post_t, fill_t, fill_side, fill_window_s, needed_x)


def _drain_member(zf: zipfile.ZipFile, entry_name: str) -> bool:
    """Drain `entry_name` through a newly opened stream. Returns False only on known zip read errors."""
    try:
        with zf.open(entry_name, "r") as s:
            while s.read(_DRAIN_BYTES):
                pass
    except _ZIP_READ_ERRORS:
        return False
    return True


def _inspect_header(zf: zipfile.ZipFile, entry_name: str, zip_name: str) -> bool:
    """True when entry starts with exact header; False for data row; raises format or wrong_layout."""
    wrong_msg: str | None = None
    try:
        with zf.open(entry_name, "r") as stream:
            first_line = stream.readline(_HEADER_READ_LIMIT)
            if not first_line:
                wrong_msg = "empty csv member"
            elif len(first_line) >= _HEADER_READ_LIMIT and not first_line.endswith(b"\n"):
                wrong_msg = "first line too long"
            else:
                try:
                    line_str = first_line.decode("ascii").rstrip("\r\n")
                except UnicodeDecodeError:
                    wrong_msg = "first line is not ascii"
                else:
                    if not line_str:
                        wrong_msg = "empty first line"
                    elif line_str == ",".join(CSV_COLUMNS):
                        return True
                    elif line_str[0].isascii() and line_str[0].isdigit():
                        return False
                    else:
                        parts = line_str.split(",")
                        if (
                            len(parts) == 7
                            and parts[5].isascii()
                            and parts[5].isdigit()
                            and parts[6].isascii()
                            and parts[6].isdigit()
                        ):
                            return False
                        wrong_msg = "unexpected header"
    except _ZIP_READ_ERRORS:
        raise _DayFormatSignal from None

    if wrong_msg is not None:
        if not _drain_member(zf, entry_name):
            raise _DayFormatSignal
        raise RefusalError("wrong_layout", zip_name, wrong_msg)
    return False


def _validate_and_extract_batch(
    batch: pa.RecordBatch,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]:
    """Check one CSV batch. Returns six columns and the rows of which a size held an exponent."""
    if batch.column(0).null_count > 0:
        empty_row = pc.and_(
            batch.column(0).is_null(),
            pc.and_(
                pc.equal(batch.column(1), ""),
                pc.and_(
                    pc.equal(batch.column(2), ""),
                    pc.and_(
                        pc.equal(batch.column(3), ""),
                        pc.and_(
                            pc.equal(batch.column(4), ""),
                            pc.and_(batch.column(5).is_null(), batch.column(6).is_null()),
                        ),
                    ),
                ),
            ),
        )
        if bool(pc.any(empty_row).as_py()):
            raise _EmptyLineSignal
    if any(col.null_count > 0 for col in batch.columns):
        raise _DayFormatSignal
    for col_idx in (1, 3):
        if not _plain_decimal(batch.column(col_idx)):
            raise _DayFormatSignal
    bid_sizes, ask_sizes = _plain_sizes(batch.column(2)), _plain_sizes(batch.column(4))
    if bid_sizes is None or ask_sizes is None:
        raise _DayFormatSignal

    ids = batch.column(0).to_numpy(zero_copy_only=False)
    bid = pc.cast(batch.column(1), pa.float64()).to_numpy(zero_copy_only=False)
    bid_qty = pc.cast(bid_sizes[0], pa.float64()).to_numpy(zero_copy_only=False)
    ask = pc.cast(batch.column(3), pa.float64()).to_numpy(zero_copy_only=False)
    ask_qty = pc.cast(ask_sizes[0], pa.float64()).to_numpy(zero_copy_only=False)
    t_ms = batch.column(5).to_numpy(zero_copy_only=False)

    if np.any(ids < 0):
        raise _DayFormatSignal
    if not np.all((bid > 0.0) & (ask > 0.0)):
        raise _DayFormatSignal
    if not np.all((bid_qty >= 0.0) & (ask_qty >= 0.0)):
        raise _DayFormatSignal
    if np.any((t_ms < QUOTES_FIRST_MS) | (t_ms >= QUOTES_END_MS)):
        raise _ForeignTimeSignal
    return (ids, bid, bid_qty, ask, ask_qty, t_ms, int(np.count_nonzero(bid_sizes[1] | ask_sizes[1])))


def _iter_csv_batches(
    zf: zipfile.ZipFile,
    entry_name: str,
    zip_name: str,
    *,
    header_present: bool,
    block_bytes: int,
):
    saw_invalid_row = False

    def _invalid_row(_row: Any) -> str:
        nonlocal saw_invalid_row
        saw_invalid_row = True
        return "error"

    read_opts = pacsv.ReadOptions(
        column_names=list(CSV_COLUMNS),
        skip_rows=1 if header_present else 0,
        block_size=block_bytes,
    )
    parse_opts = pacsv.ParseOptions(
        ignore_empty_lines=False,
        invalid_row_handler=_invalid_row,
    )
    conv_opts = pacsv.ConvertOptions(
        column_types=_CSV_TYPES,
        null_values=[""],
        strings_can_be_null=False,
    )
    wrong_msg: str | None = None
    try:
        with zf.open(entry_name, "r") as stream:
            try:
                with pacsv.open_csv(
                    stream,
                    read_options=read_opts,
                    parse_options=parse_opts,
                    convert_options=conv_opts,
                ) as reader:
                    for batch in reader:
                        if batch.num_rows > 0:
                            yield _validate_and_extract_batch(batch)
            except _EmptyLineSignal:
                wrong_msg = "empty line in csv"
            except (_DayFormatSignal, _ForeignTimeSignal, _OutOfOrderSignal):
                raise
            except (pa.ArrowInvalid, *_ZIP_READ_ERRORS):
                if saw_invalid_row:
                    wrong_msg = "invalid row layout"
                else:
                    raise _DayFormatSignal from None
    except _ZIP_READ_ERRORS:
        raise _DayFormatSignal from None

    if wrong_msg is not None:
        if not _drain_member(zf, entry_name):
            raise _DayFormatSignal from None
        raise RefusalError("wrong_layout", zip_name, wrong_msg) from None


def _count_raised_clock(t_ms: np.ndarray, clock_arr: np.ndarray) -> tuple[int, int]:
    """Count rows where clock > transaction_time and the largest difference in ms."""
    raised_mask = clock_arr > t_ms
    n_raised = int(np.count_nonzero(raised_mask))
    if n_raised == 0:
        return (0, 0)
    return (n_raised, int(np.max(clock_arr[raised_mask] - t_ms[raised_mask])))


def _valid_clock_raised(data: dict[str, Any], *, has_book: bool, rows: Any) -> bool:
    if "clock_raised_rows" not in data or "clock_raised_max_ms" not in data:
        return False
    c_rows = data["clock_raised_rows"]
    c_max = data["clock_raised_max_ms"]
    if not has_book:
        return c_rows is None and c_max is None
    if not _is_int(c_rows) or not _is_int(c_max) or not _is_int(rows):
        return False
    if c_rows < 0 or c_max < 0 or c_rows > rows:
        return False
    return (c_rows == 0 and c_max == 0) or (c_rows > 0 and c_max > 0)


def _valid_exponent_rows(data: dict[str, Any], *, has_book: bool, rows: Any) -> bool:
    if "exponent_rows" not in data:
        return False
    n = data["exponent_rows"]
    if not has_book:
        return n is None
    return _is_int(n) and _is_int(rows) and n >= 0


def _record_chunk_answers(
    *,
    bid: np.ndarray,
    bid_qty: np.ndarray,
    ask: np.ndarray,
    ask_qty: np.ndarray,
    clock_arr: np.ndarray,
    needed_x: np.ndarray,
    prev_row: tuple[float, float, float, float, int] | None,
    out_x: list[int],
    out_bid: list[float],
    out_bid_qty: list[float],
    out_ask: list[float],
    out_ask_qty: list[float],
    out_clock: list[int],
) -> tuple[float, float, float, float, int]:
    """Record answers for needed times whose transition falls in this chunk (or the gap before it)."""
    if len(needed_x) > 0:
        if prev_row is not None:
            prev_clk = prev_row[4]
            c0 = int(clock_arr[0])
            if c0 > prev_clk:
                lo = int(np.searchsorted(needed_x, prev_clk, side="right"))
                hi = int(np.searchsorted(needed_x, c0, side="right"))
                if hi > lo:
                    pb, pbq, pa_p, paq, pc_val = prev_row
                    for x_val in needed_x[lo:hi].tolist():
                        out_x.append(x_val)
                        out_bid.append(pb)
                        out_bid_qty.append(pbq)
                        out_ask.append(pa_p)
                        out_ask_qty.append(paq)
                        out_clock.append(pc_val)

        c_first = int(clock_arr[0])
        c_last = int(clock_arr[-1])
        if c_last > c_first:
            lo_in = int(np.searchsorted(needed_x, c_first, side="right"))
            hi_in = int(np.searchsorted(needed_x, c_last, side="right"))
            if hi_in > lo_in:
                xs = needed_x[lo_in:hi_in]
                idxs = np.searchsorted(clock_arr, xs, side="left") - 1
                for x_val, idx in zip(xs.tolist(), idxs.tolist(), strict=True):
                    out_x.append(x_val)
                    out_bid.append(float(bid[idx]))
                    out_bid_qty.append(float(bid_qty[idx]))
                    out_ask.append(float(ask[idx]))
                    out_ask_qty.append(float(ask_qty[idx]))
                    out_clock.append(int(clock_arr[idx]))

    return (
        float(bid[-1]),
        float(bid_qty[-1]),
        float(ask[-1]),
        float(ask_qty[-1]),
        int(clock_arr[-1]),
    )


def _parse_stream_pass(
    zf: zipfile.ZipFile,
    entry_name: str,
    zip_name: str,
    *,
    date_str: str,
    zip_sha256: str,
    header_present: bool,
    block_bytes: int,
    carry_in: CarryState | None,
    needed_x: np.ndarray,
) -> DayBook:
    rows = 0
    prev_id: int | None = None
    min_id: int | None = None
    first_clock: int | None = None
    continues = False
    cur_clock: int | None = None
    clock_raised_rows = 0
    clock_raised_max_ms = 0
    exponent_rows = 0
    prev_row: tuple[float, float, float, float, int] | None = None
    out_x: list[int] = []
    out_bid: list[float] = []
    out_bid_qty: list[float] = []
    out_ask: list[float] = []
    out_ask_qty: list[float] = []
    out_clock: list[int] = []

    for ids, bid, bid_qty, ask, ask_qty, t_ms, n_exponent in _iter_csv_batches(
        zf, entry_name, zip_name, header_present=header_present, block_bytes=block_bytes
    ):
        n = len(ids)
        exponent_rows += n_exponent
        if prev_id is None:
            min_id = int(ids[0])
            if carry_in is not None and min_id > carry_in.last_id:
                continues = True
                cur_clock = carry_in.last_clock
        else:
            if int(ids[0]) <= prev_id:
                raise _OutOfOrderSignal
        if n > 1 and np.any(ids[1:] <= ids[:-1]):
            raise _OutOfOrderSignal

        clock_arr = np.maximum.accumulate(t_ms)
        if cur_clock is not None:
            clock_arr = np.maximum(cur_clock, clock_arr)
        if first_clock is None:
            first_clock = int(clock_arr[0])

        n_raised, block_max = _count_raised_clock(t_ms, clock_arr)
        clock_raised_rows += n_raised
        if block_max > clock_raised_max_ms:
            clock_raised_max_ms = block_max

        prev_row = _record_chunk_answers(
            bid=bid,
            bid_qty=bid_qty,
            ask=ask,
            ask_qty=ask_qty,
            clock_arr=clock_arr,
            needed_x=needed_x,
            prev_row=prev_row,
            out_x=out_x,
            out_bid=out_bid,
            out_bid_qty=out_bid_qty,
            out_ask=out_ask,
            out_ask_qty=out_ask_qty,
            out_clock=out_clock,
        )
        cur_clock = int(clock_arr[-1])
        prev_id = int(ids[-1])
        rows += n

    if rows == 0:
        return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=0)

    assert min_id is not None and prev_id is not None and first_clock is not None and prev_row is not None
    return DayBook(
        date_str=date_str,
        reason=None,
        zip_sha256=zip_sha256,
        rows=rows,
        first_clock=first_clock,
        last_clock=prev_row[4],
        min_id=min_id,
        max_id=prev_id,
        continues=continues,
        last_row=prev_row,
        answers={
            "x": out_x,
            "bid": out_bid,
            "bid_qty": out_bid_qty,
            "ask": out_ask,
            "ask_qty": out_ask_qty,
            "clock": out_clock,
        },
        clock_raised_rows=clock_raised_rows,
        clock_raised_max_ms=clock_raised_max_ms,
        exponent_rows=exponent_rows,
    )


def _join_and_clear(chunks: list[np.ndarray]) -> np.ndarray:
    arr = chunks[0] if len(chunks) == 1 else np.concatenate(chunks)
    chunks.clear()
    return arr


def _parse_sorted_pass(
    zf: zipfile.ZipFile,
    entry_name: str,
    zip_name: str,
    *,
    date_str: str,
    zip_sha256: str,
    header_present: bool,
    block_bytes: int,
    sort_limit_rows: int,
    carry_in: CarryState | None,
    needed_x: np.ndarray,
) -> DayBook:
    col_lists: list[list[np.ndarray]] = [[] for _ in range(6)]
    rows_in = exponent_rows = 0
    batches = _iter_csv_batches(zf, entry_name, zip_name, header_present=header_present, block_bytes=block_bytes)
    for *arrays, n_exponent in batches:
        rows_in += len(arrays[0])
        exponent_rows += n_exponent
        if rows_in > sort_limit_rows:
            raise RefusalError("sort_limit_exceeded", zip_name, "unordered input exceeds sort limit")
        for idx, arr in enumerate(arrays):
            col_lists[idx].append(arr)

    if rows_in == 0:
        return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=0)

    cols: list[np.ndarray] = [_join_and_clear(col_lists[i]) for i in range(6)]
    del col_lists

    order = np.argsort(cols[0], kind="mergesort")
    for i in range(6):
        old = cols[i]
        cols[i] = old[order]
        del old
    del order

    n = len(cols[0])
    if n > 1:
        same_id = cols[0][1:] == cols[0][:-1]
        if np.any(same_id):
            for i in range(1, 6):
                col = cols[i]
                diff_col = col[1:] != col[:-1]
                if np.any(same_id & diff_col):
                    del diff_col, same_id, cols
                    return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=None)
                del diff_col
            keep = np.empty(n, dtype=np.bool_)
            keep[0] = True
            keep[1:] = ~same_id
            del same_id
            for i in range(6):
                old = cols[i]
                cols[i] = old[keep]
                del old
            del keep

    ids, bid, bid_qty, ask, ask_qty, t_ms = cols
    del cols
    rows = len(ids)
    min_id = int(ids[0])
    max_id = int(ids[-1])
    del ids

    continues = carry_in is not None and min_id > carry_in.last_id
    clock_raised_rows = 0
    clock_raised_max_ms = 0
    if continues:
        assert carry_in is not None
        run_max: int | None = carry_in.last_clock
    else:
        run_max = None
    step_rows = max(1, block_bytes // 16)
    for start in range(0, rows, step_rows):
        stop = min(rows, start + step_rows)
        t_blk = t_ms[start:stop]
        c_blk = np.maximum.accumulate(t_blk)
        if run_max is not None:
            np.maximum(run_max, c_blk, out=c_blk)
        n_raised, block_max = _count_raised_clock(t_blk, c_blk)
        clock_raised_rows += n_raised
        if block_max > clock_raised_max_ms:
            clock_raised_max_ms = block_max
        t_blk[:] = c_blk
        run_max = int(c_blk[-1])
    clock_arr = t_ms
    del t_ms

    first_clock = int(clock_arr[0])
    out_x: list[int] = []
    out_bid: list[float] = []
    out_bid_qty: list[float] = []
    out_ask: list[float] = []
    out_ask_qty: list[float] = []
    out_clock: list[int] = []
    last_row = _record_chunk_answers(
        bid=bid,
        bid_qty=bid_qty,
        ask=ask,
        ask_qty=ask_qty,
        clock_arr=clock_arr,
        needed_x=needed_x,
        prev_row=None,
        out_x=out_x,
        out_bid=out_bid,
        out_bid_qty=out_bid_qty,
        out_ask=out_ask,
        out_ask_qty=out_ask_qty,
        out_clock=out_clock,
    )
    return DayBook(
        date_str=date_str,
        reason=None,
        zip_sha256=zip_sha256,
        rows=rows,
        first_clock=first_clock,
        last_clock=last_row[4],
        min_id=min_id,
        max_id=max_id,
        continues=continues,
        last_row=last_row,
        answers={
            "x": out_x,
            "bid": out_bid,
            "bid_qty": out_bid_qty,
            "ask": out_ask,
            "ask_qty": out_ask_qty,
            "clock": out_clock,
        },
        clock_raised_rows=clock_raised_rows,
        clock_raised_max_ms=clock_raised_max_ms,
        exponent_rows=exponent_rows,
    )


def parse_book_zip(
    zip_path: Path,
    *,
    symbol: str,
    date_str: str,
    zip_sha256: str,
    carry_in: CarryState | None,
    needed_x: np.ndarray,
    block_bytes: int = DEFAULT_BLOCK_BYTES,
    sort_limit_rows: int = SORT_LIMIT_ROWS,
) -> DayBook:
    """Parse one verified bookTicker zip into a `DayBook`."""
    zip_name = zip_path.name
    expected_member = f"{symbol}-bookTicker-{date_str}.csv"
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except _ZIP_READ_ERRORS:
        return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=None)

    with zf:
        try:
            names = zf.namelist()
        except _ZIP_READ_ERRORS:
            return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=None)
        if len(names) != 1 or names[0] != expected_member:
            raise RefusalError("wrong_layout", zip_name, "unexpected zip member list")

        if zf.getinfo(expected_member).flag_bits & 0x1:
            return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=None)

        try:
            header_present = _inspect_header(zf, expected_member, zip_name)
        except _DayFormatSignal:
            return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=None)

        try:
            return _parse_stream_pass(
                zf,
                expected_member,
                zip_name,
                date_str=date_str,
                zip_sha256=zip_sha256,
                header_present=header_present,
                block_bytes=block_bytes,
                carry_in=carry_in,
                needed_x=needed_x,
            )
        except _ForeignTimeSignal:
            return DayBook(date_str=date_str, reason="foreign_time", zip_sha256=zip_sha256, rows=None)
        except _DayFormatSignal:
            return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=None)
        except _OutOfOrderSignal:
            pass

        try:
            return _parse_sorted_pass(
                zf,
                expected_member,
                zip_name,
                date_str=date_str,
                zip_sha256=zip_sha256,
                header_present=header_present,
                block_bytes=block_bytes,
                sort_limit_rows=sort_limit_rows,
                carry_in=carry_in,
                needed_x=needed_x,
            )
        except _ForeignTimeSignal:
            return DayBook(date_str=date_str, reason="foreign_time", zip_sha256=zip_sha256, rows=None)
        except _DayFormatSignal:
            return DayBook(date_str=date_str, reason="format", zip_sha256=zip_sha256, rows=None)


def _day_book_to_dict(day: DayBook) -> dict[str, Any]:
    if day.reason is not None:
        return {
            "date": day.date_str,
            "reason": day.reason,
            "zip_sha256": day.zip_sha256,
            "rows": day.rows,
            "clock_raised_rows": None,
            "clock_raised_max_ms": None,
            "exponent_rows": None,
        }
    assert day.last_row is not None and day.answers is not None
    return {
        "date": day.date_str,
        "reason": None,
        "zip_sha256": day.zip_sha256,
        "rows": day.rows,
        "first_clock": day.first_clock,
        "last_clock": day.last_clock,
        "min_id": day.min_id,
        "max_id": day.max_id,
        "continues": day.continues,
        "last_row": list(day.last_row),
        "answers": day.answers,
        "clock_raised_rows": day.clock_raised_rows,
        "clock_raised_max_ms": day.clock_raised_max_ms,
        "exponent_rows": day.exponent_rows,
    }


def _load_and_verify_day_file(
    day_path: Path,
    date_str: str,
    log_entry: dict[str, Any] | None = None,
) -> DayBook:
    if day_path.is_symlink() or not day_path.is_file():
        raise RefusalError("missing_day_file", day_path.name, "finished day file missing")
    raw = day_path.read_bytes()
    actual_sha = _sha256_bytes(raw)
    if log_entry is not None:
        logged_sha = log_entry.get("day_sha256")
        if not isinstance(logged_sha, str) or logged_sha != actual_sha:
            raise RefusalError("day_sha256_mismatch", day_path.name, "finished day file hash mismatch")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError("bad_day_json", day_path.name, "invalid day json") from exc
    if not isinstance(data, dict) or data.get("date") != date_str:
        raise RefusalError("bad_day_json", day_path.name, "day file date mismatch")

    reason = data.get("reason")
    zip_sha256 = data.get("zip_sha256")
    rows = data.get("rows")
    if reason is not None and reason not in NO_BOOK_REASONS:
        raise RefusalError("bad_day_json", day_path.name, "invalid day reason")
    if zip_sha256 is not None and (not isinstance(zip_sha256, str) or _SHA256_RE.fullmatch(zip_sha256) is None):
        raise RefusalError("bad_day_json", day_path.name, "invalid day zip_sha256")
    if rows is not None and (not _is_int(rows) or rows < 0):
        raise RefusalError("bad_day_json", day_path.name, "invalid day rows")
    if not _valid_clock_raised(data, has_book=(reason is None), rows=rows):
        raise RefusalError("bad_day_json", day_path.name, "invalid clock_raised fields")
    if not _valid_exponent_rows(data, has_book=(reason is None), rows=rows):
        raise RefusalError("bad_day_json", day_path.name, "invalid exponent_rows field")
    if log_entry is not None:
        if log_entry.get("reason") != reason:
            raise RefusalError("day_log_mismatch", day_path.name, "day reason disagrees with log")
        if log_entry.get("zip_sha256") != zip_sha256:
            raise RefusalError("day_log_mismatch", day_path.name, "day zip_sha256 disagrees with log")
        if log_entry.get("rows") != rows:
            raise RefusalError("day_log_mismatch", day_path.name, "day rows disagrees with log")

    if reason is not None:
        return DayBook(date_str=date_str, reason=reason, zip_sha256=zip_sha256, rows=rows)

    last_row_raw = data.get("last_row")
    answers = data.get("answers")
    if (
        not _is_int(data.get("first_clock"))
        or not _is_int(data.get("last_clock"))
        or not _is_int(data.get("min_id"))
        or not _is_int(data.get("max_id"))
        or not isinstance(data.get("continues"), bool)
        or not isinstance(last_row_raw, list)
        or len(last_row_raw) != 5
        or not isinstance(answers, dict)
    ):
        raise RefusalError("bad_day_json", day_path.name, "incomplete book day fields")

    last_row = (
        float(last_row_raw[0]),
        float(last_row_raw[1]),
        float(last_row_raw[2]),
        float(last_row_raw[3]),
        int(last_row_raw[4]),
    )
    return DayBook(
        date_str=date_str,
        reason=None,
        zip_sha256=zip_sha256,
        rows=rows,
        first_clock=data["first_clock"],
        last_clock=data["last_clock"],
        min_id=data["min_id"],
        max_id=data["max_id"],
        continues=data["continues"],
        last_row=last_row,
        answers=answers,
        clock_raised_rows=data["clock_raised_rows"],
        clock_raised_max_ms=data["clock_raised_max_ms"],
        exponent_rows=data["exponent_rows"],
    )


def _carry_from_day(day: DayBook) -> CarryState | None:
    if day.reason is not None:
        return None
    assert day.max_id is not None and day.last_clock is not None and day.last_row is not None
    return CarryState(last_id=day.max_id, last_clock=day.last_clock, last_row=day.last_row)


def _build_day_runs(days: list[DayBook]) -> tuple[list[tuple[int, int] | None], dict[int, list[int]]]:
    """Compute joined-run `(lo, hi)` bounds and per-run `first_clock` lists once for all days."""
    n = len(days)
    run_bounds: list[tuple[int, int] | None] = [None] * n
    run_first_clocks: dict[int, list[int]] = {}
    idx = 0
    while idx < n:
        if days[idx].reason is not None:
            idx += 1
            continue
        lo = idx
        hi = idx
        while hi + 1 < n and days[hi + 1].reason is None and days[hi + 1].continues:
            hi += 1
        bounds = (lo, hi)
        clocks: list[int] = []
        for j in range(lo, hi + 1):
            run_bounds[j] = bounds
            fc = days[j].first_clock
            assert fc is not None
            clocks.append(fc)
        run_first_clocks[lo] = clocks
        idx = hi + 1
    return (run_bounds, run_first_clocks)


def _lookup_x_in_days(
    days: list[DayBook],
    answer_arrays: list[tuple[np.ndarray, ...] | None],
    x_val: int,
    *,
    run_bounds: list[tuple[int, int] | None] | None = None,
    run_first_clocks: dict[int, list[int]] | None = None,
    symbol: str | None = None,
):
    """Return `(day_reason, row_or_none)` for needed time `x_val`."""
    day_idx = (x_val - QUOTES_FIRST_MS) // DAY_MS
    if day_idx < 0 or day_idx >= len(days):
        raise RefusalError(
            "time_out_of_range",
            f"quotes-{symbol}" if symbol else "quotes",
            "needed time outside the 320 dates",
        )
    own_day = days[day_idx]
    if own_day.reason is not None:
        return (own_day.reason, None)

    if run_bounds is None or run_first_clocks is None:
        run_bounds, run_first_clocks = _build_day_runs(days)
    bounds = run_bounds[day_idx]
    assert bounds is not None
    lo, _hi = bounds
    pos_day = bisect_left(run_first_clocks[lo], x_val) - 1
    if pos_day < 0:
        return (None, None)
    chosen_idx = lo + pos_day

    chosen = days[chosen_idx]
    assert chosen.last_clock is not None and chosen.last_row is not None
    if x_val > chosen.last_clock:
        return (None, chosen.last_row)

    day_file_name = f"day-{symbol}-{chosen.date_str}.json" if symbol else f"day-{chosen.date_str}.json"
    ans = answer_arrays[chosen_idx]
    if ans is None or len(ans[0]) == 0:
        raise RefusalError("missing_answer", day_file_name, "missing stored answer for needed time")
    xs, bids, bid_qtys, asks, ask_qtys, clocks = ans
    pos = int(np.searchsorted(xs, x_val, side="left"))
    if pos >= len(xs) or int(xs[pos]) != x_val:
        raise RefusalError("missing_answer", day_file_name, "missing stored answer for needed time")
    return (None, (float(bids[pos]), float(bid_qtys[pos]), float(asks[pos]), float(ask_qtys[pos]), int(clocks[pos])))


def _classify_row(
    x_val: int,
    day_reason: str | None,
    row: tuple[float, float, float, float, int] | None,
) -> tuple[bool, str | None, float | None, float | None, float | None, float | None, int | None]:
    if day_reason is not None:
        return (False, f"day_{day_reason}", None, None, None, None, None)
    if row is None:
        return (False, "no_row", None, None, None, None, None)
    bid, bid_qty, ask, ask_qty, clk = row
    age_ms = x_val - clk
    if age_ms > BOOK_STALE_MS:
        return (False, "old", bid, bid_qty, ask, ask_qty, age_ms)
    if bid >= ask:
        return (False, "crossed", bid, bid_qty, ask, ask_qty, age_ms)
    if bid_qty <= 0.0 or ask_qty <= 0.0:
        return (False, "size", bid, bid_qty, ask, ask_qty, age_ms)
    return (True, None, bid, bid_qty, ask, ask_qty, age_ms)


def assemble_tables(
    days: list[DayBook],
    orders_table: pa.Table,
    *,
    symbol: str | None = None,
) -> tuple[pa.Table, pa.Table]:
    """Assemble `books-<SYMBOL>.parquet` and `mids-<SYMBOL>.parquet` from the 320 `DayBook` entries."""
    post_t, fill_t, fill_side, fill_window_s, _needed_x = extract_needed_times(orders_table)
    run_bounds, run_first_clocks = _build_day_runs(days)
    answer_arrays: list[tuple[np.ndarray, ...] | None] = []
    for day in days:
        if day.reason is not None or day.answers is None:
            answer_arrays.append(None)
        else:
            a = day.answers
            answer_arrays.append(
                (
                    np.asarray(a["x"], dtype=np.int64),
                    np.asarray(a["bid"], dtype=np.float64),
                    np.asarray(a["bid_qty"], dtype=np.float64),
                    np.asarray(a["ask"], dtype=np.float64),
                    np.asarray(a["ask_qty"], dtype=np.float64),
                    np.asarray(a["clock"], dtype=np.int64),
                )
            )

    b_usable: list[bool] = []
    b_reason: list[str | None] = []
    b_bid: list[float | None] = []
    b_bid_qty: list[float | None] = []
    b_ask: list[float | None] = []
    b_ask_qty: list[float | None] = []
    b_age: list[int | None] = []

    for x_val in post_t.tolist():
        day_reason, row = _lookup_x_in_days(
            days,
            answer_arrays,
            x_val,
            run_bounds=run_bounds,
            run_first_clocks=run_first_clocks,
            symbol=symbol,
        )
        usable, reason, bid, bid_qty, ask, ask_qty, age_ms = _classify_row(x_val, day_reason, row)
        b_usable.append(usable)
        b_reason.append(reason)
        b_bid.append(bid)
        b_bid_qty.append(bid_qty)
        b_ask.append(ask)
        b_ask_qty.append(ask_qty)
        b_age.append(age_ms)

    books_table = pa.Table.from_arrays(
        [
            pa.array(post_t, type=pa.int64()),
            pa.array(b_usable, type=pa.bool_()),
            pa.array(b_reason, type=pa.string()),
            pa.array(b_bid, type=pa.float64()),
            pa.array(b_bid_qty, type=pa.float64()),
            pa.array(b_ask, type=pa.float64()),
            pa.array(b_ask_qty, type=pa.float64()),
            pa.array(b_age, type=pa.int64()),
        ],
        schema=_BOOKS_SCHEMA,
    )

    mids_cols: dict[str, list[Any]] = {}
    for m in MARK_MINUTES:
        mids_cols[f"usable_{m}"] = []
        mids_cols[f"mid_{m}"] = []
        mids_cols[f"age_{m}"] = []

    if len(fill_t) > 0:
        t_arr = orders_table.column("t").to_numpy(zero_copy_only=False)
        row_in_range = (t_arr >= QUOTES_FIRST_MS) & (t_arr < QUOTES_POST_LIMIT_MS)
        status_arr = orders_table.column("status").to_numpy(zero_copy_only=False)
        fill_idx = np.flatnonzero(row_in_range & (status_arr == "filled"))
        fill_rt = orders_table.column("fill_rt").fill_null(0).to_numpy(zero_copy_only=False)[fill_idx]

        for rt_val in fill_rt.tolist():
            for m, off_ms in zip(MARK_MINUTES, MARK_OFFSETS_MS, strict=True):
                mx = rt_val + off_ms
                day_reason, row = _lookup_x_in_days(
                    days,
                    answer_arrays,
                    mx,
                    run_bounds=run_bounds,
                    run_first_clocks=run_first_clocks,
                    symbol=symbol,
                )
                usable, _reason, bid, _bq, ask, _aq, age_ms = _classify_row(mx, day_reason, row)
                mids_cols[f"usable_{m}"].append(usable)
                if usable:
                    assert bid is not None and ask is not None
                    mids_cols[f"mid_{m}"].append((bid + ask) / 2.0)
                else:
                    mids_cols[f"mid_{m}"].append(None)
                mids_cols[f"age_{m}"].append(age_ms)

    mids_arrays = [
        pa.array(fill_t, type=pa.int64()),
        pa.array(fill_side.tolist(), type=pa.string()),
        pa.array(fill_window_s, type=pa.int16()),
    ]
    for m in MARK_MINUTES:
        mids_arrays.append(pa.array(mids_cols[f"usable_{m}"], type=pa.bool_()))
        mids_arrays.append(pa.array(mids_cols[f"mid_{m}"], type=pa.float64()))
        mids_arrays.append(pa.array(mids_cols[f"age_{m}"], type=pa.int64()))

    mids_table = pa.Table.from_arrays(mids_arrays, schema=_MIDS_SCHEMA)
    return (books_table, mids_table)


def _table_to_zstd_bytes(table: pa.Table) -> bytes:
    buf = pa.BufferOutputStream()
    pq.write_table(table, buf, compression="zstd")
    return buf.getvalue().to_pybytes()


def _verify_scored_and_orders(
    scored_dir: Path,
    scored_sha256: str,
    symbol: str,
) -> pa.Table:
    if _SHA256_RE.fullmatch(scored_sha256) is None:
        raise RefusalError("bad_scored_sha256", "scored.json", "scored_sha256 must be 64 hex chars")
    _validate_symbol(symbol)
    if not scored_dir.is_dir():
        raise RefusalError("missing_scored_dir", scored_dir.name, "scored directory does not exist")

    scored_path = scored_dir / "scored.json"
    if scored_path.is_symlink() or not scored_path.is_file():
        raise RefusalError("missing_scored", "scored.json", "scored.json missing")
    scored_bytes = scored_path.read_bytes()
    if _sha256_bytes(scored_bytes) != scored_sha256:
        raise RefusalError("scored_sha256_mismatch", "scored.json", "scored.json sha256 mismatch")
    try:
        scored_data = json.loads(scored_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError("bad_scored_json", "scored.json", "scored.json invalid JSON") from exc
    if not isinstance(scored_data, dict):
        raise RefusalError("bad_scored_json", "scored.json", "scored.json must be an object")

    symbols = scored_data.get("symbols")
    if not isinstance(symbols, list) or symbol not in symbols:
        raise RefusalError("unknown_symbol", symbol, "symbol not in scored.json")

    orders_name = f"orders-{symbol}.parquet"
    files_meta = scored_data.get("files")
    if not isinstance(files_meta, list):
        raise RefusalError("bad_scored_files", "scored.json", "files must be a list")
    o_meta = None
    for entry in files_meta:
        if isinstance(entry, dict) and entry.get("name") == orders_name:
            o_meta = entry
            break
    if o_meta is None:
        raise RefusalError("missing_file_entry", orders_name, "orders entry missing in scored.json")
    expected_sha = o_meta.get("sha256")
    expected_size = o_meta.get("bytes")
    if not isinstance(expected_sha, str) or _SHA256_RE.fullmatch(expected_sha) is None:
        raise RefusalError("bad_scored_files", orders_name, "invalid orders sha256 in scored.json")
    if expected_size is not None and (not _is_int(expected_size) or expected_size < 0):
        raise RefusalError("bad_scored_files", orders_name, "invalid orders size in scored.json")

    orders_path = scored_dir / orders_name
    if orders_path.is_symlink() or not orders_path.is_file():
        raise RefusalError("missing_orders_file", orders_name, "orders file missing")
    o_bytes = orders_path.read_bytes()
    if (expected_size is not None and len(o_bytes) != expected_size) or _sha256_bytes(o_bytes) != expected_sha:
        raise RefusalError("orders_sha256_mismatch", orders_name, "orders file hash or size mismatch")
    return _parse_and_check_orders_bytes(o_bytes, orders_name, symbol)


def _check_existing_summary(
    summary_path: Path,
    books_path: Path,
    mids_path: Path,
    scored_sha256: str,
    quotes_py_sha256: str,
    on_scored_ok: Callable[[], None] | None = None,
) -> str:
    """Verify existing `quotes-<SYMBOL>.json` and tables. Calls `on_scored_ok` once identity hashes match."""
    if summary_path.is_symlink() or not summary_path.is_file():
        raise RefusalError("bad_summary", summary_path.name, "summary path is not a regular file")
    raw = summary_path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError("bad_summary", summary_path.name, "summary is not valid JSON") from exc
    if not isinstance(data, dict):
        raise RefusalError("bad_summary", summary_path.name, "summary must be an object")

    if data.get("scored_sha256") != scored_sha256:
        raise RefusalError("scored_sha256_mismatch", summary_path.name, "summary names another scored.json")
    if data.get("quotes_py_sha256") != quotes_py_sha256:
        raise RefusalError("quotes_py_sha256_mismatch", summary_path.name, "summary names another quotes.py")

    if on_scored_ok is not None:
        on_scored_ok()

    books_sha = data.get("books_sha256")
    mids_sha = data.get("mids_sha256")
    if not isinstance(books_sha, str) or _SHA256_RE.fullmatch(books_sha) is None:
        raise RefusalError("bad_summary", summary_path.name, "invalid books_sha256")
    if not isinstance(mids_sha, str) or _SHA256_RE.fullmatch(mids_sha) is None:
        raise RefusalError("bad_summary", summary_path.name, "invalid mids_sha256")

    for t_path, exp_sha in ((books_path, books_sha), (mids_path, mids_sha)):
        if t_path.is_symlink() or not t_path.is_file():
            raise RefusalError("missing_output_table", t_path.name, "output table missing")
        if _sha256_file(t_path) != exp_sha:
            raise RefusalError("table_sha256_mismatch", t_path.name, "output table sha256 mismatch")

    return _sha256_bytes(raw)


def _remove_daily_files(books_dir: Path, symbol: str) -> None:
    for d_str in QUOTES_DATES:
        _quiet_unlink(_day_file_path(books_dir, symbol, d_str))
        _quiet_unlink(_day_tmp_path(books_dir, symbol, d_str))


def _check_log_finished_prefix(log_events: list[dict[str, Any]], log_name: str) -> list[dict[str, Any]]:
    """Require finished_file entries to be a prefix of QUOTES_DATES with no duplicates or holes."""
    finished_list: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ev in log_events:
        if ev.get("event") != "finished_file":
            continue
        period = ev.get("period")
        if not isinstance(period, str) or period not in _QUOTES_DATE_TO_IDX:
            raise RefusalError("bad_log_period", log_name, "unknown date in finished_file")
        if period in seen:
            raise RefusalError("duplicate_log_period", log_name, "duplicate date in finished_file")
        expected = QUOTES_DATES[len(finished_list)]
        if period != expected:
            raise RefusalError("log_hole", log_name, "finished dates must be the first ones without a hole")
        seen.add(period)
        finished_list.append(ev)
    return finished_list


def run_quotes(
    *,
    scored_dir: Path,
    scored_sha256: str,
    books_dir: Path,
    scratch_dir: Path,
    min_free_bytes: int,
    symbol: str,
    opener: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    free_bytes_fn: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free,
    block_bytes: int = DEFAULT_BLOCK_BYTES,
    sort_limit_rows: int = SORT_LIMIT_ROWS,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    """Execute the `quotes` command for one coin and return its exit code (0, 1, 2, 4, 5)."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    refusal_path = books_dir / f"refused-quotes-{symbol}.json"
    log_path = books_dir / f"quotes-{symbol}.jsonl"
    step = "setup"
    current_file = ""
    lock_fd: int | None = None
    leaves_file = False
    started = False
    log_ok = True
    starts_count = 0
    retries_count = 0

    def _log(event: dict[str, Any]) -> None:
        nonlocal log_ok
        try:
            append_jsonl_event(log_path, {**event, "time": clock().astimezone(UTC).isoformat()})
        except BaseException:
            log_ok = False
            raise

    def _stop(kind: str, reason: str) -> None:
        if started and log_ok:
            with suppress(Exception):
                _log({"event": "stop", "kind": kind, "reason": reason})

    def _on_retry(file_name: str, reason: str) -> None:
        nonlocal retries_count
        retries_count += 1
        _log({"event": "retry", "file_name": file_name, "reason": reason})
        with suppress(OSError, ValueError):
            out.write(f"retry {file_name} {reason}\n")
            out.flush()

    def _need_space(file_name: str) -> None:
        if free_bytes_fn(books_dir) < min_free_bytes or free_bytes_fn(scratch_dir) < min_free_bytes:
            raise SpaceError(file_name, "insufficient free disk space")

    try:
        # Order at a start: scored.json and orders table, lock, log, start line, refusal file, scratch folder,
        # then whether quotes-<SYMBOL>.json is there. Only when it is not there, take-over and the days.
        orders_table = _verify_scored_and_orders(scored_dir, scored_sha256, symbol)
        if not books_dir.is_dir():
            raise RefusalError("missing_books_dir", books_dir.name, "books directory does not exist")
        if not scratch_dir.is_dir():
            raise RefusalError("missing_scratch_dir", scratch_dir.name, "scratch directory does not exist")

        step = "lock"
        lock_path = books_dir / f".quotes-{symbol}.lock"
        lock_fd = take_lock(lock_path)
        if lock_fd is None:
            _say(err, f"STOPPED quotes {step} locked: {lock_path.name}")
            return 1

        step = "log"
        leaves_file = True
        log_state = read_jsonl_log(log_path, allow_truncated_tail=True)

        step = "start"
        leaves_file = False
        quotes_py_sha = _sha256_file(Path(__file__))
        start_event: dict[str, Any] = {
            "event": "start",
            "symbol": symbol,
            "scored_sha256": scored_sha256,
            "quotes_py_sha256": quotes_py_sha,
        }
        if log_state.needs_repair_marker:
            start_event["repaired_truncated_line"] = True
        _log(start_event)
        started = True
        starts_count = log_state.starts + 1
        retries_count = len(log_state.retries)

        step = "refusal-check"
        if _present(refusal_path):
            raise RefusalError("refusal_file_exists", refusal_path.name, "refusal file exists")

        step = "scratch"
        clean_scratch(scratch_dir, all_quote_keys(symbol))

        books_path, mids_path, summary_path, books_tmp, mids_tmp, summary_tmp = _closing_paths(books_dir, symbol)

        step = "summary-check"
        if _present(summary_path):

            def _mark_leaves_file() -> None:
                nonlocal leaves_file
                leaves_file = True

            summary_sha = _check_existing_summary(
                summary_path,
                books_path,
                mids_path,
                scored_sha256,
                quotes_py_sha,
                on_scored_ok=_mark_leaves_file,
            )
            _sync_dir(books_dir)
            _remove_daily_files(books_dir, symbol)
            _quiet_unlink(books_tmp)
            _quiet_unlink(mids_tmp)
            _quiet_unlink(summary_tmp)
            _log({"event": "stop", "kind": "done", "reason": "ok"})
            out.write(f"{summary_path.name} {summary_sha}\n")
            out.flush()
            return 0

        step = "take-over"
        for ev in log_state.events:
            if ev.get("event") == "finished_file" and ev.get("scored_sha256") != scored_sha256:
                leaves_file = False
                raise RefusalError(
                    "scored_sha256_mismatch",
                    log_path.name,
                    "finished_file names another scored.json",
                )
        for ev in log_state.events:
            if ev.get("event") == "finished_file" and ev.get("quotes_py_sha256") != quotes_py_sha:
                leaves_file = False
                raise RefusalError(
                    "quotes_py_sha256_mismatch",
                    log_path.name,
                    "finished_file names another quotes.py",
                )
        leaves_file = True
        finished_list = _check_log_finished_prefix(log_state.events, log_path.name)
        finished_map = {ev["period"]: ev for ev in finished_list}
        days: list[DayBook] = []

        def _verify_day(period: str, entry: Any) -> None:
            day_obj = _load_and_verify_day_file(_day_file_path(books_dir, symbol, period), period, dict(entry))
            days.append(day_obj)

        items = [
            (d_str, (_day_file_path(books_dir, symbol, d_str), _day_tmp_path(books_dir, symbol, d_str)))
            for d_str in QUOTES_DATES
        ]
        take_over(items, finished_map, _verify_day)

        format_days = sum(1 for d in days if d.reason == "format")
        if format_days >= MAX_FORMAT_DAYS:
            raise RefusalError("format_limit", f"quotes-{symbol}", "format day limit reached")

        _post_t, _fill_t, _fill_side, _fill_window_s, needed_x = extract_needed_times(orders_table)
        carry_in: CarryState | None = _carry_from_day(days[-1]) if days else None

        for d_idx in range(len(days), QUOTES_NUM_DAYS):
            d_str = QUOTES_DATES[d_idx]
            step = f"day {d_str}"
            z_key = quote_key(symbol, d_str)
            z_name = z_key.rsplit("/", 1)[-1]
            c_name = f"{z_name}.CHECKSUM"
            z_path = scratch_dir / z_name
            c_path = scratch_dir / c_name
            allowed_set = frozenset((z_key, f"{z_key}.CHECKSUM"))
            day_book: DayBook | None = None
            try:
                current_file = z_name
                _need_space(z_name)
                try:
                    download_with_retries(
                        z_key,
                        z_path,
                        allowed=allowed_set,
                        opener=opener,
                        sleep=sleep,
                        on_retry=_on_retry,
                        object_base=OBJECT_BASE,
                    )
                except NotFoundError:
                    day_book = DayBook(date_str=d_str, reason="missing", zip_sha256=None, rows=None)

                if day_book is None:
                    zip_sha256 = _sha256_file(z_path)
                    current_file = c_name
                    _need_space(c_name)
                    try:
                        download_with_retries(
                            f"{z_key}.CHECKSUM",
                            c_path,
                            allowed=allowed_set,
                            opener=opener,
                            sleep=sleep,
                            on_retry=_on_retry,
                            object_base=OBJECT_BASE,
                        )
                    except NotFoundError:
                        day_book = DayBook(date_str=d_str, reason="missing", zip_sha256=zip_sha256, rows=None)

                    if day_book is None:
                        csum_bytes = c_path.read_bytes()
                        try:
                            expected_digest = parse_checksum(csum_bytes, z_name)
                        except IntegrityAbort:
                            day_book = DayBook(date_str=d_str, reason="format", zip_sha256=zip_sha256, rows=None)
                        else:
                            if zip_sha256 != expected_digest:
                                day_book = DayBook(
                                    date_str=d_str,
                                    reason="checksum",
                                    zip_sha256=zip_sha256,
                                    rows=None,
                                )
                            else:
                                current_file = z_name
                                day_book = parse_book_zip(
                                    z_path,
                                    symbol=symbol,
                                    date_str=d_str,
                                    zip_sha256=zip_sha256,
                                    carry_in=carry_in,
                                    needed_x=needed_x,
                                    block_bytes=block_bytes,
                                    sort_limit_rows=sort_limit_rows,
                                )
            finally:
                _quiet_unlink(z_path)
                _quiet_unlink(c_path)
                _quiet_unlink(z_path.with_name(f"{z_name}.part"))
                _quiet_unlink(c_path.with_name(f"{c_name}.part"))

            assert day_book is not None
            day_payload = _day_book_to_dict(day_book)
            day_raw = _json_bytes(day_payload)
            day_sha = _sha256_bytes(day_raw)
            d_path = _day_file_path(books_dir, symbol, d_str)
            d_tmp = _day_tmp_path(books_dir, symbol, d_str)
            current_file = d_path.name
            _write_via_tmp(d_path, d_tmp, day_raw, readonly=True)
            _sync_dir(books_dir)

            _log(
                {
                    "event": "finished_file",
                    "period": d_str,
                    "reason": day_book.reason,
                    "zip_sha256": day_book.zip_sha256,
                    "rows": day_book.rows,
                    "clock_raised_rows": day_book.clock_raised_rows,
                    "clock_raised_max_ms": day_book.clock_raised_max_ms,
                    "exponent_rows": day_book.exponent_rows,
                    "day_sha256": day_sha,
                    "scored_sha256": scored_sha256,
                    "quotes_py_sha256": quotes_py_sha,
                }
            )
            days.append(day_book)
            carry_in = _carry_from_day(day_book)
            rows_text = "none" if day_book.rows is None else str(day_book.rows)
            reason_text = "ok" if day_book.reason is None else day_book.reason
            out.write(f"{d_str} rows={rows_text} reason={reason_text}\n")
            out.flush()

            if day_book.reason == "format":
                format_days += 1
                if format_days >= MAX_FORMAT_DAYS:
                    raise RefusalError("format_limit", z_name, "third format day")

        step = "closing"
        for p in (books_path, mids_path, books_tmp, mids_tmp, summary_tmp):
            _quiet_unlink(p)

        books_table, mids_table = assemble_tables(days, orders_table, symbol=symbol)
        books_bytes = _table_to_zstd_bytes(books_table)
        mids_bytes = _table_to_zstd_bytes(mids_table)
        books_sha = _sha256_bytes(books_bytes)
        mids_sha = _sha256_bytes(mids_bytes)

        current_file = books_path.name
        _write_via_tmp(books_path, books_tmp, books_bytes, readonly=True)
        current_file = mids_path.name
        _write_via_tmp(mids_path, mids_tmp, mids_bytes, readonly=True)

        summary_payload = {
            "symbol": symbol,
            "dates": [
                {
                    "date": d.date_str,
                    "zip_sha256": d.zip_sha256,
                    "rows": d.rows,
                    "reason": d.reason,
                    "clock_raised_rows": d.clock_raised_rows,
                    "clock_raised_max_ms": d.clock_raised_max_ms,
                    "exponent_rows": d.exponent_rows,
                }
                for d in days
            ],
            "starts": starts_count,
            "retries": retries_count,
            "books_sha256": books_sha,
            "mids_sha256": mids_sha,
            "scored_sha256": scored_sha256,
            "quotes_py_sha256": quotes_py_sha,
        }
        summary_raw = _json_bytes(summary_payload)
        summary_sha = _sha256_bytes(summary_raw)
        current_file = summary_path.name
        _write_via_tmp(summary_path, summary_tmp, summary_raw, readonly=True)
        _sync_dir(books_dir)

        _remove_daily_files(books_dir, symbol)
        _log({"event": "stop", "kind": "done", "reason": "ok"})
        out.write(f"{summary_path.name} {summary_sha}\n")
        out.flush()
        return 0
    except SpaceError as exc:
        _stop("no_space", exc.file_name)
        _say(err, f"STOPPED quotes {step} no_space: {exc.file_name}")
        return 4
    except RetriesExhausted:
        _stop("cut", current_file)
        _say(err, f"CUT quotes {step} retries_exhausted: {current_file}")
        return 5
    except RefusalError as exc:
        note = ""
        if leaves_file:
            with suppress(Exception):
                write_refusal(refusal_path, symbol=symbol, file_name=exc.file_name, rule=exc.rule, when=clock())
            if not _present(refusal_path):
                note = " (refusal file not written)"
        _stop("refusal", exc.rule)
        _say(err, f"REFUSED quotes {step} {_cause(exc)}{note}")
        return 2
    except Exception as exc:
        if _has_space_errno(exc):
            _stop("no_space", current_file)
            _say(err, f"STOPPED quotes {step} no_space: {current_file or type(exc).__name__}")
            return 4
        _stop("error", type(exc).__name__)
        _say(err, f"STOPPED quotes {step} {type(exc).__name__}")
        return 1
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `quotes`."""
    parser = _Parser(prog="quotes")
    subparsers = parser.add_subparsers(dest="command", required=True)

    q_cmd = subparsers.add_parser("quotes")
    q_cmd.add_argument("--scored-dir", required=True, type=Path, dest="scored_dir")
    q_cmd.add_argument("--scored-sha256", required=True, dest="scored_sha256")
    q_cmd.add_argument("--books", required=True, type=Path, dest="books_dir")
    q_cmd.add_argument("--scratch", required=True, type=Path, dest="scratch_dir")
    q_cmd.add_argument("--min-free-bytes", required=True, type=_non_negative_int, dest="min_free_bytes")
    q_cmd.add_argument("--symbol", required=True, dest="symbol")

    args = parser.parse_args(argv)
    if args.command == "quotes":
        try:
            code = run_quotes(
                scored_dir=args.scored_dir,
                scored_sha256=args.scored_sha256,
                books_dir=args.books_dir,
                scratch_dir=args.scratch_dir,
                min_free_bytes=args.min_free_bytes,
                symbol=args.symbol,
            )
        except KeyboardInterrupt as exc:
            _say(sys.stderr, f"STOPPED quotes interrupted {type(exc).__name__}")
            return 1
        if code != 0:
            _silence_stdout()
        return code
    return 64


if __name__ == "__main__":
    raise SystemExit(main())
