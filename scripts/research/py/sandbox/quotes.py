"""Readers for the CM1 quote files and, through `sandbox.taker_orders`, its trade files. SANDBOX, exploration, no claim.

The readers turn one pulled quote file into the quote in force at each whole second of its day and the quote just
before each of a list of instants. They score nothing and count nothing toward a trial.

A file is opened only through the pull's manifest. A file whose manifest says it holds a row stamped in the sealed span
is never opened. Every other file is hashed against its manifest line before a row is read, and then read in chunks of
rows, so that a quote file of 24 million rows is never held whole. Rows stamped outside the file's day are refused.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, HISTORY_END, HISTORY_END_MS, bars, pulls

QUOTES = "um-bookticker"
FUTURES_TRADES = "um-aggtrades"
SPOT_TRADES = "spot-aggtrades"
CALENDAR_DAYS = (
    "2023-06-15",
    "2023-07-15",
    "2023-08-15",
    "2023-09-15",
    "2023-10-15",
    "2023-11-15",
    "2023-12-15",
    "2024-01-15",
    "2024-02-15",
    "2024-03-15",
)
STRESSED_DAYS = ("2023-10-23", "2024-03-05", "2023-08-17", "2023-10-16", "2024-02-28")  # from the widest day down
MAX_DROPPED = 3  # at least two stressed days stay
SECOND_MS = 1_000
SECONDS = 86_400
STALE_MS = 300_000
CHUNK_ROWS = 2_000_000
HASH_BLOCK = 1_048_576

_DIGITS = frozenset("0123456789")
_HEX_LOWER = frozenset("0123456789abcdef")
_BYTE_ORDER_MARK = chr(0xFEFF)


@dataclass(frozen=True)
class Layout:
    """Where a dataset's files live in the archive and what a file of it looks like."""

    prefix: str
    word: str
    header: str | None
    fields: int


LAYOUTS: dict[str, Layout] = {
    QUOTES: Layout(
        prefix="data/futures/um/daily/bookTicker/",
        word="bookTicker",
        header="update_id,best_bid_price,best_bid_qty,best_ask_price,best_ask_qty,transaction_time,event_time",
        fields=7,
    ),
    FUTURES_TRADES: Layout(
        prefix="data/futures/um/daily/aggTrades/",
        word="aggTrades",
        header="agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker",
        fields=7,
    ),
    SPOT_TRADES: Layout(prefix="data/spot/daily/aggTrades/", word="aggTrades", header=None, fields=8),
}


class SampleError(ValueError):
    """A pull's content or layout is refused."""


class SealedRowsError(SampleError):
    """A row stamped at or after the end of exploration was met inside a file."""


def sample_days(dropped: int) -> tuple[str, ...]:
    """The ten calendar days and the first `5 - dropped` stressed days, ascending."""
    if type(dropped) is not int or not 0 <= dropped <= MAX_DROPPED:
        raise ValueError(f"dropped must be an int from 0 to {MAX_DROPPED}, got {dropped!r}")
    return tuple(sorted((*CALENDAR_DAYS, *STRESSED_DAYS[: len(STRESSED_DAYS) - dropped])))


def day_start_ms(day: str) -> int:
    """The first millisecond of a `YYYY-MM-DD` day, in UTC."""
    moment = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
    return int(moment.timestamp()) * 1000


def second_times(day: str) -> np.ndarray:
    """The `SECONDS` whole-second instants of a day, in epoch ms."""
    return day_start_ms(day) + np.arange(SECONDS, dtype=np.int64) * SECOND_MS


@dataclass(frozen=True)
class SampleFile:
    """One file of a sample pull, as its manifest line states it."""

    dataset: str
    symbol: str
    day: str
    key: str
    path: Path
    sha256: str
    rows: int
    first_time: int | None
    last_time: int | None


@dataclass(frozen=True)
class SamplePull:
    """A validated sample pull folder: its days and its files by symbol, each sorted by day."""

    directory: Path
    dataset: str
    days: tuple[str, ...]
    files: dict[str, tuple[SampleFile, ...]]


def _is_int(value: object) -> bool:
    return type(value) is int


