"""Maker fill measurement driver (Part A): download/reduce, one-shot scoring, and figures reporting.

WHAT IT DOES
- `pull`: downloads Binance USDT-M aggTrades monthly zips (falling back to daily zips only when a MONTHLY file
  raises `UnorderedInput`) for 2023-01..2024-12 for one coin of the signed coin-list record, reduces them via
  `aggtrades.reduce_zip`, keeps an append-only JSONL pull log with crash recovery, holds one lock a coin, and
  deletes downloaded zips in `finally`.
- `score`: runs every pre-check (all rows of all files are read once), writes `started.json` once, scores all ten
  coins in record order with `POST_SEED`, checks posting times, writes mode-400 `orders-<SYMBOL>.parquet`,
  `stream-<SYMBOL>.json`, and `scored.json` without printing any loss or fill count.
- `figures`: verifies `scored.json` and the twenty output files by sha256 and the signed spec by its own, runs
  `fillfigures.measure` with `BOOT_SEED`, writes mode-400 `withheld.json` only when not valid, and prints one
  sorted-keys JSON record to standard output.

GUARDS
- Never reads any trade file in `figures` or touches network in `score`/`figures`.
- `download_file` enforces an explicit allowed-key set before calling the opener, streams in 1 MiB blocks to
  `<name>.part`, sets only `User-Agent: curl`, disables redirects, and separates CUT (`ArchiveError`) from
  REFUSAL (`RefusalError`).
- Every stop is one line on standard error: the command, the step, and either the rule and file of a refusal or
  the type of the error. Never an exception's text, never a traceback.
- Exit codes. `pull`: 0 done, 1 unplanned error or coin locked, 2 refusal, 4 not enough space, 5 cut, 64 bad
  command line. `score` and `figures`: 0 done, 1 done but not all printed, 2 stopped, 64 bad command line.
"""

import argparse
import calendar
import errno
import fcntl
import hashlib
import http.client
import io
import json
import os
import platform
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from horizon.st1 import aggtrades, fillfigures, fillorders
from horizon.st1.aggtrades import ReduceError, UnorderedInput, parse_source_name, reduce_zip
from horizon.st1.coinlist import RETRY_WAITS_S, ArchiveError, BodyLost, RetriesExhausted, _NoRedirect, with_retries
from horizon.st1.fillfigures import BOOT_SEED, check_posting_times, measure
from horizon.st1.fillorders import (
    _ORDERS_SCHEMA,
    HOURS_IN_DESIGN,
    POST_SEED,
    CoinOrders,
    LongestInterval,
    RtDiffDistribution,
    StreamError,
    StreamSummary,
    _load_and_check_manifest,
    coin_files,
    iter_rows,
    score_coin,
)

EXPECTED_RECORD_SHA256 = "71f3fb8c55e43bf2122d15ba3bd009b94cd268cf3a38be41c4f6bb78ac4ac33b"
EXPECTED_REGISTRATION_SHA256 = "1f20ca54772a9b8fd1fd003bf71cf2f3f6dbad65d5fddca8371d418002c2c00f"
SPEC_SHA256 = "dfbde1900f9309727130fd7666360aad82258b50521cc2fa403bbeb4e9f3ecf6"
EXPECTED_NUMPY_VERSION = "2.5.4"
MIN_OUT_FREE_BYTES = 5 * 1024 * 1024 * 1024

OBJECT_BASE = "https://data.binance.vision"
AGG_MONTHLY_PREFIX = "data/futures/um/monthly/aggTrades/"
AGG_DAILY_PREFIX = "data/futures/um/daily/aggTrades/"
DOWNLOAD_BLOCK_BYTES = 1024 * 1024
DEFAULT_TIMEOUT_S = 60.0

_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
_COMMIT_RE = re.compile(r"[0-9a-f]{40}", re.ASCII)
_N_COINS = 10
_DESIGN_YEARS = (2023, 2024)
_SPEC_SECTION_13_HEADING = "## 13. Known limits, printed with the result"
_SPEC_SECTION_14_PREFIX = "## 14. "
_SOURCE_KEYS = ("source_name", "source_sha256", "output_sha256", "rows", "path_taken", "rows_outside_period")
_WITHHELD_NOTE = (
    "The owner's ruling of 2026-12-24: \"A not valid run shows only how many orders were placed and filled, "
    'and why it is not valid. Losses, their range and the 2 bp result stay hidden unless you ask for them." '
    "The ten order tables hold losses and stay closed as well."
)


class DriverError(Exception):
    """Base error for fillrun driver refusals and stoppages."""


class RefusalError(DriverError):
    """Non-retriable refusal with rule name and file name (never an ArchiveError)."""

    def __init__(self, rule: str, file_name: str, message: str) -> None:
        super().__init__(message)
        self.rule = rule
        self.file_name = file_name


class NotFoundError(RefusalError):
    """HTTP 404 / not found refusal."""


class SpaceError(DriverError):
    """Insufficient free disk space for a download."""

    def __init__(self, file_name: str, message: str) -> None:
        super().__init__(message)
        self.file_name = file_name


@dataclass(slots=True)
class JsonlLogState:
    """Parsed state of a pull/download JSONL log."""

    starts: int
    retries: list[dict[str, str]]
    finished: dict[str, dict[str, Any]]
    unordered_months: set[str]
    truncated_lines: int
    needs_newline: bool
    needs_repair_marker: bool
    events: list[dict[str, Any]]


@dataclass(slots=True)
class RunStatus:
    """Where a `score` or `figures` run stands, for the one line a stop prints."""

    step: str = "pre-check"
    spent: bool = False
    print_failed: bool = False


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _quiet_unlink(path: Path) -> None:
    with suppress(OSError):
        path.unlink(missing_ok=True)


def _present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _sync_dir(folder: Path) -> None:
    """Flush directory entries to disk via os.fsync on a directory descriptor."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _has_space_errno(exc: BaseException) -> bool:
    """True when `exc` or any chained cause/context is an OSError with ENOSPC or EDQUOT."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, OSError) and cur.errno in (errno.ENOSPC, errno.EDQUOT):
            return True
        cur = cur.__cause__ if cur.__cause__ is not None else cur.__context__
    return False


def _say(stream: Any, line: str) -> None:
    """Write one line, whatever the names in it hold. A stream that cannot be written to is left alone."""
    text = "".join(ch if ch.isprintable() else "?" for ch in line)
    with suppress(OSError, ValueError, AttributeError):
        stream.write(f"{text}\n")
        stream.flush()


def _cause(exc: BaseException) -> str:
    """What a stop line says about an error: rule and file of a refusal, else only the type."""
    if isinstance(exc, RefusalError):
        return f"{exc.rule}: {exc.file_name}"
    return type(exc).__name__


