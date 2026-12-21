"""Guarded readers for horizon-zf1 (rule 2 and the data rules of section 3, written for lock draft 4 in stage A, the
print filter and the value-key functions as lock draft 12 reads them in Part A0). Every read goes through here.

LAYOUT (as the pull stores it)
- Archive day files: <archive root>/date=YYYY-MM-DD.trades.parquet (flat, no day folder), one file per UTC day.
  First day 2025-01-17.
  `archive_day_path` is the one function that knows this layout.
- Fold day files: <fold root>/v1/date=YYYY-MM-DD.parquet with the manifest written by `lighter/fold_trades.py` (one JSON
  line per day, the last line of a date wins, `output_sha256` is the hash of the day file).
- `markets.json`: the static market list of `lighter/fold_trades.py` (version 3, entries under `order_books`).

GUARDS
- `HARD_LAST` is 2026-06-30 and `FIRST_DAY` is 2025-01-17. A date outside them is refused, with no override, in every
  function that turns a date into a path. The root folders are never listed: a file is opened only through a path built
  from a date that passed the guard, so a file of a later date is never opened, and no folder is listed.
- The return-free reader refuses a column list that holds `price`, `size` or `usdc_amount`, reads one row group at a
  time with column projection, and checks the block time `timestamp` (milliseconds) of the WHOLE day file before it
  yields one row: a first pass reads the `timestamp` column only (no price, size, amount, account or fee column), row
  group by row group, and stops the file when a block time is null, at or after 2026-07-01 00:00:00 UTC, before
  FLOOR_MS (the first archive day, so seconds in place of milliseconds fail), or outside the file's own UTC day (a
  day file is one UTC day, so the month of a row and the month of its file name always agree). The error names the
  file and the counts and prints no value of any row.
- Every path is resolved (symlinks followed, the target must exist) BEFORE it is checked. A day file is a regular file
  whose resolved path is exactly `<resolved root>/date=<its day>.trades.parquet` (fold: `<root>/v1/date=<day>.parquet`),
  so a link to another day or to a file outside the root is refused before it is opened or hashed. The metadata files
  (markets, fold manifest, listing, and `sha256_file`) accept only files that are NOT day files.
- The fold reader checks each day file against the `output_sha256` of its manifest line before reading it, and reads
  only the six columns of `FOLD_COLUMNS` (no account id, no fee, no size).
- Fee and clock column names are allow-listed (`check_fee_column`, `check_clock_column`): an account id can never be
  read as a fee value.
- No function here prints, logs or writes an account id. An Arrow, value or overflow error raised while reading is
  re-raised as a `ReaderError` that holds the exception class name, the file label and the column name, never the
  exception's own text (Arrow messages can carry a value).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Context, Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

HARD_LAST = dt.date(2026, 6, 30)
FIRST_DAY = dt.date(2025, 1, 17)
NOTHING_FROM_MS = int(dt.datetime(2026, 7, 1, tzinfo=dt.UTC).timestamp() * 1000)
FLOOR_MS = int(dt.datetime(2025, 1, 17, tzinfo=dt.UTC).timestamp() * 1000)
DAY_MS = 86_400_000
INT64_MAX = 2**63 - 1
PRICE_COLUMNS = ("price", "size", "usdc_amount")

DEFAULT_MAKER_FEE = "maker_fee"
DEFAULT_TAKER_FEE = "taker_fee"
DEFAULT_CLOCK = "transaction_time"
# The only fee columns the lock text names (rule 3 item 5, check C1: the WebSocket names `maker_fee` and `taker_fee`),
# one per role, and the only clock columns (rule 3 item 1 and check C4: `transaction_time`, or the block time
# `timestamp` where C4 finds no usable execution time).
FEE_COLUMN_ALLOWED = {"maker": DEFAULT_MAKER_FEE, "taker": DEFAULT_TAKER_FEE}
CLOCK_COLUMN_ALLOWED = (DEFAULT_CLOCK, "timestamp")
FORBIDDEN_NAME_PARTS = ("account", "id", "order", "time", "ts")
BLOCK_TIME = "timestamp"
TRADE_TYPE = "trade"
PERP = "perp"
FOLD_COLUMNS = ("market_id", "minute", "last_buy_px", "last_sell_px", "last_buy_ts", "last_sell_ts")
FOLD_VERSION_DIR = "v1"


class DataError(RuntimeError):
    """Raised when an input is missing, malformed or refused by a guard."""


class ReaderError(DataError):
    """A read failed inside pyarrow or numpy. Its text holds the exception class name, a file label and a column name,
    never the exception's own message (Arrow messages can carry a value, an account id included)."""