def open_sample_pull(directory: str | Path, dataset: str) -> SamplePull:
    """Open a sample pull folder from `plan.json` and `manifest.jsonl` alone. No zip is opened."""
    if not isinstance(dataset, str) or dataset not in LAYOUTS:
        raise ValueError(f"unknown dataset: {dataset!r}")
    layout = LAYOUTS[dataset]
    root = Path(directory)
    plan_path = root / "plan.json"
    manifest_path = root / "manifest.jsonl"
    if not plan_path.is_file():
        raise FileNotFoundError(str(plan_path))
    if not manifest_path.is_file():
        raise FileNotFoundError(str(manifest_path))

    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise SampleError(f"plan.json is not readable JSON: {exc}") from exc
    if not isinstance(plan, dict):
        raise SampleError("plan.json must be a JSON object")
    if plan.get("dataset") != dataset:
        raise SampleError(f"plan.json dataset is {plan.get('dataset')!r}, asked for {dataset!r}")
    if plan.get("historyEnd") != HISTORY_END:
        raise SampleError(f"plan.json historyEnd must equal {HISTORY_END!r}, got {plan.get('historyEnd')!r}")
    dropped = plan.get("droppedStressed")
    if not _is_int(dropped) or not 0 <= dropped <= MAX_DROPPED:
        raise SampleError(f"plan.json droppedStressed must be an int from 0 to {MAX_DROPPED}, got {dropped!r}")
    days = sample_days(dropped)
    day_list = plan.get("dayList")
    if not isinstance(day_list, list) or day_list != list(days):
        raise SampleError(f"plan.json dayList does not equal the sample days for droppedStressed {dropped}")

    grouped: dict[str, list[SampleFile]] = {}
    seen: set[tuple[str, str]] = set()
    listed: set[str] = set()
    for number, raw_line in enumerate(manifest_path.read_text(encoding="utf-8").splitlines(), start=1):
        text = raw_line.strip()
        if not text:
            continue
        try:
            item = json.loads(text)
        except ValueError as exc:
            raise SampleError(f"manifest.jsonl line {number} is not readable JSON: {exc}") from exc
        if not isinstance(item, dict):
            raise SampleError(f"manifest.jsonl line {number} must be a JSON object")
        key = item.get("key")
        symbol = item.get("symbol")
        period = item.get("period")
        if not isinstance(key, str) or not isinstance(symbol, str) or not isinstance(period, str):
            raise SampleError(f"manifest.jsonl line {number} needs string key, symbol and period")
        try:
            pulls._validate_manifest_key(key)
        except ValueError as exc:
            raise SampleError(f"manifest.jsonl line {number}: {exc}") from exc
        expected_key = f"{layout.prefix}{symbol}/{symbol}-{layout.word}-{period}.zip"
        if key != expected_key:
            raise SampleError(f"manifest.jsonl line {number}: key {key!r} is not {expected_key!r}")
        if period not in days:
            raise SampleError(f"manifest.jsonl line {number}: period {period!r} is not a sample day")
        if (symbol, period) in seen:
            raise SampleError(f"manifest.jsonl line {number}: {symbol} {period} occurs twice")
        seen.add((symbol, period))
        sha = item.get("sha256")
        if not isinstance(sha, str) or len(sha) != 64 or not set(sha) <= _HEX_LOWER:
            raise SampleError(f"manifest.jsonl line {number}: sha256 must be 64 lower-case hex characters")
        rows = item.get("rows")
        if not _is_int(rows) or rows < 0:
            raise SampleError(f"manifest.jsonl line {number}: rows must be an int at or above zero")
        times: list[int | None] = []
        for name in ("firstTime", "lastTime"):
            if name not in item:
                raise SampleError(f"manifest.jsonl line {number}: {name} is missing")
            value = item[name]
            if value is not None and not _is_int(value):
                raise SampleError(f"manifest.jsonl line {number}: {name} must be an int or null")
            times.append(value)
        zip_file = pulls._zip_path(root, key)
        if not zip_file.is_file():
            raise SampleError(f"missing zip listed in manifest: {key}")
        listed.add(key)
        grouped.setdefault(symbol, []).append(
            SampleFile(
                dataset=dataset,
                symbol=symbol,
                day=period,
                key=key,
                path=zip_file,
                sha256=sha,
                rows=rows,
                first_time=times[0],
                last_time=times[1],
            )
        )

    zips_dir = root / "zips"
    if zips_dir.is_dir():
        for path in sorted(zips_dir.rglob("*")):
            if path.is_file() and path.name.endswith(".zip"):
                relative = path.relative_to(zips_dir).as_posix()
                if relative not in listed:
                    raise SampleError(f"zip on disk that the manifest does not list: {relative}")

    files = {symbol: tuple(sorted(entries, key=lambda entry: entry.day)) for symbol, entries in grouped.items()}
    return SamplePull(directory=root, dataset=dataset, days=days, files=files)


