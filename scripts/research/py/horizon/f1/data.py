"""Guarded readers of the quote tape for the horizon-f1 lock (rule 1).
Every read of the study goes through this module.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import io
import json
import math
import re
import zlib
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from horizon.f1 import lock

__all__ = [
    "FILE_RE",
    "GuardError",
    "PRINT_CARRY_MS",
    "MISSING_TIME",
    "PatternRows",
    "PrintRows",
    "QUOTE_STREAMS",
    "QuoteRows",
    "ReadLog",
    "StreamFile",
    "TRADE_STREAM",
    "day_start_ms",
    "gap_seconds",
    "gap_spans",
    "is_present",
    "iter_lines",
    "read_gap_lines",
    "read_pattern_day",
    "read_pattern_prints",
    "read_print_day",
    "read_quote_day",
    "sha256_file",
    "span_dates",
    "stream_files",
    "stream_like_names",
]


class GuardError(RuntimeError):
    """A guard of the lock refused a read."""


QUOTE_STREAMS = ("lighter-100ms", "binance-100ms")
TRADE_STREAM = "lighter-trades"
PRINT_CARRY_MS = max(*lock.FLOW_WINDOWS_MS, lock.LIQ_WINDOW_MS)  # the longest look-back of a print feature
MISSING_TIME = -1
FILE_RE = re.compile(r"^(?P<stream>[a-z0-9-]+)-(?P<hour>\d\d)(?:\.part(?P<part>\d+))?\.jsonl\.gz$")

assert QUOTE_STREAMS + (TRADE_STREAM,) == lock.STREAMS


def day_start_ms(day: dt.date) -> int:
    """UTC midnight of the day in ms."""
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)


def span_dates() -> tuple[dt.date, ...]:
    """lock.READ_FIRST_DATE .. lock.HARD_LAST_DATE inclusive, date order."""
    n_days = (lock.HARD_LAST_DATE - lock.READ_FIRST_DATE).days + 1
    return tuple(lock.READ_FIRST_DATE + dt.timedelta(days=i) for i in range(n_days))


def sha256_file(path: Path) -> str:
    """1 MB chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class StreamFile:
    day: dt.date
    stream: str
    hour: int
    part: int
    name: str
    path: Path

    @property
    def rel(self) -> str:
        return f"{self.day.isoformat()}/{self.name}"


def stream_files(tape: Path, day: dt.date, stream: str) -> list[StreamFile]:
    """R1.1: the published files of one stream in the day folder tape/YYYY-MM-DD, sorted by (hour, part, name).
    A name counts only when FILE_RE matches it fully, its stream group equals `stream` exactly, and its hour is
    00 to 23. Anything else (.tmp, .crashed-*, .failed-*, other streams, hour 24+) is left out. A missing folder
    gives []. `stream` must be one of lock.STREAMS, otherwise GuardError."""
    if stream not in lock.STREAMS:
        raise GuardError(f"unknown stream {stream}")
    day_folder = Path(tape) / day.isoformat()
    if not day_folder.is_dir():
        return []
    found: list[StreamFile] = []
    for entry in day_folder.iterdir():
        m = FILE_RE.match(entry.name)
        if not m or m.group("stream") != stream:
            continue
        hour = int(m.group("hour"))
        if not (0 <= hour <= 23):
            continue
        part = int(m.group("part")) if m.group("part") else 1
        found.append(
            StreamFile(
                day=day,
                stream=stream,
                hour=hour,
                part=part,
                name=entry.name,
                path=entry,
            )
        )
    found.sort(key=lambda f: (f.hour, f.part, f.name))
    return found


def stream_like_names(tape: Path, day: dt.date) -> list[str]:
    """R1.10 (used by a later task): every file name in the day folder that starts with one of lock.STREAMS followed
    by "-", sorted. It includes unpublished names such as "lighter-100ms-05.jsonl.gz.1795.tmp"."""
    day_folder = Path(tape) / day.isoformat()
    if not day_folder.is_dir():
        return []
    prefixes = tuple(f"{s}-" for s in lock.STREAMS)
    names = [entry.name for entry in day_folder.iterdir() if entry.name.startswith(prefixes)]
    names.sort()
    return names


@dataclass
class ReadLog:
    counts: Counter = field(default_factory=Counter)
    truncated: list[str] = field(default_factory=list)
    files: dict[str, int] = field(default_factory=dict)