class DayListError(DataError, ValueError):
    """The list of days given to a command is not a run of consecutive, distinct, whole weeks. No date in the text."""


@contextmanager
def arrow_guard(label: str, what: str) -> Iterator[None]:
    """Turn an Arrow, value or overflow error into a ReaderError that carries only the class name.

    The new error is raised outside the `except` block with `from None`, so no traceback chain (and no pytest failure
    report) prints the original message.
    """
    failure: str | None = None
    try:
        yield
    except DataError:
        raise
    except (pa.ArrowException, ValueError, OverflowError) as exc:
        failure = type(exc).__name__
    if failure is not None:
        raise ReaderError(f"{label}: {failure} while {what}") from None


def check_fee_column(name: str, role: str) -> str:
    """The one shared check of a fee column name (C2, C3 and C7). The text of a refusal holds no column value."""
    if not isinstance(name, str) or role not in FEE_COLUMN_ALLOWED:
        raise DataError("a fee column name is refused: not a known fee column")
    lowered = name.lower()
    if any(part in lowered for part in FORBIDDEN_NAME_PARTS) or name != FEE_COLUMN_ALLOWED[role]:
        # one text for both reasons, and never the name itself
        raise DataError(f"the {role} fee column name is refused, only {FEE_COLUMN_ALLOWED[role]} is accepted")
    return name


def check_clock_column(name: str) -> str:
    if not isinstance(name, str) or name not in CLOCK_COLUMN_ALLOWED:
        raise DataError(f"the clock column name is refused: only {', '.join(CLOCK_COLUMN_ALLOWED)} are accepted")
    return name


# ---------------------------------------------------------------- fee value keys (one definition for the whole package)


def value_key(value: Any) -> str | None:
    """A plain string key for a fee or id value. None stays None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, Decimal):
        # exact: the default context rounds to 28 digits, a decimal128 holds 38
        return format(value.normalize(Context(prec=max(len(value.as_tuple().digits), 1) + 2)), "f")
    return str(value)


def key_is_positive(key: str) -> bool:
    try:
        return float(key) > 0
    except ValueError:
        return False


def key_is_zero(key: str) -> bool:
    """True for every key that reads as the number zero: `0`, a string column's `0.0000` and a decimal `-0`."""
    try:
        return float(key) == 0
    except ValueError:
        return False


# ---------------------------------------------------------------- dates and paths


def check_date(day: dt.date) -> dt.date:
    """Refuse a date outside FIRST_DAY to HARD_LAST. There is no override."""
    if not isinstance(day, dt.date):
        raise DataError(f"not a date: {day!r}")
    if day > HARD_LAST:
        raise DataError(f"date {day.isoformat()} is after the hard last day {HARD_LAST.isoformat()}, refused")
    if day < FIRST_DAY:
        raise DataError(f"date {day.isoformat()} is before the first archive day {FIRST_DAY.isoformat()}, refused")
    return day


def parse_day(text: str) -> dt.date:
    try:
        return check_date(dt.date.fromisoformat(text))
    except ValueError as exc:
        raise DataError(f"not an ISO date: {text!r}") from exc


def day_range(first: dt.date, last: dt.date) -> list[dt.date]:
    """Every date from first to last inclusive, both guarded."""
    check_date(first)
    check_date(last)
    if last < first:
        raise DataError(f"empty day range: {first.isoformat()} to {last.isoformat()}")
    return [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]


def parse_days(text: str | None) -> list[dt.date]:
    """`FIRST:LAST` (inclusive, ISO dates), default the whole span FIRST_DAY to HARD_LAST."""
    if text is None:
        return day_range(FIRST_DAY, HARD_LAST)
    parts = text.split(":")
    if len(parts) != 2:
        raise DataError(f"--days must read FIRST:LAST with ISO dates, got {text!r}")
    return day_range(parse_day(parts[0]), parse_day(parts[1]))


def archive_day_path(archive_root: Path | str, day: dt.date) -> Path:
    """The archive file of one day. The only place that knows the layout."""
    check_date(day)
    return Path(archive_root) / f"date={day.isoformat()}.trades.parquet"