def file_sha256(path: str | Path) -> str:
    """The sha256 of a file's bytes, read in blocks of `HASH_BLOCK`."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while block := handle.read(HASH_BLOCK):
            digest.update(block)
    return digest.hexdigest()


def gate_file(file: SampleFile) -> bool:
    """True when a file may be read. The manifest gate first, then the hash gate. Run before any row is read."""
    if file.last_time is not None and file.last_time >= EXPLORE_END_MS:
        bars.note_sealed_file(file.path)
        return False
    if file_sha256(file.path) != file.sha256:
        raise SampleError(f"{file.key}: the zip's bytes differ from the manifest sha256")
    return True


@contextmanager
def open_member(file: SampleFile) -> Iterator[IO[bytes]]:
    """Open a file's zip and yield the binary handle of its one member."""
    try:
        with zipfile.ZipFile(file.path) as archive:
            names = archive.namelist()
            if len(names) != 1:
                raise SampleError(f"{file.key}: the zip holds {len(names)} members, expected one")
            with archive.open(names[0]) as handle:
                yield handle
    except zipfile.BadZipFile as exc:
        raise SampleError(f"{file.key}: not a readable zip: {exc}") from exc


def data_start(file: SampleFile) -> int:
    """The number of header lines to skip: 0 when the file starts with data, 1 when it starts with its header."""
    layout = LAYOUTS[file.dataset]
    with open_member(file) as handle:
        raw = handle.readline()
    if not raw:
        return 0
    try:
        line = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SampleError(f"{file.key}: the first line is not UTF-8") from exc
    line = line.removeprefix(_BYTE_ORDER_MARK).strip()
    first = line.split(",")[0].strip()
    if first and set(first) <= _DIGITS:
        return 0
    if layout.header is None or line != layout.header:
        raise SampleError(f"{file.key}: unexpected header {line!r}")
    return 1


def _guard_sealed(file: SampleFile, times: np.ndarray) -> None:
    """Refuse a chunk with a row stamped in the sealed span or after the end of history. Reads the time column only."""
    n_sealed = int(np.count_nonzero((times >= EXPLORE_END_MS) & (times < HISTORY_END_MS)))
    n_after = int(np.count_nonzero(times >= HISTORY_END_MS))
    if n_sealed or n_after:
        if n_sealed:
            bars._note_sealed(file.path, n_sealed)
        if n_after:
            bars._note_refused(file.path, n_after)
        raise SealedRowsError(f"{file.key}: {n_sealed} sealed rows and {n_after} rows after the end of history")


def read_chunks(
    file: SampleFile,
    names: tuple[str, ...],
    dtypes: dict[str, Any],
    time_name: str,
    chunk_rows: int,
    required: tuple[str, ...] = (),
    guarded: tuple[str, ...] = (),
) -> Iterator[dict[str, np.ndarray]]:
    """Yield the chunks of a file as dicts of numpy arrays, every field read, nothing skipped.

    `names` ends with the name "extra". A chunk with a value in "extra" is refused: the row had too many fields. A
    row with too few fields leaves a whole-number column missing, which the parser refuses. A column named in
    `required` may hold no missing value. The sealed guard reads `time_name` and every column named in `guarded`,
    and a row counts once whichever of them is sealed. The time column and every guarded column must be read as
    int64, else the file is refused before the guard. A whole-number or decimal column that the parser returns in
    another type is refused.

    This function does not gate the file. `read_quote_day` and `sandbox.taker_orders.read_trades` call `gate_file`
    first, and no other caller exists.
    """
    start = data_start(file)
    with open_member(file) as handle:
        try:
            with pd.read_csv(
                handle,
                header=None,
                skiprows=start,
                names=list(names),
                dtype={name: dtypes[name] for name in names},
                index_col=False,
                chunksize=chunk_rows,
            ) as reader:
                for chunk in reader:
                    arrays = {name: chunk[name].to_numpy() for name in names if name != "extra"}
                    for name in (time_name, *guarded):
                        if arrays[name].dtype != np.dtype("int64"):
                            raise SampleError(
                                f"{file.key}: time column {name} was read as {arrays[name].dtype}, not int64"
                            )
                    stamps = arrays[time_name]
                    for name in guarded:
                        stamps = np.maximum(stamps, arrays[name])
                    _guard_sealed(file, stamps)
                    for name, values in arrays.items():
                        wanted = dtypes[name]
                        if wanted in ("int64", "float64") and values.dtype != np.dtype(wanted):
                            raise SampleError(f"{file.key}: column {name} was read as {values.dtype}, not {wanted}")
                    if not chunk["extra"].isna().to_numpy().all():
                        raise SampleError(f"{file.key}: a row has more fields than the layout")
                    for name in required:
                        if chunk[name].isna().to_numpy().any():
                            raise SampleError(f"{file.key}: a row has no value in {name}")
                    yield arrays
        except pd.errors.EmptyDataError:
            return
        except SampleError:
            raise
        except (ValueError, OverflowError) as exc:
            raise SampleError(f"{file.key}: a row cannot be read: {exc}") from exc


