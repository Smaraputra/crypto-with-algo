"""Rehearsal tool, NO PART OF THE MEASUREMENT: made-up archive files and an offline wrapper around the commands.

It works on made-up data below one marked folder only and never on the folders of the real run. No module of the
measurement imports it, and nothing it makes is read by the real run.

WHAT IT DOES
- `make-trades`: writes synthetic Binance USDT-M monthly (and daily for unordered months) aggTrades zips and
  `.CHECKSUM` files below `BASE/archive/` according to a JSON plan.
- `make-quotes`: writes synthetic daily bookTicker zips and `.CHECKSUM` files below `BASE/archive/` for a date range
  within `quotes.QUOTES_DATES`.
- `run`: calls the real `fillrun.main`, `quotes.main`, or `quotecheck.main` in-process while replacing
  `fillrun._build_default_opener`, `fillrun.POST_SEED`, and `fillrun.BOOT_SEED`, restoring all three in `finally`,
  and writing a run report JSON to `BASE/runs/<NAME>.json`.

GUARDS
- `BASE` holds a regular file named `REHEARSAL`, and no part of its resolved path begins with `st1-run`, the folder
  below which the real run lives on the server and inside its containers.
- Every path is built here from `BASE`. A link in any of them, or anywhere below the folders that a command of the
  measurement writes to, is a refusal.
- The two registered seeds are replaced before a command runs and refused as seeds of the made-up data.
"""

import argparse
import calendar
import hashlib
import io
import json
import math
import os
import re
import resource
import signal
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any, NoReturn

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv

from horizon.st1 import aggtrades, fillrun, quotecheck, quotes

COINS: tuple[str, ...] = (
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
COIN_TO_IDX: dict[str, int] = {sym: idx for idx, sym in enumerate(COINS)}

BLOCK_ROWS = 1_000_000
BURST_SIZE = 4
MIN_MONTH_ROWS = 248
KIND_TRADES = 0
KIND_QUOTES = 1

REHEARSE_POST_SEED = 68950
REHEARSE_BOOT_SEED = 68951
REGISTERED_SEEDS: tuple[int, ...] = (20270401, 20270402)

DAY_MS = 86_400_000
_TWO_PI = 2.0 * math.pi
_MID_BASE = 30_000.0
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MS = timedelta(milliseconds=1)

MONTH_PERIODS: tuple[str, ...] = tuple(f"{y:04d}-{m:02d}" for y in (2023, 2024) for m in range(1, 13))
_MONTH_TO_IDX: dict[str, int] = {p: i for i, p in enumerate(MONTH_PERIODS)}

ZIP_FIXED_DATE_TIME = (2023, 1, 1, 0, 0, 0)
ZIP_COMPRESS_LEVEL = 6
_CSV_CHUNK_ROWS = 200_000
_HASH_CHUNK_BYTES = 1024 * 1024
SLOW_READ_CHUNK_BYTES = 65_536

_SUBDIRS: tuple[str, ...] = ("archive", "data", "scratch", "out", "books", "report", "runs")
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)
_CGROUP_DIR = Path("/sys/fs/cgroup")
_CGROUP_FILES: tuple[str, ...] = ("memory.peak", "memory.max", "memory.events")

_CSV_WRITE_OPTIONS = pacsv.WriteOptions(include_header=False, quoting_style="none")
_TRADE_HEADER = (",".join(aggtrades.CSV_COLUMNS) + "\n").encode("ascii")
_QUOTE_HEADER = (",".join(quotes.CSV_COLUMNS) + "\n").encode("ascii")
_QUOTES_DATE_TO_IDX: dict[str, int] = {d: i for i, d in enumerate(quotes.QUOTES_DATES)}


class _Refusal(Exception):
    """Refusal before or outside the real command's handlers (exit code 2)."""


REAL_RUN_FOLDER = "st1-run"


class _CliError(Exception):
    """Bad command line argument (exit code 2)."""


class _ForeignAddress(BaseException):
    """Raised when a command requests any URL outside `BASE/archive/`."""


class _ArchiveLinkRefusal(BaseException):
    """Raised when a symlink is found under `BASE/archive/` during a request."""