def archive_day_name(day: dt.date) -> str:
    check_date(day)
    return f"date={day.isoformat()}.trades.parquet"


def fold_day_path(fold_root: Path | str, day: dt.date) -> Path:
    check_date(day)
    return Path(fold_root) / FOLD_VERSION_DIR / f"date={day.isoformat()}.parquet"


def _resolve_root(root: Path | str, what: str) -> Path:
    try:
        resolved = Path(root).resolve(strict=True)
    except (OSError, RuntimeError):
        raise DataError(f"{what} root cannot be resolved") from None
    if not resolved.is_dir():
        raise DataError(f"{what} root is not a folder")
    return resolved


def _resolve_exact(built: Path, expected: Path, label: str) -> Path | None:
    """Resolve a day path FIRST (links followed, target must exist), then require the resolved path to be exactly the
    expected one. None when nothing exists at the built path. A link to another day or to a file outside the root is
    refused here, before any open or hash."""
    if not os.path.lexists(built):
        return None
    try:
        resolved = built.resolve(strict=True)
    except (OSError, RuntimeError):
        raise DataError(f"day file {label} cannot be resolved, refused") from None
    if resolved != expected or not resolved.is_file():
        raise DataError(f"day file {label} is not a regular file at its own day name inside the root, refused")
    return resolved


def resolve_day_file(archive_root: Path | str, day: dt.date) -> Path | None:
    """The resolved path of the archive file of one day, None when the file is absent, DataError when the path is a link
    (or anything) that does not resolve to `<resolved root>/date=<day>.trades.parquet`."""
    built = archive_day_path(archive_root, day)
    label = archive_day_name(day)
    if not os.path.lexists(built):
        return None
    root = _resolve_root(archive_root, "archive")
    return _resolve_exact(built, root / f"date={day.isoformat()}.trades.parquet", label)


def resolve_fold_file(fold_root: Path | str, day: dt.date) -> Path | None:
    built = fold_day_path(fold_root, day)
    label = f"date={day.isoformat()}.parquet"
    if not os.path.lexists(built):
        return None
    root = _resolve_root(fold_root, "fold")
    return _resolve_exact(built, root / FOLD_VERSION_DIR / label, label)


_DAY_DIR_NAME = re.compile(r"^date=\d{4}-\d{2}-\d{2}$")
_DAY_FILE_NAME = re.compile(r"^date=\d{4}-\d{2}-\d{2}(\..*)?$")


def resolve_metadata_file(path: Path | str, what: str) -> Path:
    """Resolve a markets, manifest or listing path and refuse a day file (or a Parquet file at all, or a file inside a
    `date=...` folder, or a name that is a day name followed by a dot and anything (the pull's sibling files)). The
    check runs on the RESOLVED path, so a link named like a metadata file is caught."""
    p = Path(path)
    try:
        resolved = p.resolve(strict=True)
    except FileNotFoundError:
        raise DataError(f"{what} missing: {p.name}") from None
    except (OSError, RuntimeError):
        raise DataError(f"{what} cannot be resolved: {p.name}") from None
    if not resolved.is_file():
        raise DataError(f"{what} missing: {p.name}")
    if (
        resolved.suffix == ".parquet"
        or _DAY_FILE_NAME.match(resolved.name)
        or any(_DAY_DIR_NAME.match(part) for part in resolved.parts)
    ):
        raise DataError(f"{what} {p.name} is a day file or lies inside a day-file folder, refused")
    return resolved


def _hash_stream(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path: Path | str) -> str:
    """The sha256 of a metadata file. It refuses a day file: day files are hashed only through `sha256_day_file`."""
    return _hash_stream(resolve_metadata_file(path, "file to hash"))