_QUOTE_NAMES = (
    "update_id",
    "bid",
    "bid_qty",
    "ask",
    "ask_qty",
    "transaction_time",
    "event_time",
    "extra",
)
_QUOTE_DTYPES: dict[str, Any] = {
    "update_id": "int64",
    "bid": "float64",
    "bid_qty": "float64",
    "ask": "float64",
    "ask_qty": "float64",
    "transaction_time": "int64",
    "event_time": "int64",
    "extra": object,
}


@dataclass(frozen=True, eq=False)
class QuoteDay:
    """The quote in force at each whole second of a day and the quote before each query instant."""

    symbol: str
    day: str
    opened: bool
    rows: int
    out_of_day_rows: int
    bad_rows: int
    late_rows: int
    sec_time: np.ndarray
    sec_bid: np.ndarray
    sec_bid_qty: np.ndarray
    sec_ask: np.ndarray
    sec_ask_qty: np.ndarray
    q_time: np.ndarray
    q_bid: np.ndarray
    q_ask: np.ndarray


def _none_quote_day(file: SampleFile, queries: int) -> QuoteDay:
    return QuoteDay(
        symbol=file.symbol,
        day=file.day,
        opened=False,
        rows=0,
        out_of_day_rows=0,
        bad_rows=0,
        late_rows=0,
        sec_time=np.full(SECONDS, -1, dtype=np.int64),
        sec_bid=np.full(SECONDS, np.nan),
        sec_bid_qty=np.full(SECONDS, np.nan),
        sec_ask=np.full(SECONDS, np.nan),
        sec_ask_qty=np.full(SECONDS, np.nan),
        q_time=np.full(queries, -1, dtype=np.int64),
        q_bid=np.full(queries, np.nan),
        q_ask=np.full(queries, np.nan),
    )


def _greater(
    t: np.ndarray, uid: np.ndarray, pos: np.ndarray, ct: np.ndarray, cuid: np.ndarray, cpos: np.ndarray
) -> np.ndarray:
    """Elementwise: the key (time, update id, position) of the first side is greater than that of the second."""
    return (t > ct) | ((t == ct) & ((uid > cuid) | ((uid == cuid) & (pos > cpos))))


class _Best:
    """The row with the greatest key per slot, carried from chunk to chunk."""

    def __init__(self, size: int, value_names: tuple[str, ...]) -> None:
        self.t = np.full(size, -1, dtype=np.int64)
        self.uid = np.zeros(size, dtype=np.int64)
        self.pos = np.full(size, -1, dtype=np.int64)
        self.values = {name: np.full(size, np.nan) for name in value_names}

    def offer(
        self, slots: np.ndarray, t: np.ndarray, uid: np.ndarray, pos: np.ndarray, values: dict[str, np.ndarray]
    ) -> None:
        """Offer one row per slot (slots are distinct). A row replaces the carried one only with a greater key."""
        better = _greater(t, uid, pos, self.t[slots], self.uid[slots], self.pos[slots])
        slots = slots[better]
        self.t[slots] = t[better]
        self.uid[slots] = uid[better]
        self.pos[slots] = pos[better]
        for name, column in values.items():
            self.values[name][slots] = column[better]


def _check_chunk_rows(chunk_rows: int) -> None:
    if type(chunk_rows) is not int or chunk_rows < 1:
        raise ValueError(f"chunk_rows must be an int of at least 1, got {chunk_rows!r}")