class _Parser(argparse.ArgumentParser):
    """Argument parser that reports errors cleanly without abbreviations or exiting directly."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        raise _CliError(message)


def _utc_ms(dt: datetime) -> int:
    return int((dt - _EPOCH_UTC) // _ONE_MS)


def _month_bounds(month_idx: int) -> tuple[int, int, int, int, int]:
    """Return `(year, month, n_days, start_ms, length_ms)` for `month_idx` in 0..23."""
    year = 2023 + month_idx // 12
    month = (month_idx % 12) + 1
    n_days = calendar.monthrange(year, month)[1]
    start_dt = datetime(year, month, 1, tzinfo=UTC)
    end_dt = datetime(year + 1, 1, 1, tzinfo=UTC) if month == 12 else datetime(year, month + 1, 1, tzinfo=UTC)
    start_ms = _utc_ms(start_dt)
    end_ms = _utc_ms(end_dt)
    return (year, month, n_days, start_ms, end_ms - start_ms)


def _say_err(line: str) -> None:
    clean = " ".join(line.splitlines())
    clean = "".join(ch if ch.isprintable() else "?" for ch in clean)
    with suppress(OSError, ValueError):
        sys.stderr.write(f"{clean}\n")
        sys.stderr.flush()


def _sync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _non_negative_int(value: str) -> int:
    if not value.isascii() or not value.isdigit():
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return int(value)


def _positive_int(value: str) -> int:
    val = _non_negative_int(value)
    if val < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return val


def _validate_name(name: str, label: str) -> str:
    if _NAME_RE.fullmatch(name) is None:
        raise _Refusal(f"invalid {label}")
    return name


def _validate_seed(seed: int) -> int:
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise _Refusal("seed must be a non-negative integer")
    if seed in REGISTERED_SEEDS:
        raise _Refusal("registered seeds are refused")
    return seed


def _validate_symbol(symbol: str) -> int:
    idx = COIN_TO_IDX.get(symbol)
    if idx is None:
        raise _Refusal(f"unknown coin: {symbol}")
    return idx


def _validate_block_rows(block_rows: int) -> int:
    if isinstance(block_rows, bool) or not isinstance(block_rows, int) or block_rows < BURST_SIZE:
        raise _Refusal("BLOCK_ROWS must be an integer >= 4")
    if block_rows % BURST_SIZE != 0:
        raise _Refusal("BLOCK_ROWS must be a multiple of 4")
    return block_rows


def _validate_base(base_arg: Path) -> Path:
    try:
        base = base_arg.resolve(strict=True)
    except OSError as exc:
        raise _Refusal("base folder does not exist") from exc
    if not base.is_dir():
        raise _Refusal("base path is not a directory")
    if any(part.lower().startswith(REAL_RUN_FOLDER) for part in base.parts):
        raise _Refusal("base folder lies in the folder of the real run")
    marker = base / "REHEARSAL"
    try:
        st = os.lstat(marker)
    except OSError as exc:
        raise _Refusal("missing REHEARSAL file in base folder") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise _Refusal("REHEARSAL must be a regular file, not a link or folder")
    return base


def _check_rel_parts(rel_parts: tuple[str, ...]) -> None:
    for part in rel_parts:
        if part in ("", ".", "..") or "/" in part or "\\" in part or "\x00" in part:
            raise _Refusal(f"invalid path component: {part!r}")


def _check_no_links(base: Path, rel_parts: tuple[str, ...]) -> Path:
    _check_rel_parts(rel_parts)
    cur = base
    for part in rel_parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise _Refusal(f"cannot inspect path component {part}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise _Refusal(f"symlink refused at {cur.relative_to(base)}")
    return cur


def _ensure_dir(base: Path, rel_parts: tuple[str, ...]) -> Path:
    _check_rel_parts(rel_parts)
    cur = base
    for part in rel_parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            cur.mkdir()
            continue
        except OSError as exc:
            raise _Refusal(f"cannot inspect directory component {part}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise _Refusal(f"symlink refused at {cur.relative_to(base)}")
        if not stat.S_ISDIR(st.st_mode):
            raise _Refusal(f"expected directory at {cur.relative_to(base)}")
    return cur


def _path_present_lstat(path: Path) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def _pair_exists(zip_path: Path, csum_path: Path) -> bool:
    ok_zip = False
    ok_csum = False
    for path, is_zip in ((zip_path, True), (csum_path, False)):
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise _Refusal(f"cannot inspect archive file {path.name}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise _Refusal(f"symlink refused at {path.name}")
        if not stat.S_ISREG(st.st_mode):
            raise _Refusal(f"expected regular file at {path.name}")
        if is_zip:
            ok_zip = True
        else:
            ok_csum = True
    return ok_zip and ok_csum


def _clean_hidden_files(archive_dir: Path) -> None:
    """Remove all hidden regular files inside `archive_dir` and refuse any symlink."""
    for root, dirs, files in os.walk(archive_dir, followlinks=False):
        root_path = Path(root)
        for name in dirs:
            p = root_path / name
            if p.is_symlink():
                raise _Refusal(f"symlink refused in archive: {name}")
        for name in files:
            p = root_path / name
            if p.is_symlink():
                raise _Refusal(f"symlink refused in archive: {name}")
            if name.startswith("."):
                p.unlink()


def _check_all_subdirs_no_links(base: Path) -> None:
    for sub in _SUBDIRS:
        _check_no_links(base, (sub,))


def _refuse_links_below(base: Path) -> None:
    """The commands open their logs and locks by name, so a link there would lead them out of the base folder."""
    for sub in _SUBDIRS:
        for root, dirs, files in os.walk(base / sub, followlinks=False):
            for name in (*dirs, *files):
                if (Path(root) / name).is_symlink():
                    raise _Refusal(f"symlink refused in {sub}: {name}")


def _ensure_all_subdirs(base: Path) -> dict[str, Path]:
    return {sub: _ensure_dir(base, (sub,)) for sub in _SUBDIRS}


def _mid_ticks(t_ms: np.ndarray) -> np.ndarray:
    """Middle price in whole 0.1 ticks as int64 for millisecond timestamps `t_ms`."""
    p1 = 0.02 * np.sin((_TWO_PI / 86_400_000.0) * (t_ms % 86_400_000).astype(np.float64))
    p2 = 0.003 * np.sin((_TWO_PI / 3_600_000.0) * (t_ms % 3_600_000).astype(np.float64))
    p3 = 0.0005 * np.sin((_TWO_PI / 600_000.0) * (t_ms % 600_000).astype(np.float64))
    mid = _MID_BASE * (1.0 + p1 + p2 + p3)
    return np.rint(mid / 0.1).astype(np.int64)


def _burst_times_ms(
    rng: np.random.Generator,
    *,
    burst_start: int,
    n_bursts: int,
    total_bursts: int,
    start_ms: int,
    length_ms: int,
) -> np.ndarray:
    """Return `n_bursts * BURST_SIZE` times in ms that never fall, inside `[start_ms, start_ms + length_ms)`."""
    u = rng.random(n_bursts)
    j = np.arange(burst_start, burst_start + n_bursts, dtype=np.float64)
    scale = float(length_ms) / float(total_bursts)
    offsets = np.floor((j + u) * scale).astype(np.int64)
    offsets = np.clip(offsets, 0, length_ms - 1)
    burst_t = start_ms + offsets
    return np.repeat(burst_t, BURST_SIZE)


def make_trade_block(
    *,
    seed: int,
    coin_idx: int,
    period_idx: int,
    block_idx: int,
    total_rows: int,
    start_ms: int,
    length_ms: int,
    first_id: int,
    block_rows: int | None = None,
) -> dict[str, np.ndarray]:
    """Generate one deterministic block of synthetic aggregate trades."""
    b_rows = _validate_block_rows(BLOCK_ROWS if block_rows is None else block_rows)
    if total_rows < BURST_SIZE or total_rows % BURST_SIZE != 0:
        raise _Refusal("total_rows must be a positive multiple of 4")
    row_start = block_idx * b_rows
    row_count = min(b_rows, total_rows - row_start)
    if row_count <= 0:
        raise _Refusal("block_idx out of range")

    burst_start = row_start // BURST_SIZE
    n_bursts = row_count // BURST_SIZE
    total_bursts = total_rows // BURST_SIZE

    rng = np.random.default_rng([seed, KIND_TRADES, coin_idx, period_idx, block_idx])
    t_ms = _burst_times_ms(
        rng,
        burst_start=burst_start,
        n_bursts=n_bursts,
        total_bursts=total_bursts,
        start_ms=start_ms,
        length_ms=length_ms,
    )
    burst_seller = rng.integers(0, 2, size=n_bursts, dtype=np.int8).astype(np.bool_)
    walk = rng.integers(0, 4, size=row_count, dtype=np.int64)
    qty_milli = rng.integers(1, 5000, size=row_count, dtype=np.int64)

    is_buyer_maker = np.repeat(burst_seller, BURST_SIZE)
    mid_ticks = _mid_ticks(t_ms)
    price_ticks = np.where(is_buyer_maker, (mid_ticks - 5) - walk, (mid_ticks + 5) + walk)
    ids = np.arange(first_id + row_start, first_id + row_start + row_count, dtype=np.int64)
    return {
        "id": ids,
        "price_ticks": price_ticks,
        "qty_milli": qty_milli,
        "t_ms": t_ms,
        "is_buyer_maker": is_buyer_maker,
    }


def make_quote_block(
    *,
    seed: int,
    coin_idx: int,
    day_idx: int,
    block_idx: int,
    total_rows: int,
    start_ms: int,
    length_ms: int,
    block_rows: int | None = None,
) -> dict[str, np.ndarray]:
    """Generate one deterministic block of synthetic best bid and ask quotes."""
    b_rows = _validate_block_rows(BLOCK_ROWS if block_rows is None else block_rows)
    if total_rows < BURST_SIZE or total_rows % BURST_SIZE != 0:
        raise _Refusal("total_rows must be a positive multiple of 4")
    row_start = block_idx * b_rows
    row_count = min(b_rows, total_rows - row_start)
    if row_count <= 0:
        raise _Refusal("block_idx out of range")

    burst_start = row_start // BURST_SIZE
    n_bursts = row_count // BURST_SIZE
    total_bursts = total_rows // BURST_SIZE

    rng = np.random.default_rng([seed, KIND_QUOTES, coin_idx, day_idx, block_idx])
    t_ms = _burst_times_ms(
        rng,
        burst_start=burst_start,
        n_bursts=n_bursts,
        total_bursts=total_bursts,
        start_ms=start_ms,
        length_ms=length_ms,
    )
    bid_qty_milli = rng.integers(1, 5000, size=row_count, dtype=np.int64)
    ask_qty_milli = rng.integers(1, 5000, size=row_count, dtype=np.int64)

    mid_ticks = _mid_ticks(t_ms)
    bid_ticks = mid_ticks - 5
    ask_ticks = mid_ticks + 5
    first_update_id = day_idx * 1_000_000_000 + 1 + row_start
    update_id = np.arange(first_update_id, first_update_id + row_count, dtype=np.int64)
    return {
        "update_id": update_id,
        "bid_ticks": bid_ticks,
        "bid_qty_milli": bid_qty_milli,
        "ask_ticks": ask_ticks,
        "ask_qty_milli": ask_qty_milli,
        "t_ms": t_ms,
        "event_time": t_ms + 2,
    }


def _format_price_ticks(ticks: np.ndarray) -> pa.Array:
    """Format integer 0.1-tick prices as decimal strings with one fractional digit."""
    whole_s = pc.cast(pa.array(ticks // 10, type=pa.int64()), pa.string())
    frac_s = pc.cast(pa.array(ticks % 10, type=pa.int64()), pa.string())
    return pc.binary_join_element_wise(whole_s, frac_s, ".")


def _format_qty_milli(q_milli: np.ndarray) -> pa.Array:
    """Format integer thousandth quantities as decimal strings with three fractional digits."""
    whole_s = pc.cast(pa.array(q_milli // 1000, type=pa.int64()), pa.string())
    frac_s = pc.utf8_lpad(pc.cast(pa.array(q_milli % 1000, type=pa.int64()), pa.string()), width=3, padding="0")
    return pc.binary_join_element_wise(whole_s, frac_s, ".")


def _write_trade_slice(member: Any, block: dict[str, np.ndarray], start: int, stop: int) -> int:
    for pos in range(start, stop, _CSV_CHUNK_ROWS):
        end = min(pos + _CSV_CHUNK_ROWS, stop)
        ids_arr = pa.array(block["id"][pos:end], type=pa.int64())
        table = pa.table(
            {
                "agg_trade_id": ids_arr,
                "price": _format_price_ticks(block["price_ticks"][pos:end]),
                "quantity": _format_qty_milli(block["qty_milli"][pos:end]),
                "first_trade_id": ids_arr,
                "last_trade_id": ids_arr,
                "transact_time": pa.array(block["t_ms"][pos:end], type=pa.int64()),
                "is_buyer_maker": pa.array(block["is_buyer_maker"][pos:end], type=pa.bool_()),
            }
        )
        sink = pa.BufferOutputStream()
        pacsv.write_csv(table, sink, write_options=_CSV_WRITE_OPTIONS)
        member.write(sink.getvalue().to_pybytes())
    return stop - start


def _write_quote_slice(member: Any, block: dict[str, np.ndarray], start: int, stop: int) -> int:
    for pos in range(start, stop, _CSV_CHUNK_ROWS):
        end = min(pos + _CSV_CHUNK_ROWS, stop)
        table = pa.table(
            {
                "update_id": pa.array(block["update_id"][pos:end], type=pa.int64()),
                "best_bid_price": _format_price_ticks(block["bid_ticks"][pos:end]),
                "best_bid_qty": _format_qty_milli(block["bid_qty_milli"][pos:end]),
                "best_ask_price": _format_price_ticks(block["ask_ticks"][pos:end]),
                "best_ask_qty": _format_qty_milli(block["ask_qty_milli"][pos:end]),
                "transaction_time": pa.array(block["t_ms"][pos:end], type=pa.int64()),
                "event_time": pa.array(block["event_time"][pos:end], type=pa.int64()),
            }
        )
        sink = pa.BufferOutputStream()
        pacsv.write_csv(table, sink, write_options=_CSV_WRITE_OPTIONS)
        member.write(sink.getvalue().to_pybytes())
    return stop - start


class _StreamingZipPair:
    """Writes a deterministic deflated-level-6 zip and `.CHECKSUM` via hidden names, checksum renamed last."""

    def __init__(self, zip_path: Path, member_name: str, header_bytes: bytes) -> None:
        self.zip_path = zip_path
        self.csum_path = zip_path.with_name(f"{zip_path.name}.CHECKSUM")
        self.tmp_zip = zip_path.with_name(f".{zip_path.name}.tmp")
        self.tmp_csum = zip_path.with_name(f".{self.csum_path.name}.tmp")
        self.rows = 0
        self._closed = False
        self._fh = self.tmp_zip.open("wb")
        try:
            self._zf = zipfile.ZipFile(
                self._fh,
                "w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=ZIP_COMPRESS_LEVEL,
            )
            info = zipfile.ZipInfo(filename=member_name, date_time=ZIP_FIXED_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info._compresslevel = ZIP_COMPRESS_LEVEL
            info.external_attr = 0o644 << 16
            self._member = self._zf.open(info, "w", force_zip64=True)
            self._member.write(header_bytes)
        except BaseException:
            self.abort()
            raise

    def write_trade_slice(self, block: dict[str, np.ndarray], start: int, stop: int) -> None:
        if stop > start:
            self.rows += _write_trade_slice(self._member, block, start, stop)

    def write_quote_slice(self, block: dict[str, np.ndarray], start: int, stop: int) -> None:
        if stop > start:
            self.rows += _write_quote_slice(self._member, block, start, stop)

    def finish(self) -> tuple[int, int]:
        if self._closed:
            raise RuntimeError("zip writer already closed")
        self._member.close()
        self._zf.close()
        self._fh.flush()
        os.fsync(self._fh.fileno())
        zip_bytes = self._fh.tell()
        self._fh.close()
        self._closed = True

        digest = _sha256_file(self.tmp_zip)
        csum_bytes = f"{digest}  {self.zip_path.name}\n".encode("ascii")
        with self.tmp_csum.open("wb") as cfh:
            cfh.write(csum_bytes)
            cfh.flush()
            os.fsync(cfh.fileno())

        os.replace(self.tmp_zip, self.zip_path)
        _sync_dir(self.zip_path.parent)
        os.replace(self.tmp_csum, self.csum_path)
        _sync_dir(self.zip_path.parent)
        return (self.rows, zip_bytes)

    def abort(self) -> None:
        if self._closed:
            return
        self._closed = True
        for obj_name in ("_member", "_zf", "_fh"):
            obj = getattr(self, obj_name, None)
            if obj is not None:
                with suppress(Exception):
                    obj.close()
        with suppress(OSError):
            self.tmp_zip.unlink(missing_ok=True)
        with suppress(OSError):
            self.tmp_csum.unlink(missing_ok=True)


def _print_zip_line(symbol: str, period: str, n_rows: int, zip_bytes: int) -> None:
    bpr = zip_bytes / n_rows if n_rows > 0 else 0.0
    print(f"{symbol} {period} rows={n_rows} bytes={zip_bytes} bytes_per_row={bpr:.2f}")


def _load_plan(plan_path: Path) -> dict[str, tuple[list[int], set[str]]]:
    try:
        raw = plan_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _Refusal(f"cannot read plan file: {type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise _Refusal("plan must be a JSON object")

    parsed: dict[str, tuple[list[int], set[str]]] = {}
    for sym, spec in data.items():
        if not isinstance(sym, str) or sym not in COIN_TO_IDX:
            raise _Refusal(f"unknown coin in plan: {sym!r}")
        if not isinstance(spec, dict):
            raise _Refusal(f"plan entry for {sym} must be an object")
        extra_keys = set(spec) - {"rows", "unordered"}
        if extra_keys:
            raise _Refusal(f"unexpected keys in plan for {sym}: {sorted(extra_keys)}")
        rows = spec.get("rows")
        if not isinstance(rows, list) or len(rows) != 24:
            raise _Refusal(f"plan for {sym} must have exactly 24 monthly row counts")
        clean_rows: list[int] = []
        for idx, val in enumerate(rows):
            if isinstance(val, bool) or not isinstance(val, int) or val < MIN_MONTH_ROWS or val % BURST_SIZE != 0:
                raise _Refusal(f"invalid row count for {sym} month {idx}: {val!r}")
            clean_rows.append(val)
        unordered_raw = spec.get("unordered", [])
        if not isinstance(unordered_raw, list):
            raise _Refusal(f"unordered for {sym} must be a list")
        unordered_set: set[str] = set()
        for item in unordered_raw:
            if not isinstance(item, str) or item not in _MONTH_TO_IDX:
                raise _Refusal(f"invalid unordered month for {sym}: {item!r}")
            unordered_set.add(item)
        parsed[sym] = (clean_rows, unordered_set)
    return parsed


def _write_monthly_trades(
    *,
    zip_path: Path,
    symbol: str,
    coin_idx: int,
    month_idx: int,
    total_rows: int,
    start_ms: int,
    length_ms: int,
    first_id: int,
    seed: int,
    unordered: bool,
    block_rows: int,
) -> tuple[int, int]:
    n_blocks = math.ceil(total_rows / block_rows)
    if unordered and n_blocks >= 2:
        order = list(range(n_blocks - 2)) + [n_blocks - 1, n_blocks - 2]
    else:
        order = list(range(n_blocks))

    writer = _StreamingZipPair(zip_path, f"{zip_path.stem}.csv", _TRADE_HEADER)
    try:
        for b_idx in order:
            block = make_trade_block(
                seed=seed,
                coin_idx=coin_idx,
                period_idx=month_idx,
                block_idx=b_idx,
                total_rows=total_rows,
                start_ms=start_ms,
                length_ms=length_ms,
                first_id=first_id,
                block_rows=block_rows,
            )
            b_len = len(block["id"])
            if unordered and n_blocks == 1:
                mid = b_len // 2
                writer.write_trade_slice(block, mid, b_len)
                writer.write_trade_slice(block, 0, mid)
            else:
                writer.write_trade_slice(block, 0, b_len)
        return writer.finish()
    except BaseException:
        writer.abort()
        raise


def _write_unordered_daily_trades(
    *,
    base: Path,
    symbol: str,
    coin_idx: int,
    month_idx: int,
    year: int,
    month: int,
    n_days: int,
    total_rows: int,
    start_ms: int,
    length_ms: int,
    first_id: int,
    seed: int,
    block_rows: int,
) -> tuple[int, int]:
    daily_rel = tuple(f"{fillrun.AGG_DAILY_PREFIX}{symbol}".split("/"))
    daily_dir = _ensure_dir(base, ("archive", *daily_rel))
    day_paths: list[tuple[str, Path, Path]] = []
    missing_days: set[int] = set()
    for day_num in range(1, n_days + 1):
        date_str = f"{year:04d}-{month:02d}-{day_num:02d}"
        zip_name = f"{symbol}-aggTrades-{date_str}.zip"
        z_path = daily_dir / zip_name
        c_path = daily_dir / f"{zip_name}.CHECKSUM"
        _check_no_links(base, ("archive", *daily_rel, zip_name))
        _check_no_links(base, ("archive", *daily_rel, f"{zip_name}.CHECKSUM"))
        day_paths.append((date_str, z_path, c_path))
        if not _pair_exists(z_path, c_path):
            missing_days.add(day_num - 1)

    if not missing_days:
        return (0, 0)

    n_blocks = math.ceil(total_rows / block_rows)
    total_written_rows = 0
    total_written_bytes = 0
    cur_day: int | None = None
    cur_writer: _StreamingZipPair | None = None

    def _close_current() -> None:
        nonlocal cur_day, cur_writer, total_written_rows, total_written_bytes
        if cur_writer is None or cur_day is None:
            return
        d_rows, d_bytes = cur_writer.finish()
        _print_zip_line(symbol, day_paths[cur_day][0], d_rows, d_bytes)
        total_written_rows += d_rows
        total_written_bytes += d_bytes
        cur_writer = None
        cur_day = None

    try:
        for b_idx in range(n_blocks):
            block = make_trade_block(
                seed=seed,
                coin_idx=coin_idx,
                period_idx=month_idx,
                block_idx=b_idx,
                total_rows=total_rows,
                start_ms=start_ms,
                length_ms=length_ms,
                first_id=first_id,
                block_rows=block_rows,
            )
            t_ms = block["t_ms"]
            b_len = len(t_ms)
            pos = 0
            while pos < b_len:
                d_idx = int((int(t_ms[pos]) - start_ms) // DAY_MS)
                day_end_ms = start_ms + (d_idx + 1) * DAY_MS
                end = int(np.searchsorted(t_ms, day_end_ms, side="left"))
                if cur_day is not None and d_idx > cur_day:
                    _close_current()
                if d_idx in missing_days:
                    if cur_writer is None:
                        _date_str, z_path, _c_path = day_paths[d_idx]
                        cur_writer = _StreamingZipPair(z_path, f"{z_path.stem}.csv", _TRADE_HEADER)
                        cur_day = d_idx
                    cur_writer.write_trade_slice(block, pos, end)
                pos = end
        _close_current()
    except BaseException:
        if cur_writer is not None:
            cur_writer.abort()
        raise
    return (total_written_rows, total_written_bytes)


def _cmd_make_trades(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    base = _validate_base(args.base)
    seed = _validate_seed(args.seed)
    block_rows = _validate_block_rows(BLOCK_ROWS)
    plan = _load_plan(args.plan)
    _check_all_subdirs_no_links(base)
    dirs = _ensure_all_subdirs(base)
    _clean_hidden_files(dirs["archive"])

    total_rows = 0
    total_bytes = 0
    for sym, (rows_list, unordered_set) in plan.items():
        coin_idx = COIN_TO_IDX[sym]
        monthly_rel = tuple(f"{fillrun.AGG_MONTHLY_PREFIX}{sym}".split("/"))
        monthly_dir = _ensure_dir(base, ("archive", *monthly_rel))
        next_id = 1
        for month_idx, period in enumerate(MONTH_PERIODS):
            n_rows = rows_list[month_idx]
            month_first_id = next_id
            next_id += n_rows
            year, month, n_days, start_ms, length_ms = _month_bounds(month_idx)
            is_unordered = period in unordered_set

            m_zip_name = f"{sym}-aggTrades-{period}.zip"
            m_zip_path = monthly_dir / m_zip_name
            m_csum_path = monthly_dir / f"{m_zip_name}.CHECKSUM"
            _check_no_links(base, ("archive", *monthly_rel, m_zip_name))
            _check_no_links(base, ("archive", *monthly_rel, f"{m_zip_name}.CHECKSUM"))
            if not _pair_exists(m_zip_path, m_csum_path):
                w_rows, w_bytes = _write_monthly_trades(
                    zip_path=m_zip_path,
                    symbol=sym,
                    coin_idx=coin_idx,
                    month_idx=month_idx,
                    total_rows=n_rows,
                    start_ms=start_ms,
                    length_ms=length_ms,
                    first_id=month_first_id,
                    seed=seed,
                    unordered=is_unordered,
                    block_rows=block_rows,
                )
                _print_zip_line(sym, period, w_rows, w_bytes)
                total_rows += w_rows
                total_bytes += w_bytes

            if is_unordered:
                d_rows, d_bytes = _write_unordered_daily_trades(
                    base=base,
                    symbol=sym,
                    coin_idx=coin_idx,
                    month_idx=month_idx,
                    year=year,
                    month=month,
                    n_days=n_days,
                    total_rows=n_rows,
                    start_ms=start_ms,
                    length_ms=length_ms,
                    first_id=month_first_id,
                    seed=seed,
                    block_rows=block_rows,
                )
                total_rows += d_rows
                total_bytes += d_bytes

    elapsed = time.monotonic() - t0
    print(f"total rows={total_rows} bytes={total_bytes} seconds={elapsed:.2f}")
    return 0


def _write_daily_quotes(
    *,
    zip_path: Path,
    coin_idx: int,
    day_idx: int,
    total_rows: int,
    start_ms: int,
    seed: int,
    unordered: bool,
    block_rows: int,
) -> tuple[int, int]:
    n_blocks = math.ceil(total_rows / block_rows)
    if unordered and n_blocks >= 2:
        order: list[int] = []
        for i in range(0, n_blocks, 2):
            if i + 1 < n_blocks:
                order.extend((i + 1, i))
            else:
                order.append(i)
    else:
        order = list(range(n_blocks))

    writer = _StreamingZipPair(zip_path, f"{zip_path.stem}.csv", _QUOTE_HEADER)
    try:
        for b_idx in order:
            block = make_quote_block(
                seed=seed,
                coin_idx=coin_idx,
                day_idx=day_idx,
                block_idx=b_idx,
                total_rows=total_rows,
                start_ms=start_ms,
                length_ms=DAY_MS,
                block_rows=block_rows,
            )
            b_len = len(block["update_id"])
            if unordered and n_blocks == 1:
                mid = b_len // 2
                writer.write_quote_slice(block, mid, b_len)
                writer.write_quote_slice(block, 0, mid)
            else:
                writer.write_quote_slice(block, 0, b_len)
        return writer.finish()
    except BaseException:
        writer.abort()
        raise


def _cmd_make_quotes(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    base = _validate_base(args.base)
    seed = _validate_seed(args.seed)
    block_rows = _validate_block_rows(BLOCK_ROWS)
    coin_idx = _validate_symbol(args.symbol)
    if args.first not in _QUOTES_DATE_TO_IDX:
        raise _Refusal(f"first date outside QUOTES_DATES: {args.first}")
    if args.last not in _QUOTES_DATE_TO_IDX:
        raise _Refusal(f"last date outside QUOTES_DATES: {args.last}")
    first_idx = _QUOTES_DATE_TO_IDX[args.first]
    last_idx = _QUOTES_DATE_TO_IDX[args.last]
    if first_idx > last_idx:
        raise _Refusal("first date is after last date")
    if isinstance(args.rows, bool) or not isinstance(args.rows, int) or args.rows < BURST_SIZE:
        raise _Refusal("rows must be a positive multiple of 4")
    if args.rows % BURST_SIZE != 0:
        raise _Refusal("rows must be a multiple of 4")

    _check_all_subdirs_no_links(base)
    dirs = _ensure_all_subdirs(base)
    _clean_hidden_files(dirs["archive"])

    total_rows = 0
    total_bytes = 0
    for day_idx in range(first_idx, last_idx + 1):
        date_str = quotes.QUOTES_DATES[day_idx]
        key = quotes.quote_key(args.symbol, date_str)
        rel_parts = tuple(key.split("/"))
        parent_dir = _ensure_dir(base, ("archive", *rel_parts[:-1]))
        zip_path = parent_dir / rel_parts[-1]
        csum_path = parent_dir / f"{rel_parts[-1]}.CHECKSUM"
        _check_no_links(base, ("archive", *rel_parts))
        _check_no_links(base, ("archive", *rel_parts[:-1], f"{rel_parts[-1]}.CHECKSUM"))
        if _pair_exists(zip_path, csum_path):
            continue
        start_ms = quotes.QUOTES_FIRST_MS + day_idx * DAY_MS
        w_rows, w_bytes = _write_daily_quotes(
            zip_path=zip_path,
            coin_idx=coin_idx,
            day_idx=day_idx,
            total_rows=args.rows,
            start_ms=start_ms,
            seed=seed,
            unordered=bool(args.unordered),
            block_rows=block_rows,
        )
        _print_zip_line(args.symbol, date_str, w_rows, w_bytes)
        total_rows += w_rows
        total_bytes += w_bytes

    elapsed = time.monotonic() - t0
    print(f"total rows={total_rows} bytes={total_bytes} seconds={elapsed:.2f}")
    return 0


class _LocalResponse:
    """File-backed urllib-like HTTP 200 response with optional rate limiting."""

    def __init__(
        self,
        fh: io.BufferedReader,
        file_size: int,
        entry: list[Any],
        *,
        bytes_per_second: int | None,
    ) -> None:
        self.status = 200
        self.code = 200
        self.headers = {"Content-Length": str(file_size)}
        self._fh = fh
        self._entry = entry
        self._bytes_per_second = bytes_per_second
        self._start = time.monotonic()
        self._served = 0
        self._closed = False

    def read(self, n: int | None = -1) -> bytes:
        if self._closed:
            return b""
        if n is None or n < 0:
            limit = SLOW_READ_CHUNK_BYTES if self._bytes_per_second is not None else -1
        elif self._bytes_per_second is not None:
            limit = min(n, SLOW_READ_CHUNK_BYTES)
        else:
            limit = n
        data = self._fh.read(limit)
        if not data:
            return b""
        self._served += len(data)
        self._entry[2] = self._served
        if self._bytes_per_second is not None:
            target_elapsed = self._served / self._bytes_per_second
            remaining = target_elapsed - (time.monotonic() - self._start)
            if remaining > 0.0:
                time.sleep(remaining)
        return data

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with suppress(OSError):
            self._fh.close()


class _LocalOpener:
    """Opener serving plain keys from `archive_dir` and aborting on any foreign URL or symlink."""

    def __init__(
        self,
        archive_dir: Path,
        requests_log: list[list[Any]],
        *,
        bytes_per_second: int | None,
    ) -> None:
        self._archive_dir = archive_dir
        self._requests = requests_log
        self._bytes_per_second = bytes_per_second

    def open(self, request: Any, timeout: float | None = None) -> _LocalResponse:
        del timeout
        url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
        prefix = fillrun.OBJECT_BASE.rstrip("/") + "/"
        if not url.startswith(prefix):
            self._requests.append(["<foreign>", 0, 0])
            raise _ForeignAddress()
        key = url[len(prefix) :]
        if (
            not key
            or "%" in key
            or "?" in key
            or "#" in key
            or "\\" in key
            or "\x00" in key
            or "\r" in key
            or "\n" in key
            or key.startswith("/")
            or key.endswith("/")
        ):
            self._requests.append(["<foreign>", 0, 0])
            raise _ForeignAddress()
        parts = tuple(key.split("/"))
        if any(p in ("", ".", "..") for p in parts):
            self._requests.append(["<foreign>", 0, 0])
            raise _ForeignAddress()

        cur = self._archive_dir
        for part in parts:
            cur = cur / part
            try:
                st = os.lstat(cur)
            except FileNotFoundError:
                self._requests.append([key, 404, 0])
                raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None) from None
            except OSError:
                self._requests.append([key, 404, 0])
                raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None) from None
            if stat.S_ISLNK(st.st_mode):
                raise _ArchiveLinkRefusal()
        if not stat.S_ISREG(st.st_mode):
            self._requests.append([key, 404, 0])
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)

        fh = cur.open("rb")
        entry: list[Any] = [key, 200, 0]
        self._requests.append(entry)
        return _LocalResponse(fh, st.st_size, entry, bytes_per_second=self._bytes_per_second)


def _read_cgroup_text() -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for name in _CGROUP_FILES:
        path = _CGROUP_DIR / name
        try:
            result[name] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            result[name] = None
    return result


def _maxrss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def _write_exclusive(path: Path, data: bytes) -> None:
    with path.open("xb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _hash_checked_file(base: Path, rel_parts: tuple[str, ...], label: str) -> tuple[Path, str]:
    path = _check_no_links(base, rel_parts)
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise _Refusal(f"missing {label}") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise _Refusal(f"invalid {label}")
    return (path, _sha256_file(path))


def _hold_sigint() -> Any:
    """From here on a SIGINT is let pass, so that the report of a stopped run is still written. Returns the old way."""
    if threading.current_thread() is not threading.main_thread():
        return None
    return signal.signal(signal.SIGINT, signal.SIG_IGN)


def _release_sigint(old: Any) -> None:
    if old is not None:
        signal.signal(signal.SIGINT, old)


def _cmd_run(args: argparse.Namespace) -> int:
    base = _validate_base(args.base)
    name = _validate_name(args.name, "--name")
    step = args.step
    bytes_per_second: int | None = args.bytes_per_second

    _check_all_subdirs_no_links(base)
    _refuse_links_below(base)
    report_path = _check_no_links(base, ("runs", f"{name}.json"))
    if _path_present_lstat(report_path):
        raise _Refusal(f"report already exists: {name}.json")
    out_file_path: Path | None = None
    if step in ("figures", "show"):
        out_file_path = _check_no_links(base, ("runs", f"{name}.out"))
        if _path_present_lstat(out_file_path):
            raise _Refusal(f"output already exists: {name}.out")

    if step in ("pull", "quotes"):
        _validate_symbol(args.symbol)
        _check_no_links(base, ("scratch", args.symbol))
        _check_no_links(base, ("data", args.symbol))
    elif step in ("score", "check"):
        for sym in COINS:
            _check_no_links(base, ("data", sym))

    # Resolve input hashes from files below BASE before creating any missing directory.
    scored_sha256: str | None = None
    check_sha256: str | None = None
    fig_out_path: Path | None = None
    fig_out_sha256: str | None = None
    if step in ("figures", "quotes", "check"):
        _sp, scored_sha256 = _hash_checked_file(base, ("out", "scored.json"), "out/scored.json")
    if step == "show":
        fig_name = _validate_name(args.figures_name, "--figures-name")
        _cp, check_sha256 = _hash_checked_file(base, ("report", "check.json"), "report/check.json")
        fig_out_path, fig_out_sha256 = _hash_checked_file(base, ("runs", f"{fig_name}.out"), f"runs/{fig_name}.out")

    dirs = _ensure_all_subdirs(base)
    data_dir = dirs["data"]
    out_dir = dirs["out"]
    books_dir = dirs["books"]
    report_dir = dirs["report"]
    archive_dir = dirs["archive"]

    if step == "pull":
        scratch_dir = _ensure_dir(base, ("scratch", args.symbol))
        target_main = fillrun.main
        cmd_argv = [
            "pull",
            "--record",
            str(args.record),
            "--data",
            str(data_dir),
            "--scratch",
            str(scratch_dir),
            "--min-free-bytes",
            str(args.min_free_bytes),
            "--symbol",
            args.symbol,
        ]
    elif step == "score":
        target_main = fillrun.main
        cmd_argv = [
            "score",
            "--record",
            str(args.record),
            "--data",
            str(data_dir),
            "--out",
            str(out_dir),
            "--spec-sha256",
            fillrun.SPEC_SHA256,
            "--code-commit",
            args.code_commit,
        ]
    elif step == "figures":
        assert scored_sha256 is not None
        target_main = fillrun.main
        cmd_argv = [
            "figures",
            "--out",
            str(out_dir),
            "--scored-sha256",
            scored_sha256,
            "--report",
            str(report_dir),
            "--code-commit",
            args.code_commit,
            "--spec",
            str(args.spec),
        ]
    elif step == "quotes":
        assert scored_sha256 is not None
        scratch_dir = _ensure_dir(base, ("scratch", args.symbol))
        target_main = quotes.main
        cmd_argv = [
            "quotes",
            "--scored-dir",
            str(out_dir),
            "--scored-sha256",
            scored_sha256,
            "--books",
            str(books_dir),
            "--scratch",
            str(scratch_dir),
            "--min-free-bytes",
            str(args.min_free_bytes),
            "--symbol",
            args.symbol,
        ]
    elif step == "check":
        assert scored_sha256 is not None
        target_main = quotecheck.main
        cmd_argv = [
            "check",
            "--record",
            str(args.record),
            "--data",
            str(data_dir),
            "--scored-dir",
            str(out_dir),
            "--scored-sha256",
            scored_sha256,
            "--books",
            str(books_dir),
            "--report",
            str(report_dir),
            "--code-commit",
            args.code_commit,
        ]
    elif step == "show":
        assert check_sha256 is not None and fig_out_path is not None and fig_out_sha256 is not None
        target_main = quotecheck.main
        cmd_argv = [
            "show",
            "--report",
            str(report_dir),
            "--check-sha256",
            check_sha256,
            "--record",
            str(fig_out_path),
            "--record-sha256",
            fig_out_sha256,
        ]
    else:
        raise _Refusal(f"unknown step: {step}")

    requests_log: list[list[Any]] = []
    opener_obj = _LocalOpener(archive_dir, requests_log, bytes_per_second=bytes_per_second)
    orig_opener = fillrun._build_default_opener
    orig_post_seed = fillrun.POST_SEED
    orig_boot_seed = fillrun.BOOT_SEED

    capture = step in ("figures", "show")
    buf = io.StringIO()
    real_stdout = sys.stdout
    started_at = datetime.now(UTC).isoformat()
    wall_start = time.monotonic()
    cpu_start = time.process_time()
    exit_code: int | None = None
    error_name: str | None = None
    ret_code = 1

    try:
        fillrun._build_default_opener = lambda: opener_obj
        fillrun.POST_SEED = REHEARSE_POST_SEED
        fillrun.BOOT_SEED = REHEARSE_BOOT_SEED
        if capture:
            sys.stdout = buf
        try:
            exit_code = int(target_main(cmd_argv))
            ret_code = exit_code
        except _ForeignAddress as exc:
            error_name = type(exc).__name__
            ret_code = 70
            _say_err("STOPPED run foreign address")
        except _ArchiveLinkRefusal as exc:
            error_name = type(exc).__name__
            ret_code = 2
            _say_err("REFUSED symlink refused in archive")
        except KeyboardInterrupt as exc:
            error_name = type(exc).__name__
            ret_code = 1 if step in ("pull", "quotes") else 2
        except SystemExit as exc:
            error_name = type(exc).__name__
            ret_code = exc.code if isinstance(exc.code, int) else 1
        except BaseException as exc:
            error_name = type(exc).__name__
            ret_code = 1 if step in ("pull", "quotes") else 2
            _say_err(f"STOPPED run {step} {error_name}")
    finally:
        old_sigint = _hold_sigint()
        if capture:
            sys.stdout = real_stdout
        fillrun._build_default_opener = orig_opener
        fillrun.POST_SEED = orig_post_seed
        fillrun.BOOT_SEED = orig_boot_seed

    if capture:
        captured = buf.getvalue()
        if exit_code == 0 and out_file_path is not None:
            try:
                _check_no_links(base, ("runs", out_file_path.name))
                _write_exclusive(out_file_path, captured.encode("utf-8"))
            except (_Refusal, OSError) as exc:
                error_name = error_name or type(exc).__name__
                ret_code = 2
                _say_err(f"REFUSED cannot write {out_file_path.name}")
        if captured:
            with suppress(OSError, ValueError):
                real_stdout.write(captured)
                real_stdout.flush()

    wall_seconds = time.monotonic() - wall_start
    cpu_seconds = time.process_time() - cpu_start
    ended_at = datetime.now(UTC).isoformat()

    report = {
        "step": step,
        "argv": cmd_argv,
        "started_at": started_at,
        "ended_at": ended_at,
        "wall_seconds": wall_seconds,
        "cpu_seconds": cpu_seconds,
        "exit_code": exit_code,
        "error": error_name,
        "maxrss_bytes": _maxrss_bytes(),
        "cgroup": _read_cgroup_text(),
        "requests": requests_log,
    }
    report_bytes = (json.dumps(report, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    try:
        _check_no_links(base, ("runs", report_path.name))
        _write_exclusive(report_path, report_bytes)
    except (_Refusal, OSError) as exc:
        _say_err(f"REFUSED cannot write {report_path.name}: {type(exc).__name__}")
        ret_code = 2
    finally:
        _release_sigint(old_sigint)
    return ret_code


def _build_parser() -> _Parser:
    parser = _Parser(prog="rehearse")
    sub = parser.add_subparsers(dest="command", required=True)

    mt = sub.add_parser("make-trades", allow_abbrev=False)
    mt.add_argument("--base", required=True, type=Path)
    mt.add_argument("--plan", required=True, type=Path)
    mt.add_argument("--seed", required=True, type=_non_negative_int)

    mq = sub.add_parser("make-quotes", allow_abbrev=False)
    mq.add_argument("--base", required=True, type=Path)
    mq.add_argument("--symbol", required=True)
    mq.add_argument("--first", required=True)
    mq.add_argument("--last", required=True)
    mq.add_argument("--rows", required=True, type=_positive_int)
    mq.add_argument("--seed", required=True, type=_non_negative_int)
    mq.add_argument("--unordered", action="store_true")

    rn = sub.add_parser("run", allow_abbrev=False)
    rn.add_argument("--base", required=True, type=Path)
    rn.add_argument("--name", required=True)
    rn.add_argument("--bytes-per-second", default=None, type=_positive_int, dest="bytes_per_second")
    steps = rn.add_subparsers(dest="step", required=True)

    s_pull = steps.add_parser("pull", allow_abbrev=False)
    s_pull.add_argument("--record", required=True, type=Path)
    s_pull.add_argument("--symbol", required=True)
    s_pull.add_argument("--min-free-bytes", required=True, type=_non_negative_int, dest="min_free_bytes")

    s_score = steps.add_parser("score", allow_abbrev=False)
    s_score.add_argument("--record", required=True, type=Path)
    s_score.add_argument("--code-commit", required=True, dest="code_commit")

    s_fig = steps.add_parser("figures", allow_abbrev=False)
    s_fig.add_argument("--spec", required=True, type=Path)
    s_fig.add_argument("--code-commit", required=True, dest="code_commit")

    s_q = steps.add_parser("quotes", allow_abbrev=False)
    s_q.add_argument("--symbol", required=True)
    s_q.add_argument("--min-free-bytes", required=True, type=_non_negative_int, dest="min_free_bytes")

    s_chk = steps.add_parser("check", allow_abbrev=False)
    s_chk.add_argument("--record", required=True, type=Path)
    s_chk.add_argument("--code-commit", required=True, dest="code_commit")

    s_show = steps.add_parser("show", allow_abbrev=False)
    s_show.add_argument("--figures-name", required=True, dest="figures_name")

    return parser


def main(argv: list[str] | None = None) -> int:
    """Command line entry point for `make-trades`, `make-quotes`, and `run`."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
        if args.command == "make-trades":
            return _cmd_make_trades(args)
        if args.command == "make-quotes":
            return _cmd_make_quotes(args)
        if args.command == "run":
            return _cmd_run(args)
        raise _CliError("unknown command")
    except (_Refusal, _CliError) as exc:
        _say_err(f"REFUSED {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