def sha256_day_file(resolved_path: Path) -> str:
    """The sha256 of a day file that `resolve_day_file` or `resolve_fold_file` returned."""
    return _hash_stream(resolved_path)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json_atomic(path: Path | str, payload: Any) -> str:
    """Write a JSON file with sorted keys atomically (temporary file, fsync, rename). Returns its sha256."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(payload, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return sha256_bytes(data)


# ---------------------------------------------------------------- markets


def read_markets(path: Path | str) -> tuple[dict[str, Any], str]:
    """Read markets.json as a file. Returns its content and the sha256 of its bytes."""
    p = resolve_metadata_file(path, "markets file")
    raw = p.read_bytes()
    try:
        content = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataError(f"markets file is not valid JSON: {p.name}") from exc
    if not isinstance(content, dict) or not isinstance(content.get("order_books"), list):
        raise DataError(f"markets file {p.name} has no order_books list")
    return content, sha256_bytes(raw)


def _entries(markets: Mapping[str, Any]) -> Iterator[tuple[int, Mapping[str, Any]]]:
    seen: set[int] = set()
    for entry in markets["order_books"]:
        if not isinstance(entry, dict) or "market_id" not in entry:
            raise DataError("markets file holds an entry without a market_id")
        try:
            market_id = int(entry["market_id"])
        except (TypeError, ValueError) as exc:
            raise DataError("markets file holds a non-integer market_id") from exc
        if market_id in seen:
            raise DataError(f"markets file lists market id {market_id} twice")
        seen.add(market_id)
        yield market_id, entry


def market_types(markets: Mapping[str, Any]) -> dict[int, str]:
    """market id to market_type, for every listed entry. An entry without a string type reads as `unknown`."""
    out: dict[int, str] = {}
    for market_id, entry in _entries(markets):
        kind = entry.get("market_type")
        out[market_id] = kind if isinstance(kind, str) else "unknown"
    return out


def market_symbols(markets: Mapping[str, Any]) -> dict[int, str]:
    out: dict[int, str] = {}
    for market_id, entry in _entries(markets):
        symbol = entry.get("symbol")
        out[market_id] = symbol if isinstance(symbol, str) else ""
    return out


def perp_market_ids(markets: Mapping[str, Any]) -> frozenset[int]:
    """The ids whose market_type is exactly `perp` (rule 2 item 4)."""
    return frozenset(i for i, kind in market_types(markets).items() if kind == PERP)


# ---------------------------------------------------------------- the return-free reader


def _return_free_columns(columns: Sequence[str]) -> list[str]:
    cols = list(dict.fromkeys(columns))
    if not cols:
        raise DataError("an empty column list is refused: every read projects named columns")
    banned = [c for c in cols if c in PRICE_COLUMNS]
    if banned:
        raise DataError(f"the return-free reader refuses the column(s) {banned}")
    return cols


def open_day_file(archive_root: Path | str, day: dt.date) -> tuple[pq.ParquetFile, str]:
    """Open the footer of one day file. Returns the file and its label (`date=YYYY-MM-DD.trades.parquet`)."""
    label = archive_day_name(day)
    path = resolve_day_file(archive_root, day)
    if path is None:
        raise DataError(f"archive day file missing: {label}")
    with arrow_guard(label, "opening the footer"):
        pf = pq.ParquetFile(path)
    return pf, label


def day_file_exists(archive_root: Path | str, day: dt.date) -> bool:
    return resolve_day_file(archive_root, day) is not None


def require_columns(names: Sequence[str], wanted: Sequence[str], label: str) -> None:
    missing = [c for c in wanted if c not in names]
    if missing:
        raise DataError(f"{label}: column(s) {missing} absent, the file's columns are {list(names)}")


def day_bounds_ms(day: dt.date) -> tuple[int, int]:
    """The first millisecond of the UTC day and the first millisecond after it."""
    start = int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)
    return start, start + DAY_MS


def _count(mask: Any) -> int:
    return int(pc.sum(pc.cast(pc.fill_null(mask, False), pa.int64())).as_py() or 0)


def block_time_findings(ts: Any, day: dt.date) -> Counter:
    """Count the rows of a block time column that a day file may not hold. The groups are exclusive and a value is never
    returned: `null`, `late` (at or after 2026-07-01), `below_floor` (before 2025-01-17, a unit mistake such as seconds)
    and `outside_day` (any other time that is not inside the file's own UTC day)."""
    start, end = day_bounds_ms(day)
    out: Counter = Counter()
    out["null"] = int(ts.null_count)
    late = pc.greater_equal(ts, NOTHING_FROM_MS)
    below = pc.less(ts, FLOOR_MS)
    outside = pc.or_kleene(pc.less(ts, start), pc.greater_equal(ts, end))
    out["late"] = _count(late)
    out["below_floor"] = _count(pc.and_kleene(below, pc.invert(pc.fill_null(late, False))))
    out["outside_day"] = _count(
        pc.and_kleene(
            outside, pc.and_kleene(pc.invert(pc.fill_null(late, False)), pc.invert(pc.fill_null(below, False)))
        )
    )
    return out


def _block_time_error(findings: Counter, label: str) -> DataError:
    parts: list[str] = []
    if findings["null"]:
        parts.append(f"{findings['null']} row(s) with a null block time")
    if findings["late"]:
        parts.append(f"{findings['late']} row(s) with a block time at or after 2026-07-01 00:00 UTC")
    if findings["below_floor"]:
        parts.append(
            f"{findings['below_floor']} row(s) with a block time before 2025-01-17 00:00 UTC (a unit mistake?)"
        )
    if findings["outside_day"]:
        parts.append(f"{findings['outside_day']} row(s) with a block time outside the file's own UTC day")
    return DataError(f"{label}: {'; '.join(parts)}, the read stops")


def read_day(archive_root: Path | str, day: dt.date, columns: Sequence[str]) -> Iterator[pa.Table]:
    """Yield the day file one row group at a time with the named columns plus `timestamp`.

    The WHOLE day is checked before the first row group is yielded, by a first pass that reads the `timestamp` column
    only (never a price, size, amount, account or fee column), one row group at a time. The second pass reads the
    named columns plus `timestamp`, so `timestamp` is read twice and nothing else is. Refuses price columns, a missing
    column (the error lists the file's real columns), a null block time, a row at or after NOTHING_FROM_MS, a row before
    FLOOR_MS and a row outside the file's UTC day. Memory is one row group.
    """
    cols = _return_free_columns(columns)
    pf, label = open_day_file(archive_root, day)
    require_columns(pf.schema_arrow.names, [BLOCK_TIME, *cols], label)
    wanted = list(dict.fromkeys([*cols, BLOCK_TIME]))
    totals: Counter = Counter()
    with arrow_guard(label, f"reading column {BLOCK_TIME}"):
        for i in range(pf.num_row_groups):
            ts = pf.read_row_group(i, columns=[BLOCK_TIME]).column(BLOCK_TIME)
            if not pa.types.is_integer(ts.type):
                raise DataError(f"{label}: the block time column is {ts.type}, not an integer")
            totals.update(block_time_findings(ts, day))
    if any(totals.values()):
        raise _block_time_error(totals, label)
    for i in range(pf.num_row_groups):
        with arrow_guard(label, f"reading column(s) {', '.join(wanted)}"):
            table = pf.read_row_group(i, columns=wanted)
            again = block_time_findings(table.column(BLOCK_TIME), day)
        if any(again.values()):
            raise _block_time_error(again, label)
        yield table


# ---------------------------------------------------------------- column helpers (no account id leaves a function)


def int_column(table: pa.Table, name: str, label: str = "") -> tuple[np.ndarray, np.ndarray]:
    """An integer column as (int64 values with nulls as 0, boolean null mask)."""
    col = table.column(name)
    if not pa.types.is_integer(col.type):
        raise DataError(f"{label or 'table'}: column {name} is {col.type}, an integer is needed")
    with arrow_guard(label or "table", f"reading column {name}"):
        if pa.types.is_unsigned_integer(col.type) and col.type.bit_width == 64 and len(col):
            top = pc.max(col).as_py()
            if top is not None and top > INT64_MAX:
                raise DataError(f"{label or 'table'}: column {name} holds a value above the signed 64-bit range")
        arr = col.combine_chunks()
        null = np.asarray(arr.is_null().to_numpy(zero_copy_only=False), dtype=bool)
        vals = np.asarray(pc.fill_null(arr, 0).to_numpy(zero_copy_only=False), dtype=np.int64)
    return vals, null


def bool_column(table: pa.Table, name: str, label: str = "") -> tuple[np.ndarray, np.ndarray]:
    """A boolean column as (values with nulls as False, null mask)."""
    col = table.column(name)
    if not pa.types.is_boolean(col.type):
        raise DataError(f"{label or 'table'}: column {name} is {col.type}, a boolean is needed")
    with arrow_guard(label or "table", f"reading column {name}"):
        arr = col.combine_chunks()
        null = np.asarray(arr.is_null().to_numpy(zero_copy_only=False), dtype=bool)
        vals = np.asarray(pc.fill_null(arr, False).to_numpy(zero_copy_only=False), dtype=bool)
    return vals, null


# ---------------------------------------------------------------- prints


def month_labels(ts: np.ndarray) -> np.ndarray:
    """`YYYY-MM` labels of epoch-millisecond times (the month of the block time, in UTC)."""
    return np.asarray(ts, dtype=np.int64).astype("datetime64[ms]").astype("datetime64[M]").astype(str)


@dataclass
class PrintCounts:
    """What the print filter saw and dropped, by reason. Counts only."""

    rows_read: int = 0
    rows_by_market_type: Counter = field(default_factory=Counter)
    rows_dropped_market: int = 0
    rows_not_trade: int = 0
    rows_equal_accounts: int = 0
    rows_dropped_null_account: Counter = field(default_factory=Counter)
    rows_dropped_zero_account: Counter = field(default_factory=Counter)
    rows_kept: int = 0

    def add(self, other: PrintCounts) -> None:
        self.rows_read += other.rows_read
        self.rows_by_market_type.update(other.rows_by_market_type)
        self.rows_dropped_market += other.rows_dropped_market
        self.rows_not_trade += other.rows_not_trade
        self.rows_equal_accounts += other.rows_equal_accounts
        self.rows_dropped_null_account.update(other.rows_dropped_null_account)
        self.rows_dropped_zero_account.update(other.rows_dropped_zero_account)
        self.rows_kept += other.rows_kept

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows_read": self.rows_read,
            "rows_by_market_type": dict(sorted(self.rows_by_market_type.items())),
            "rows_dropped_market": self.rows_dropped_market,
            "rows_not_trade": self.rows_not_trade,
            "rows_equal_accounts": self.rows_equal_accounts,
            "rows_dropped_null_account": dict(sorted(self.rows_dropped_null_account.items())),
            "rows_dropped_null_account_total": sum(self.rows_dropped_null_account.values()),
            "rows_dropped_zero_account": dict(sorted(self.rows_dropped_zero_account.items())),
            "rows_dropped_zero_account_total": sum(self.rows_dropped_zero_account.values()),
            "rows_kept": self.rows_kept,
        }