def _int_not_bool(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _pos(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def is_present(row: dict) -> bool:
    """R1.4, exactly: row.get("ok") is True; bid, ask, bidSz, askSz each an int or float that is not a bool, finite
    and > 0; bid < ask; st and recv each an int that is not a bool; st - recv <= lock.STALE_ROW_MS (signed)."""
    if row.get("ok") is not True:
        return False
    bid = row.get("bid")
    ask = row.get("ask")
    bid_sz = row.get("bidSz")
    ask_sz = row.get("askSz")
    if not (_pos(bid) and _pos(ask) and _pos(bid_sz) and _pos(ask_sz)):
        return False
    if not (bid < ask):
        return False
    st = row.get("st")
    recv = row.get("recv")
    if not (_int_not_bool(st) and _int_not_bool(recv)):
        return False
    return st - recv <= lock.STALE_ROW_MS


def iter_lines(file: StreamFile, log: ReadLog, sha256: str | None = None) -> Iterator[dict]:
    """R1.3 and R1.7. Opens file.path with gzip.open(path, "rb") and yields each line that parses to a dict.
    With `sha256` (the span readers) the file's bytes are read ONCE, their sha256 is compared with it (GuardError,
    nothing parsed and nothing counted) and the lines are parsed from those same bytes, so a file replaced between
    the check and the parse cannot be read.
    A line that is empty after strip() is skipped and not counted. Every other line that parses adds 1 to this
    file's entry in log.files. A parsed line that is not a dict adds 1 to log.counts["non_object_lines"] and is not
    yielded. A line that does not parse (ValueError from json.loads), or a read error (EOFError, OSError,
    zlib.error) at any point, ends the file: file.rel is appended to log.truncated and the generator returns
    normally. log.files[file.rel] is set (to 0 at least) even when the file yields nothing."""
    rel = file.rel
    source: Path | io.BytesIO = file.path
    if sha256 is not None:
        blob = Path(file.path).read_bytes()
        if hashlib.sha256(blob).hexdigest() != sha256:
            raise GuardError(f"sha256 mismatch for {rel}")
        source = io.BytesIO(blob)
    log.files.setdefault(rel, 0)
    try:
        with gzip.open(source, "rb") as fh:
            while True:
                try:
                    line = fh.readline()
                except (EOFError, OSError, zlib.error):
                    log.truncated.append(rel)
                    return
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except ValueError:
                    log.truncated.append(rel)
                    return
                log.files[rel] += 1
                if isinstance(obj, dict):
                    yield obj
                else:
                    log.counts["non_object_lines"] += 1
    except (EOFError, OSError, zlib.error):
        log.truncated.append(rel)
        return


@dataclass
class QuoteRows:
    """The rows of one stream and coin that claim a tick (R1.3), in read order, duplicates included."""

    t: np.ndarray
    st: np.ndarray
    exch: np.ndarray
    recv: np.ndarray
    present: np.ndarray
    bid: np.ndarray
    ask: np.ndarray
    bid_sz: np.ndarray
    ask_sz: np.ndarray
    rt100: np.ndarray


def _parse_quote_files(
    files: list[StreamFile],
    day: dt.date,
    log: ReadLog,
    expect: Mapping[str, str] | None = None,
) -> dict[str, QuoteRows]:
    d0 = day_start_ms(day)
    d1 = d0 + lock.DAY_MS
    chunks: dict[str, list[QuoteRows]] = {c: [] for c in lock.COINS}

    for sf in files:
        per_coin_t: dict[str, list[int]] = {c: [] for c in lock.COINS}
        per_coin_st: dict[str, list[int]] = {c: [] for c in lock.COINS}
        per_coin_exch: dict[str, list[int]] = {c: [] for c in lock.COINS}
        per_coin_recv: dict[str, list[int]] = {c: [] for c in lock.COINS}
        per_coin_pres: dict[str, list[bool]] = {c: [] for c in lock.COINS}
        per_coin_bid: dict[str, list[float]] = {c: [] for c in lock.COINS}
        per_coin_ask: dict[str, list[float]] = {c: [] for c in lock.COINS}
        per_coin_bid_sz: dict[str, list[float]] = {c: [] for c in lock.COINS}
        per_coin_ask_sz: dict[str, list[float]] = {c: [] for c in lock.COINS}
        per_coin_rt100: dict[str, list[float]] = {c: [] for c in lock.COINS}

        for row in iter_lines(sf, log, None if expect is None else expect[sf.rel]):
            coin = row.get("coin")
            if coin not in lock.COINS:
                continue
            t = row.get("t")
            st = row.get("st")
            if not (_int_not_bool(t) and _int_not_bool(st) and t % lock.TICK_MS == 0):
                log.counts["quote_rows_without_tick"] += 1
                continue
            if not (d0 <= t < d1):
                log.counts["quote_rows_outside_day"] += 1
                continue

            pres = is_present(row)
            exch = row.get("exch")
            recv = row.get("recv")
            exch_val = exch if _int_not_bool(exch) else MISSING_TIME
            recv_val = recv if _int_not_bool(recv) else MISSING_TIME

            if pres:
                bid_val = float(row.get("bid"))
                ask_val = float(row.get("ask"))
                bid_sz_val = float(row.get("bidSz"))
                ask_sz_val = float(row.get("askSz"))
                rt = row.get("rt100")
                rt_val = (
                    float(rt)
                    if (isinstance(rt, (int, float)) and not isinstance(rt, bool) and math.isfinite(rt))
                    else float("nan")
                )
            else:
                bid_val = float("nan")
                ask_val = float("nan")
                bid_sz_val = float("nan")
                ask_sz_val = float("nan")
                rt_val = float("nan")

            per_coin_t[coin].append(t)
            per_coin_st[coin].append(st)
            per_coin_exch[coin].append(exch_val)
            per_coin_recv[coin].append(recv_val)
            per_coin_pres[coin].append(pres)
            per_coin_bid[coin].append(bid_val)
            per_coin_ask[coin].append(ask_val)
            per_coin_bid_sz[coin].append(bid_sz_val)
            per_coin_ask_sz[coin].append(ask_sz_val)
            per_coin_rt100[coin].append(rt_val)

        for c in lock.COINS:
            if per_coin_t[c]:
                chunks[c].append(
                    QuoteRows(
                        t=np.asarray(per_coin_t[c], dtype=np.int64),
                        st=np.asarray(per_coin_st[c], dtype=np.int64),
                        exch=np.asarray(per_coin_exch[c], dtype=np.int64),
                        recv=np.asarray(per_coin_recv[c], dtype=np.int64),
                        present=np.asarray(per_coin_pres[c], dtype=bool),
                        bid=np.asarray(per_coin_bid[c], dtype=np.float64),
                        ask=np.asarray(per_coin_ask[c], dtype=np.float64),
                        bid_sz=np.asarray(per_coin_bid_sz[c], dtype=np.float64),
                        ask_sz=np.asarray(per_coin_ask_sz[c], dtype=np.float64),
                        rt100=np.asarray(per_coin_rt100[c], dtype=np.float64),
                    )
                )

    out: dict[str, QuoteRows] = {}
    for c in lock.COINS:
        chk = chunks[c]
        if not chk:
            out[c] = QuoteRows(
                t=np.zeros(0, dtype=np.int64),
                st=np.zeros(0, dtype=np.int64),
                exch=np.zeros(0, dtype=np.int64),
                recv=np.zeros(0, dtype=np.int64),
                present=np.zeros(0, dtype=bool),
                bid=np.zeros(0, dtype=np.float64),
                ask=np.zeros(0, dtype=np.float64),
                bid_sz=np.zeros(0, dtype=np.float64),
                ask_sz=np.zeros(0, dtype=np.float64),
                rt100=np.zeros(0, dtype=np.float64),
            )
        elif len(chk) == 1:
            out[c] = chk[0]
        else:
            out[c] = QuoteRows(
                t=np.concatenate([k.t for k in chk]),
                st=np.concatenate([k.st for k in chk]),
                exch=np.concatenate([k.exch for k in chk]),
                recv=np.concatenate([k.recv for k in chk]),
                present=np.concatenate([k.present for k in chk]),
                bid=np.concatenate([k.bid for k in chk]),
                ask=np.concatenate([k.ask for k in chk]),
                bid_sz=np.concatenate([k.bid_sz for k in chk]),
                ask_sz=np.concatenate([k.ask_sz for k in chk]),
                rt100=np.concatenate([k.rt100 for k in chk]),
            )
    return out


def read_quote_day(
    tape: Path,
    day: dt.date,
    stream: str,
    log: ReadLog,
    expect: Mapping[str, str],
) -> dict[str, QuoteRows]:
    """THE SPAN READER for a quote stream. Guards, each a GuardError: `stream` not in QUOTE_STREAMS; `day` outside
    lock.READ_FIRST_DATE..lock.HARD_LAST_DATE (no override exists); for every file of stream_files(tape, day,
    stream): file.rel missing from `expect`, or sha256_file(file.path) != expect[file.rel] (checked BEFORE the file
    is parsed). Then every line of every file in order (iter_lines): coin = row.get("coin"); a coin not in
    lock.COINS is skipped silently. For a row of one of COINS: t and st must both be ints that are not bools and
    t % lock.TICK_MS == 0, otherwise log.counts["quote_rows_without_tick"] += 1 and the row is dropped. A row whose
    t is outside [day_start_ms(day), day_start_ms(day) + lock.DAY_MS) adds 1 to
    log.counts["quote_rows_outside_day"] and is dropped. Every other row is appended to its coin. Returns one
    QuoteRows per coin of lock.COINS (empty arrays of the right dtype when the coin has no row). Build the numpy
    arrays per FILE (Python lists for one file, converted when the file ends) and concatenate at the end, so memory
    stays bounded."""
    if stream not in QUOTE_STREAMS:
        raise GuardError(f"stream {stream} is not in QUOTE_STREAMS")
    if not (lock.READ_FIRST_DATE <= day <= lock.HARD_LAST_DATE):
        raise GuardError(f"day {day} is outside span {lock.READ_FIRST_DATE}..{lock.HARD_LAST_DATE}")

    files = stream_files(tape, day, stream)
    for f in files:
        if f.rel not in expect:
            raise GuardError(f"expect map missing {f.rel}")
        actual_sha = sha256_file(f.path)
        if actual_sha != expect[f.rel]:
            raise GuardError(f"sha256 mismatch for {f.rel}")

    return _parse_quote_files(files, day, log, expect)


@dataclass
class PatternRows:
    """R9.1: what the pre-span reader returns for one stream and coin. No price and no size."""

    t: np.ndarray
    st: np.ndarray
    exch: np.ndarray
    recv: np.ndarray
    present: np.ndarray


def read_pattern_day(tape: Path, day: dt.date, stream: str, log: ReadLog) -> dict[str, PatternRows]:
    """THE PRE-SPAN READER (R9.1), a separate function: GuardError unless day < lock.READ_FIRST_DATE. Same parsing
    and the same counters as read_quote_day, no `expect`. It must not return, store or log bid, ask, sizes or
    rt100: they are used for is_present alone."""
    if stream not in QUOTE_STREAMS:
        raise GuardError(f"stream {stream} is not in QUOTE_STREAMS")
    if not (day < lock.READ_FIRST_DATE):
        raise GuardError(f"day {day} is not before READ_FIRST_DATE {lock.READ_FIRST_DATE}")

    files = stream_files(tape, day, stream)
    quotes = _parse_quote_files(files, day, log)
    return {
        c: PatternRows(
            t=q.t,
            st=q.st,
            exch=q.exch,
            recv=q.recv,
            present=q.present,
        )
        for c, q in quotes.items()
    }


@dataclass
class PrintRows:
    """The prints of one coin that count (R3.4), in read order."""

    t: np.ndarray
    recv: np.ndarray
    usd: np.ndarray
    buy: np.ndarray
    liq: np.ndarray
    trade: np.ndarray
    fee_class: np.ndarray


def _fee_class(tfee: object) -> int:
    """R8.10: 0 no tfee (key missing, null, or not an int/float), 1 tfee == 0, 2 tfee > 0; a negative tfee is 0."""
    if tfee is None or isinstance(tfee, bool) or not isinstance(tfee, (int, float)) or not math.isfinite(tfee):
        return 0
    if tfee > 0:
        return 2
    if tfee == 0:
        return 1
    return 0


def _parse_print_files(
    files: list[StreamFile],
    day: dt.date,
    log: ReadLog,
    expect: Mapping[str, str] | None = None,
) -> dict[str, PrintRows]:
    d0 = day_start_ms(day)
    d1 = d0 + lock.DAY_MS
    # R1.2: the recorder files a print by its receipt, so the first prints of a folder can belong to the last
    # seconds of the day before. Nothing dated before READ_FIRST_DATE is kept.
    lo = d0 if day <= lock.READ_FIRST_DATE else d0 - PRINT_CARRY_MS
    chunks: dict[str, list[PrintRows]] = {c: [] for c in lock.COINS}

    for sf in files:
        per_coin_t: dict[str, list[int]] = {c: [] for c in lock.COINS}
        per_coin_recv: dict[str, list[int]] = {c: [] for c in lock.COINS}
        per_coin_usd: dict[str, list[float]] = {c: [] for c in lock.COINS}
        per_coin_buy: dict[str, list[bool]] = {c: [] for c in lock.COINS}
        per_coin_liq: dict[str, list[bool]] = {c: [] for c in lock.COINS}
        per_coin_trade: dict[str, list[bool]] = {c: [] for c in lock.COINS}
        per_coin_fee: dict[str, list[int]] = {c: [] for c in lock.COINS}

        for row in iter_lines(sf, log, None if expect is None else expect[sf.rel]):
            coin = row.get("coin")
            if coin not in lock.COINS:
                continue
            t = row.get("t")
            recv = row.get("recv")
            usd = row.get("usd")
            buy = row.get("buy")
            if not (_int_not_bool(t) and _int_not_bool(recv) and _pos(usd) and (buy is True or buy is False)):
                log.counts["prints_ignored"] += 1
                continue
            if not (lo <= t < d1):
                log.counts["prints_outside_day"] += 1
                continue

            row_type = row.get("type")
            per_coin_t[coin].append(t)
            per_coin_recv[coin].append(recv)
            per_coin_usd[coin].append(float(usd))
            per_coin_buy[coin].append(bool(buy))
            per_coin_liq[coin].append(row_type == "liquidation")
            per_coin_trade[coin].append(row_type == "trade")
            per_coin_fee[coin].append(_fee_class(row.get("tfee")))

        for c in lock.COINS:
            if per_coin_t[c]:
                chunks[c].append(
                    PrintRows(
                        t=np.asarray(per_coin_t[c], dtype=np.int64),
                        recv=np.asarray(per_coin_recv[c], dtype=np.int64),
                        usd=np.asarray(per_coin_usd[c], dtype=np.float64),
                        buy=np.asarray(per_coin_buy[c], dtype=bool),
                        liq=np.asarray(per_coin_liq[c], dtype=bool),
                        trade=np.asarray(per_coin_trade[c], dtype=bool),
                        fee_class=np.asarray(per_coin_fee[c], dtype=np.int8),
                    )
                )

    out: dict[str, PrintRows] = {}
    for c in lock.COINS:
        chk = chunks[c]
        if not chk:
            out[c] = PrintRows(
                t=np.zeros(0, dtype=np.int64),
                recv=np.zeros(0, dtype=np.int64),
                usd=np.zeros(0, dtype=np.float64),
                buy=np.zeros(0, dtype=bool),
                liq=np.zeros(0, dtype=bool),
                trade=np.zeros(0, dtype=bool),
                fee_class=np.zeros(0, dtype=np.int8),
            )
        elif len(chk) == 1:
            out[c] = chk[0]
        else:
            out[c] = PrintRows(
                t=np.concatenate([k.t for k in chk]),
                recv=np.concatenate([k.recv for k in chk]),
                usd=np.concatenate([k.usd for k in chk]),
                buy=np.concatenate([k.buy for k in chk]),
                liq=np.concatenate([k.liq for k in chk]),
                trade=np.concatenate([k.trade for k in chk]),
                fee_class=np.concatenate([k.fee_class for k in chk]),
            )
    return out


def read_print_day(
    tape: Path,
    day: dt.date,
    log: ReadLog,
    expect: Mapping[str, str],
) -> dict[str, PrintRows]:
    """THE SPAN READER for lighter-trades, with the same guards as read_quote_day (day in span, expect, sha256).
    A row of one of COINS counts only when t and recv are ints (not bools), usd is an int or float (not bool) that
    is finite and > 0, and buy is exactly True or False; any other row of a COIN adds 1 to
    log.counts["prints_ignored"]. R1.2: a folder holds the prints RECEIVED on its day, so a counted print is kept
    when its t lies in [day start - PRINT_CARRY_MS, day end) (in [day start, day end) for lock.READ_FIRST_DATE:
    nothing dated before it is kept). Any other counted print adds 1 to log.counts["prints_outside_day"] and is
    dropped. Prints are never deduplicated (R1.5)."""
    if not (lock.READ_FIRST_DATE <= day <= lock.HARD_LAST_DATE):
        raise GuardError(f"day {day} is outside span {lock.READ_FIRST_DATE}..{lock.HARD_LAST_DATE}")

    files = stream_files(tape, day, TRADE_STREAM)
    for f in files:
        if f.rel not in expect:
            raise GuardError(f"expect map missing {f.rel}")
        actual_sha = sha256_file(f.path)
        if actual_sha != expect[f.rel]:
            raise GuardError(f"sha256 mismatch for {f.rel}")

    return _parse_print_files(files, day, log, expect)


def read_pattern_prints(tape: Path, day: dt.date, log: ReadLog) -> dict[str, PrintRows]:
    """The pre-span reader for prints (R9.1): GuardError unless day < lock.READ_FIRST_DATE. Same rows as
    read_print_day but usd is replaced by an array of NaN (no size leaves the reader)."""
    if not (day < lock.READ_FIRST_DATE):
        raise GuardError(f"day {day} is not before READ_FIRST_DATE {lock.READ_FIRST_DATE}")

    files = stream_files(tape, day, TRADE_STREAM)
    prints = _parse_print_files(files, day, log)
    return {
        c: PrintRows(
            t=p.t,
            recv=p.recv,
            usd=np.full_like(p.usd, np.nan),
            buy=p.buy,
            liq=p.liq,
            trade=p.trade,
            fee_class=p.fee_class,
        )
        for c, p in prints.items()
    }


def read_gap_lines(path: Path, log: ReadLog) -> list[dict]:
    """The gaps file (plain JSON Lines, not gzip). A blank line is skipped. A line that does not parse or is not a
    dict adds 1 to log.counts["gap_lines_unreadable"] and is skipped (the file is NOT ended). A missing file is a
    GuardError."""
    p = Path(path)
    if not p.is_file():
        raise GuardError(f"gap file {p} does not exist")
    out: list[dict] = []
    with open(p, "rb") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except ValueError:
                log.counts["gap_lines_unreadable"] += 1
                continue
            if isinstance(obj, dict):
                out.append(obj)
            else:
                log.counts["gap_lines_unreadable"] += 1
    return out


def gap_spans(lines: list[dict], coin: str, log: ReadLog | None = None) -> np.ndarray:
    """R2.5: float64 array of shape (n, 2) holding [from, to] of every qualifying line, in file order. A line
    qualifies when line.get("venue") in ("lighter", "tape"), line.get("coin") is None or == coin, and
    line.get("stream") is None or == "lighter-trades". from and to must be ints or floats (not bools), finite,
    with from <= to; a qualifying line that fails this adds 1 to log.counts["gap_lines_ignored"] (when log is
    given) and is left out."""
    spans: list[list[float]] = []
    for line in lines:
        venue = line.get("venue")
        if venue not in ("lighter", "tape"):
            continue
        c = line.get("coin")
        if c is not None and c != coin:
            continue
        stream = line.get("stream")
        if stream not in (None, "lighter-trades"):
            continue

        f = line.get("from")
        to = line.get("to")
        valid_f = isinstance(f, (int, float)) and not isinstance(f, bool) and math.isfinite(f)
        valid_to = isinstance(to, (int, float)) and not isinstance(to, bool) and math.isfinite(to)
        if not (valid_f and valid_to and f <= to):
            if log is not None:
                log.counts["gap_lines_ignored"] += 1
            continue

        spans.append([float(f), float(to)])

    if not spans:
        return np.zeros((0, 2), dtype=np.float64)
    return np.asarray(spans, dtype=np.float64)


def gap_seconds(spans: np.ndarray, day: dt.date) -> np.ndarray:
    """R2.5: bool array of lock.DAY_S. Second k (time t = day_start_ms(day) + 1000 k) is True when some span has
    from <= t and to >= t - lock.GAP_LINE_LOOKBACK_MS. Do it with a difference array: a = max(0, ceil((from - d0)
    / 1000)), b = min(DAY_S - 1, floor((to + GAP_LINE_LOOKBACK_MS - d0) / 1000)), skip when b < a, then cumsum > 0.
    Use math.ceil and math.floor on Python floats."""
    d0 = day_start_ms(day)
    diff = np.zeros(lock.DAY_S + 1, dtype=np.int64)
    for span in spans:
        f_val = float(span[0])
        t_val = float(span[1])
        a = max(0, math.ceil((f_val - d0) / 1000.0))
        b = min(lock.DAY_S - 1, math.floor((t_val + lock.GAP_LINE_LOOKBACK_MS - d0) / 1000.0))
        if b < a:
            continue
        diff[a] += 1
        diff[b + 1] -= 1
    return np.cumsum(diff[: lock.DAY_S]) > 0
