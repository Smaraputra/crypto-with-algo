"""Guarded readers for horizon-zf1 (lock draft 4, rule 2 and the data rules of section 3). Every read goes through here.

LAYOUT (as the pull stores it)
- Archive day files: <archive root>/date=YYYY-MM-DD/trades.parquet, one file per UTC day, first day 2025-01-17.
  `archive_day_path` is the one function that knows this layout.
- Fold day files: <fold root>/v1/date=YYYY-MM-DD.parquet with the manifest written by `lighter/fold_trades.py` (one JSON
  line per day, the last line of a date wins, `output_sha256` is the hash of the day file).
- `markets.json`: the static market list of `lighter/fold_trades.py` (version 3, entries under `order_books`).

GUARDS
- `HARD_LAST` is 2026-06-30 and `FIRST_DAY` is 2025-01-17. A date outside them is refused, with no override, in every
  function that turns a date into a path. The root folders are never listed: a file is opened only through a path built
  from a date that passed the guard, so a folder of a later date is never opened or listed for content.
- The return-free reader refuses a column list that holds `price`, `size` or `usdc_amount`, reads one row group at a
  time with column projection, and stops a day file that holds a row whose block time `timestamp` (milliseconds) is at
  or after 2026-07-01 00:00:00 UTC. The error names the file and the count and prints no value of any row.
- The fold reader checks each day file against the `output_sha256` of its manifest line before reading it, and reads
  only the six columns of `FOLD_COLUMNS` (no account id, no fee, no size).
- No function here prints, logs or writes an account id.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

HARD_LAST = dt.date(2026, 6, 30)
FIRST_DAY = dt.date(2025, 1, 17)
NOTHING_FROM_MS = int(dt.datetime(2026, 7, 1, tzinfo=dt.UTC).timestamp() * 1000)
PRICE_COLUMNS = ("price", "size", "usdc_amount")

DEFAULT_MAKER_FEE = "maker_fee"
DEFAULT_TAKER_FEE = "taker_fee"
DEFAULT_CLOCK = "transaction_time"
BLOCK_TIME = "timestamp"
TRADE_TYPE = "trade"
PERP = "perp"
FOLD_COLUMNS = ("market_id", "minute", "last_buy_px", "last_sell_px", "last_buy_ts", "last_sell_ts")
FOLD_VERSION_DIR = "v1"


class DataError(RuntimeError):
    """Raised when an input is missing, malformed or refused by a guard."""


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
    return Path(archive_root) / f"date={day.isoformat()}" / "trades.parquet"


def archive_day_name(day: dt.date) -> str:
    check_date(day)
    return f"date={day.isoformat()}/trades.parquet"


def fold_day_path(fold_root: Path | str, day: dt.date) -> Path:
    check_date(day)
    return Path(fold_root) / FOLD_VERSION_DIR / f"date={day.isoformat()}.parquet"


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
    p = Path(path)
    if not p.is_file():
        raise DataError(f"markets file missing: {p.name}")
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
    """Open the footer of one day file. Returns the file and its label (`date=YYYY-MM-DD/trades.parquet`)."""
    path = archive_day_path(archive_root, day)
    label = archive_day_name(day)
    if not path.is_file():
        raise DataError(f"archive day file missing: {label}")
    return pq.ParquetFile(path), label


def day_file_exists(archive_root: Path | str, day: dt.date) -> bool:
    return archive_day_path(archive_root, day).is_file()


def require_columns(names: Sequence[str], wanted: Sequence[str], label: str) -> None:
    missing = [c for c in wanted if c not in names]
    if missing:
        raise DataError(f"{label}: column(s) {missing} absent, the file's columns are {list(names)}")


def _late_row_error(pf: pq.ParquetFile, label: str) -> DataError:
    """Count the rows at or after the cut-off over the whole file (block time only), for the error text."""
    late = 0
    nulls = 0
    for i in range(pf.num_row_groups):
        ts = pf.read_row_group(i, columns=[BLOCK_TIME]).column(BLOCK_TIME)
        nulls += ts.null_count
        late += int(pc.sum(pc.cast(pc.greater_equal(ts, NOTHING_FROM_MS), pa.int64())).as_py() or 0)
    if late:
        return DataError(f"{label}: {late} row(s) with a block time at or after 2026-07-01 00:00 UTC, the read stops")
    return DataError(f"{label}: {nulls} row(s) with a null block time, the read stops")


def read_day(archive_root: Path | str, day: dt.date, columns: Sequence[str]) -> Iterator[pa.Table]:
    """Yield the day file one row group at a time with the named columns plus `timestamp`.

    Refuses price columns, a missing column (the error lists the file's real columns), a null block time and a row
    at or after NOTHING_FROM_MS. Memory is one row group.
    """
    cols = _return_free_columns(columns)
    pf, label = open_day_file(archive_root, day)
    require_columns(pf.schema_arrow.names, [BLOCK_TIME, *cols], label)
    wanted = list(dict.fromkeys([*cols, BLOCK_TIME]))
    for i in range(pf.num_row_groups):
        table = pf.read_row_group(i, columns=wanted)
        ts = table.column(BLOCK_TIME)
        if not pa.types.is_integer(ts.type):
            raise DataError(f"{label}: the block time column is {ts.type}, not an integer")
        if ts.null_count or (table.num_rows and (pc.max(ts).as_py() or 0) >= NOTHING_FROM_MS):
            raise _late_row_error(pf, label)
        yield table


# ---------------------------------------------------------------- column helpers (no account id leaves a function)


def int_column(table: pa.Table, name: str, label: str = "") -> tuple[np.ndarray, np.ndarray]:
    """An integer column as (int64 values with nulls as 0, boolean null mask)."""
    col = table.column(name)
    if not pa.types.is_integer(col.type):
        raise DataError(f"{label or 'table'}: column {name} is {col.type}, an integer is needed")
    arr = col.combine_chunks()
    null = np.asarray(arr.is_null().to_numpy(zero_copy_only=False), dtype=bool)
    vals = np.asarray(pc.fill_null(arr, 0).to_numpy(zero_copy_only=False), dtype=np.int64)
    return vals, null


def bool_column(table: pa.Table, name: str, label: str = "") -> tuple[np.ndarray, np.ndarray]:
    """A boolean column as (values with nulls as False, null mask)."""
    col = table.column(name)
    if not pa.types.is_boolean(col.type):
        raise DataError(f"{label or 'table'}: column {name} is {col.type}, a boolean is needed")
    arr = col.combine_chunks()
    null = np.asarray(arr.is_null().to_numpy(zero_copy_only=False), dtype=bool)
    vals = np.asarray(pc.fill_null(arr, False).to_numpy(zero_copy_only=False), dtype=bool)
    return vals, null


# ---------------------------------------------------------------- prints


@dataclass
class PrintCounts:
    """What the print filter saw and dropped, by reason. Counts only."""

    rows_read: int = 0
    rows_by_market_type: Counter = field(default_factory=Counter)
    rows_dropped_market: int = 0
    rows_not_trade: int = 0
    rows_equal_accounts: int = 0
    rows_kept: int = 0
    rows_kept_with_null_account: int = 0

    def add(self, other: PrintCounts) -> None:
        self.rows_read += other.rows_read
        self.rows_by_market_type.update(other.rows_by_market_type)
        self.rows_dropped_market += other.rows_dropped_market
        self.rows_not_trade += other.rows_not_trade
        self.rows_equal_accounts += other.rows_equal_accounts
        self.rows_kept += other.rows_kept
        self.rows_kept_with_null_account += other.rows_kept_with_null_account

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows_read": self.rows_read,
            "rows_by_market_type": dict(sorted(self.rows_by_market_type.items())),
            "rows_dropped_market": self.rows_dropped_market,
            "rows_not_trade": self.rows_not_trade,
            "rows_equal_accounts": self.rows_equal_accounts,
            "rows_kept": self.rows_kept,
            "rows_kept_with_null_account": self.rows_kept_with_null_account,
        }


PRINT_FILTER_COLUMNS = ("market_id", "trade_type", "ask_account_id", "bid_account_id")


def filter_prints(
    table: pa.Table,
    types: Mapping[int, str],
    *,
    perp_only: bool = True,
    drop_equal_accounts: bool = True,
) -> tuple[np.ndarray, PrintCounts]:
    """The print filter of rule 2 items 4 and 5. Returns the keep mask and what it dropped, by reason.

    Reasons apply in this order, each row counted once: a market that is not a perp (a listed spot or other type, or an
    id the file does not list, only when `perp_only`), a `trade_type` other than `trade`, two equal account ids (only
    when `drop_equal_accounts`). `rows_by_market_type` counts every row read by its market's type, `unlisted` for an id
    the file does not list and `null_market_id` for a null one. A null account id is not equal to anything: such a row
    is kept and counted in `rows_kept_with_null_account`.
    """
    n = table.num_rows
    counts = PrintCounts(rows_read=n)
    if n == 0:
        return np.zeros(0, dtype=bool), counts
    mid, mid_null = int_column(table, "market_id", "print filter")
    labels = np.empty(n, dtype=object)
    uniq, inverse, cnt = np.unique(mid, return_inverse=True, return_counts=True)
    uniq_labels = np.array([types.get(int(u), "unlisted") for u in uniq], dtype=object)
    labels[:] = uniq_labels[inverse]
    labels[mid_null] = "null_market_id"
    for label in set(labels.tolist()):
        counts.rows_by_market_type[label] = int((labels == label).sum())
    if perp_only:
        market_ok = labels == PERP
    else:
        market_ok = np.ones(n, dtype=bool)
    counts.rows_dropped_market = int((~market_ok).sum())
    is_trade = np.asarray(
        pc.fill_null(pc.equal(table.column("trade_type").combine_chunks(), TRADE_TYPE), False).to_numpy(
            zero_copy_only=False
        ),
        dtype=bool,
    )
    after_market = market_ok
    counts.rows_not_trade = int((after_market & ~is_trade).sum())
    after_trade = after_market & is_trade
    ask = table.column("ask_account_id").combine_chunks()
    bid = table.column("bid_account_id").combine_chunks()
    equal = np.asarray(pc.fill_null(pc.equal(ask, bid), False).to_numpy(zero_copy_only=False), dtype=bool)
    any_null = np.asarray(
        pc.or_(pc.is_null(ask), pc.is_null(bid)).to_numpy(zero_copy_only=False),
        dtype=bool,
    )
    if drop_equal_accounts:
        counts.rows_equal_accounts = int((after_trade & equal).sum())
        keep = after_trade & ~equal
    else:
        keep = after_trade
    counts.rows_kept = int(keep.sum())
    counts.rows_kept_with_null_account = int((keep & any_null).sum())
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
    p = Path(path)
    if not p.is_file():
        raise DataError(f"fold manifest missing: {p.name}")
    raw = p.read_bytes()
    entries: dict[dt.date, dict[str, Any]] = {}
    for number, line in enumerate(raw.decode("utf-8").splitlines(), start=1):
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
    path = fold_day_path(fold_root, day)
    name = f"date={day.isoformat()}.parquet"
    entry = manifest.entries.get(day)
    if entry is None:
        raise DataError(f"fold day {day.isoformat()} has no manifest line")
    if not path.is_file():
        raise DataError(f"fold day file missing: {name}")
    if sha256_file(path) != entry.get("output_sha256"):
        raise DataError(f"fold day file {name} differs from its manifest line")
    pf = pq.ParquetFile(path)
    require_columns(pf.schema_arrow.names, FOLD_COLUMNS, name)
    table = pf.read(columns=list(FOLD_COLUMNS))
    for col in ("minute", "last_buy_ts", "last_sell_ts"):
        top = pc.max(table.column(col)).as_py() if table.num_rows else None
        if top is not None and top >= NOTHING_FROM_MS:
            raise DataError(f"fold day file {name} holds a time at or after 2026-07-01 00:00 UTC in {col}")
    return table