PRINT_FILTER_COLUMNS = ("market_id", "trade_type", "ask_account_id", "bid_account_id")


def filter_prints(
    table: pa.Table,
    types: Mapping[int, str],
    *,
    perp_only: bool = True,
    drop_equal_accounts: bool = True,
    label: str = "",
) -> tuple[np.ndarray, PrintCounts]:
    """The print filter of rule 2 items 4 and 5. Returns the keep mask and what it dropped, by reason.

    Reasons apply in this order, each row counted once: a market that is not a perp (a listed spot or other type, or an
    id the file does not list, only when `perp_only`), a `trade_type` other than `trade`, then, only when
    `drop_equal_accounts` (rule 2 item 5: "rows whose two account ids are equal or of which either account id is
    missing (null or 0) are dropped"), a row of which either account id is null (counted per month of the block time in
    `rows_dropped_null_account`), a row of which either account id is 0 and none is null (counted per month in
    `rows_dropped_zero_account`, a row whose two ids are 0 included, so it is never an equal-ids row) and a row whose
    two ids are equal and not 0. A row with one null id and one 0 id counts as null. `rows_by_market_type` counts every
    row read by its market's type, `unlisted` for an id the file does not list and `null_market_id` for a null one. With
    `drop_equal_accounts` False (check C7, which counts missing and equal ids itself) neither account rule applies.
    """
    n = table.num_rows
    counts = PrintCounts(rows_read=n)
    if n == 0:
        return np.zeros(0, dtype=bool), counts
    where = label or "print filter"
    mid, mid_null = int_column(table, "market_id", where)
    labels = np.empty(n, dtype=object)
    uniq, inverse = np.unique(mid, return_inverse=True)
    uniq_labels = np.array([types.get(int(u), "unlisted") for u in uniq], dtype=object)
    labels[:] = uniq_labels[inverse]
    labels[mid_null] = "null_market_id"
    for kind in set(labels.tolist()):
        counts.rows_by_market_type[kind] = int((labels == kind).sum())
    if perp_only:
        market_ok = labels == PERP
    else:
        market_ok = np.ones(n, dtype=bool)
    counts.rows_dropped_market = int((~market_ok).sum())
    for name in ("ask_account_id", "bid_account_id"):
        if not pa.types.is_integer(table.column(name).type):
            raise DataError(f"{where}: column {name} is {table.column(name).type}, an integer is needed")
    with arrow_guard(where, "applying the print filter to ask_account_id and bid_account_id"):
        is_trade = np.asarray(
            pc.fill_null(pc.equal(table.column("trade_type").combine_chunks(), TRADE_TYPE), False).to_numpy(
                zero_copy_only=False
            ),
            dtype=bool,
        )
        after_trade = market_ok & is_trade
        counts.rows_not_trade = int((market_ok & ~is_trade).sum())
        ask = table.column("ask_account_id").combine_chunks()
        bid = table.column("bid_account_id").combine_chunks()
        any_null = np.asarray(pc.or_(pc.is_null(ask), pc.is_null(bid)).to_numpy(zero_copy_only=False), dtype=bool)
        equal = np.asarray(pc.fill_null(pc.equal(ask, bid), False).to_numpy(zero_copy_only=False), dtype=bool)
        ask_zero = np.asarray(
            pc.fill_null(pc.equal(ask, pa.scalar(0, ask.type)), False).to_numpy(zero_copy_only=False), dtype=bool
        )
        bid_zero = np.asarray(
            pc.fill_null(pc.equal(bid, pa.scalar(0, bid.type)), False).to_numpy(zero_copy_only=False), dtype=bool
        )
    if drop_equal_accounts:
        any_zero = ask_zero | bid_zero
        null_drop = after_trade & any_null
        zero_drop = after_trade & ~any_null & any_zero
        if null_drop.any() or zero_drop.any():
            ts, _ = int_column(table, BLOCK_TIME, where)
            if null_drop.any():
                counts.rows_dropped_null_account.update(Counter(month_labels(ts[null_drop]).tolist()))
            if zero_drop.any():
                counts.rows_dropped_zero_account.update(Counter(month_labels(ts[zero_drop]).tolist()))
        counts.rows_equal_accounts = int((after_trade & ~any_null & ~any_zero & equal).sum())
        keep = after_trade & ~any_null & ~any_zero & ~equal
    else:
        keep = after_trade
    counts.rows_kept = int(keep.sum())
    return keep, counts