def read_quote_day(
    file: SampleFile, query_times: np.ndarray | None = None, *, chunk_rows: int = CHUNK_ROWS
) -> QuoteDay:
    """Read one quote file: the quote in force at each whole second and the quote strictly before each query."""
    if file.dataset != QUOTES:
        raise ValueError(f"read_quote_day needs a {QUOTES} file, got {file.dataset}")
    _check_chunk_rows(chunk_rows)
    if query_times is None:
        queries = np.zeros(0, dtype=np.int64)
    elif isinstance(query_times, np.ndarray) and query_times.dtype == np.int64 and query_times.ndim == 1:
        queries = query_times
    else:
        raise ValueError("query_times must be None or a one-dimensional int64 array")
    if not gate_file(file):
        return _none_quote_day(file, queries.shape[0])

    day_start = day_start_ms(file.day)
    day_end = day_start + bars.DAY_MS
    by_second = _Best(SECONDS, ("bid", "bid_qty", "ask", "ask_qty"))
    by_query = _Best(queries.shape[0], ("bid", "ask"))
    rows = out_of_day = bad = late = 0
    next_position = 0
    for arrays in read_chunks(
        file, _QUOTE_NAMES, _QUOTE_DTYPES, "transaction_time", chunk_rows, guarded=("event_time",)
    ):
        t = arrays["transaction_time"]
        count = t.shape[0]
        position = np.arange(next_position, next_position + count, dtype=np.int64)
        next_position += count
        rows += count
        in_day = (t >= day_start) & (t < day_end)
        out_of_day += count - int(np.count_nonzero(in_day))
        bid, bid_qty, ask, ask_qty = arrays["bid"], arrays["bid_qty"], arrays["ask"], arrays["ask_qty"]
        sane = (
            np.isfinite(bid)
            & (bid > 0)
            & np.isfinite(ask)
            & (ask > 0)
            & np.isfinite(bid_qty)
            & (bid_qty >= 0)
            & np.isfinite(ask_qty)
            & (ask_qty >= 0)
        )
        bad += int(np.count_nonzero(in_day & ~sane))
        keep = in_day & sane
        if not keep.any():
            continue
        t = t[keep]
        uid = arrays["update_id"][keep]
        pos = position[keep]
        values = {"bid": bid[keep], "bid_qty": bid_qty[keep], "ask": ask[keep], "ask_qty": ask_qty[keep]}
        order = np.lexsort((pos, uid, t))
        t, uid, pos = t[order], uid[order], pos[order]
        values = {name: column[order] for name, column in values.items()}

        bucket = (t - day_start + (SECOND_MS - 1)) // SECOND_MS
        inside = np.flatnonzero(bucket < SECONDS)
        late += t.shape[0] - inside.shape[0]
        if inside.shape[0]:
            in_bucket = bucket[inside]
            last = np.flatnonzero(np.append(in_bucket[1:] != in_bucket[:-1], True))
            chosen = inside[last]
            by_second.offer(
                in_bucket[last], t[chosen], uid[chosen], pos[chosen], {n: v[chosen] for n, v in values.items()}
            )
        if queries.shape[0]:
            before = np.searchsorted(t, queries, side="left") - 1
            asked = np.flatnonzero(before >= 0)
            source = before[asked]
            by_query.offer(
                asked, t[source], uid[source], pos[source], {"bid": values["bid"][source], "ask": values["ask"][source]}
            )

    have = by_second.t >= 0
    carried = np.maximum.accumulate(np.where(have, np.arange(SECONDS), -1))
    present = carried >= 0
    safe = np.where(present, carried, 0)
    return QuoteDay(
        symbol=file.symbol,
        day=file.day,
        opened=True,
        rows=rows,
        out_of_day_rows=out_of_day,
        bad_rows=bad,
        late_rows=late,
        sec_time=np.where(present, by_second.t[safe], -1).astype(np.int64),
        sec_bid=np.where(present, by_second.values["bid"][safe], np.nan),
        sec_bid_qty=np.where(present, by_second.values["bid_qty"][safe], np.nan),
        sec_ask=np.where(present, by_second.values["ask"][safe], np.nan),
        sec_ask_qty=np.where(present, by_second.values["ask_qty"][safe], np.nan),
        q_time=by_query.t.copy(),
        q_bid=by_query.values["bid"].copy(),
        q_ask=by_query.values["ask"].copy(),
    )


def quote_state(quote_time: np.ndarray, bid: np.ndarray, ask: np.ndarray, at_ms: np.ndarray) -> np.ndarray:
    """Codes per quote: 0 in force, 1 no quote, 2 bid at or above ask, 3 older than `STALE_MS`. First reason wins.

    A quote stamped after the instant it is asked for is refused: no caller may read ahead.
    """
    quote_time = np.asarray(quote_time, dtype=np.int64)
    bid = np.asarray(bid, dtype=np.float64)
    ask = np.asarray(ask, dtype=np.float64)
    at_ms = np.asarray(at_ms, dtype=np.int64)
    if not quote_time.shape == bid.shape == ask.shape == at_ms.shape:
        raise ValueError("quote_time, bid, ask and at_ms must have one shape")
    if (quote_time > at_ms).any():
        raise ValueError("a quote is stamped after the instant it is asked for")
    codes = np.zeros(quote_time.shape, dtype=np.int8)
    codes[at_ms - quote_time > STALE_MS] = 3
    codes[bid >= ask] = 2
    codes[quote_time < 0] = 1
    return codes