def _silence_stdout() -> None:
    """Point a broken standard output at nothing, so the flush at exit cannot change the exit code."""
    with suppress(OSError, ValueError, AttributeError):
        target = sys.stdout.fileno()
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, target)
        os.close(devnull)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(DOWNLOAD_BLOCK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _write_exclusive_bytes(path: Path, data: bytes, *, readonly: bool = False) -> None:
    """Create `path` exclusively, write `data`, flush, fsync, close, and optionally chmod 400."""
    try:
        fh = path.open("xb")
    except FileExistsError as exc:
        raise RefusalError("output_exists", path.name, f"file already exists: {path.name}") from exc
    try:
        with fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if readonly:
            os.chmod(path, 0o400)
    except BaseException:
        _quiet_unlink(path)
        raise


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def _write_exclusive_json(path: Path, payload: Any, *, readonly: bool = False) -> tuple[int, str]:
    raw = _json_bytes(payload)
    _write_exclusive_bytes(path, raw, readonly=readonly)
    return (len(raw), _sha256_bytes(raw))


def _validate_symbol(symbol: str) -> None:
    if not isinstance(symbol, str) or not symbol:
        raise RefusalError("bad_symbol", str(symbol), "symbol must be a non-empty string")
    try:
        parse_source_name(f"{symbol}-aggTrades-2023-01.zip")
    except ReduceError as exc:
        raise RefusalError("bad_symbol", symbol, "invalid symbol") from exc


def _write_refusal_bytes(path: Path, data: bytes) -> None:
    """Create refusal file exclusively and write `data` without unlinking if writing fails."""
    fh = path.open("xb")
    with fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def load_coins(
    record_path: Path | str,
    *,
    expected_record_sha256: str | None = None,
    expected_registration_sha256: str | None = None,
) -> tuple[str, ...]:
    """Load and verify the ten-coin selection record and return its symbols in rising order."""
    if expected_record_sha256 is None:
        expected_record_sha256 = EXPECTED_RECORD_SHA256
    if expected_registration_sha256 is None:
        expected_registration_sha256 = EXPECTED_REGISTRATION_SHA256
    path = Path(record_path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise RefusalError("bad_record", path.name, "cannot read coin list record") from exc

    if _sha256_bytes(raw) != expected_record_sha256:
        raise RefusalError("record_hash_mismatch", path.name, "coin list record sha256 mismatch")

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError("bad_record_json", path.name, "coin list record is not valid JSON") from exc

    if not isinstance(data, dict):
        raise RefusalError("bad_record", path.name, "coin list record must be a JSON object")

    code = data.get("code")
    if not isinstance(code, dict) or code.get("registration_sha256") != expected_registration_sha256:
        raise RefusalError("registration_mismatch", path.name, "unexpected registration_sha256")

    symbols = data.get("symbols")
    if not isinstance(symbols, list) or len(symbols) != _N_COINS:
        raise RefusalError("bad_symbols", path.name, "record symbols must have 10 entries")

    for sym in symbols:
        _validate_symbol(sym)

    for idx in range(_N_COINS - 1):
        if symbols[idx] >= symbols[idx + 1]:
            raise RefusalError("symbols_not_rising", path.name, "record symbols must strictly rise")

    return tuple(symbols)


def allowed_keys(symbol: str) -> tuple[str, ...]:
    """Return the 24 monthly aggTrades zip keys for `symbol` across 2023-01..2024-12."""
    _validate_symbol(symbol)
    return tuple(
        f"{AGG_MONTHLY_PREFIX}{symbol}/{symbol}-aggTrades-{year:04d}-{month:02d}.zip"
        for year in _DESIGN_YEARS
        for month in range(1, 13)
    )


def daily_keys(symbol: str, year: int, month: int) -> tuple[str, ...]:
    """Return the daily aggTrades zip keys for `symbol` in `(year, month)` within 2023-2024."""
    _validate_symbol(symbol)
    if not _is_int(year) or not _is_int(month) or year not in _DESIGN_YEARS or not (1 <= month <= 12):
        raise RefusalError("bad_period", f"{year}-{month}", "period outside 2023-2024")
    n_days = calendar.monthrange(year, month)[1]
    return tuple(
        f"{AGG_DAILY_PREFIX}{symbol}/{symbol}-aggTrades-{year:04d}-{month:02d}-{day:02d}.zip"
        for day in range(1, n_days + 1)
    )


def _all_agg_keys(symbol: str) -> tuple[str, ...]:
    keys = list(allowed_keys(symbol))
    for year in _DESIGN_YEARS:
        for month in range(1, 13):
            keys.extend(daily_keys(symbol, year, month))
    return tuple(keys)


def _get_content_length(resp: Any, file_name: str) -> int | None:
    headers = getattr(resp, "headers", None)
    if headers is None:
        return None
    val = headers.get("Content-Length")
    if val is None and isinstance(headers, dict):
        for k, v in headers.items():
            if isinstance(k, str) and k.lower() == "content-length":
                val = v
                break
    if val is None:
        return None
    val_s = str(val).strip()
    if not val_s or not val_s.isascii() or not val_s.isdigit():
        raise RefusalError("bad_content_length", file_name, "invalid Content-Length header")
    return int(val_s)


def _build_default_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect)


def download_file(
    key: str,
    dest: Path,
    *,
    allowed: AbstractSet[str],
    opener: Callable[..., Any] | None = None,
    object_base: str | None = None,
    timeout_s: float | None = None,
) -> int:
    """Stream `key` into `dest.part` in 1 MiB blocks, verify status and length, and rename to `dest`.

    Raises `ArchiveError`/`BodyLost` on a CUT (retriable) and `RefusalError` on a REFUSAL (not retriable).
    """
    if object_base is None:
        object_base = OBJECT_BASE
    if timeout_s is None:
        timeout_s = DEFAULT_TIMEOUT_S

    file_name = dest.name
    if key not in allowed:
        raise RefusalError("disallowed_key", file_name, f"key not in allowed set: {key}")

    url = f"{object_base.rstrip('/')}/{key.lstrip('/')}"
    req = urllib.request.Request(url, headers={"User-Agent": "curl"}, method="GET")
    open_fn = opener if opener is not None else _build_default_opener().open

    try:
        resp = open_fn(req, timeout=timeout_s)
    except urllib.error.HTTPError as exc:
        with suppress(OSError):
            exc.close()
        if 500 <= exc.code <= 599:
            raise ArchiveError(f"HTTP {exc.code}") from None
        if exc.code == 404:
            raise NotFoundError("not_found", file_name, "HTTP 404") from None
        raise RefusalError(f"http_{exc.code}", file_name, f"HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        name = type(reason).__name__ if reason is not None else type(exc).__name__
        raise ArchiveError(name) from None
    except (http.client.HTTPException, TimeoutError, OSError) as exc:
        raise ArchiveError(type(exc).__name__) from None

    part_path = dest.with_name(f"{dest.name}.part")
    try:
        status = getattr(resp, "status", None)
        if status is None:
            status = getattr(resp, "code", 200)
        if status != 200:
            if 500 <= status <= 599:
                raise ArchiveError(f"HTTP {status}")
            if status == 404:
                raise NotFoundError("not_found", file_name, "HTTP 404")
            raise RefusalError(f"http_{status}", file_name, f"HTTP {status}")

        expected_len = _get_content_length(resp, file_name)
        received = 0
        try:
            with part_path.open("wb") as fh:
                while True:
                    try:
                        chunk = resp.read(DOWNLOAD_BLOCK_BYTES)
                    except (http.client.HTTPException, TimeoutError, OSError) as exc:
                        raise BodyLost(type(exc).__name__) from None
                    if not chunk:
                        break
                    received += len(chunk)
                    if expected_len is not None and received > expected_len:
                        raise RefusalError("body_too_long", file_name, "body longer than Content-Length")
                    fh.write(chunk)
                fh.flush()
                os.fsync(fh.fileno())

            if expected_len is not None and received < expected_len:
                raise BodyLost("body shorter than Content-Length")
            os.replace(part_path, dest)
            return received
        except BaseException:
            _quiet_unlink(part_path)
            raise
    finally:
        with suppress(OSError):
            resp.close()


def download_with_retries(
    key: str,
    dest: Path,
    *,
    allowed: AbstractSet[str],
    opener: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] | None = None,
    on_retry: Callable[[str, str], None] | None = None,
    object_base: str | None = None,
    timeout_s: float | None = None,
) -> tuple[int, int]:
    """Download `key` with up to 3 retries on `ArchiveError` via `coinlist.with_retries`."""
    sleep_fn = time.sleep if sleep is None else sleep
    attempt = 0

    def _once() -> int:
        nonlocal attempt
        try:
            return download_file(
                key,
                dest,
                allowed=allowed,
                opener=opener,
                object_base=object_base,
                timeout_s=timeout_s,
            )
        except ArchiveError as exc:
            if on_retry is not None and attempt < len(RETRY_WAITS_S):
                on_retry(dest.name, str(exc))
            attempt += 1
            raise

    return with_retries(_once, sleep_fn)


def _parse_log_line(line: bytes) -> dict[str, Any] | None:
    """The event of one log line, or None when the line is broken."""
    try:
        obj = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) and isinstance(obj.get("event"), str) else None