# ---------------------------------------------------------------- the fold


@dataclass(frozen=True)
class FoldManifest:
    sha256: str
    entries: dict[dt.date, dict[str, Any]]


def read_fold_manifest(path: Path | str) -> FoldManifest:
    """Read the fold manifest: its whole-file sha256 and the line of every day up to HARD_LAST.

    The last line of a date wins. Lines of later dates are parsed to find their date and dropped, never used.
    """
    p = resolve_metadata_file(path, "fold manifest")
    raw = p.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise DataError(f"fold manifest {p.name} is not UTF-8 text") from None
    entries: dict[dt.date, dict[str, Any]] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            day = dt.date.fromisoformat(record["date"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise DataError(f"fold manifest line {number} is not a record with a date") from exc
        if day > HARD_LAST:
            continue
        entries[day] = record
    return FoldManifest(sha256=sha256_bytes(raw), entries=entries)


def read_fold_day(fold_root: Path | str, manifest: FoldManifest, day: dt.date) -> pa.Table:
    """One fold day file with the six columns of FOLD_COLUMNS, after its hash matched its manifest line."""
    name = f"date={day.isoformat()}.parquet"
    entry = manifest.entries.get(day)
    if entry is None:
        check_date(day)
        raise DataError(f"fold day {day.isoformat()} has no manifest line")
    path = resolve_fold_file(fold_root, day)
    if path is None:
        raise DataError(f"fold day file missing: {name}")
    if sha256_day_file(path) != entry.get("output_sha256"):
        raise DataError(f"fold day file {name} differs from its manifest line")
    with arrow_guard(name, f"reading the columns {', '.join(FOLD_COLUMNS)}"):
        pf = pq.ParquetFile(path)
        require_columns(pf.schema_arrow.names, FOLD_COLUMNS, name)
        table = pf.read(columns=list(FOLD_COLUMNS))
        for col in ("minute", "last_buy_ts", "last_sell_ts"):
            top = pc.max(table.column(col)).as_py() if table.num_rows else None
            if top is not None and top >= NOTHING_FROM_MS:
                raise DataError(f"fold day file {name} holds a time at or after 2026-07-01 00:00 UTC in {col}")
    return table