def read_jsonl_log(log_path: Path, *, allow_truncated_tail: bool = True) -> JsonlLogState:
    """Parse an append-only JSONL pull/download log.

    A run of broken lines is what crashes leave. It is accepted at the end of the log, and before a start line
    that carries the repair mark. Before any other line it is a refusal. A read error is not caught here.
    """
    state = JsonlLogState(
        starts=0,
        retries=[],
        finished={},
        unordered_months=set(),
        truncated_lines=0,
        needs_newline=False,
        needs_repair_marker=False,
        events=[],
    )
    if not _present(log_path):
        return state
    if log_path.is_symlink() or not log_path.is_file():
        raise RefusalError("bad_log", log_path.name, "log path is not a regular file")

    def _corrupt(message: str) -> RefusalError:
        return RefusalError("corrupt_log", log_path.name, message)

    raw = log_path.read_bytes()
    lines = raw.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    else:
        state.needs_newline = True

    broken_run = 0
    for line in lines:
        obj = _parse_log_line(line)
        if obj is None:
            broken_run += 1
            state.truncated_lines += 1
            continue
        event = obj["event"]
        if broken_run and not (event == "start" and obj.get("repaired_truncated_line") is True):
            raise _corrupt("broken line in middle of log")
        broken_run = 0
        state.events.append(obj)
        if event == "start":
            state.starts += 1
        elif event == "retry":
            fname, reason = obj.get("file_name"), obj.get("reason")
            if not isinstance(fname, str) or not isinstance(reason, str):
                raise _corrupt("invalid retry log entry")
            state.retries.append({"file_name": fname, "reason": reason})
        elif event in ("finished_file", "month_unordered"):
            period = obj.get("period")
            if not isinstance(period, str):
                raise _corrupt(f"invalid {event} log entry")
            if event == "finished_file":
                state.finished[period] = obj
            else:
                state.unordered_months.add(period)

    state.needs_repair_marker = broken_run > 0
    if not allow_truncated_tail and (state.needs_newline or broken_run):
        raise _corrupt("log ends in a cut line")
    return state


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def append_jsonl_event(log_path: Path, event: dict[str, Any]) -> None:
    """Append one JSON event line to `log_path` and fsync it.

    The file's own last byte is read first, so a line cut earlier can never merge with this one.
    """
    line = (json.dumps(event, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    fd = os.open(log_path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            line = b"\n" + line
        _write_all(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def clean_scratch(scratch_dir: Path, keys: Iterable[str]) -> None:
    """Verify `scratch_dir` contains only exact partial/zip files for `keys` and remove them."""
    if not scratch_dir.is_dir():
        raise RefusalError("missing_scratch_dir", scratch_dir.name, "scratch directory does not exist")

    allowed_names: set[str] = set()
    for key in keys:
        name = key.rsplit("/", 1)[-1]
        allowed_names.add(name)
        allowed_names.add(f"{name}.part")
        allowed_names.add(f"{name}.CHECKSUM")
        allowed_names.add(f"{name}.CHECKSUM.part")

    entries = list(scratch_dir.iterdir())
    for entry in entries:
        if entry.is_symlink() or not entry.is_file() or entry.name not in allowed_names:
            raise RefusalError("foreign_scratch_file", entry.name, f"unexpected scratch entry: {entry.name}")

    for entry in entries:
        (scratch_dir / entry.name).unlink()


def write_refusal(refusal_path: Path, *, symbol: str, file_name: str, rule: str, when: datetime) -> None:
    """Write `refused-<SYMBOL>.json` if not there yet. The file blocks by being there, whatever it holds."""
    if _present(refusal_path):
        return
    payload = {
        "symbol": symbol,
        "file_name": file_name,
        "rule": rule,
        "time": when.astimezone(UTC).isoformat(),
    }
    _write_refusal_bytes(refusal_path, _json_bytes(payload))
    _sync_dir(refusal_path.parent)


def take_lock(lock_path: Path) -> int | None:
    """Open `lock_path` and take an exclusive, non-blocking flock; return the fd, or None when held."""
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def take_over(
    items: Iterable[tuple[str, Iterable[Path]]],
    finished: Mapping[str, Mapping[str, Any]],
    verify: Callable[[str, Mapping[str, Any]], None],
) -> None:
    """Keep what the log names as finished and remove what a cut or a crash left of the rest.

    `items` gives for each period the exact paths that may be removed. `verify(period, log_entry)` raises when a
    finished period does not match. A finished period loses nothing.
    """
    for period, paths in items:
        if period in finished:
            verify(period, finished[period])
            continue
        for path in paths:
            if _present(path):
                path.unlink()


def _verify_finished_pair(
    coin_data_dir: Path,
    symbol: str,
    period: str,
    log_entry: Mapping[str, Any],
) -> None:
    pq_name = f"{symbol}-aggTrades-{period}.parquet"
    js_name = f"{symbol}-aggTrades-{period}.json"
    pq_path = coin_data_dir / pq_name
    js_path = coin_data_dir / js_name
    if pq_path.is_symlink() or not pq_path.is_file():
        raise RefusalError("missing_finished_parquet", pq_name, "finished parquet file missing")
    if js_path.is_symlink() or not js_path.is_file():
        raise RefusalError("missing_finished_manifest", js_name, "finished manifest missing")

    try:
        manifest, _sym = _load_and_check_manifest(pq_path, symbol)
    except (ReduceError, StreamError) as exc:
        if isinstance(exc.__cause__, OSError):
            raise exc.__cause__ from None
        raise RefusalError("bad_finished_manifest", js_name, type(exc).__name__) from exc

    if manifest.get("period") != period:
        raise RefusalError("bad_finished_manifest", js_name, "manifest period mismatch")

    actual_sha = _sha256_file(pq_path)
    if actual_sha != manifest["output_sha256"]:
        raise RefusalError("parquet_sha256_mismatch", pq_name, "finished parquet sha256 mismatch")

    logged_sha = log_entry.get("output_sha256")
    if isinstance(logged_sha, str) and logged_sha != actual_sha:
        raise RefusalError("parquet_sha256_mismatch", pq_name, "finished parquet differs from pull log")


def _period_paths(coin_data_dir: Path, symbol: str, period: str) -> tuple[Path, ...]:
    """The two final names and the two staging names of `reduce_zip` for one period."""
    pq_name = f"{symbol}-aggTrades-{period}.parquet"
    js_name = f"{symbol}-aggTrades-{period}.json"
    return tuple(coin_data_dir / name for name in (pq_name, js_name, f".{pq_name}.tmp", f".{js_name}.tmp"))


def run_pull(
    *,
    record_path: Path,
    data_dir: Path,
    scratch_dir: Path,
    min_free_bytes: int,
    symbol: str,
    opener: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    free_bytes_fn: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free,
    sort_limit_rows: int | None = None,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    """Execute the `pull` command for one symbol and return its exit code (0, 1, 2, 4, 5)."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    if sort_limit_rows is None:
        sort_limit_rows = aggtrades.SORT_LIMIT_ROWS

    refusal_path = data_dir / f"refused-{symbol}.json"
    log_path = data_dir / f"pull-{symbol}.jsonl"
    coin_data_dir = data_dir / symbol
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
            # The log may now end in a cut line. Nothing more is written after it: the next start marks it.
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

    def _need_space(file_name: str) -> None:
        if free_bytes_fn(data_dir) < min_free_bytes or free_bytes_fn(scratch_dir) < min_free_bytes:
            raise SpaceError(file_name, "insufficient free disk space")

    def _pull_one(zip_key: str, period: str, cadence: str, allowed_set: AbstractSet[str]) -> None:
        nonlocal current_file
        zip_name = zip_key.rsplit("/", 1)[-1]
        csum_name = f"{zip_name}.CHECKSUM"
        zip_path = scratch_dir / zip_name
        csum_path = scratch_dir / csum_name
        try:
            for key, path in ((zip_key, zip_path), (f"{zip_key}.CHECKSUM", csum_path)):
                current_file = path.name
                _need_space(path.name)
                download_with_retries(key, path, allowed=allowed_set, opener=opener, sleep=sleep, on_retry=_on_retry)

            current_file = zip_name
            try:
                manifest = reduce_zip(zip_path, coin_data_dir, sort_limit_rows=sort_limit_rows)
            except ReduceError as exc:
                if _has_space_errno(exc):
                    raise SpaceError(zip_name, "no space while reducing") from exc
                if isinstance(exc.__cause__, OSError):
                    # This machine failed to read or write. That says nothing about the file, so it is no refusal.
                    raise exc.__cause__ from None
                if isinstance(exc, UnorderedInput) and cadence == "monthly":
                    raise
                raise RefusalError(f"reduce_{type(exc).__name__}", zip_name, type(exc).__name__) from None

            _log(
                {
                    "event": "finished_file",
                    "period": period,
                    "cadence": cadence,
                    "source_name": manifest["source_name"],
                    "output_name": manifest["output_name"],
                    "output_sha256": manifest["output_sha256"],
                    "rows": manifest["rows"],
                    "path_taken": manifest["path_taken"],
                    "source_bytes": manifest["source_bytes"],
                    "output_bytes": manifest["output_bytes"],
                }
            )
            out.write(
                f"{manifest['source_name']} rows={manifest['rows']} path={manifest['path_taken']} "
                f"zip_bytes={manifest['source_bytes']} parquet_bytes={manifest['output_bytes']}\n"
            )
            out.flush()
        finally:
            _quiet_unlink(zip_path)
            _quiet_unlink(csum_path)
            _quiet_unlink(zip_path.with_name(f"{zip_name}.part"))
            _quiet_unlink(csum_path.with_name(f"{csum_name}.part"))

    try:
        if not data_dir.is_dir():
            raise RefusalError("missing_data_dir", data_dir.name, "data directory does not exist")
        symbols = load_coins(record_path)
        _validate_symbol(symbol)
        if symbol not in symbols:
            raise RefusalError("unknown_symbol", symbol, "symbol not in coin list record")

        step = "lock"
        lock_path = data_dir / f".pull-{symbol}.lock"
        lock_fd = take_lock(lock_path)
        if lock_fd is None:
            _say(err, f"STOPPED pull {step} locked: {lock_path.name}")
            return 1

        step = "log"
        leaves_file = True
        log_state = read_jsonl_log(log_path, allow_truncated_tail=True)

        step = "start"
        leaves_file = False
        start_event: dict[str, Any] = {"event": "start", "symbol": symbol}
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
        clean_scratch(scratch_dir, _all_agg_keys(symbol))
        if _present(coin_data_dir) and (coin_data_dir.is_symlink() or not coin_data_dir.is_dir()):
            raise RefusalError("bad_coin_dir", coin_data_dir.name, "coin data path is not a folder")

        step = "take-over"
        leaves_file = True
        items: list[tuple[str, tuple[Path, ...]]] = []
        for year in _DESIGN_YEARS:
            for month in range(1, 13):
                ym = f"{year:04d}-{month:02d}"
                d_periods = [f"{ym}-{day:02d}" for day in range(1, len(daily_keys(symbol, year, month)) + 1)]
                has_monthly = ym in log_state.finished
                has_any_daily = any(dp in log_state.finished for dp in d_periods)
                if has_monthly and (ym in log_state.unordered_months or has_any_daily):
                    raise RefusalError("conflicting_log", log_path.name, "conflicting monthly and daily entries")
                if has_any_daily and ym not in log_state.unordered_months:
                    raise RefusalError("conflicting_log", log_path.name, "daily entries without month_unordered")
                items.extend((p, _period_paths(coin_data_dir, symbol, p)) for p in (ym, *d_periods))
        take_over(
            items,
            log_state.finished,
            lambda period, entry: _verify_finished_pair(coin_data_dir, symbol, period, entry),
        )
        coin_data_dir.mkdir(exist_ok=True)

        for year in _DESIGN_YEARS:
            for month in range(1, 13):
                ym = f"{year:04d}-{month:02d}"
                step = f"month {ym}"
                m_key = f"{AGG_MONTHLY_PREFIX}{symbol}/{symbol}-aggTrades-{ym}.zip"
                d_keys = daily_keys(symbol, year, month)
                d_periods = [f"{ym}-{day:02d}" for day in range(1, len(d_keys) + 1)]

                if ym in log_state.finished or all(dp in log_state.finished for dp in d_periods):
                    cadence = "monthly" if ym in log_state.finished else "daily"
                    n_files = 1 if cadence == "monthly" else len(d_periods)
                    _log({"event": "month_taken_over", "period": ym, "cadence": cadence, "files": n_files})
                    out.write(f"taken_over {ym} {cadence} files={n_files}\n")
                    out.flush()
                    continue

                if ym not in log_state.unordered_months:
                    monthly_allowed = frozenset((m_key, f"{m_key}.CHECKSUM"))
                    try:
                        _pull_one(m_key, ym, "monthly", monthly_allowed)
                        continue
                    except UnorderedInput:
                        _log({"event": "month_unordered", "period": ym, "source_name": m_key.rsplit("/", 1)[-1]})

                daily_allowed = frozenset(d_keys) | frozenset(f"{k}.CHECKSUM" for k in d_keys)
                for d_key, dp in zip(d_keys, d_periods, strict=True):
                    if dp in log_state.finished:
                        continue
                    _pull_one(d_key, dp, "daily", daily_allowed)

        step = "closing"
        _log({"event": "stop", "kind": "done", "reason": "ok"})
        out.write(f"pull {symbol} starts={starts_count} retries={retries_count}\n")
        out.flush()
        return 0
    except SpaceError as exc:
        _stop("no_space", exc.file_name)
        _say(err, f"STOPPED pull {step} no_space: {exc.file_name}")
        return 4
    except RetriesExhausted:
        _stop("cut", current_file)
        _say(err, f"CUT pull {step} retries_exhausted: {current_file}")
        return 5
    except RefusalError as exc:
        note = ""
        if leaves_file:
            with suppress(Exception):
                write_refusal(refusal_path, symbol=symbol, file_name=exc.file_name, rule=exc.rule, when=clock())
            if not _present(refusal_path):
                note = " (refusal file not written)"
        _stop("refusal", exc.rule)
        _say(err, f"REFUSED pull {step} {_cause(exc)}{note}")
        return 2
    except Exception as exc:
        if _has_space_errno(exc):
            _stop("no_space", current_file)
            _say(err, f"STOPPED pull {step} no_space: {current_file or type(exc).__name__}")
            return 4
        _stop("error", type(exc).__name__)
        _say(err, f"STOPPED pull {step} {type(exc).__name__}")
        return 1
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


def _module_sha256s(modules: tuple[tuple[str, Any], ...]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for name, mod in modules:
        mod_file = getattr(mod, "__file__", None)
        if mod_file is None:
            raise RefusalError("missing_module_file", name, f"no __file__ for {name}")
        hashes[name] = _sha256_file(Path(mod_file))
    return hashes


def run_score(
    *,
    record_path: Path,
    data_dir: Path,
    out_dir: Path,
    spec_sha256: str,
    code_commit: str,
    post_seed: int,
    first_hour: int = 0,
    last_hour: int = HOURS_IN_DESIGN - 1,
    partial: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    stdout: Any = None,
    status: RunStatus | None = None,
) -> bool:
    """Run all pre-checks, record `started.json`, score all ten coins, and write `scored.json`.

    Returns False when a line could not be printed. After the start a failure to print never stops the work.
    """
    out = sys.stdout if stdout is None else stdout
    status = RunStatus() if status is None else status
    started_path = out_dir / "started.json"
    mark_path = data_dir / "score-started.json"
    for start_file in (mark_path, started_path):
        with suppress(OSError):
            status.spent = status.spent or _present(start_file)

    def _print(line: str) -> None:
        try:
            out.write(f"{line}\n")
            out.flush()
        except (OSError, ValueError):
            status.print_failed = True

    if spec_sha256 != SPEC_SHA256:
        raise RefusalError("bad_spec_sha256", "spec", "spec_sha256 mismatch")
    if _COMMIT_RE.fullmatch(code_commit) is None:
        raise RefusalError("bad_code_commit", "commit", "code_commit must be 40 hex chars")
    if np.__version__ != EXPECTED_NUMPY_VERSION:
        raise RefusalError("bad_numpy_version", "numpy", "unexpected numpy version")
    if not out_dir.is_dir():
        raise RefusalError("missing_out_dir", out_dir.name, "output directory does not exist")
    if any(out_dir.iterdir()):
        raise RefusalError("out_dir_not_empty", out_dir.name, "output directory is not empty")
    if not data_dir.is_dir():
        raise RefusalError("missing_data_dir", data_dir.name, "data directory does not exist")

    symbols = load_coins(record_path)
    lock_fds: list[int] = []
    try:
        status.step = "pre-check"
        for sym in symbols:
            lock_path = data_dir / f".pull-{sym}.lock"
            fd = take_lock(lock_path)
            if fd is None:
                raise RefusalError("pull_running", lock_path.name, "pull lock held")
            lock_fds.append(fd)

        if _present(mark_path):
            status.spent = True
            raise RefusalError("start_mark_exists", mark_path.name, "score start mark already exists")

        record_sha256 = _sha256_bytes(record_path.read_bytes())

        for sym in symbols:
            ref_path = data_dir / f"refused-{sym}.json"
            if _present(ref_path):
                raise RefusalError("refusal_file_exists", ref_path.name, "refusal file exists")

        code_hashes = _module_sha256s(
            (
                ("aggtrades.py", aggtrades),
                ("fillorders.py", fillorders),
                ("fillfigures.py", fillfigures),
                ("fillrun.py", sys.modules[__name__]),
            )
        )

        pull_info: dict[str, dict[str, Any]] = {}
        files_by_coin: dict[str, list[Path]] = {}
        sources: list[dict[str, Any]] = []

        for sym in symbols:
            status.step = f"pre-check {sym}"
            log_path = data_dir / f"pull-{sym}.jsonl"
            if not log_path.is_file() or log_path.is_symlink():
                raise RefusalError("missing_pull_log", log_path.name, "pull log missing")
            log_state = read_jsonl_log(log_path, allow_truncated_tail=False)
            pull_info[sym] = {
                "starts": log_state.starts,
                "retries": len(log_state.retries),
                "retry_details": log_state.retries,
                "log_sha256": _sha256_file(log_path),
                "truncated_lines": log_state.truncated_lines,
            }

            coin_paths = coin_files(data_dir / sym, sym)
            files_by_coin[sym] = coin_paths
            seen_periods: set[str] = set()
            for pq_path in coin_paths:
                manifest, _m_sym = _load_and_check_manifest(pq_path, sym)
                for req_key in _SOURCE_KEYS:
                    if req_key not in manifest:
                        raise RefusalError("bad_manifest", pq_path.with_suffix(".json").name, f"missing {req_key}")
                period = parse_source_name(manifest["source_name"]).period
                if period not in log_state.finished:
                    raise RefusalError("not_in_pull_log", pq_path.name, "period not finished in pull log")
                logged_sha = log_state.finished[period].get("output_sha256")
                if not isinstance(logged_sha, str) or logged_sha != manifest["output_sha256"]:
                    raise RefusalError(
                        "pull_log_sha256_mismatch", pq_path.name, "pull log output_sha256 differs from manifest"
                    )
                seen_periods.add(period)
                source_entry = {key: manifest[key] for key in _SOURCE_KEYS}
                try:
                    _json_bytes(source_entry)
                except ValueError as exc:
                    raise RefusalError(
                        "bad_manifest", pq_path.with_suffix(".json").name, "source entry is not valid JSON"
                    ) from exc
                sources.append(source_entry)
            if set(log_state.finished) - seen_periods:
                raise RefusalError(
                    "pull_log_extra_period", log_path.name, "pull log names finished period without file"
                )

        status.step = "pre-check"
        if shutil.disk_usage(out_dir).free < MIN_OUT_FREE_BYTES:
            raise RefusalError("out_space", out_dir.name, "not enough free space for the output")

        # Everything the data can stop is found here: hash, schema, row count, nulls, years and rising ids.
        # Nothing is computed from the rows, kept or printed.
        for sym in symbols:
            status.step = f"pre-check {sym}"
            for _chunk in iter_rows(files_by_coin[sym], symbol=sym):
                pass
        status.step = "pre-check"
        if shutil.disk_usage(out_dir).free < MIN_OUT_FREE_BYTES:
            raise RefusalError("out_space", out_dir.name, "not enough free space for the output")

        started_dt = clock().astimezone(UTC)
        started_iso = started_dt.isoformat()
        out_text = str(out_dir.resolve())
        # Under the ten locks the mark was not there, so from here on a mark is this command's own.
        own_mark = True
        # The start counts as spent until a look at the files has shown that neither is there.
        status.spent = True
        try:
            try:
                _write_exclusive_json(
                    mark_path,
                    {
                        "time": started_iso,
                        "commit": code_commit,
                        "spec_sha256": spec_sha256,
                        "out_dir": out_text,
                    },
                    readonly=True,
                )
            except RefusalError as exc:
                if exc.rule == "output_exists":
                    own_mark = False
                    raise RefusalError("start_mark_exists", mark_path.name, "score start mark already exists") from exc
                raise
            _sync_dir(data_dir)
            _write_exclusive_json(
                started_path,
                {
                    "time": started_iso,
                    "commit": code_commit,
                    "spec_sha256": spec_sha256,
                },
                readonly=True,
            )
        except BaseException:
            if own_mark and not _present(started_path):
                _quiet_unlink(mark_path)
                with suppress(OSError):
                    _sync_dir(data_dir)
            raise
        finally:
            with suppress(OSError):
                status.spent = _present(mark_path) or _present(started_path)
        status.step = "started"
        _sync_dir(out_dir)

        written_files: list[dict[str, Any]] = []
        for coin_idx, sym in enumerate(symbols):
            status.step = f"scoring {sym}"
            c_paths = files_by_coin[sym]
            if not partial and first_hour == 0 and last_hour == HOURS_IN_DESIGN - 1:
                co = score_coin(c_paths, symbol=sym, coin_index=coin_idx, seed=post_seed)
                check_posting_times(co.orders, seed=post_seed, coin_index=coin_idx)
            else:
                co = score_coin(
                    c_paths,
                    symbol=sym,
                    coin_index=coin_idx,
                    seed=post_seed,
                    first_hour=first_hour,
                    last_hour=last_hour,
                    partial=partial,
                )
                check_posting_times(
                    co.orders,
                    seed=post_seed,
                    coin_index=coin_idx,
                    first_hour=first_hour,
                    last_hour=last_hour,
                )

            orders_name = f"orders-{sym}.parquet"
            buf = pa.BufferOutputStream()
            pq.write_table(co.orders, buf, compression="zstd")
            order_bytes = buf.getvalue().to_pybytes()
            _write_exclusive_bytes(out_dir / orders_name, order_bytes, readonly=True)
            written_files.append({"name": orders_name, "bytes": len(order_bytes), "sha256": _sha256_bytes(order_bytes)})

            stream_name = f"stream-{sym}.json"
            stream_bytes, stream_sha = _write_exclusive_json(out_dir / stream_name, asdict(co.stream), readonly=True)
            written_files.append({"name": stream_name, "bytes": stream_bytes, "sha256": stream_sha})

            _sync_dir(out_dir)
            _print(sym)

        status.step = "closing"
        ended_dt = clock().astimezone(UTC)
        scored_payload = {
            "files": written_files,
            "sources": sources,
            "pull": pull_info,
            "symbols": list(symbols),
            "code": {
                "commit": code_commit,
                "modules": code_hashes,
            },
            "spec_sha256": spec_sha256,
            "record_sha256": record_sha256,
            "versions": {
                "python": platform.python_version(),
                "numpy": np.__version__,
                "pyarrow": pa.__version__,
            },
            "started_at": started_dt.isoformat(),
            "ended_at": ended_dt.isoformat(),
        }
        _scored_bytes, scored_sha = _write_exclusive_json(out_dir / "scored.json", scored_payload, readonly=True)
        _sync_dir(out_dir)
        _print(
            f"scored.json {scored_sha} - The order tables hold losses. "
            "Do not open them before figures has run, and after a not valid measurement only on the owner's word."
        )
        return not status.print_failed
    finally:
        for fd in lock_fds:
            with suppress(OSError):
                os.close(fd)


def _read_known_limits(spec_path: Path) -> list[str]:
    """The non-empty lines of section 13 of the signed spec, unchanged."""
    raw = spec_path.read_bytes()
    if _sha256_bytes(raw) != SPEC_SHA256:
        raise RefusalError("spec_sha256_mismatch", spec_path.name, "spec file sha256 mismatch")
    lines = raw.decode("utf-8").splitlines()
    if _SPEC_SECTION_13_HEADING in lines:
        first = lines.index(_SPEC_SECTION_13_HEADING) + 1
        for end in range(first, len(lines)):
            if lines[end].startswith(_SPEC_SECTION_14_PREFIX):
                return [line for line in lines[first:end] if line.strip()]
    raise RefusalError("missing_spec_heading", spec_path.name, "section 13 or 14 heading missing")


def _reconstruct_stream_summary(raw: Any, file_name: str) -> StreamSummary:
    if not isinstance(raw, dict):
        raise RefusalError("bad_stream", file_name, "stream summary must be an object")

    def _req_int(obj: dict[str, Any], key: str) -> int:
        val = obj.get(key)
        if not _is_int(val):
            raise RefusalError("bad_stream", file_name, f"invalid integer field {key}")
        return val

    def _opt_int(obj: dict[str, Any], key: str) -> int | None:
        val = obj.get(key)
        if val is None:
            return None
        if not _is_int(val):
            raise RefusalError("bad_stream", file_name, f"invalid optional integer field {key}")
        return val

    dt_raw = raw.get("dt_distribution")
    if not isinstance(dt_raw, dict):
        raise RefusalError("bad_stream", file_name, "dt_distribution must be an object")
    longest_raw = dt_raw.get("longest")
    if not isinstance(longest_raw, list):
        raise RefusalError("bad_stream", file_name, "longest must be a list")

    longest_items: list[LongestInterval] = []
    for item in longest_raw:
        if not isinstance(item, dict):
            raise RefusalError("bad_stream", file_name, "longest item must be an object")
        longest_items.append(LongestInterval(dt_ms=_req_int(item, "dt_ms"), end_rt=_req_int(item, "end_rt")))

    dt_dist = RtDiffDistribution(
        count=_req_int(dt_raw, "count"),
        p50=_opt_int(dt_raw, "p50"),
        p90=_opt_int(dt_raw, "p90"),
        p99=_opt_int(dt_raw, "p99"),
        p99_9=_opt_int(dt_raw, "p99_9"),
        p99_99=_opt_int(dt_raw, "p99_99"),
        longest=tuple(longest_items),
    )
    return StreamSummary(
        rows=_req_int(raw, "rows"),
        gap_rows=_req_int(raw, "gap_rows"),
        missing_ids=_req_int(raw, "missing_ids"),
        rows_rt_above_t=_req_int(raw, "rows_rt_above_t"),
        dt_distribution=dt_dist,
    )


def run_figures(
    *,
    out_dir: Path,
    scored_sha256: str,
    report_dir: Path,
    code_commit: str,
    spec_path: Path,
    boot_seed: int,
    min_fills: int | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    status: RunStatus | None = None,
) -> str:
    """Verify `scored.json` and the 20 scored files, run `measure`, write `withheld.json` if invalid, return JSON."""
    status = RunStatus() if status is None else status
    if _SHA256_RE.fullmatch(scored_sha256) is None:
        raise RefusalError("bad_scored_sha256", "scored.json", "scored_sha256 must be 64 hex chars")
    if _COMMIT_RE.fullmatch(code_commit) is None:
        raise RefusalError("bad_code_commit", "commit", "code_commit must be 40 hex chars")
    if np.__version__ != EXPECTED_NUMPY_VERSION:
        raise RefusalError("bad_numpy_version", "numpy", "unexpected numpy version")
    if not out_dir.is_dir():
        raise RefusalError("missing_out_dir", out_dir.name, "output directory does not exist")
    if not report_dir.is_dir():
        raise RefusalError("missing_report_dir", report_dir.name, "report directory does not exist")
    known_limits = _read_known_limits(spec_path)

    for entry in report_dir.iterdir():
        if entry.name != "check.json" or entry.is_symlink() or not entry.is_file():
            raise RefusalError("unexpected_report_entry", entry.name, "unexpected entry in report folder")

    code_hashes = _module_sha256s(
        (
            ("fillfigures.py", fillfigures),
            ("fillrun.py", sys.modules[__name__]),
        )
    )

    status.step = "verify"
    scored_path = out_dir / "scored.json"
    if scored_path.is_symlink() or not scored_path.is_file():
        raise RefusalError("missing_scored", "scored.json", "scored.json missing")
    scored_bytes = scored_path.read_bytes()
    if _sha256_bytes(scored_bytes) != scored_sha256:
        raise RefusalError("scored_sha256_mismatch", "scored.json", "scored.json sha256 mismatch")

    try:
        scored_data = json.loads(scored_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError("bad_scored_json", "scored.json", "scored.json is not valid JSON") from exc

    if not isinstance(scored_data, dict):
        raise RefusalError("bad_scored_json", "scored.json", "scored.json must be an object")

    symbols = scored_data.get("symbols")
    if not isinstance(symbols, list) or len(symbols) != _N_COINS:
        raise RefusalError("bad_scored_symbols", "scored.json", "symbols must have 10 entries")
    for sym in symbols:
        _validate_symbol(sym)
    for idx in range(_N_COINS - 1):
        if symbols[idx] >= symbols[idx + 1]:
            raise RefusalError("bad_scored_symbols", "scored.json", "symbols must strictly rise")

    files_meta = scored_data.get("files")
    if not isinstance(files_meta, list) or len(files_meta) != 2 * _N_COINS:
        raise RefusalError("bad_scored_files", "scored.json", "files must have 20 entries")

    by_name: dict[str, dict[str, Any]] = {}
    for entry in files_meta:
        if not isinstance(entry, dict):
            raise RefusalError("bad_scored_files", "scored.json", "file entry must be an object")
        name = entry.get("name")
        size = entry.get("bytes")
        sha = entry.get("sha256")
        if (
            not isinstance(name, str)
            or not _is_int(size)
            or size < 0
            or not isinstance(sha, str)
            or _SHA256_RE.fullmatch(sha) is None
            or name in by_name
        ):
            raise RefusalError("bad_scored_files", "scored.json", "invalid file entry in scored.json")
        by_name[name] = entry

    coins: list[tuple[str, CoinOrders]] = []
    for sym in symbols:
        orders_name = f"orders-{sym}.parquet"
        stream_name = f"stream-{sym}.json"
        if orders_name not in by_name or stream_name not in by_name:
            raise RefusalError("missing_file_entry", orders_name, "missing expected file entry in scored.json")

        o_meta = by_name[orders_name]
        o_path = out_dir / orders_name
        if o_path.is_symlink() or not o_path.is_file():
            raise RefusalError("missing_orders_file", orders_name, "orders file missing")
        o_bytes = o_path.read_bytes()
        if len(o_bytes) != o_meta["bytes"] or _sha256_bytes(o_bytes) != o_meta["sha256"]:
            raise RefusalError("orders_sha256_mismatch", orders_name, "orders file hash or size mismatch")
        try:
            o_table = pq.read_table(io.BytesIO(o_bytes))
        except (pa.ArrowException, OSError) as exc:
            raise RefusalError("bad_orders_parquet", orders_name, "cannot parse orders parquet") from exc
        if o_table.schema != _ORDERS_SCHEMA:
            raise RefusalError("bad_orders_schema", orders_name, "unexpected orders parquet schema")

        s_meta = by_name[stream_name]
        s_path = out_dir / stream_name
        if s_path.is_symlink() or not s_path.is_file():
            raise RefusalError("missing_stream_file", stream_name, "stream file missing")
        s_bytes = s_path.read_bytes()
        if len(s_bytes) != s_meta["bytes"] or _sha256_bytes(s_bytes) != s_meta["sha256"]:
            raise RefusalError("stream_sha256_mismatch", stream_name, "stream file hash or size mismatch")
        try:
            s_raw = json.loads(s_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RefusalError("bad_stream_json", stream_name, "cannot parse stream json") from exc
        stream = _reconstruct_stream_summary(s_raw, stream_name)
        coins.append((sym, CoinOrders(orders=o_table, stream=stream)))

    status.step = "measure"
    if min_fills is None:
        meas = measure(coins, boot_seed=boot_seed)
    else:
        meas = measure(coins, boot_seed=boot_seed, min_fills=min_fills)

    status.step = "record"
    withheld_file_meta: dict[str, Any] | None = None
    withheld_note: str | None = None
    if not meas.result["valid"]:
        if meas.withheld is None:
            raise RefusalError("missing_withheld", "withheld.json", "invalid measurement lacked withheld payload")
        _w_bytes, w_sha = _write_exclusive_json(report_dir / "withheld.json", meas.withheld, readonly=True)
        # No size: it would show whether the exact path decided, and so how near the figure is to the line.
        withheld_file_meta = {"name": "withheld.json", "sha256": w_sha}
        withheld_note = _WITHHELD_NOTE

    record = {
        "code": {
            "commit": code_commit,
            "modules": code_hashes,
        },
        "known_limits": known_limits,
        "result": meas.result,
        "scored": scored_data,
        "scored_sha256": scored_sha256,
        "time": clock().astimezone(UTC).isoformat(),
        "versions": {
            "numpy": np.__version__,
            "pyarrow": pa.__version__,
            "python": platform.python_version(),
        },
        "withheld_file": withheld_file_meta,
        "withheld_note": withheld_note,
    }
    return _json_bytes(record).decode("ascii")


class _Parser(argparse.ArgumentParser):
    """Reports a bad command line without repeating what was typed."""

    def error(self, message: str) -> NoReturn:
        self.exit(64, "STOPPED: bad command line\n")


def _non_negative_int(value: str) -> int:
    if not value.isascii() or not value.isdigit():
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return int(value)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `pull`, `score`, and `figures`."""
    parser = _Parser(prog="fillrun")
    subparsers = parser.add_subparsers(dest="command", required=True)

    pull_cmd = subparsers.add_parser("pull")
    pull_cmd.add_argument("--record", required=True, type=Path, dest="record_path")
    pull_cmd.add_argument("--data", required=True, type=Path, dest="data_dir")
    pull_cmd.add_argument("--scratch", required=True, type=Path, dest="scratch_dir")
    pull_cmd.add_argument("--min-free-bytes", required=True, type=_non_negative_int, dest="min_free_bytes")
    pull_cmd.add_argument("--symbol", required=True, dest="symbol")

    score_cmd = subparsers.add_parser("score")
    score_cmd.add_argument("--record", required=True, type=Path, dest="record_path")
    score_cmd.add_argument("--data", required=True, type=Path, dest="data_dir")
    score_cmd.add_argument("--out", required=True, type=Path, dest="out_dir")
    score_cmd.add_argument("--spec-sha256", required=True, dest="spec_sha256")
    score_cmd.add_argument("--code-commit", required=True, dest="code_commit")

    fig_cmd = subparsers.add_parser("figures")
    fig_cmd.add_argument("--out", required=True, type=Path, dest="out_dir")
    fig_cmd.add_argument("--scored-sha256", required=True, dest="scored_sha256")
    fig_cmd.add_argument("--report", required=True, type=Path, dest="report_dir")
    fig_cmd.add_argument("--code-commit", required=True, dest="code_commit")
    fig_cmd.add_argument("--spec", required=True, type=Path, dest="spec_path")

    args = parser.parse_args(argv)

    if args.command == "pull":
        try:
            code = run_pull(
                record_path=args.record_path,
                data_dir=args.data_dir,
                scratch_dir=args.scratch_dir,
                min_free_bytes=args.min_free_bytes,
                symbol=args.symbol,
            )
        except KeyboardInterrupt as exc:
            _say(sys.stderr, f"STOPPED pull interrupted {type(exc).__name__}")
            return 1
        if code != 0:
            _silence_stdout()
        return code

    if args.command == "score":
        status = RunStatus()
        try:
            printed = run_score(
                record_path=args.record_path,
                data_dir=args.data_dir,
                out_dir=args.out_dir,
                spec_sha256=args.spec_sha256,
                code_commit=args.code_commit,
                post_seed=POST_SEED,
                status=status,
            )
        except (Exception, KeyboardInterrupt) as exc:
            if status.print_failed:
                _silence_stdout()
            spent = "start spent" if status.spent else "start not spent"
            _say(sys.stderr, f"STOPPED score {status.step}, {spent}: {_cause(exc)}")
            return 2
        if not printed:
            _silence_stdout()
            _say(sys.stderr, "scored, output not printed")
            return 1
        return 0

    if args.command == "figures":
        status = RunStatus()
        try:
            record_text = run_figures(
                out_dir=args.out_dir,
                scored_sha256=args.scored_sha256,
                report_dir=args.report_dir,
                code_commit=args.code_commit,
                spec_path=args.spec_path,
                boot_seed=BOOT_SEED,
                status=status,
            )
        except (Exception, KeyboardInterrupt) as exc:
            _say(sys.stderr, f"STOPPED figures {status.step} {_cause(exc)}")
            return 2

        try:
            sys.stdout.write(record_text)
            sys.stdout.flush()
        except (OSError, ValueError) as exc:
            _silence_stdout()
            _say(sys.stderr, f"STOPPED figures print {type(exc).__name__}")
            return 1
        return 0

    return 64


if __name__ == "__main__":
    raise SystemExit(main())
