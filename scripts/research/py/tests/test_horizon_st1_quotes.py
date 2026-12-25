"""Tests for maker fill measurement Part B: quotes.py and quotecheck.py."""

import errno
import hashlib
import io
import json
import os
import re
import stat
import threading
import urllib.error
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.st1 import aggtrades, fillfigures, fillorders, fillrun, quotecheck, quotes
from horizon.st1.aggtrades import _decimal_to_e8
from horizon.st1.fillorders import _ORDERS_SCHEMA, MARK_MINUTES, MARK_OFFSETS_MS, REST_WINDOWS_S
from horizon.st1.fillrun import RefusalError, _json_bytes, _sha256_bytes, _sha256_file
from horizon.st1.quotes import (
    _BOOKS_SCHEMA,
    _MIDS_SCHEMA,
    BOOK_STALE_MS,
    CSV_COLUMNS,
    DAY_MS,
    QUOTES_DATES,
    QUOTES_END_MS,
    QUOTES_FIRST_MS,
    QUOTES_POST_LIMIT_MS,
    DayBook,
    assemble_tables,
    extract_needed_times,
    parse_book_zip,
    quote_key,
    run_quotes,
)

TEST_POST_SEED = 68101
TEST_BOOT_SEED = 68102
TEST_RNG_SEED = 68203
TEST_COMMIT = "a" * 40
TEST_REG_SHA = "b" * 64

TEST_SYMBOLS = (
    "AAUSDT",
    "BBUSDT",
    "CCUSDT",
    "DDUSDT",
    "EEUSDT",
    "FFUSDT",
    "GGUSDT",
    "HHUSDT",
    "IIUSDT",
    "JJUSDT",
)

EXPECTED_SEAT_NOTE = (
    "Trades and quotes of the archive cannot be matched at the millisecond. "
    "On four days checked on 2026-12-18 (BTCUSDT and SOLUSDT, 2023-06-15 and 2024-03-30) "
    "16.5% to 45.2% of the aggregate trades printed outside the quote in force at their own time, "
    "with quotes timed by transaction_time. "
    "Every shift tried between the two clocks, from minus 100 to plus 100 ms, "
    "made that share larger on all four days. "
    "On SOLUSDT 2023-06-15 the trades outside were off by 0.70 bp at the median and 3.4 bp at the 90th percentile. "
    "The cause was not shown: one order that takes several price levels within a millisecond is one possible cause, "
    "a quote file that leaves out changes is another. "
    "Spot checks of that day's work saw the quote change several times within one millisecond "
    "and the file not carry every best price in between, which supports the second cause and does not prove it. "
    "So the best bid and ask that Part B takes for a posting time can differ from the book an order would have met "
    "at that moment, and its distances, its queue sizes and its orders at the best price are uncertain to that extent."
)


@pytest.fixture(autouse=True)
def _test_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fillorders, "POST_SEED", TEST_POST_SEED)
    monkeypatch.setattr(fillfigures, "BOOT_SEED", TEST_BOOT_SEED)
    monkeypatch.setattr(fillrun, "POST_SEED", TEST_POST_SEED)
    monkeypatch.setattr(fillrun, "BOOT_SEED", TEST_BOOT_SEED)


def _utc_ms(y: int, m: int, d: int, hh: int = 0, mm: int = 0, ss: int = 0, ms: int = 0) -> int:
    return int(datetime(y, m, d, hh, mm, ss, ms * 1000, tzinfo=UTC).timestamp() * 1000)


def _make_csv_bytes(
    rows: list[tuple[Any, ...]],
    *,
    header: bool = True,
    extra_lines: list[bytes] | None = None,
) -> bytes:
    lines: list[bytes] = []
    if header:
        lines.append((",".join(CSV_COLUMNS) + "\n").encode("ascii"))
    for row in rows:
        lines.append((",".join(str(x) for x in row) + "\n").encode("ascii"))
    if extra_lines:
        lines.extend(extra_lines)
    return b"".join(lines)


def _make_book_zip_bytes(
    symbol: str,
    date_str: str,
    csv_bytes: bytes,
    *,
    member_name: str | None = None,
    extra_member: tuple[str, bytes] | None = None,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member_name or f"{symbol}-bookTicker-{date_str}.csv", csv_bytes)
        if extra_member is not None:
            zf.writestr(extra_member[0], extra_member[1])
    return buf.getvalue()


def _make_checksum(data: bytes, zip_name: str) -> bytes:
    return f"{hashlib.sha256(data).hexdigest()}  {zip_name}\n".encode("ascii")


def _write_book_zip(
    tmp_path: Path,
    symbol: str,
    date_str: str,
    rows: list[tuple[Any, ...]],
    *,
    header: bool = True,
    csv_bytes: bytes | None = None,
    member_name: str | None = None,
    extra_member: tuple[str, bytes] | None = None,
) -> tuple[Path, str]:
    raw_csv = _make_csv_bytes(rows, header=header) if csv_bytes is None else csv_bytes
    z_bytes = _make_book_zip_bytes(symbol, date_str, raw_csv, member_name=member_name, extra_member=extra_member)
    z_path = tmp_path / f"{symbol}-bookTicker-{date_str}.zip"
    z_path.write_bytes(z_bytes)
    return (z_path, _sha256_bytes(z_bytes))


def _make_truncated_mid_row_zip(
    symbol: str,
    date_str: str,
    *,
    num_rows: int = 5,
    flip_end_byte: bool = True,
) -> bytes:
    """Create a stored zip with a 6-field row near the start and optionally a flipped byte near the end."""
    lines = [(",".join(CSV_COLUMNS) + "\n").encode("ascii")]
    for i in range(num_rows):
        t_ms = QUOTES_FIRST_MS + 100 + i
        if i == 5 or (num_rows <= 5 and i == num_rows - 1):
            lines.append(f"{i + 1},100.0,1.0,101.0,1.0,{t_ms}\n".encode("ascii"))
        else:
            lines.append(f"{i + 1},100.0,1.0,101.0,1.0,{t_ms},{t_ms}\n".encode("ascii"))
    if num_rows <= 5:
        # Remove the last 7-field line replaced above and use an explicit short row at the end.
        lines[-1] = b"6,100.0,1.0,101.0\n"
    csv_bytes = b"".join(lines)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(f"{symbol}-bookTicker-{date_str}.csv", csv_bytes)
    raw = bytearray(buf.getvalue())
    if flip_end_byte:
        pos = raw.rfind(b"100.0,1.0,101.0")
        assert pos > 0
        raw[pos + 2] = ord("9")
    return bytes(raw)


def _make_orders_table(coin_idx: int, blocks: list[dict[str, Any]]) -> pa.Table:
    """Build an `_ORDERS_SCHEMA` Arrow table from posting-time block specifications."""
    cols: dict[str, list[Any]] = {f.name: [] for f in _ORDERS_SCHEMA}
    for blk in blocks:
        t_val = blk["t"]
        pa_status = blk.get("status", "valid")
        for side in ("buy", "sell"):
            s_spec = blk.get(side, {})
            for w_s in REST_WINDOWS_S:
                w_spec = s_spec.get(w_s, {})
                cols["coin"].append(coin_idx)
                cols["t"].append(t_val)
                cols["side"].append(side)
                cols["window_s"].append(w_s)
                if pa_status != "valid":
                    cols["status"].append(pa_status)
                    cols["price"].append(s_spec.get("price"))
                    cols["touch_through"].append(None)
                    cols["touch_at"].append(None)
                    cols["fill_rt"].append(None)
                    for m in MARK_MINUTES:
                        cols[f"ref_{m}"].append(None)
                        cols[f"age_{m}"].append(None)
                        cols[f"gap_{m}"].append(None)
                        cols[f"loss_{m}"].append(None)
                else:
                    st = w_spec.get("status", "unfilled")
                    p_val = s_spec.get("price", 100.0 if side == "buy" else 101.0)
                    cols["status"].append(st)
                    cols["price"].append(p_val)
                    cols["touch_through"].append(w_spec.get("touch_through", st == "filled"))
                    cols["touch_at"].append(w_spec.get("touch_at", False))
                    if st == "filled":
                        frt = w_spec["fill_rt"]
                        cols["fill_rt"].append(frt)
                        for m in MARK_MINUTES:
                            ref_p = w_spec.get(f"ref_{m}", p_val)
                            age = w_spec.get(f"age_{m}", 10)
                            gap_b = w_spec.get(f"gap_{m}", False)
                            loss = (
                                (p_val - ref_p) / p_val * 10000.0
                                if side == "buy"
                                else (ref_p - p_val) / p_val * 10000.0
                            )
                            cols[f"ref_{m}"].append(ref_p)
                            cols[f"age_{m}"].append(age)
                            cols[f"gap_{m}"].append(gap_b)
                            cols[f"loss_{m}"].append(loss)
                    else:
                        cols["fill_rt"].append(None)
                        for m in MARK_MINUTES:
                            cols[f"ref_{m}"].append(None)
                            cols[f"age_{m}"].append(None)
                            cols[f"gap_{m}"].append(None)
                            cols[f"loss_{m}"].append(None)
    arrays = [pa.array(cols[f.name], type=f.type) for f in _ORDERS_SCHEMA]
    return pa.Table.from_arrays(arrays, schema=_ORDERS_SCHEMA)


def _write_orders_parquet(path: Path, table: pa.Table) -> tuple[int, str]:
    buf = pa.BufferOutputStream()
    pq.write_table(table, buf, compression="zstd")
    raw = buf.getvalue().to_pybytes()
    path.write_bytes(raw)
    return (len(raw), _sha256_bytes(raw))


def _write_trade_month(
    coin_dir: Path,
    symbol: str,
    year: int,
    month: int,
    rows: list[tuple[int, int, float, float, bool]],
    *,
    row_group_size: int | None = None,
) -> dict[str, Any]:
    """Write one reduced monthly trade Parquet + manifest matching aggtrades format."""
    coin_dir.mkdir(parents=True, exist_ok=True)
    period = f"{year:04d}-{month:02d}"
    pq_name = f"{symbol}-aggTrades-{period}.parquet"
    js_name = f"{symbol}-aggTrades-{period}.json"
    pq_path = coin_dir / pq_name
    js_path = coin_dir / js_name

    schema = aggtrades._TRADE_SCHEMA
    if not rows:
        t_ms = _utc_ms(year, month, 1, 0, 0, 0, 1)
        base_id = (year - 2023) * 1_000_000 + month * 10_000
        rows = [(base_id, t_ms, 100.0, 1.0, False)]

    table = pa.Table.from_arrays(
        [
            pa.array([r[0] for r in rows], type=pa.int64()),
            pa.array([r[1] for r in rows], type=pa.int64()),
            pa.array([r[2] for r in rows], type=pa.float64()),
            pa.array([r[3] for r in rows], type=pa.float64()),
            pa.array([r[4] for r in rows], type=pa.bool_()),
        ],
        schema=schema,
    )
    buf = pa.BufferOutputStream()
    pq.write_table(table, buf, compression="zstd", row_group_size=row_group_size)
    raw = buf.getvalue().to_pybytes()
    pq_path.write_bytes(raw)
    out_sha = _sha256_bytes(raw)
    manifest = {
        "source_name": f"{symbol}-aggTrades-{period}.zip",
        "source_sha256": _sha256_bytes(b"src-" + period.encode("ascii")),
        "output_name": pq_name,
        "output_sha256": out_sha,
        "symbol": symbol,
        "cadence": "monthly",
        "period": period,
        "rows": len(rows),
        "path_taken": "streamed",
        "rows_outside_period": 0,
    }
    js_path.write_bytes(_json_bytes(manifest))
    return {k: manifest[k] for k in fillrun._SOURCE_KEYS}


def _make_fake_resp(data: bytes, status: int = 200) -> Any:
    class _Resp:
        def __init__(self, body: bytes, code: int) -> None:
            self._buf = io.BytesIO(body)
            self.status = code
            self.headers = {"Content-Length": str(len(body))}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def close(self) -> None:
            pass

    return _Resp(data, status)


class _FakeOpener:
    """In-memory opener returning configured bodies or raising HTTP/network errors."""

    def __init__(self, objects: dict[str, bytes | Exception | int] | None = None) -> None:
        self.objects: dict[str, bytes | Exception | int] = {} if objects is None else dict(objects)
        self.requested_keys: list[str] = []

    def __call__(self, req: Any, timeout: float = 60.0) -> Any:
        url = req.full_url
        prefix = f"{fillrun.OBJECT_BASE}/"
        assert url.startswith(prefix), f"unexpected url: {url}"
        key = url.removeprefix(prefix)
        self.requested_keys.append(key)
        if key not in self.objects:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        val = self.objects[key]
        if isinstance(val, Exception):
            raise val
        if isinstance(val, int):
            raise urllib.error.HTTPError(url, val, f"HTTP {val}", {}, None)
        return _make_fake_resp(val)


def _setup_scored_for_one_coin(
    tmp_path: Path,
    symbol: str,
    orders_table: pa.Table,
) -> tuple[Path, str]:
    scored_dir = tmp_path / "scored"
    scored_dir.mkdir(parents=True, exist_ok=True)
    o_size, o_sha = _write_orders_parquet(scored_dir / f"orders-{symbol}.parquet", orders_table)
    scored_payload = {
        "symbols": [symbol],
        "files": [{"name": f"orders-{symbol}.parquet", "bytes": o_size, "sha256": o_sha}],
        "sources": [],
    }
    raw = _json_bytes(scored_payload)
    (scored_dir / "scored.json").write_bytes(raw)
    return (scored_dir, _sha256_bytes(raw))


def _make_empty_320_objects(
    symbol: str,
    overrides: dict[str, list[tuple[Any, ...]] | bytes | Exception | int] | None = None,
) -> dict[str, bytes | Exception | int]:
    """Build a 320-day map defaulting to missing, with per-date overrides."""
    objs: dict[str, bytes | Exception | int] = {}
    if overrides:
        for d_str, spec in overrides.items():
            key = quote_key(symbol, d_str)
            z_name = key.rsplit("/", 1)[-1]
            if isinstance(spec, list):
                csv_b = _make_csv_bytes(spec)
                z_b = _make_book_zip_bytes(symbol, d_str, csv_b)
                objs[key] = z_b
                objs[f"{key}.CHECKSUM"] = _make_checksum(z_b, z_name)
            elif isinstance(spec, bytes):
                objs[key] = spec
                objs[f"{key}.CHECKSUM"] = _make_checksum(spec, z_name)
            else:
                objs[key] = spec
    return objs


def _slow_ref_section3(
    raw_days: dict[str, list[tuple[int, float, float, float, float, int]] | str],
    needed_x: list[int],
) -> dict[int, tuple[bool, str | None, tuple[float, float, float, float, int] | None]]:
    """Slow plain-loop reference for section 3: holds all valid rows in one list and searches for each x."""
    all_rows: list[tuple[int, int, float, float, float, float, int, int]] = []
    # Tuple: (day_idx, chain_id, bid, bid_qty, ask, ask_qty, clock, update_id)
    prev_last_id: int | None = None
    prev_last_clock: int | None = None
    chain_id = -1
    day_chain: dict[int, int] = {}
    day_reason: dict[int, str | None] = {}

    for d_idx, d_str in enumerate(QUOTES_DATES):
        entry = raw_days.get(d_str, "missing")
        if isinstance(entry, str):
            day_reason[d_idx] = entry
            prev_last_id = None
            prev_last_clock = None
            continue
        if not entry:
            day_reason[d_idx] = "format"
            prev_last_id = None
            prev_last_clock = None
            continue

        # Sort by update_id, check duplicates.
        s = sorted(entry, key=lambda r: r[0])
        dedup: list[tuple[int, float, float, float, float, int]] = []
        bad = False
        for row in s:
            if dedup and dedup[-1][0] == row[0]:
                if dedup[-1] != row:
                    bad = True
                    break
                continue
            dedup.append(row)
        if bad:
            day_reason[d_idx] = "format"
            prev_last_id = None
            prev_last_clock = None
            continue

        day_reason[d_idx] = None
        min_id = dedup[0][0]
        if prev_last_id is not None and min_id > prev_last_id:
            cur_clk = prev_last_clock
        else:
            chain_id += 1
            cur_clk = None
        day_chain[d_idx] = chain_id

        for uid, bd, bq, ak, aq, t_ms in dedup:
            cur_clk = t_ms if cur_clk is None else max(cur_clk, t_ms)
            all_rows.append((d_idx, chain_id, bd, bq, ak, aq, cur_clk, uid))
        prev_last_id = dedup[-1][0]
        prev_last_clock = cur_clk

    out: dict[int, tuple[bool, str | None, tuple[float, float, float, float, int] | None]] = {}
    for x in needed_x:
        d_idx = (x - QUOTES_FIRST_MS) // DAY_MS
        r = day_reason[d_idx]
        if r is not None:
            out[x] = (False, f"day_{r}", None)
            continue
        cid = day_chain[d_idx]
        found = None
        for row in all_rows:
            if row[1] == cid and row[6] < x:
                found = row
        if found is None:
            out[x] = (False, "no_row", None)
            continue
        _, _, bd, bq, ak, aq, clk, _ = found
        age = x - clk
        row_t = (bd, bq, ak, aq, clk)
        if age > BOOK_STALE_MS:
            out[x] = (False, "old", row_t)
        elif bd >= ak:
            out[x] = (False, "crossed", row_t)
        elif bq <= 0.0 or aq <= 0.0:
            out[x] = (False, "size", row_t)
        else:
            out[x] = (True, None, row_t)
    return out


# --- Test 1 & Test 2: section 3 replay reference, hand-made cases, block sizes, day-by-day restarts ---


def test_section3_reference_and_hand_made_cases(tmp_path: Path) -> None:
    symbol = "BTCUSDT"
    rng = np.random.default_rng(TEST_RNG_SEED)
    d0 = QUOTES_FIRST_MS

    # Build 8 random small days covering equal times, backwards clocks, non-rising ids, copies, missing, faults.
    raw_days: dict[str, list[tuple[int, float, float, float, float, int]] | str] = {}
    needed_set: set[int] = set()
    cur_id = 100
    for d_idx in range(8):
        d_str = QUOTES_DATES[d_idx]
        day_start = d0 + d_idx * DAY_MS
        if d_idx == 2:
            raw_days[d_str] = "missing"
            needed_set.add(day_start + 500)
            continue
        if d_idx == 5:
            # Fault in last row (price 0)
            raw_days[d_str] = "format"
            needed_set.add(day_start + 100)
            continue
        if d_idx == 4:
            # Does not continue above previous day's last id
            cur_id = max(1, cur_id - 50)
        rows: list[tuple[int, float, float, float, float, int]] = []
        t_cur = day_start + 10
        for j in range(12):
            cur_id += int(rng.integers(1, 5))
            # Sometimes move clock backwards or equal time
            delta = int(rng.choice([-200, 0, 0, 50, 2000, 6000]))
            t_cur = max(day_start - (100 if d_idx > 0 else 0), min(day_start + DAY_MS + 5000, t_cur + delta))
            t_cur = max(QUOTES_FIRST_MS, min(QUOTES_END_MS - 1, t_cur))
            bd = float(rng.choice([100.0, 100.0, 101.0]))
            ak = float(rng.choice([100.0, 101.0, 102.0]))
            bq = float(rng.choice([0.0, 1.5, 2.5]))
            aq = float(rng.choice([0.0, 1.0, 3.0]))
            row = (cur_id, bd, bq, ak, aq, t_cur)
            rows.append(row)
            if j in (3, 7):
                rows.append(row)  # exact copy
            needed_set.update([t_cur, t_cur + 1, t_cur + 5000, t_cur + 5001])
        if d_idx in (1, 3, 6):
            rng.shuffle(rows)
        needed_set.update([day_start, day_start + 1, day_start + 1000])
        raw_days[d_str] = rows

    # Hand-made cases on days 10..22:
    # Case (a): Day 10 last row stamped 5s after midnight, needed time 1s after midnight -> row before last answers.
    d10_start = d0 + 10 * DAY_MS
    d11_start = d0 + 11 * DAY_MS
    raw_days[QUOTES_DATES[10]] = [
        (1000, 50.0, 2.0, 51.0, 2.0, d10_start + DAY_MS - 2000),
        (1001, 60.0, 2.0, 61.0, 2.0, d11_start + 5000),
    ]
    raw_days[QUOTES_DATES[11]] = [(1002, 70.0, 2.0, 71.0, 2.0, d11_start + 8000)]
    x_case_a = d11_start + 1000
    needed_set.add(x_case_a)

    # Case (b1): Next day first row stamped before midnight, next day HAS a book -> answers needed time on day 12.
    d12_start = d0 + 12 * DAY_MS
    d13_start = d0 + 13 * DAY_MS
    raw_days[QUOTES_DATES[12]] = [(2000, 80.0, 1.0, 81.0, 1.0, d12_start + DAY_MS - 3000)]
    raw_days[QUOTES_DATES[13]] = [
        (2001, 82.0, 1.0, 83.0, 1.0, d12_start + DAY_MS - 2000),
        (2002, 84.0, 1.0, 85.0, 1.0, d13_start + 1000),
    ]
    x_case_b1 = d12_start + DAY_MS - 1000
    needed_set.add(x_case_b1)

    # Case (b2): Same setup, but next day (15) fails in its last row -> day 14's own row answers!
    d14_start = d0 + 14 * DAY_MS
    raw_days[QUOTES_DATES[14]] = [(3000, 90.0, 1.0, 91.0, 1.0, d14_start + DAY_MS - 3000)]
    raw_days[QUOTES_DATES[15]] = "format"
    x_case_b2 = d14_start + DAY_MS - 1000
    needed_set.add(x_case_b2)

    # Case (c): Clock above own transaction_time; x exactly 5000 ms after clock and > 5000 ms after transaction_time.
    d16_start = d0 + 16 * DAY_MS
    raw_days[QUOTES_DATES[16]] = [
        (4000, 100.0, 1.0, 101.0, 1.0, d16_start + 10_000),
        (4001, 102.0, 1.0, 103.0, 1.0, d16_start + 8_000),  # clock = 10_000 > tx_time 8_000
    ]
    x_case_c = d16_start + 15_000  # age from clock = 5000 (usable), age from tx_time = 7000
    needed_set.add(x_case_c)

    # Case (d): File whose first id > prev last_id, later id is not -> sorted, does NOT continue, no clock carried in.
    d17_start = d0 + 17 * DAY_MS
    d18_start = d0 + 18 * DAY_MS
    raw_days[QUOTES_DATES[17]] = [(5000, 110.0, 1.0, 111.0, 1.0, d17_start + 50_000)]
    raw_days[QUOTES_DATES[18]] = [
        (5005, 112.0, 1.0, 113.0, 1.0, d18_start + 100),
        (4999, 114.0, 1.0, 115.0, 1.0, d18_start + 200),  # smaller than 5000!
    ]
    x_case_d = d18_start + 300
    needed_set.add(x_case_d)

    # Case (e): Two equal ids next to each other in otherwise rising file: exact copy dropped.
    d19_start = d0 + 19 * DAY_MS
    raw_days[QUOTES_DATES[19]] = [
        (6000, 120.0, 1.0, 121.0, 1.0, d19_start + 1000),
        (6000, 120.0, 1.0, 121.0, 1.0, d19_start + 1000),
        (6001, 122.0, 1.0, 123.0, 1.0, d19_start + 2000),
    ]
    x_case_e = d19_start + 1500
    needed_set.add(x_case_e)

    # Case (e2): Two equal ids with different price -> format!
    d20_start = d0 + 20 * DAY_MS
    z_conflict, z_conflict_sha = _write_book_zip(
        tmp_path,
        symbol,
        QUOTES_DATES[20],
        [
            (7000, "120.0", "1.0", "121.0", "1.0", d20_start + 1000, d20_start + 1000),
            (7000, "120.5", "1.0", "121.0", "1.0", d20_start + 1000, d20_start + 1000),
        ],
    )
    conflict_day = parse_book_zip(
        z_conflict,
        symbol=symbol,
        date_str=QUOTES_DATES[20],
        zip_sha256=z_conflict_sha,
        carry_in=None,
        needed_x=np.array([], dtype=np.int64),
    )
    assert conflict_day.reason == "format"

    needed_x_list = sorted(x for x in needed_set if QUOTES_FIRST_MS <= x < QUOTES_POST_LIMIT_MS)
    needed_arr = np.asarray(needed_x_list, dtype=np.int64)
    expected = _slow_ref_section3(raw_days, needed_x_list)

    # Verify hand-made case expectations explicitly.
    assert expected[x_case_a][2] is not None and expected[x_case_a][2][0] == 50.0
    assert expected[x_case_b1][2] is not None and expected[x_case_b1][2][0] == 82.0
    assert expected[x_case_b2][2] is not None and expected[x_case_b2][2][0] == 90.0
    assert expected[x_case_c][0] is True and expected[x_case_c][2][0] == 102.0
    assert expected[x_case_d][2] is not None and expected[x_case_d][2][0] == 112.0
    assert expected[x_case_e][2] is not None and expected[x_case_e][2][0] == 120.0

    orders_tbl = _make_orders_table(0, [{"t": x} for x in needed_x_list])

    # Test 2: same result for every block size of the reader.
    for blk_size in (192, 512, 4096, quotes.DEFAULT_BLOCK_BYTES):
        days: list[DayBook] = []
        carry = None
        for d_str in QUOTES_DATES:
            entry = raw_days.get(d_str, "missing")
            if isinstance(entry, str):
                db = DayBook(date_str=d_str, reason=entry, zip_sha256=None, rows=None)
            else:
                z_rows = [(u, b, bq, a, aq, t, t) for u, b, bq, a, aq, t in entry]
                (tmp_path / f"b{blk_size}").mkdir(exist_ok=True)
                zp, zsha = _write_book_zip(tmp_path / f"b{blk_size}", symbol, d_str, z_rows)
                db = parse_book_zip(
                    zp,
                    symbol=symbol,
                    date_str=d_str,
                    zip_sha256=zsha,
                    carry_in=carry,
                    needed_x=needed_arr,
                    block_bytes=blk_size,
                )
            days.append(db)
            carry = quotes._carry_from_day(db)

        books_tbl, _mids_tbl = assemble_tables(days, orders_tbl)
        for i, x in enumerate(needed_x_list):
            exp_usable, exp_reason, exp_row = expected[x]
            assert books_tbl.column("usable")[i].as_py() is exp_usable, f"blk={blk_size} x={x}"
            assert books_tbl.column("reason")[i].as_py() == exp_reason, f"blk={blk_size} x={x}"
            if exp_row is None:
                assert books_tbl.column("bid")[i].as_py() is None
                assert books_tbl.column("age_ms")[i].as_py() is None
            else:
                assert books_tbl.column("bid")[i].as_py() == exp_row[0]
                assert books_tbl.column("bid_qty")[i].as_py() == exp_row[1]
                assert books_tbl.column("ask")[i].as_py() == exp_row[2]
                assert books_tbl.column("ask_qty")[i].as_py() == exp_row[3]
                assert books_tbl.column("age_ms")[i].as_py() == x - exp_row[4]


def test_section3_200_random_draws_with_real_faulty_files_and_mids(tmp_path: Path) -> None:
    """Item 9: 200 random draws against slow reference, real faulty last-row zips, and all four marks in mids."""
    symbol = "BTCUSDT"
    d0 = QUOTES_FIRST_MS
    n_days = 6
    zip_path = tmp_path / f"{symbol}-bookTicker-cur.zip"
    usable_counts: dict[int, int] = {mk: 0 for mk in MARK_MINUTES}
    distinct_all_four = 0

    for draw in range(200):
        rng = np.random.default_rng(68300 + draw)
        raw_days: dict[str, list[tuple[int, float, float, float, float, int]] | str] = {}
        days: list[DayBook] = []
        needed_set: set[int] = set()
        order_blocks: list[dict[str, Any]] = []
        fill_times: list[int] = []
        cur_id = int(rng.integers(50, 200))
        carry = None
        blk_size = int(rng.choice([192, 512, 4096]))

        # Collect 1..2 filled orders whose 4 mark offsets stay inside the 320 dates.
        for f_idx in range(int(rng.integers(1, 3))):
            post_day = int(rng.integers(0, n_days - 2))
            t_post = d0 + post_day * DAY_MS + int(rng.integers(0, 80_000)) + f_idx * 100
            fill_rt = t_post + int(rng.integers(100, 10_000))
            needed_set.add(t_post)
            for off_ms in MARK_OFFSETS_MS:
                needed_set.add(fill_rt + off_ms)
            fill_times.append(fill_rt)
            order_blocks.append(
                {
                    "t": t_post,
                    "status": "valid",
                    "buy": {"price": 100.0, 60: {"status": "filled", "fill_rt": fill_rt}},
                }
            )

        for d_idx in range(n_days):
            d_str = QUOTES_DATES[d_idx]
            day_start = d0 + d_idx * DAY_MS
            roll = float(rng.random())
            if roll < 0.12:
                raw_days[d_str] = "missing"
                needed_set.add(day_start + int(rng.integers(0, 5000)))
                continue
            if roll < 0.24:
                # Real faulty zip with fault in the LAST row (parsed below).
                raw_days[d_str] = "format"
                needed_set.add(day_start + 150)
                cur_id += 10
                continue

            if rng.random() < 0.25:
                cur_id = max(1, cur_id - int(rng.integers(1, 30)))
            rows: list[tuple[int, float, float, float, float, int]] = []
            # Frequently start before midnight (when d_idx > 0) and cross past next midnight.
            if d_idx > 0 and rng.random() < 0.5:
                t_cur = day_start - int(rng.integers(1, 4000))
            else:
                t_cur = day_start + int(rng.integers(0, 2000))
            n_rows = int(rng.integers(2, 10))
            cross_row: tuple[float, float, float, float, int] | None = None
            for j in range(n_rows):
                if j == n_rows - 1 and rng.random() < 0.5:
                    t_cross = max(
                        QUOTES_FIRST_MS,
                        min(QUOTES_END_MS - 1, day_start + DAY_MS + int(rng.integers(1, 5000))),
                    )
                    bd = float(rng.choice([100.0, 100.5, 101.0]))
                    ak = float(rng.choice([100.0, 101.0, 102.0]))
                    bq = float(rng.choice([0.0, 1.0, 2.0]))
                    aq = float(rng.choice([0.0, 1.0, 3.0]))
                    cross_row = (bd, bq, ak, aq, t_cross)
                    needed_set.add(t_cross)
                    if t_cross + 1 < QUOTES_POST_LIMIT_MS:
                        needed_set.add(t_cross + 1)
                    if t_cross + 5000 < QUOTES_POST_LIMIT_MS:
                        needed_set.add(t_cross + 5000)
                    if t_cross + 5001 < QUOTES_POST_LIMIT_MS:
                        needed_set.add(t_cross + 5001)
                    continue
                cur_id += int(rng.integers(1, 5))
                delta = int(rng.choice([-1500, -100, 0, 0, 50, 1500, 5000, 6000]))
                t_cur = t_cur + delta
                t_cur = max(QUOTES_FIRST_MS, min(QUOTES_END_MS - 1, t_cur))
                bd = float(rng.choice([100.0, 100.5, 101.0]))
                ak = float(rng.choice([100.0, 101.0, 102.0]))
                bq = float(rng.choice([0.0, 1.0, 2.0]))
                aq = float(rng.choice([0.0, 1.0, 3.0]))
                row = (cur_id, bd, bq, ak, aq, t_cur)
                rows.append(row)
                if rng.random() < 0.15:
                    rows.append(row)
                needed_set.add(t_cur)
                if t_cur + 1 < QUOTES_POST_LIMIT_MS:
                    needed_set.add(t_cur + 1)
                if t_cur + 5000 < QUOTES_POST_LIMIT_MS:
                    needed_set.add(t_cur + 5000)
                if t_cur + 5001 < QUOTES_POST_LIMIT_MS:
                    needed_set.add(t_cur + 5001)

            # Inject usable quote rows within 5s before the four mark times with distinct bids and asks.
            mark_specs: list[tuple[int, float, float, float, float]] = []
            for f_rt in fill_times:
                for m_i, off_ms in enumerate(MARK_OFFSETS_MS):
                    mx = f_rt + off_ms
                    if day_start <= mx < day_start + DAY_MS and rng.random() < 0.9:
                        qt = max(day_start, mx - int(rng.integers(1, 5000)))
                        bd_m = 100.0 + m_i * 1.0
                        ak_m = bd_m + 0.5 + m_i * 0.25
                        mark_specs.append((qt, bd_m, 2.0, ak_m, 3.0))
            mark_specs.sort(key=lambda item: item[0])
            for qt, bd_m, bq_m, ak_m, aq_m in mark_specs:
                cur_id += int(rng.integers(1, 5))
                rows.append((cur_id, bd_m, bq_m, ak_m, aq_m, qt))

            if cross_row is not None:
                cur_id += int(rng.integers(1, 5))
                rows.append((cur_id, cross_row[0], cross_row[1], cross_row[2], cross_row[3], cross_row[4]))

            if rng.random() < 0.45:
                rng.shuffle(rows)
            needed_set.update([day_start, day_start + 1, day_start + 1000])
            raw_days[d_str] = rows

        # Build faulty day zips deterministically from the same seed-independent structure.
        post_times_set = {blk["t"] for blk in order_blocks}
        extra_posts = sorted(
            x for x in needed_set if QUOTES_FIRST_MS <= x < QUOTES_POST_LIMIT_MS and x not in post_times_set
        )
        for x in extra_posts:
            order_blocks.append({"t": x})
        order_blocks.sort(key=lambda b: b["t"])
        orders_tbl = _make_orders_table(0, order_blocks)
        post_t_arr, _ft, _fs, _fw, needed_arr = extract_needed_times(orders_tbl)
        fill_times_sorted = [
            rt for _pt, rt in sorted((b["t"], b["buy"][60]["fill_rt"]) for b in order_blocks if "buy" in b)
        ]
        all_query_x = sorted(
            set(post_t_arr.tolist()) | {rt + off for rt in fill_times_sorted for off in MARK_OFFSETS_MS}
        )
        expected = _slow_ref_section3(raw_days, all_query_x)

        for d_idx, d_str in enumerate(QUOTES_DATES):
            entry = raw_days.get(d_str, "missing")
            if entry == "missing":
                db = DayBook(date_str=d_str, reason="missing", zip_sha256=None, rows=None)
            elif entry == "format":
                day_start = d0 + d_idx * DAY_MS
                f_rows: list[tuple[Any, ...]] = [
                    (1, "100.0", "1.0", "101.0", "1.0", day_start + 100, day_start + 100),
                    (2, "100.5", "1.0", "101.5", "1.0", day_start + 200, day_start + 200),
                ]
                f_kind = (draw + d_idx) % 3
                if f_kind == 0:
                    f_rows.append((3, "0.0", "1.0", "101.5", "1.0", day_start + 300, day_start + 300))
                elif f_kind == 1:
                    f_rows.append(("badid", "100.5", "1.0", "101.5", "1.0", day_start + 300, day_start + 300))
                else:
                    f_rows.append((2, "99.0", "1.0", "101.5", "1.0", day_start + 300, day_start + 300))
                z_bytes = _make_book_zip_bytes(symbol, d_str, _make_csv_bytes(f_rows))
                zip_path.write_bytes(z_bytes)
                db = parse_book_zip(
                    zip_path,
                    symbol=symbol,
                    date_str=d_str,
                    zip_sha256=_sha256_bytes(z_bytes),
                    carry_in=carry,
                    needed_x=needed_arr,
                    block_bytes=blk_size,
                )
                assert db.reason == "format", f"draw={draw} day={d_str}"
            else:
                assert isinstance(entry, list)
                z_rows = [(u, b, bq, a, aq, t, t) for u, b, bq, a, aq, t in entry]
                z_bytes = _make_book_zip_bytes(symbol, d_str, _make_csv_bytes(z_rows))
                zip_path.write_bytes(z_bytes)
                db = parse_book_zip(
                    zip_path,
                    symbol=symbol,
                    date_str=d_str,
                    zip_sha256=_sha256_bytes(z_bytes),
                    carry_in=carry,
                    needed_x=needed_arr,
                    block_bytes=blk_size,
                )
            days.append(db)
            carry = quotes._carry_from_day(db)

        books_tbl, mids_tbl = assemble_tables(days, orders_tbl)
        for i, x in enumerate(post_t_arr.tolist()):
            exp_usable, exp_reason, exp_row = expected[x]
            assert books_tbl.column("usable")[i].as_py() is exp_usable, f"draw={draw} x={x}"
            assert books_tbl.column("reason")[i].as_py() == exp_reason, f"draw={draw} x={x}"
            if exp_row is None:
                assert books_tbl.column("bid")[i].as_py() is None
                assert books_tbl.column("age_ms")[i].as_py() is None
            else:
                assert books_tbl.column("bid")[i].as_py() == exp_row[0]
                assert books_tbl.column("bid_qty")[i].as_py() == exp_row[1]
                assert books_tbl.column("ask")[i].as_py() == exp_row[2]
                assert books_tbl.column("ask_qty")[i].as_py() == exp_row[3]
                assert books_tbl.column("age_ms")[i].as_py() == x - exp_row[4]

        for j, rt_val in enumerate(fill_times_sorted):
            draw_mids: list[float] = []
            for mk, off_ms in zip(MARK_MINUTES, MARK_OFFSETS_MS, strict=True):
                mx = rt_val + off_ms
                exp_usable, _exp_reason, exp_row = expected[mx]
                assert mids_tbl.column(f"usable_{mk}")[j].as_py() is exp_usable, f"draw={draw} mk={mk}"
                if exp_usable:
                    assert exp_row is not None
                    mid_val = (exp_row[0] + exp_row[2]) / 2.0
                    assert mids_tbl.column(f"mid_{mk}")[j].as_py() == mid_val
                    usable_counts[mk] += 1
                    draw_mids.append(mid_val)
                else:
                    assert mids_tbl.column(f"mid_{mk}")[j].as_py() is None
                if exp_row is None:
                    assert mids_tbl.column(f"age_{mk}")[j].as_py() is None
                else:
                    assert mids_tbl.column(f"age_{mk}")[j].as_py() == mx - exp_row[4]
            if len(draw_mids) == 4 and len(set(draw_mids)) == 4:
                distinct_all_four += 1

    for mk in MARK_MINUTES:
        assert usable_counts[mk] > 50, f"mk={mk} usable={usable_counts[mk]}"
    assert distinct_all_four > 50, f"distinct_all_four={distinct_all_four}"


def test_day_by_day_restart_equivalence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Item 10: 6 midnight-crossing days cut after every day, kill before log, and truncated log tail."""
    symbol = "BTCUSDT"
    d0 = QUOTES_FIRST_MS
    d1 = d0 + DAY_MS
    d2 = d0 + 2 * DAY_MS
    d3 = d0 + 3 * DAY_MS
    d5 = d0 + 5 * DAY_MS
    t_fill = d0 + 10_000
    orders_tbl = _make_orders_table(
        0,
        [
            {"t": d0 + 1000, "status": "valid", "buy": {"price": 99.0, 60: {"status": "filled", "fill_rt": t_fill}}},
            # Answered by day 0's row before day 0's last row (which is stamped past midnight).
            {"t": d1 + 1000},
            # Answered by day 2's first row (which is stamped before day 2's midnight).
            {"t": d2 - 500},
            {"t": d3 + 1000},
            # Answered by day 4's row before day 4's last row (stamped past d5 midnight).
            {"t": d5 + 500},
            {"t": d5 + 5000},
        ],
    )
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)

    overrides: dict[str, list[tuple[Any, ...]] | bytes | Exception | int] = {
        QUOTES_DATES[0]: [
            (1, "100.0", "2.0", "101.0", "3.0", d0 + 500, d0 + 500),
            (2, "100.5", "2.0", "101.5", "3.0", d1 - 1500, d1 - 1500),
            (3, "102.0", "2.0", "103.0", "3.0", d1 + 4000, d1 + 4000),
        ],
        QUOTES_DATES[1]: [
            (4, "104.0", "2.0", "105.0", "3.0", d1 + 6000, d1 + 6000),
            (5, "106.0", "2.0", "107.0", "3.0", d2 - 2000, d2 - 2000),
        ],
        QUOTES_DATES[2]: [
            (6, "108.0", "2.0", "109.0", "3.0", d2 - 1000, d2 - 1000),
            (7, "110.0", "2.0", "111.0", "3.0", d2 + 2000, d2 + 2000),
        ],
        QUOTES_DATES[3]: [
            (8, "112.0", "2.0", "113.0", "3.0", d3 + 500, d3 + 500),
        ],
        QUOTES_DATES[4]: [
            (9, "114.0", "2.0", "115.0", "3.0", d5 - 1000, d5 - 1000),
            (10, "116.0", "2.0", "117.0", "3.0", d5 + 3000, d5 + 3000),
        ],
        QUOTES_DATES[5]: [
            (11, "118.0", "2.0", "119.0", "3.0", d5 + 4000, d5 + 4000),
        ],
    }
    objs = _make_empty_320_objects(symbol, overrides)

    # Full run
    books_full = tmp_path / "books_full"
    scratch_full = tmp_path / "scratch_full"
    books_full.mkdir()
    scratch_full.mkdir()
    rc = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=books_full,
        scratch_dir=scratch_full,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc == 0
    full_books_b = (books_full / f"books-{symbol}.parquet").read_bytes()
    full_mids_b = (books_full / f"mids-{symbol}.parquet").read_bytes()

    # Cut after every single one of the 6 days, restart after each.
    books_res = tmp_path / "books_res"
    scratch_res = tmp_path / "scratch_res"
    books_res.mkdir()
    scratch_res.mkdir()

    def _make_cutting_opener(base: _FakeOpener, limit: int) -> Any:
        state = {"n": 0}

        def _op(req: Any, timeout: float = 60.0) -> Any:
            if req.full_url.endswith(".zip") and limit < 999:
                state["n"] += 1
                if state["n"] > limit:
                    raise TimeoutError("simulated cut")
            return base(req, timeout=timeout)

        return _op

    for cut_limit in (1, 1, 1, 1, 1, 1, 999):
        rc_part = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=books_res,
            scratch_dir=scratch_res,
            min_free_bytes=0,
            symbol=symbol,
            opener=_make_cutting_opener(_FakeOpener(objs), cut_limit),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        assert rc_part == (0 if cut_limit == 999 else 5)

    assert (books_res / f"books-{symbol}.parquet").read_bytes() == full_books_b
    assert (books_res / f"mids-{symbol}.parquet").read_bytes() == full_mids_b

    # Kill between rename of day 1 file and its log line: day 1 must be fetched again.
    books_k = tmp_path / "books_kill"
    scratch_k = tmp_path / "scratch_kill"
    books_k.mkdir()
    scratch_k.mkdir()
    real_append = quotes.append_jsonl_event

    def _kill_before_day1_log(log_path: Path, event: dict[str, Any]) -> None:
        if event.get("event") == "finished_file" and event.get("period") == QUOTES_DATES[1]:
            raise RuntimeError("killed between rename and log")
        real_append(log_path, event)

    monkeypatch.setattr(quotes, "append_jsonl_event", _kill_before_day1_log)
    rc_kill = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=books_k,
        scratch_dir=scratch_k,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_kill == 1
    assert (books_k / f"day-{symbol}-{QUOTES_DATES[1]}.json").exists()
    monkeypatch.setattr(quotes, "append_jsonl_event", real_append)

    op_after_kill = _FakeOpener(objs)
    rc_res_k = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=books_k,
        scratch_dir=scratch_k,
        min_free_bytes=0,
        symbol=symbol,
        opener=op_after_kill,
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_res_k == 0
    assert quote_key(symbol, QUOTES_DATES[0]) not in op_after_kill.requested_keys
    assert quote_key(symbol, QUOTES_DATES[1]) in op_after_kill.requested_keys
    assert (books_k / f"books-{symbol}.parquet").read_bytes() == full_books_b
    assert (books_k / f"mids-{symbol}.parquet").read_bytes() == full_mids_b

    # Log whose last line is cut in the middle: repaired on restart and finishes identically.
    books_t = tmp_path / "books_trunc"
    scratch_t = tmp_path / "scratch_trunc"
    books_t.mkdir()
    scratch_t.mkdir()
    rc_cut = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=books_t,
        scratch_dir=scratch_t,
        min_free_bytes=0,
        symbol=symbol,
        opener=_make_cutting_opener(_FakeOpener(objs), 2),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_cut == 5
    log_p = books_t / f"quotes-{symbol}.jsonl"
    with log_p.open("ab") as fh:
        fh.write(b'{"event":"finished_file","period":"2023-05-18')
    rc_tr = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=books_t,
        scratch_dir=scratch_t,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_tr == 0
    events = []
    for line in log_p.read_text().splitlines():
        if not line.strip() or line.startswith('{"event":"finished_file","period":"2023-05-18'):
            continue
        events.append(json.loads(line))
    assert any(ev.get("event") == "start" and ev.get("repaired_truncated_line") is True for ev in events)
    assert (books_t / f"books-{symbol}.parquet").read_bytes() == full_books_b
    assert (books_t / f"mids-{symbol}.parquet").read_bytes() == full_mids_b


# --- Test 3 & Test 4: no-book reasons, wrong layout, format limit, 320 dates ---


def test_exact_320_dates_requested(tmp_path: Path) -> None:
    symbol = "ETHUSDT"
    orders_tbl = _make_orders_table(0, [{"t": QUOTES_FIRST_MS + 1000}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)
    books_dir = tmp_path / "books"
    scratch_dir = tmp_path / "scratch"
    books_dir.mkdir()
    scratch_dir.mkdir()

    # Write out expected 320 dates explicitly from month lengths (2024 is leap year).
    month_lengths = [
        (2023, 5, 16, 31),
        (2023, 6, 1, 30),
        (2023, 7, 1, 31),
        (2023, 8, 1, 31),
        (2023, 9, 1, 30),
        (2023, 10, 1, 31),
        (2023, 11, 1, 30),
        (2023, 12, 1, 31),
        (2024, 1, 1, 31),
        (2024, 2, 1, 29),
        (2024, 3, 1, 30),
    ]
    expected_dates = [f"{y:04d}-{m:02d}-{d:02d}" for y, m, d0, d1 in month_lengths for d in range(d0, d1 + 1)]
    assert len(expected_dates) == 320
    assert list(QUOTES_DATES) == expected_dates

    opener = _FakeOpener({})
    rc = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=books_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=opener,
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc == 0
    expected_keys = [f"data/futures/um/daily/bookTicker/{symbol}/{symbol}-bookTicker-{d}.zip" for d in expected_dates]
    assert opener.requested_keys == expected_keys


class _Quotes:
    """One coin with a book on the first three days, its folders, and a `quotes` on them. Other days have no file."""

    def __init__(self, root: Path) -> None:
        self.symbol = "ETHUSDT"
        orders = _make_orders_table(0, [{"t": QUOTES_FIRST_MS + 1000}])
        self.scored_dir, self.scored_sha = _setup_scored_for_one_coin(root, self.symbol, orders)
        self.books, self.scratch = root / "books", root / "scratch"
        self.books.mkdir()
        self.scratch.mkdir()
        rows = {}
        for i, d_str in enumerate(QUOTES_DATES[:3]):
            t_ms = QUOTES_FIRST_MS + i * 86_400_000 + 500
            rows[d_str] = [(i + 1, "10.0", "1.0", "10.1", "1.0", t_ms, t_ms)]
        self.objects = _make_empty_320_objects(self.symbol, rows)
        self.keys = [quote_key(self.symbol, d_str) for d_str in QUOTES_DATES]
        self.err = ""

    def run(self, opener: Any, **kwargs: Any) -> int:
        err = io.StringIO()
        args: dict[str, Any] = {
            "scored_dir": self.scored_dir,
            "scored_sha256": self.scored_sha,
            "books_dir": self.books,
            "scratch_dir": self.scratch,
            "min_free_bytes": 1_000,
            "symbol": self.symbol,
            "opener": opener,
            "sleep": lambda _s: None,
            "free_bytes_fn": lambda _p: 1_000,
            "stdout": io.StringIO(),
            "stderr": err,
        }
        args.update(kwargs)
        code = run_quotes(**args)
        self.err = err.getvalue()
        return code

    def finished(self) -> list[tuple[str, Any]]:
        lines = (self.books / f"quotes-{self.symbol}.jsonl").read_text(encoding="utf-8").splitlines()
        events = [json.loads(line) for line in lines]
        return [(e["period"], e["reason"]) for e in events if e["event"] == "finished_file"]


@pytest.mark.parametrize("short", ["books", "scratch", "before the checksum file"])
def test_quotes_stops_under_the_floor_and_asks_for_the_same_day_again(tmp_path: Path, short: str) -> None:
    env = _Quotes(tmp_path)
    opener = _FakeOpener(env.objects)
    day_2 = env.keys[1]
    zip_name = day_2.rsplit("/", 1)[-1]

    def free(path: Path) -> int:
        assert path in (env.books, env.scratch)
        if short == "before the checksum file":
            return 999 if day_2 in opener.requested_keys else 1_000
        over = len(opener.requested_keys) >= 2  # the first day's two files
        return 999 if over and path == getattr(env, short) else 1_000

    assert env.run(opener, free_bytes_fn=lambda _p: 999) == 4
    assert opener.requested_keys == []
    assert env.finished() == []

    assert env.run(opener, free_bytes_fn=free) == 4
    asked = [env.keys[0], f"{env.keys[0]}.CHECKSUM"]
    stopped_at = zip_name
    if short == "before the checksum file":
        asked, stopped_at = [*asked, day_2], f"{zip_name}.CHECKSUM"
    assert opener.requested_keys == asked
    assert env.err == f"STOPPED quotes day {QUOTES_DATES[1]} no_space: {stopped_at}\n"
    assert env.finished() == [(QUOTES_DATES[0], None)]
    assert not (env.books / f"refused-quotes-{env.symbol}.json").exists()
    assert not list(env.books.glob("quotes-*.json"))
    assert list(env.scratch.iterdir()) == []

    # Exactly at the floor it goes on, with the same day.
    again = _FakeOpener(env.objects)
    assert env.run(again) == 0
    assert again.requested_keys[:2] == [day_2, f"{day_2}.CHECKSUM"]
    assert env.finished()[:4] == [*((d_str, None) for d_str in QUOTES_DATES[:3]), (QUOTES_DATES[3], "missing")]


def test_quotes_cut_at_the_checksum_file_is_no_missing_day(tmp_path: Path) -> None:
    env = _Quotes(tmp_path)
    day_2 = env.keys[1]
    cut = _FakeOpener({**env.objects, f"{day_2}.CHECKSUM": urllib.error.URLError("cut")})
    assert env.run(cut) == 5
    assert cut.requested_keys == [env.keys[0], f"{env.keys[0]}.CHECKSUM", day_2, *[f"{day_2}.CHECKSUM"] * 4]
    assert env.err == f"CUT quotes day {QUOTES_DATES[1]} retries_exhausted: {day_2.rsplit('/', 1)[-1]}.CHECKSUM\n"
    assert env.finished() == [(QUOTES_DATES[0], None)]
    assert not (env.books / f"refused-quotes-{env.symbol}.json").exists()
    assert list(env.scratch.iterdir()) == []

    again = _FakeOpener(env.objects)
    assert env.run(again) == 0
    assert again.requested_keys[:2] == [day_2, f"{day_2}.CHECKSUM"]
    assert env.finished()[1] == (QUOTES_DATES[1], None)


def test_quotes_refuses_a_coin_that_was_not_scored(tmp_path: Path) -> None:
    env = _Quotes(tmp_path)
    opener = _FakeOpener({})
    assert env.run(opener, symbol="LTCUSDT") == 2
    assert env.err == "REFUSED quotes setup unknown_symbol: LTCUSDT\n"
    assert opener.requested_keys == []
    assert list(env.books.iterdir()) == []
    assert list(env.scratch.iterdir()) == []


def _change_last_byte(path: Path) -> None:
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 0xFF
    path.chmod(0o600)
    path.write_bytes(bytes(raw))


def test_quotes_refuses_when_the_file_of_a_finished_day_is_gone(tmp_path: Path) -> None:
    env = _Quotes(tmp_path)
    assert env.run(_FakeOpener({**env.objects, env.keys[2]: urllib.error.URLError("cut")})) == 5
    assert env.finished() == [(d_str, None) for d_str in QUOTES_DATES[:2]]
    gone = env.books / f"day-{env.symbol}-{QUOTES_DATES[0]}.json"
    gone.unlink()

    opener = _FakeOpener(env.objects)
    assert env.run(opener) == 2
    assert env.err == f"REFUSED quotes take-over missing_day_file: {gone.name}\n"
    assert opener.requested_keys == []
    assert not gone.exists()
    assert (env.books / f"day-{env.symbol}-{QUOTES_DATES[1]}.json").is_file()


@pytest.mark.parametrize("changed", ["scored.json", "orders-ETHUSDT.parquet"])
def test_quotes_refuses_a_changed_scoring(tmp_path: Path, changed: str) -> None:
    env = _Quotes(tmp_path)
    _change_last_byte(env.scored_dir / changed)
    opener = _FakeOpener(env.objects)
    assert env.run(opener) == 2
    rule = "scored_sha256_mismatch" if changed == "scored.json" else "orders_sha256_mismatch"
    assert env.err == f"REFUSED quotes setup {rule}: {changed}\n"
    assert opener.requested_keys == []
    assert list(env.books.iterdir()) == []


@pytest.mark.parametrize("table", ["books", "mids"])
def test_quotes_refuses_a_changed_table_beside_its_summary(tmp_path: Path, table: str) -> None:
    env = _Quotes(tmp_path)
    assert env.run(_FakeOpener(env.objects)) == 0
    assert env.run(_FakeOpener({})) == 0
    path = env.books / f"{table}-{env.symbol}.parquet"
    _change_last_byte(path)
    changed = path.read_bytes()

    opener = _FakeOpener(env.objects)
    assert env.run(opener) == 2
    assert env.err == f"REFUSED quotes summary-check table_sha256_mismatch: {path.name}\n"
    refused = json.loads((env.books / f"refused-quotes-{env.symbol}.json").read_text(encoding="utf-8"))
    assert refused["rule"] == "table_sha256_mismatch"
    assert opener.requested_keys == []
    assert path.read_bytes() == changed


def test_quotes_goes_on_after_a_read_only_temporary_day_file(tmp_path: Path) -> None:
    env = _Quotes(tmp_path)
    left = quotes._day_tmp_path(env.books, env.symbol, QUOTES_DATES[0])
    left.write_bytes(b"whole, but not renamed")
    left.chmod(0o400)
    assert env.run(_FakeOpener(env.objects)) == 0
    assert not left.exists()
    assert env.finished()[0] == (QUOTES_DATES[0], None)


def test_day_reasons_wrong_layout_and_format_limit(tmp_path: Path) -> None:
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    t_crossed = QUOTES_FIRST_MS + DAY_MS + 1000
    t_size = QUOTES_FIRST_MS + 2 * DAY_MS + 1000
    t_mid = QUOTES_FIRST_MS + 3 * DAY_MS + 1000
    orders_tbl = _make_orders_table(
        0,
        [
            {
                "t": t0,
                "status": "valid",
                "buy": {"price": 99.0, 60: {"status": "filled", "fill_rt": t0 + 1000}},
            },
            {"t": t_crossed},
            {"t": t_size},
            {"t": t_mid},
        ],
    )
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)

    # All no-book reasons + crossed (bid == ask) + size (0 qty) + valid midpoint
    bad_csum_key = quote_key(symbol, QUOTES_DATES[4])
    bad_csum_zip = _make_book_zip_bytes(
        symbol, QUOTES_DATES[4], _make_csv_bytes([(1, "10", "1", "11", "1", QUOTES_FIRST_MS + 4 * DAY_MS, 0)])
    )
    missing_csum_key = quote_key(symbol, QUOTES_DATES[5])
    missing_csum_zip = _make_book_zip_bytes(
        symbol, QUOTES_DATES[5], _make_csv_bytes([(1, "10", "1", "11", "1", QUOTES_FIRST_MS + 5 * DAY_MS, 0)])
    )
    objs = _make_empty_320_objects(
        symbol,
        {
            # Day 0: usable book (for midpoint of fill at t0 + 1000 + 60_000 -> 100.25)
            QUOTES_DATES[0]: [
                (1, "100.0", "2.0", "100.5", "2.0", t0 - 100, t0 - 100),
                (2, "100.0", "2.0", "100.5", "2.0", t0 + 60_000, t0 + 60_000),
            ],
            # Day 1: bid == ask -> crossed
            QUOTES_DATES[1]: [(10, "50.0", "1.0", "50.0", "1.0", t_crossed - 100, 0)],
            # Day 2: bid_qty == 0 -> no fault in file, book reason is "size"
            QUOTES_DATES[2]: [(20, "50.0", "0", "51.0", "1.0", t_size - 100, 0)],
            # Day 3: checksum mismatch
            QUOTES_DATES[3]: [(30, "50.0", "1.0", "51.0", "1.0", t_mid - 100, 0)],
            # Day 6: foreign time (exactly 2024-03-31 00:00 UTC)
            QUOTES_DATES[6]: [(60, "50.0", "1.0", "51.0", "1.0", QUOTES_END_MS, 0)],
            # Day 7: price 0 -> format (1st format day)
            QUOTES_DATES[7]: [(70, "0", "1.0", "51.0", "1.0", QUOTES_FIRST_MS + 7 * DAY_MS, 0)],
            # Day 8: header-only -> format (2nd format day)
            QUOTES_DATES[8]: _make_book_zip_bytes(symbol, QUOTES_DATES[8], (",".join(CSV_COLUMNS) + "\n").encode()),
        },
    )
    objs[f"{quote_key(symbol, QUOTES_DATES[3])}.CHECKSUM"] = (
        f"{'0' * 64}  {symbol}-bookTicker-{QUOTES_DATES[3]}.zip\n".encode("ascii")
    )
    # Day 4: malformed checksum file -> format (WAIT: that would be 3rd format day; put day 4 bad csum & drop day 8)
    del objs[quote_key(symbol, QUOTES_DATES[8])]
    del objs[f"{quote_key(symbol, QUOTES_DATES[8])}.CHECKSUM"]
    objs[bad_csum_key] = bad_csum_zip
    objs[f"{bad_csum_key}.CHECKSUM"] = b"not-a-checksum\n"
    # Day 5: missing checksum file -> missing
    objs[missing_csum_key] = missing_csum_zip
    # Days 9..19 are missing (10+ missing days in a row go on!)

    books_dir = tmp_path / "books_ok"
    scratch_dir = tmp_path / "scratch_ok"
    books_dir.mkdir()
    scratch_dir.mkdir()
    rc = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=books_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc == 0
    summary = json.loads((books_dir / f"quotes-{symbol}.json").read_text())
    by_date = {d["date"]: d for d in summary["dates"]}
    assert by_date[QUOTES_DATES[0]]["reason"] is None
    assert by_date[QUOTES_DATES[1]]["reason"] is None
    assert by_date[QUOTES_DATES[2]]["reason"] is None
    assert by_date[QUOTES_DATES[3]]["reason"] == "checksum"
    assert by_date[QUOTES_DATES[4]]["reason"] == "format"
    assert by_date[QUOTES_DATES[5]]["reason"] == "missing"
    assert by_date[QUOTES_DATES[6]]["reason"] == "foreign_time"
    assert by_date[QUOTES_DATES[7]]["reason"] == "format"
    assert all(by_date[QUOTES_DATES[i]]["reason"] == "missing" for i in range(9, 20))

    books_tbl = pq.read_table(books_dir / f"books-{symbol}.parquet")
    assert books_tbl.column("reason")[0].as_py() is None
    assert books_tbl.column("reason")[1].as_py() == "crossed"
    assert books_tbl.column("reason")[2].as_py() == "size"
    assert books_tbl.column("reason")[3].as_py() == "day_checksum"
    mids_tbl = pq.read_table(books_dir / f"mids-{symbol}.parquet")
    assert mids_tbl.column("mid_1")[0].as_py() == 100.25

    # Cut (exit 5) and 403 (exit 2) stop immediately and never make a day bookless.
    for err_val, exp_rc, exp_rule in ((TimeoutError("cut"), 5, None), (403, 2, "http_403")):
        b_dir = tmp_path / f"b_{exp_rc}"
        s_dir = tmp_path / f"s_{exp_rc}"
        b_dir.mkdir()
        s_dir.mkdir()
        stderr = io.StringIO()
        rc_e = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener({quote_key(symbol, QUOTES_DATES[0]): err_val}),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=stderr,
        )
        assert rc_e == exp_rc
        assert not (b_dir / f"day-{symbol}-{QUOTES_DATES[0]}.json").exists()
        if exp_rule is not None:
            assert exp_rule in stderr.getvalue()

    # Wrong layouts stop on day 1 with refusal file and no request for day 2.
    bad_layouts = {
        "member_name": _make_book_zip_bytes(symbol, QUOTES_DATES[0], _make_csv_bytes([]), member_name="wrong.csv"),
        "two_members": _make_book_zip_bytes(
            symbol, QUOTES_DATES[0], _make_csv_bytes([]), extra_member=("extra.csv", b"1\n")
        ),
        "bad_header": _make_book_zip_bytes(symbol, QUOTES_DATES[0], b"a,b,c,d,e,f,g\n"),
        "six_fields": _make_book_zip_bytes(
            symbol, QUOTES_DATES[0], _make_csv_bytes([(1, "10", "1", "11", "1", QUOTES_FIRST_MS)])
        ),
        "eight_fields": _make_book_zip_bytes(
            symbol, QUOTES_DATES[0], _make_csv_bytes([(1, "10", "1", "11", "1", QUOTES_FIRST_MS, 0, 99)])
        ),
        "empty_line": _make_book_zip_bytes(
            symbol,
            QUOTES_DATES[0],
            (
                ",".join(CSV_COLUMNS) + f"\n1,10,1,11,1,{QUOTES_FIRST_MS},0\n\n2,10,1,11,1,{QUOTES_FIRST_MS + 1},0\n"
            ).encode("ascii"),
        ),
    }
    for label, z_bytes in bad_layouts.items():
        b_dir = tmp_path / f"wl_{label}"
        s_dir = tmp_path / f"ws_{label}"
        b_dir.mkdir()
        s_dir.mkdir()
        op = _FakeOpener(_make_empty_320_objects(symbol, {QUOTES_DATES[0]: z_bytes}))
        stderr = io.StringIO()
        rc_wl = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=op,
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=stderr,
        )
        assert rc_wl == 2, label
        assert "wrong_layout" in stderr.getvalue(), label
        assert (b_dir / f"refused-quotes-{symbol}.json").exists(), label
        assert all(QUOTES_DATES[1] not in k for k in op.requested_keys), label

    # Day 5 (index 4): truncated/corrupt zip mid-row is format, letter in update_id is format.
    for label, z_bytes in (
        ("corrupt_mid_row", _make_truncated_mid_row_zip(symbol, QUOTES_DATES[4])),
        (
            "letter_update_id",
            _make_book_zip_bytes(
                symbol,
                QUOTES_DATES[4],
                _make_csv_bytes([("abc", "10", "1", "11", "1", QUOTES_FIRST_MS + 4 * DAY_MS, 0)]),
            ),
        ),
    ):
        b_dir = tmp_path / f"fmt5_{label}"
        s_dir = tmp_path / f"sfmt5_{label}"
        b_dir.mkdir()
        s_dir.mkdir()
        rc_f = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(_make_empty_320_objects(symbol, {QUOTES_DATES[4]: z_bytes})),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        assert rc_f == 0, label
        s = json.loads((b_dir / f"quotes-{symbol}.json").read_text())
        assert s["dates"][4]["reason"] == "format", label

    # Two format days before a restart and one after it stop with format_limit!
    b_fl = tmp_path / "b_fmtlim"
    s_fl = tmp_path / "s_fmtlim"
    b_fl.mkdir()
    s_fl.mkdir()
    fl_objs = _make_empty_320_objects(
        symbol,
        {
            QUOTES_DATES[0]: [("bad", "10", "1", "11", "1", QUOTES_FIRST_MS, 0)],
            QUOTES_DATES[1]: [("bad", "10", "1", "11", "1", QUOTES_FIRST_MS + DAY_MS, 0)],
            QUOTES_DATES[2]: TimeoutError("cut before day 2"),
        },
    )
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_fl,
            scratch_dir=s_fl,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(fl_objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 5
    )
    fl_objs2 = _make_empty_320_objects(
        symbol,
        {
            QUOTES_DATES[2]: [("bad", "10", "1", "11", "1", QUOTES_FIRST_MS + 2 * DAY_MS, 0)],
        },
    )
    stderr_fl = io.StringIO()
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_fl,
            scratch_dir=s_fl,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(fl_objs2),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=stderr_fl,
        )
        == 2
    )
    assert "format_limit" in stderr_fl.getvalue()
    assert (b_fl / f"refused-quotes-{symbol}.json").exists()


def test_item11_restart_other_scoring_and_missing_answer(tmp_path: Path) -> None:
    """Item 11: changed scored.json on restart (no refusal file, no request), log fields, and missing_answer."""
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_a = _make_orders_table(
        0,
        [
            {
                "t": t0,
                "status": "valid",
                "buy": {"price": 100.0, 60: {"status": "filled", "fill_rt": t0 + 1000}},
            }
        ],
    )
    orders_b = _make_orders_table(
        0,
        [
            {
                "t": t0,
                "status": "valid",
                "buy": {"price": 100.0, 60: {"status": "filled", "fill_rt": t0 + 2000}},
            }
        ],
    )
    sd_a, sha_a = _setup_scored_for_one_coin(tmp_path / "a", symbol, orders_a)
    sd_b, sha_b = _setup_scored_for_one_coin(tmp_path / "b", symbol, orders_b)

    objs = _make_empty_320_objects(
        symbol,
        {
            QUOTES_DATES[0]: [
                (1, "100.0", "1.0", "101.0", "1.0", t0 - 100, t0 - 100),
                (2, "100.5", "1.0", "101.5", "1.0", t0 + 200_000, t0 + 200_000),
            ],
        },
    )
    books_dir = tmp_path / "books"
    scratch_dir = tmp_path / "scratch"
    books_dir.mkdir()
    scratch_dir.mkdir()

    # Cut after day 0.
    def _cut_after_0(req: Any, timeout: float = 60.0) -> Any:
        if QUOTES_DATES[1] in req.full_url:
            raise TimeoutError("cut after day 0")
        return _FakeOpener(objs)(req, timeout=timeout)

    rc_cut = run_quotes(
        scored_dir=sd_a,
        scored_sha256=sha_a,
        books_dir=books_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=_cut_after_0,
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_cut == 5

    # Check start line holds scored_sha256 and quotes_py_sha256; finished_file holds scored_sha256.
    log_path = books_dir / f"quotes-{symbol}.jsonl"
    log_events = [json.loads(line) for line in log_path.read_text().splitlines() if line.strip()]
    start_evs = [ev for ev in log_events if ev.get("event") == "start"]
    fin_evs = [ev for ev in log_events if ev.get("event") == "finished_file"]
    assert start_evs[0].get("scored_sha256") == sha_a
    assert start_evs[0].get("quotes_py_sha256") == _sha256_file(Path(quotes.__file__))
    assert len(fin_evs) == 1 and fin_evs[0].get("scored_sha256") == sha_a

    # Put a .tmp file in books_dir to confirm nothing is removed on scored_sha256_mismatch.
    stale_tmp = books_dir / f".day-{symbol}-{QUOTES_DATES[1]}.json.tmp"
    stale_tmp.write_bytes(b"partial")
    before_files = {p.name: p.read_bytes() for p in books_dir.iterdir() if p.name != log_path.name}

    op_b = _FakeOpener(objs)
    err_b = io.StringIO()
    rc_b = run_quotes(
        scored_dir=sd_b,
        scored_sha256=sha_b,
        books_dir=books_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=op_b,
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=err_b,
    )
    assert rc_b == 2
    assert "scored_sha256_mismatch" in err_b.getvalue()
    assert not (books_dir / f"refused-quotes-{symbol}.json").exists()
    assert op_b.requested_keys == []
    after_files = {p.name: p.read_bytes() for p in books_dir.iterdir() if p.name != log_path.name}
    assert after_files == before_files

    # Missing scored_sha256 in a finished_file log line must also refuse with scored_sha256_mismatch.
    b_nosha = tmp_path / "books_nosha"
    s_nosha = tmp_path / "scratch_nosha"
    b_nosha.mkdir()
    s_nosha.mkdir()
    fillrun.append_jsonl_event(
        b_nosha / f"quotes-{symbol}.jsonl",
        {
            "event": "finished_file",
            "period": QUOTES_DATES[0],
            "reason": "missing",
            "zip_sha256": None,
            "rows": None,
            "day_sha256": "0" * 64,
        },
    )
    err_ns = io.StringIO()
    op_ns = _FakeOpener({})
    rc_ns = run_quotes(
        scored_dir=sd_a,
        scored_sha256=sha_a,
        books_dir=b_nosha,
        scratch_dir=s_nosha,
        min_free_bytes=0,
        symbol=symbol,
        opener=op_ns,
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=err_ns,
    )
    assert rc_ns == 2
    assert "scored_sha256_mismatch" in err_ns.getvalue()
    assert not (b_nosha / f"refused-quotes-{symbol}.json").exists()
    assert op_ns.requested_keys == []

    # Right command afterwards ends with 0.
    rc_ok = run_quotes(
        scored_dir=sd_a,
        scored_sha256=sha_a,
        books_dir=books_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_ok == 0

    # Change 2: a day file without one answer it must hold, with a fitting log line -> missing_answer.
    b_ma = tmp_path / "books_ma"
    s_ma = tmp_path / "scratch_ma"
    b_ma.mkdir()
    s_ma.mkdir()
    assert (
        run_quotes(
            scored_dir=sd_a,
            scored_sha256=sha_a,
            books_dir=b_ma,
            scratch_dir=s_ma,
            min_free_bytes=0,
            symbol=symbol,
            opener=_cut_after_0,
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 5
    )
    d0_file = b_ma / f"day-{symbol}-{QUOTES_DATES[0]}.json"
    d0_data = json.loads(d0_file.read_text())
    drop_x = t0
    keep_idx = [i for i, xv in enumerate(d0_data["answers"]["x"]) if xv != drop_x]
    assert len(keep_idx) < len(d0_data["answers"]["x"])
    for key in ("x", "bid", "bid_qty", "ask", "ask_qty", "clock"):
        d0_data["answers"][key] = [d0_data["answers"][key][i] for i in keep_idx]
    new_d0_raw = _json_bytes(d0_data)
    os.chmod(d0_file, 0o600)
    d0_file.write_bytes(new_d0_raw)
    os.chmod(d0_file, 0o400)
    new_d0_sha = _sha256_bytes(new_d0_raw)

    ma_log = b_ma / f"quotes-{symbol}.jsonl"
    ma_lines = []
    for line in ma_log.read_text().splitlines():
        ev = json.loads(line)
        if ev.get("event") == "finished_file" and ev.get("period") == QUOTES_DATES[0]:
            ev["day_sha256"] = new_d0_sha
        ma_lines.append(json.dumps(ev, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n")
    ma_log.write_text("".join(ma_lines))

    err_ma = io.StringIO()
    rc_ma = run_quotes(
        scored_dir=sd_a,
        scored_sha256=sha_a,
        books_dir=b_ma,
        scratch_dir=s_ma,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener({}),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=err_ma,
    )
    assert rc_ma == 2
    assert "missing_answer" in err_ma.getvalue()
    assert d0_file.name in err_ma.getvalue()

    # Needed time outside the 320 dates is an error too, never "missing".
    bad_orders = _make_orders_table(
        0,
        [
            {
                "t": QUOTES_POST_LIMIT_MS - 1000,
                "status": "valid",
                "buy": {"price": 100.0, 60: {"status": "filled", "fill_rt": QUOTES_END_MS - 1000}},
            }
        ],
    )
    missing_days = [DayBook(date_str=d, reason="missing", zip_sha256=None, rows=None) for d in QUOTES_DATES]
    with pytest.raises(RefusalError) as exc_oor:
        assemble_tables(missing_days, bad_orders)
    assert "missing" not in exc_oor.value.rule


def test_item12_machine_faults_and_encrypted_member(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Item 12: EIO, MemoryError, ArrowMemoryError exit 1 with no day/refusal file; encrypted member is format."""
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_tbl = _make_orders_table(0, [{"t": t0}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)
    rows = [(i + 1, "100.0", "1.0", "101.0", "1.0", t0 + i, t0 + i) for i in range(100)]
    objs = _make_empty_320_objects(symbol, {QUOTES_DATES[0]: rows})

    real_zip_open = zipfile.ZipFile.open

    def _make_eio_open(real_fn: Any) -> Any:
        def _eio_open(self: zipfile.ZipFile, name: Any, mode: str = "r", pwd: bytes | None = None) -> Any:
            raw_stream = real_fn(self, name, mode, pwd=pwd)

            class _FailingStream:
                def __init__(self, inner: Any) -> None:
                    self._inner = inner
                    self._calls = 0

                def read(self, n: int = -1) -> bytes:
                    self._calls += 1
                    if self._calls >= 2:
                        raise OSError(errno.EIO, "simulated i/o error")
                    return self._inner.read(n)

                def readline(self, n: int = -1) -> bytes:
                    return self._inner.readline(n)

                def readable(self) -> bool:
                    return True

                def seekable(self) -> bool:
                    return False

                def close(self) -> None:
                    self._inner.close()

                @property
                def closed(self) -> bool:
                    return self._inner.closed

                def __enter__(self) -> Any:
                    return self

                def __exit__(self, *args: Any) -> None:
                    self.close()

            return _FailingStream(raw_stream)

        return _eio_open

    real_validate = quotes._validate_and_extract_batch

    def _raise_mem(batch: pa.RecordBatch) -> Any:
        raise MemoryError("simulated oom")

    def _raise_arrow_mem(batch: pa.RecordBatch) -> Any:
        raise pa.ArrowMemoryError("simulated arrow oom")

    for label, patch_kind in (("eio", "eio"), ("memory_error", "mem"), ("arrow_memory_error", "amem")):
        b_dir = tmp_path / f"b_{label}"
        s_dir = tmp_path / f"s_{label}"
        b_dir.mkdir()
        s_dir.mkdir()
        if patch_kind == "eio":
            monkeypatch.setattr(zipfile.ZipFile, "open", _make_eio_open(real_zip_open))
        elif patch_kind == "mem":
            monkeypatch.setattr(quotes, "_validate_and_extract_batch", _raise_mem)
        else:
            monkeypatch.setattr(quotes, "_validate_and_extract_batch", _raise_arrow_mem)

        rc_err = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        assert rc_err == 1, label
        assert not (b_dir / f"day-{symbol}-{QUOTES_DATES[0]}.json").exists(), label
        assert not (b_dir / f"refused-quotes-{symbol}.json").exists(), label

        monkeypatch.setattr(zipfile.ZipFile, "open", real_zip_open)
        monkeypatch.setattr(quotes, "_validate_and_extract_batch", real_validate)

        rc_ok = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        assert rc_ok == 0, label

    # Encrypted member (flag_bits & 1) ends as format without opening the member.
    enc_buf = io.BytesIO()
    with zipfile.ZipFile(enc_buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(f"{symbol}-bookTicker-{QUOTES_DATES[0]}.csv", b"not-really-encrypted")
    enc_raw = bytearray(enc_buf.getvalue())
    lfh = enc_raw.index(b"PK\x03\x04")
    enc_raw[lfh + 6] |= 0x1
    cdh = enc_raw.index(b"PK\x01\x02")
    enc_raw[cdh + 8] |= 0x1
    enc_bytes = bytes(enc_raw)
    enc_path = tmp_path / f"{symbol}-bookTicker-{QUOTES_DATES[0]}.zip"
    enc_path.write_bytes(enc_bytes)
    enc_day = parse_book_zip(
        enc_path,
        symbol=symbol,
        date_str=QUOTES_DATES[0],
        zip_sha256=_sha256_bytes(enc_bytes),
        carry_in=None,
        needed_x=np.array([], dtype=np.int64),
    )
    assert enc_day.reason == "format"


class _OrderedMemberStream:
    """The member as the CSV reader gets it, with the order of two events forced: its bad row and its end.

    pyarrow reads ahead in a second thread, so by itself either event can come first. A read error also throws away
    the blocks that wait to be parsed, so the bad row may never be handled at all.
    - `row_first`: the read that would reach the end waits until the bad row was handled.
    - `end_first`: that read waits until the handler of the bad row has begun, and the handler then waits until the
      end was read (see the test).
    - `end_before_any_row`: the first read takes the whole member, so a read error is there before any row.
    """

    def __init__(self, inner: Any, size: int, order: str, events: list[str], hold_end: Any, end_read: Any) -> None:
        self._inner = inner
        self._size = size
        self._order = order
        self._events = events
        self._hold_end = hold_end
        self._end_read = end_read
        self._got = 0
        self._ahead: io.BytesIO | None = None

    def _read_member(self, n: int) -> bytes:
        try:
            out = self._inner.read(n)
        except zipfile.BadZipFile:
            self._events.append("read_error")
            self._end_read.set()
            raise
        self._got += len(out)
        if self._got == self._size and not self._end_read.is_set():
            self._events.append("end")
            self._end_read.set()
        return out

    def read(self, n: int = -1) -> bytes:
        if self._order == "end_before_any_row":
            if self._ahead is None:
                self._ahead = io.BytesIO(self._read_member(-1))
            return self._ahead.read(n)
        # A first read that asks for the whole member is not held: nothing could end the wait. The events tell it.
        if self._got and (n < 0 or self._got + n >= self._size) and not self._hold_end.wait(30):
            self._events.append("timeout")
        return self._read_member(n)

    def close(self) -> None:
        self._inner.close()

    @property
    def closed(self) -> bool:
        return self._inner.closed

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


@pytest.mark.parametrize(
    ("order", "broken", "expected_events", "expected_streams"),
    [
        ("row_first", True, ["bad_row"], 3),
        ("end_first", True, ["read_error", "bad_row"], 3),
        ("end_before_any_row", True, ["read_error"], 2),
        ("row_first", False, ["bad_row"], 3),
        ("end_first", False, ["end", "bad_row"], 3),
        ("end_before_any_row", False, ["end", "bad_row"], 3),
    ],
)
def test_item13_large_stored_member_draining(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    order: str,
    broken: bool,
    expected_events: list[str],
    expected_streams: int,
) -> None:
    """Item 13: large uncompressed member (> block_bytes and > 64 KiB) with 6-field row near start.

    A broken member is `format` and a whole one `wrong_layout`, whatever the reader meets first. When the bad row was
    seen, the member is read again to its end through a third stream, to find out whether it is broken. When the read
    error came before any row, that is known already and there is no third stream.
    """
    symbol = "BTCUSDT"
    d_str = QUOTES_DATES[0]
    # 5000 rows are 258 KiB, well over 64 KiB and 16 KiB, and 17 blocks, few enough to be read ahead whole.
    # `end_first` needs that. A pyarrow that reads less far ahead makes it fail with "timeout" in the events.
    z_bytes = _make_truncated_mid_row_zip(symbol, d_str, num_rows=5000, flip_end_byte=broken)
    assert len(z_bytes) > 180_000
    z_path = tmp_path / f"{symbol}-bookTicker-{d_str}.zip"
    z_path.write_bytes(z_bytes)

    events: list[str] = []
    row_begun = threading.Event()
    row_handled = threading.Event()
    end_read = threading.Event()
    hold_end = row_begun if order == "end_first" else row_handled
    opened_streams: list[Any] = []
    closed_at_open: list[list[bool]] = []
    real_zip_open = zipfile.ZipFile.open
    real_parse_options = quotes.pacsv.ParseOptions

    def _spy_open(self: zipfile.ZipFile, name: Any, mode: str = "r", pwd: bytes | None = None) -> Any:
        closed_at_open.append([bool(prev.closed) for prev in opened_streams])
        s = real_zip_open(self, name, mode, pwd=pwd)
        opened_streams.append(s)
        # Stream 0: header inspect, Stream 1: CSV reader (closed before drain), Stream 2: fresh drain stream.
        if len(opened_streams) == 2:
            return _OrderedMemberStream(s, self.getinfo(name).file_size, order, events, hold_end, end_read)
        return s

    def _ordered_parse_options(**kwargs: Any) -> Any:
        handler = kwargs["invalid_row_handler"]

        def _handler(row: Any) -> str:
            row_begun.set()
            if order == "end_first" and not end_read.wait(30):
                events.append("timeout")
            events.append("bad_row")
            verdict = handler(row)
            row_handled.set()
            return verdict

        return real_parse_options(**{**kwargs, "invalid_row_handler": _handler})

    monkeypatch.setattr(zipfile.ZipFile, "open", _spy_open)
    monkeypatch.setattr(quotes.pacsv, "ParseOptions", _ordered_parse_options)

    def _parse() -> DayBook:
        return parse_book_zip(
            z_path,
            symbol=symbol,
            date_str=d_str,
            zip_sha256=_sha256_bytes(z_bytes),
            carry_in=None,
            needed_x=np.array([], dtype=np.int64),
            block_bytes=16 * 1024,
        )

    if broken:
        assert _parse().reason == "format"
    else:
        with pytest.raises(RefusalError) as exc_wl:
            _parse()
        assert exc_wl.value.rule == "wrong_layout"

    # After the bad row the reader's thread may still note the end that was held back.
    assert events[: len(expected_events)] == expected_events
    assert "timeout" not in events
    assert order == "row_first" or len(events) == len(expected_events)
    assert len(opened_streams) == expected_streams
    if expected_streams == 3:
        assert closed_at_open[2] == [True, True]
        assert opened_streams[2] is not opened_streams[1]


def test_item14_does_the_day_run_on_beyond_midnight(tmp_path: Path) -> None:
    """Item 14: day 1 ends 50s past midnight; day 2 first id > day 1 last id, later id < day 1 last id."""
    symbol = "BTCUSDT"
    d0 = QUOTES_FIRST_MS
    d1 = d0 + DAY_MS
    needed_x = d1 + 5_000
    orders_tbl = _make_orders_table(0, [{"t": needed_x}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)
    objs = _make_empty_320_objects(
        symbol,
        {
            QUOTES_DATES[0]: [
                # Before the needed time: a version that joins day 2 by its first id answers with this row.
                (99, "98.0", "1.0", "99.0", "1.0", d1 + 1_000, d1 + 1_000),
                (100, "100.0", "1.0", "101.0", "1.0", d1 + 50_000, d1 + 50_000),
            ],
            QUOTES_DATES[1]: [
                (105, "102.0", "1.0", "103.0", "1.0", d1 + 10_000, d1 + 10_000),
                (90, "104.0", "1.0", "105.0", "1.0", d1 + 20_000, d1 + 20_000),
            ],
        },
    )
    b_dir = tmp_path / "books"
    s_dir = tmp_path / "scratch"
    b_dir.mkdir()
    s_dir.mkdir()
    rc = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_dir,
        scratch_dir=s_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc == 0
    books_tbl = pq.read_table(b_dir / f"books-{symbol}.parquet")
    assert books_tbl.column("usable")[0].as_py() is False
    assert books_tbl.column("reason")[0].as_py() == "no_row"
    assert books_tbl.column("bid")[0].as_py() is None
    assert books_tbl.column("age_ms")[0].as_py() is None


def test_item15_header_only_and_refusal_file_blocks_quotes(tmp_path: Path) -> None:
    """Item 15: header-only file is format through quotes; refusal file blocks quotes with exit 2 and no request."""
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_tbl = _make_orders_table(0, [{"t": t0}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)

    # Header-only day 0 through run_quotes.
    hdr_only = _make_book_zip_bytes(symbol, QUOTES_DATES[0], (",".join(CSV_COLUMNS) + "\n").encode("ascii"))
    b_hdr = tmp_path / "b_hdr"
    s_hdr = tmp_path / "s_hdr"
    b_hdr.mkdir()
    s_hdr.mkdir()
    rc_hdr = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_hdr,
        scratch_dir=s_hdr,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(_make_empty_320_objects(symbol, {QUOTES_DATES[0]: hdr_only})),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_hdr == 0
    summary = json.loads((b_hdr / f"quotes-{symbol}.json").read_text())
    assert summary["dates"][0]["reason"] == "format"
    assert summary["dates"][0]["rows"] == 0

    # Refusal file blocks quotes: exit 2, no request.
    b_ref = tmp_path / "b_ref"
    s_ref = tmp_path / "s_ref"
    b_ref.mkdir()
    s_ref.mkdir()
    (b_ref / f"refused-quotes-{symbol}.json").write_text("{}")
    op_ref = _FakeOpener({})
    err_ref = io.StringIO()
    rc_ref = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_ref,
        scratch_dir=s_ref,
        min_free_bytes=0,
        symbol=symbol,
        opener=op_ref,
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=err_ref,
    )
    assert rc_ref == 2
    assert "refusal_file_exists" in err_ref.getvalue()
    assert op_ref.requested_keys == []


# --- Test 5 & Test 6: section 5 slow reference, exact integer queue, invalid Part A posting times ---


def _slow_ref_section5(
    trades: list[tuple[int, int, float, float, bool]],
    t_post: int,
    is_buy: bool,
    order_price: float,
    order_qty: float,
    window_s: int,
    outcome: str,
) -> tuple[str, bool, bool, int | None, list[float], list[int], list[bool]]:
    """Plain-loop reference for section 5 over trades `(id, t, price, qty, buyer_maker)`."""
    # Compute rt and gap
    rows: list[tuple[int, float, float, bool, bool]] = []
    prev_id = None
    cur_rt = None
    for tid, t_ms, price, qty, bm in trades:
        gap = prev_id is not None and tid != prev_id + 1
        cur_rt = t_ms if cur_rt is None else max(cur_rt, t_ms)
        rows.append((cur_rt, price, qty, bm, gap))
        prev_id = tid

    def _marks(fill_i: int) -> tuple[list[float], list[int], list[bool]]:
        fill_rt = rows[fill_i][0]
        m_losses: list[float] = []
        m_ages: list[int] = []
        m_gaps: list[bool] = []
        for off_ms in MARK_OFFSETS_MS:
            mark = fill_rt + off_ms
            ref_i = 0
            for k in range(len(rows)):
                if rows[k][0] <= mark:
                    ref_i = k
                else:
                    break
            ref_rt, ref_price, _rq, _rbm, _rg = rows[ref_i]
            m_ages.append(mark - ref_rt)
            has_gap = False
            for k in range(fill_i + 1, ref_i + 1):
                if rows[k][4]:
                    has_gap = True
                    break
            m_gaps.append(has_gap)
            if is_buy:
                m_losses.append((order_price - ref_price) / order_price * 10000.0)
            else:
                m_losses.append((ref_price - order_price) / order_price * 10000.0)
        return (m_losses, m_ages, m_gaps)

    # Gap at rt == t_post cuts off both at once
    if any(r[4] and r[0] == t_post for r in rows):
        return ("cut_off", False, False, None, [], [], [])

    target_e8 = _decimal_to_e8(Decimal(repr(order_qty)))
    cum_e8 = 0
    w_end_rt = t_post + window_s * 1000
    tt = False
    ta = False
    for idx, (rt, price, qty, bm, gap) in enumerate(rows):
        if rt <= t_post:
            continue
        if rt > w_end_rt:
            return ("coverage_unknown" if gap else "unfilled", tt, ta, None, [], [], [])
        side_match = bm if is_buy else not bm
        if side_match and (price <= order_price if is_buy else price >= order_price):
            tt = True
        if side_match and price == order_price:
            ta = True
        if gap:
            return ("cut_off", tt, ta, None, [], [], [])
        if side_match and (price < order_price if is_buy else price > order_price):
            ml, ma, mg = _marks(idx)
            return ("filled", tt, ta, rt, ml, ma, mg)
        if outcome == "queue" and side_match and price == order_price:
            cum_e8 += _decimal_to_e8(Decimal(repr(qty)))
            if cum_e8 >= target_e8:
                ml, ma, mg = _marks(idx)
                return ("filled", tt, ta, rt, ml, ma, mg)
    return ("unfilled", tt, ta, None, [], [], [])


def test_section5_queue_and_edge_cases(tmp_path: Path) -> None:
    symbol = "BTCUSDT"
    base_t = _utc_ms(2023, 6, 1, 12, 0, 0)

    def _run_case(
        label: str,
        trades: list[tuple[int, int, float, float, bool]],
        *,
        is_buy: bool = True,
        price: float = 100.0,
        qty: float = 1.0,
        window_s: int = 60,
    ) -> tuple[dict[str, np.ndarray], dict[int, tuple[str, bool, bool]]]:
        side_tag = "buy" if is_buy else "sell"
        c_dir = tmp_path / f"s5_{label}_{side_tag}"
        _write_trade_month(c_dir, symbol, 2023, 6, trades)
        pq_path = c_dir / f"{symbol}-aggTrades-2023-06.parquet"
        res = quotecheck._score_best_quote_coin(
            [pq_path],
            symbol,
            np.array([base_t], dtype=np.int64),
            np.array([0], dtype=np.int8),
            np.array([True], dtype=np.bool_),
            np.array([price if is_buy else price - 1.0], dtype=np.float64),
            np.array([qty if is_buy else 1.0], dtype=np.float64),
            np.array([price if not is_buy else price + 1.0], dtype=np.float64),
            np.array([qty if not is_buy else 1.0], dtype=np.float64),
        )
        got: dict[int, tuple[str, bool, bool]] = {}
        st_names = (
            "seller_print",
            "buyer_print",
            "crossed",
            "gap",
            "cut_off",
            "coverage_unknown",
            "filled",
            "unfilled",
        )
        for o_code, o_name in ((0, "through"), (1, "queue")):
            m = (res["window_s"] == window_s) & (res["outcome"] == o_code) & (res["is_buy"] == is_buy)
            assert int(np.count_nonzero(m)) == 1
            st_s = st_names[int(res["status"][m][0])]
            tt_b = bool(res["touch_through"][m][0])
            ta_b = bool(res["touch_at"][m][0])
            got[o_code] = (st_s, tt_b, ta_b)
            exp_st, exp_tt, exp_ta, _exp_frt, exp_ml, exp_ma, exp_mg = _slow_ref_section5(
                trades, base_t, is_buy, price, qty, window_s, o_name
            )
            assert (st_s, tt_b, ta_b) == (exp_st, exp_tt, exp_ta), f"{label} {side_tag} {o_name}"
            if exp_st == "filled":
                for mk, lv, av, gv in zip(MARK_MINUTES, exp_ml, exp_ma, exp_mg, strict=True):
                    assert float(res[f"loss_{mk}"][m][0]) == pytest.approx(lv)
                    assert int(res[f"age_{mk}"][m][0]) == av
                    assert bool(res[f"gap_{mk}"][m][0]) is gv
        return (res, got)

    # Mirror every hand-made case for BOTH buy and sell.
    for is_buy in (True, False):
        p_at = 100.0 if is_buy else 101.0
        p_thr = 99.9 if is_buy else 101.1
        p_thr_far = 99.0 if is_buy else 102.0
        p_opp = 105.0 if is_buy else 95.0
        m_side = is_buy
        o_side = not is_buy

        # Queue reached exactly
        _, g = _run_case(
            "exact",
            [(1, base_t + 100, p_at, 0.4, m_side), (2, base_t + 200, p_at, 0.6, m_side)],
            is_buy=is_buy,
            price=p_at,
            qty=1.0,
        )
        assert g[0][0] == "unfilled" and g[1][0] == "filled"

        # One unit of 0.00000001 short
        _, g = _run_case(
            "short_1e8",
            [(1, base_t + 100, p_at, 0.99999999, m_side)],
            is_buy=is_buy,
            price=p_at,
            qty=1.0,
        )
        assert g[1][0] == "unfilled" and g[1][2] is True

        # Exact decimal sum: 0.1 + 0.2 == 0.3 (note: in float64 0.1 + 0.2 is 0.30000000000000004 >= 0.3).
        _, g = _run_case(
            "exact_01_02",
            [(1, base_t + 100, p_at, 0.1, m_side), (2, base_t + 200, p_at, 0.2, m_side)],
            is_buy=is_buy,
            price=p_at,
            qty=0.3,
        )
        assert g[1][0] == "filled"

        # Item 16: true float trap - ten trades of 0.1 sum to 0.9999999999999999 < 1.0 as floats.
        ten_tenths = [(i + 1, base_t + 100 + i, p_at, 0.1, m_side) for i in range(10)]
        f_acc = 0.0
        for _ in range(10):
            f_acc += 0.1
        assert f_acc < 1.0
        _, g = _run_case("float_trap_10x01", ten_tenths, is_buy=is_buy, price=p_at, qty=1.0)
        assert g[0][0] == "unfilled" and g[1][0] == "filled"

        # Print beyond price before queue reached
        _, g = _run_case(
            "through_first",
            [(1, base_t + 100, p_at, 0.2, m_side), (2, base_t + 200, p_thr, 0.1, m_side)],
            is_buy=is_buy,
            price=p_at,
            qty=1.0,
        )
        assert g[0][0] == "filled" and g[1][0] == "filled"

        # Gap row between queue fill and through fill: queue stays filled, through is cut_off
        _, g = _run_case(
            "gap_between",
            [
                (1, base_t + 100, p_at, 1.0, m_side),
                (3, base_t + 200, p_opp, 0.1, o_side),
                (4, base_t + 300, p_thr_far, 0.1, m_side),
            ],
            is_buy=is_buy,
            price=p_at,
            qty=1.0,
        )
        assert g[1][0] == "filled" and g[0][0] == "cut_off"

        # Gap row that would itself fill -> cut_off before price/qty used
        _, g = _run_case(
            "gap_self_fill",
            [(1, base_t + 100, p_opp, 0.1, o_side), (3, base_t + 200, p_thr_far, 5.0, m_side)],
            is_buy=is_buy,
            price=p_at,
        )
        assert g[0][0] == "cut_off" and g[1][0] == "cut_off"

        # Gap row at rt == t cuts off both at once
        _, g = _run_case(
            "gap_at_t",
            [(1, base_t - 10, p_opp, 0.1, o_side), (3, base_t, p_thr_far, 5.0, m_side)],
            is_buy=is_buy,
            price=p_at,
        )
        assert g[0] == ("cut_off", False, False) and g[1] == ("cut_off", False, False)

        # Ordinary matching trade at rt == t does nothing
        _, g = _run_case(
            "ordinary_at_t",
            [(1, base_t, p_thr_far, 5.0, m_side), (2, base_t + 100, p_opp, 1.0, o_side)],
            is_buy=is_buy,
            price=p_at,
        )
        assert g[0] == ("unfilled", False, False) and g[1] == ("unfilled", False, False)

        # Trade at exactly rt == t + W counts
        _, g = _run_case(
            "at_end_w",
            [(1, base_t + 60_000, p_thr_far, 0.1, m_side)],
            is_buy=is_buy,
            price=p_at,
            window_s=60,
        )
        assert g[0][0] == "filled" and g[1][0] == "filled"

        # Gap row at fill's own time with higher id -> gap_1 is True on mark
        res_mg, _ = _run_case(
            "gap_same_ms_mark",
            [
                (1, base_t + 100, p_thr_far, 0.5, m_side),
                (3, base_t + 100, p_opp, 0.5, o_side),
                (4, base_t + 61_000, p_at, 0.5, o_side),
            ],
            is_buy=is_buy,
            price=p_at,
        )
        m_mg = (res_mg["window_s"] == 60) & (res_mg["outcome"] == 0) & (res_mg["is_buy"] == is_buy)
        assert bool(res_mg["gap_1"][m_mg][0]) is True

        # Same ms in both orders of id: queue-completing first vs beyond-price first
        _, g1 = _run_case(
            "same_ms_q_first",
            [(1, base_t + 100, p_at, 1.0, m_side), (2, base_t + 100, p_thr_far, 0.1, m_side)],
            is_buy=is_buy,
            price=p_at,
            qty=1.0,
        )
        assert g1[1][0] == "filled" and g1[0][0] == "filled" and g1[1][2] is True
        _, g2 = _run_case(
            "same_ms_th_first",
            [(1, base_t + 100, p_thr_far, 0.1, m_side), (2, base_t + 100, p_at, 1.0, m_side)],
            is_buy=is_buy,
            price=p_at,
            qty=1.0,
        )
        assert g2[1][0] == "filled" and g2[0][0] == "filled" and g2[1][2] is False

        # First trade after window is a gap row -> coverage_unknown for open outcome only
        _, g = _run_case(
            "cov_unk_open_only",
            [(1, base_t + 100, p_at, 1.0, m_side), (3, base_t + 60_001, p_opp, 0.1, o_side)],
            is_buy=is_buy,
            price=p_at,
            qty=1.0,
        )
        assert g[1][0] == "filled" and g[0][0] == "coverage_unknown"

    # Boundary of section 1 posting times: 2024-03-30 22:54:59 is in, 22:55:00 is not
    t_in = _utc_ms(2024, 3, 30, 22, 54, 59)
    t_out = _utc_ms(2024, 3, 30, 22, 55, 0)
    assert QUOTES_FIRST_MS <= t_in < QUOTES_POST_LIMIT_MS
    assert t_out == QUOTES_POST_LIMIT_MS
    post_t, *_ = extract_needed_times(_make_orders_table(0, [{"t": t_in}, {"t": t_out}]))
    assert post_t.tolist() == [t_in]


def test_item17_section5_200_random_streams(tmp_path: Path) -> None:
    """Item 17: 200 random streams spanning two months and multiple row groups, compared to slow reference."""
    symbol = "BTCUSDT"
    st_names = ("seller_print", "buyer_print", "crossed", "gap", "cut_off", "coverage_unknown", "filled", "unfilled")
    july_start = _utc_ms(2023, 7, 1, 0, 0, 0)
    c_dir = tmp_path / "rand_s5"

    for draw in range(200):
        rng = np.random.default_rng(68500 + draw)
        n_posts = int(rng.integers(5, 21))
        # Start near end of June so streams span both 2023-06 and 2023-07 files.
        t_start = july_start - int(rng.integers(60_000, 900_000))
        post_list: list[int] = []
        t_p = t_start
        for _ in range(n_posts):
            t_p += int(rng.integers(1000, 120_000))
            post_list.append(t_p)
        post_t = np.asarray(post_list, dtype=np.int64)
        pa_codes = rng.integers(0, 5, size=n_posts, dtype=np.int8)
        usable = np.ones(n_posts, dtype=np.bool_)
        bids = rng.choice([99.5, 100.0, 100.5], size=n_posts).astype(np.float64)
        bid_qtys = rng.choice([0.1, 0.2, 0.3, 0.5, 1.0], size=n_posts).astype(np.float64)
        asks = (bids + rng.choice([0.5, 1.0], size=n_posts)).astype(np.float64)
        ask_qtys = rng.choice([0.1, 0.2, 0.3, 0.5, 1.0], size=n_posts).astype(np.float64)

        # Build trades covering [t_start - 5s, last_post + 66 min] with gaps, equal times, exact decimals.
        t_end = post_list[-1] + 66 * 60_000
        trades: list[tuple[int, int, float, float, bool]] = []
        tid = 1000
        t_cur = t_start - 5000
        while t_cur <= t_end:
            if rng.random() < 0.08:
                tid += int(rng.integers(2, 5))
            else:
                tid += 1
            if rng.random() < 0.25:
                dt = 0
            elif rng.random() < 0.12:
                dt = -int(rng.integers(1, 50))
            elif rng.random() < 0.06:
                dt = int(rng.integers(60_000, 300_000))
            else:
                dt = int(rng.integers(500, 15_000))
            t_cur += dt
            price = float(rng.choice([99.0, 99.5, 100.0, 100.5, 101.0, 101.5]))
            qty = float(rng.choice([0.1, 0.2, 0.3, 0.5, 1.0]))
            bm = bool(rng.random() < 0.5)
            trades.append((tid, max(t_start - 10_000, t_cur), price, qty, bm))

        # Split across June and July in stream order; keep split once t_cur reaches July.
        split_i = 0
        while split_i < len(trades) and trades[split_i][1] < july_start:
            split_i += 1
        june_rows = trades[:split_i]
        july_rows = trades[split_i:]
        if not june_rows or not july_rows:
            continue

        _write_trade_month(c_dir, symbol, 2023, 6, june_rows, row_group_size=11)
        _write_trade_month(c_dir, symbol, 2023, 7, july_rows, row_group_size=13)
        paths = [
            c_dir / f"{symbol}-aggTrades-2023-06.parquet",
            c_dir / f"{symbol}-aggTrades-2023-07.parquet",
        ]
        res = quotecheck._score_best_quote_coin(paths, symbol, post_t, pa_codes, usable, bids, bid_qtys, asks, ask_qtys)
        assert len(res["status"]) == n_posts * 12

        row_i = 0
        for p_i in range(n_posts):
            tp = int(post_t[p_i])
            for is_buy, o_price, o_qty in (
                (True, float(bids[p_i]), float(bid_qtys[p_i])),
                (False, float(asks[p_i]), float(ask_qtys[p_i])),
            ):
                for w_s in REST_WINDOWS_S:
                    for o_code, o_name in ((0, "through"), (1, "queue")):
                        exp_st, exp_tt, exp_ta, _exp_frt, exp_ml, exp_ma, exp_mg = _slow_ref_section5(
                            trades, tp, is_buy, o_price, o_qty, w_s, o_name
                        )
                        assert int(res["window_s"][row_i]) == w_s
                        assert int(res["outcome"][row_i]) == o_code
                        assert bool(res["is_buy"][row_i]) is is_buy
                        assert int(res["part_a"][row_i]) == int(pa_codes[p_i])
                        got_st = st_names[int(res["status"][row_i])]
                        assert got_st == exp_st, f"draw={draw} p={p_i} buy={is_buy} w={w_s} o={o_name}"
                        assert bool(res["touch_through"][row_i]) is exp_tt
                        assert bool(res["touch_at"][row_i]) is exp_ta
                        if exp_st == "filled":
                            for mk, lv, av, gv in zip(MARK_MINUTES, exp_ml, exp_ma, exp_mg, strict=True):
                                assert float(res[f"loss_{mk}"][row_i]) == pytest.approx(lv)
                                assert int(res[f"age_{mk}"][row_i]) == av
                                assert bool(res[f"gap_{mk}"][row_i]) is gv
                        row_i += 1


def test_fixed_numbers_of_the_spec_in_part_b() -> None:
    """Section 12 of the signed spec, written out: a changed limit is seen here and not only through the module."""
    assert quotes.BOOK_STALE_MS == 5_000
    assert (QUOTES_FIRST_MS, QUOTES_END_MS) == (1_684_195_200_000, 1_711_843_200_000)
    assert QUOTES_POST_LIMIT_MS == 1_711_843_200_000 - 300_000 - 3_600_000
    assert (len(QUOTES_DATES), QUOTES_DATES[0], QUOTES_DATES[-1]) == (320, "2023-05-16", "2024-03-30")
    assert (str(quotes.QUOTES_FIRST_DAY), str(quotes.QUOTES_LAST_DAY)) == (QUOTES_DATES[0], QUOTES_DATES[-1])
    assert (quotes.MAX_FORMAT_DAYS, quotes.SORT_LIMIT_ROWS) == (3, 60_000_000)
    assert (REST_WINDOWS_S, MARK_MINUTES) == ((10, 60, 300), (1, 5, 15, 60))
    assert MARK_OFFSETS_MS == (60_000, 300_000, 900_000, 3_600_000)
    assert (quotecheck.PRIMARY_WINDOW_S, quotecheck.SECONDARY_WINDOWS_S) == (60, (10, 300))
    assert quotecheck.OUTCOMES == ("through", "queue")


def test_table_2_at_every_place_beside_the_book() -> None:
    """Best bid 100, best ask 101. A buy at or below the bid rested, at or above the ask it crossed, else it improved.

    The same for a sell from the other side. The distance is counted from the best price in bp of the order's price.
    """
    buy_prices = [99.5, 100.0, 100.5, 101.0, 101.5]
    sell_prices = [101.5, 101.0, 100.5, 100.0, 99.5]
    times = [QUOTES_FIRST_MS + 1_000 * (i + 1) for i in range(5)]
    orders = _make_orders_table(
        0,
        [
            {"t": t, "status": "gap", "buy": {"price": bp}, "sell": {"price": sp}}
            for t, bp, sp in zip(times, buy_prices, sell_prices, strict=True)
        ],
    )
    book = {"usable": True, "reason": None, "bid": 100.0, "bid_qty": 1.0, "ask": 101.0, "ask_qty": 1.0, "age_ms": 5}
    books = pa.Table.from_pylist([{"t": t, **book} for t in times], schema=_BOOKS_SCHEMA)
    mids = pa.Table.from_pylist([], schema=_MIDS_SCHEMA)
    _t1, t2, _t4, _post_t, _codes = quotecheck._prepare_coin_table_arrays(orders, books, mids)

    rested, improved, crossed = 0, 1, 2
    assert t2["is_buy"].tolist() == [True] * 5 + [False] * 5
    assert t2["standing"].tolist() == [rested, rested, improved, crossed, crossed] * 2
    buy_dist = [(100.0 - 99.5) / 99.5 * 10000.0, 0.0, 0.0, 0.0, 0.0]
    sell_dist = [(101.5 - 101.0) / 101.5 * 10000.0, 0.0, 0.0, 0.0, 0.0]
    assert t2["dist_bps"].tolist() == buy_dist + sell_dist

    rows = quotecheck._build_table_2(("BTCUSDT",), [t2])
    for side, first in (("buy", buy_dist[0]), ("sell", sell_dist[0])):
        row = next(r for r in rows if (r["coin"], r["side"], r["period"]) == ("BTCUSDT", side, "all"))
        assert (row["total"], row["rested"], row["improved"], row["crossed"]) == (5, 2, 1, 2)
        assert row["rested_distance_bps"]["count"] == 2
        assert row["rested_distance_bps"]["mean"] == first / 2


def test_period_code_at_the_first_and_last_moment() -> None:
    """The first millisecond of a half-year belongs to it, the last one before it to the half-year before."""
    h2_2023 = int(datetime(2023, 7, 1, tzinfo=UTC).timestamp()) * 1000
    h1_2024 = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp()) * 1000
    moments = [QUOTES_FIRST_MS, h2_2023 - 1, h2_2023, h1_2024 - 1, h1_2024, QUOTES_POST_LIMIT_MS - 1]
    assert quotecheck._period_code(np.array(moments, dtype=np.int64)).tolist() == [0, 0, 1, 1, 2, 2]


def test_order_created_for_invalid_part_a_posting_time(tmp_path: Path) -> None:
    symbol = "BTCUSDT"
    base_t = _utc_ms(2023, 6, 1, 12, 0, 0)
    c_dir = tmp_path / "inv_pa"
    _write_trade_month(c_dir, symbol, 2023, 6, [(1, base_t + 100, 99.0, 1.0, True)])
    pq_path = c_dir / f"{symbol}-aggTrades-2023-06.parquet"
    res = quotecheck._score_best_quote_coin(
        [pq_path],
        symbol,
        np.array([base_t], dtype=np.int64),
        np.array([1], dtype=np.int8),  # seller_print
        np.array([True], dtype=np.bool_),
        np.array([100.0], dtype=np.float64),
        np.array([1.0], dtype=np.float64),
        np.array([101.0], dtype=np.float64),
        np.array([1.0], dtype=np.float64),
    )
    assert len(res["status"]) == 12  # 2 sides * 3 windows * 2 outcomes
    assert np.all(res["part_a"] == 1)


# --- Test 7, 7b, 8: 10-coin tables 1-4, check refusals, show withholding ---


def _build_ten_coin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Build a complete 10-coin environment for `check` and `show` tests (items 18, 19, 20, 21)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    rec_path = tmp_path / "coinlist.json"
    rec_raw = _json_bytes({"symbols": list(TEST_SYMBOLS), "code": {"registration_sha256": TEST_REG_SHA}})
    rec_path.write_bytes(rec_raw)
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", _sha256_bytes(rec_raw))
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)

    data_dir = tmp_path / "data"
    scored_dir = tmp_path / "scored"
    books_dir = tmp_path / "books"
    report_dir = tmp_path / "report"
    for d in (data_dir, scored_dir, books_dir, report_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Posting time in 2023H1 that fills in 2023H2 (2023-06-30 23:59:50 -> 2023-07-01 00:00:10).
    t_h1 = _utc_ms(2023, 6, 30, 23, 59, 50)
    t_h1_fill = _utc_ms(2023, 7, 1, 0, 0, 10)
    # Posting times in 2023H2.
    t_h2_a = _utc_ms(2023, 8, 1, 12, 0, 0)
    t_h2_b = _utc_ms(2023, 8, 2, 12, 0, 0)
    t_h2_c = _utc_ms(2023, 8, 3, 12, 0, 0)  # Part A seller_print, buy own_print=False
    t_h2_d = _utc_ms(2023, 8, 4, 12, 0, 0)  # Book unusable (old)
    t_h2_e = _utc_ms(2023, 8, 5, 12, 0, 0)  # Extra coin-0 seller_print (for unequal fills)
    t_h2_f = _utc_ms(2023, 8, 6, 12, 0, 0)  # Extra coin-0 rested buy/sell (distinct dists)
    # Posting times in 2024H1 (all before 2024-03-30 22:55 UTC).
    t_24_mid = _utc_ms(2024, 2, 1, 12, 0, 0)  # All 10 coins valid; coin 0 has fill without midpoint
    t_24_co = _utc_ms(2024, 2, 2, 12, 0, 0)  # Coin 0 buyer_print: cut_off with touches
    t_24_cu = _utc_ms(2024, 2, 3, 12, 0, 0)  # Coin 0 buyer_print: coverage_unknown at 60s with touches
    t_24_uf = _utc_ms(2024, 2, 4, 12, 0, 0)  # Coin 0 buyer_print: unfilled (through) / filled (queue)
    t_24_un = _utc_ms(2024, 2, 5, 12, 0, 0)  # Coin 0 buyer_print: unfilled (both), no touches
    t_24_gap = _utc_ms(2024, 2, 6, 12, 0, 0)  # Coin 0 buyer_print: filled with gap before marks
    t_24_stale = _utc_ms(2024, 2, 7, 12, 0, 0)  # Coin 0 buyer_print: filled with stale ref at 5/15/60m
    t_24_clean = _utc_ms(2024, 2, 8, 12, 0, 0)  # Coin 0 buyer_print: clean fill at all 4 marks

    sources: list[dict[str, Any]] = []
    scored_files: list[dict[str, Any]] = []

    for c_idx, sym in enumerate(TEST_SYMBOLS):
        c_dir = data_dir / sym
        next_tid = 1

        def _row(t_ms: int, price: float, qty: float, bm: bool) -> tuple[int, int, float, float, bool]:
            nonlocal next_tid
            tid = next_tid
            next_tid += 1
            return (tid, t_ms, price, qty, bm)

        for y in (2023, 2024):
            for m in range(1, 13):
                if y == 2023 and m == 6:
                    t_rows = [
                        _row(t_h1 + 100, 100.0, 1.0, False),
                        _row(t_h1 + 5000, 101.0, 1.0, False),
                    ]
                elif y == 2023 and m == 7:
                    # Fills t_h1 buy-at-bid (100.0) via 99.0 and sell-at-ask (102.0) via 103.0.
                    t_rows = [
                        _row(t_h1_fill, 99.0, 1.0, True),
                        _row(t_h1_fill + 1, 103.0, 1.0, False),
                        _row(t_h1_fill + 60_000, 99.0, 1.0, False),
                        _row(t_h1_fill + 300_000, 98.0, 1.0, False),
                        _row(t_h1_fill + 900_000, 99.5, 1.0, False),
                        _row(t_h1_fill + 3_600_000, 99.2, 1.0, False),
                    ]
                elif y == 2023 and m == 8:
                    t_rows = []
                    if c_idx == 0:
                        # Coin 0 ONLY fills at t_h2_a (60s/300s) with mark price 90.0 (different loss).
                        t_rows.extend(
                            [
                                _row(t_h2_a + 15_000, 99.0, 1.0, True),
                                _row(t_h2_a + 15_001, 104.0, 1.0, False),
                                _row(t_h2_a + 75_000, 90.0, 1.0, False),
                                _row(t_h2_a + 315_000, 92.0, 1.0, False),
                                _row(t_h2_a + 915_000, 94.0, 1.0, False),
                                _row(t_h2_a + 3_615_000, 96.0, 1.0, False),
                            ]
                        )
                    else:
                        # Coins 1..9 have quiet trades at t_h2_a (no fill).
                        t_rows.append(_row(t_h2_a + 15_000, 101.0, 0.5, False))
                    # At t_h2_c (seller_print): all 10 coins fill at +1s (10s, 60s, 300s).
                    t_rows.extend(
                        [
                            _row(t_h2_c + 1000, 99.0, 1.0, True),
                            _row(t_h2_c + 1001, 103.0, 1.0, False),
                            _row(t_h2_c + 61_000, 98.0, 1.0, False),
                            _row(t_h2_c + 301_000, 97.0, 1.0, False),
                            _row(t_h2_c + 901_000, 96.0, 1.0, False),
                            _row(t_h2_c + 3_601_000, 95.0, 1.0, False),
                        ]
                    )
                    if c_idx == 0:
                        # Coin 0 has extra seller_print fill at t_h2_e with mark price 85.0.
                        t_rows.extend(
                            [
                                _row(t_h2_e + 1000, 99.0, 1.0, True),
                                _row(t_h2_e + 1001, 103.0, 1.0, False),
                                _row(t_h2_e + 61_000, 85.0, 1.0, False),
                                _row(t_h2_e + 301_000, 86.0, 1.0, False),
                                _row(t_h2_e + 901_000, 87.0, 1.0, False),
                                _row(t_h2_e + 3_601_000, 88.0, 1.0, False),
                            ]
                        )
                elif y == 2024 and m == 2:
                    t_rows = [_row(t_24_mid + 1000, 101.0, 0.5, False)]
                    if c_idx == 0:
                        # t_24_co: touches at best quotes, then gap inside 60s window
                        t_rows.extend(
                            [
                                _row(t_24_co + 1000, 100.0, 0.5, True),
                                _row(t_24_co + 1001, 102.0, 0.5, False),
                            ]
                        )
                        next_tid += 1
                        t_rows.append(_row(t_24_co + 2000, 101.0, 0.1, False))
                        # t_24_cu: touches at best quotes, then gap just after 60s window
                        t_rows.extend(
                            [
                                _row(t_24_cu + 1000, 100.0, 0.4, True),
                                _row(t_24_cu + 1001, 102.0, 0.4, False),
                            ]
                        )
                        next_tid += 1
                        t_rows.append(_row(t_24_cu + 60_001, 101.0, 0.1, False))
                        # t_24_uf: unfilled for through, filled for queue (qty 1.0 at exact best quotes)
                        t_rows.extend(
                            [
                                _row(t_24_uf + 1000, 100.0, 1.0, True),
                                _row(t_24_uf + 1001, 102.0, 1.0, False),
                                _row(t_24_uf + 59_000, 100.0, 0.1, False),
                                _row(t_24_uf + 298_000, 103.0, 0.1, False),
                                _row(t_24_uf + 897_000, 105.5, 0.1, False),
                                _row(t_24_uf + 3_596_000, 108.0, 0.1, False),
                            ]
                        )
                        # t_24_un: unfilled for both outcomes, no touches, no gap
                        t_rows.extend(
                            [
                                _row(t_24_un + 10_000, 101.0, 0.5, False),
                                _row(t_24_un + 70_000, 101.0, 0.5, False),
                            ]
                        )
                        # t_24_gap: filled for both outcomes, gap right after fills before all 4 marks
                        t_rows.extend(
                            [
                                _row(t_24_gap + 1000, 99.0, 1.0, True),
                                _row(t_24_gap + 1001, 103.0, 1.0, False),
                            ]
                        )
                        next_tid += 1
                        t_rows.extend(
                            [
                                _row(t_24_gap + 1500, 101.0, 0.1, False),
                                _row(t_24_gap + 60_000, 91.0, 0.1, False),
                                _row(t_24_gap + 299_000, 96.0, 0.1, False),
                                _row(t_24_gap + 898_000, 94.0, 0.1, False),
                                _row(t_24_gap + 3_597_000, 92.0, 0.1, False),
                            ]
                        )
                        # t_24_stale: filled for both, clean at 1m (age 5s), stale at 5/15/60m (age 71s)
                        t_rows.extend(
                            [
                                _row(t_24_stale + 1000, 99.0, 1.0, True),
                                _row(t_24_stale + 1001, 103.0, 1.0, False),
                                _row(t_24_stale + 56_000, 95.0, 0.1, False),
                                _row(t_24_stale + 230_000, 90.0, 0.1, False),
                                _row(t_24_stale + 830_000, 88.0, 0.1, False),
                                _row(t_24_stale + 3_530_000, 86.0, 0.1, False),
                            ]
                        )
                        # t_24_clean: filled for both, clean at all 4 marks with non-zero ages
                        t_rows.extend(
                            [
                                _row(t_24_clean + 1000, 99.0, 1.0, True),
                                _row(t_24_clean + 1001, 103.0, 1.0, False),
                                _row(t_24_clean + 58_000, 101.0, 0.1, False),
                                _row(t_24_clean + 297_000, 104.0, 0.1, False),
                                _row(t_24_clean + 896_000, 106.0, 0.1, False),
                                _row(t_24_clean + 3_595_000, 108.0, 0.1, False),
                            ]
                        )
                else:
                    t_rows = [_row(_utc_ms(y, m, 1, 0, 0, 0, 1), 100.0, 1.0, False)]
                sources.append(_write_trade_month(c_dir, sym, y, m, t_rows))

        blocks: list[dict[str, Any]] = [
            {
                "t": t_h1,
                "status": "valid",
                "buy": {
                    "price": 100.0,
                    60: {
                        "status": "filled",
                        "fill_rt": t_h1_fill,
                        "ref_1": 99.0,  # trade loss = 100 bp
                        "ref_5": 98.0,  # trade loss = 200 bp
                        "ref_15": 99.0,
                        "ref_60": 99.0,
                    },
                    300: {
                        "status": "filled",
                        "fill_rt": t_h1_fill,
                        "ref_1": 97.0,  # trade loss = 300 bp
                        "ref_5": 96.0,  # trade loss = 400 bp
                        "ref_15": 97.0,
                        "ref_60": 97.0,
                    },
                },
                "sell": {
                    "price": 105.0,
                    60: {
                        "status": "filled",
                        "fill_rt": t_h1_fill,
                        "ref_1": 106.05,  # trade loss = 100 bp
                        "ref_5": 107.1,  # trade loss = 200 bp
                        "ref_15": 106.05,
                        "ref_60": 106.05,
                    },
                    300: {
                        "status": "filled",
                        "fill_rt": t_h1_fill,
                        "ref_1": 108.15,  # trade loss = 300 bp
                        "ref_5": 109.2,  # trade loss = 400 bp
                        "ref_15": 108.15,
                        "ref_60": 108.15,
                    },
                },
            },
            {
                "t": t_h2_a,
                "status": "valid",
                "buy": {"price": 101.0},  # improved (bid=100, ask=102)
                "sell": {"price": 101.5},  # improved
            },
            {
                "t": t_h2_b,
                "status": "valid",
                "buy": {"price": 103.0},  # crossed (ask=102)
                "sell": {"price": 99.0},  # crossed (bid=100)
            },
            {
                "t": t_h2_c,
                "status": "seller_print",
                "buy": {"price": None},
                "sell": {"price": 105.0},  # rested (ask=102)
            },
            {
                "t": t_h2_d,
                "status": "valid",
                "buy": {"price": 100.0},
                "sell": {"price": 105.0},
            },
        ]
        if c_idx == 0:
            # Give coin 0 an extra fill WITH midpoint at t_h2_a (loss=400 vs 100) and
            # an extra fill WITHOUT midpoint at t_h2_b (huge trade loss 5000 bp).
            blocks[1]["buy"][60] = {
                "status": "filled",
                "fill_rt": t_h2_a + 1000,
                "ref_1": 96.96,  # trade loss = 400 bp
                "ref_5": 95.95,  # trade loss = 500 bp
                "ref_15": 96.96,
                "ref_60": 96.96,
            }
            blocks[2]["buy"][60] = {
                "status": "filled",
                "fill_rt": t_h2_b + 1000,
                "ref_1": 51.5,  # HUGE trade loss = 5000 bp, NO midpoint!
                "ref_5": 51.5,
                "ref_15": 51.5,
                "ref_60": 51.5,
            }
            blocks.append(
                {
                    "t": t_h2_e,
                    "status": "seller_print",
                    "buy": {"price": None},
                    "sell": {"price": 105.0},
                }
            )
            blocks.append(
                {
                    "t": t_h2_f,
                    "status": "valid",
                    "buy": {"price": 100.0},  # rested with bid=106 -> 600 bp
                    "sell": {"price": 105.0},  # rested with ask=101 -> 380.95 bp
                }
            )
        blocks.append(
            {
                "t": t_24_mid,
                "status": "valid",
                "buy": {
                    "price": 100.0,  # rested at bid=100 -> 0 bp
                    300: {
                        "status": "filled",
                        "fill_rt": t_24_mid + 1000,
                        "ref_1": 99.0,  # trade loss = 100 bp
                        "ref_5": 97.0,  # trade loss = 300 bp
                        "ref_15": 99.0,
                        "ref_60": 99.0,
                    },
                },
                "sell": {"price": 105.0},  # rested at ask=102 -> 30000/105 bp
            }
        )
        if c_idx == 0:
            for t_bp in (t_24_co, t_24_cu, t_24_uf, t_24_un, t_24_gap, t_24_stale, t_24_clean):
                blocks.append(
                    {
                        "t": t_bp,
                        "status": "buyer_print",
                        "buy": {"price": None},
                        "sell": {"price": None},
                    }
                )

        o_tbl = _make_orders_table(c_idx, blocks)
        o_size, o_sha = _write_orders_parquet(scored_dir / f"orders-{sym}.parquet", o_tbl)
        s_raw = b"{}\n"
        (scored_dir / f"stream-{sym}.json").write_bytes(s_raw)
        scored_files.append({"name": f"orders-{sym}.parquet", "bytes": o_size, "sha256": o_sha})
        scored_files.append({"name": f"stream-{sym}.json", "bytes": len(s_raw), "sha256": _sha256_bytes(s_raw)})

    scored_payload = {
        "symbols": list(TEST_SYMBOLS),
        "files": scored_files,
        "sources": sources,
    }
    scored_raw = _json_bytes(scored_payload)
    scored_sha = _sha256_bytes(scored_raw)
    (scored_dir / "scored.json").write_bytes(scored_raw)

    for _c_idx, sym in enumerate(TEST_SYMBOLS):
        o_tbl = pq.read_table(scored_dir / f"orders-{sym}.parquet")
        post_t, fill_t, fill_side, fill_w, _nx = extract_needed_times(o_tbl)

        b_usable: list[bool] = []
        b_reason: list[str | None] = []
        b_bid: list[float | None] = []
        b_bq: list[float | None] = []
        b_ask: list[float | None] = []
        b_aq: list[float | None] = []
        b_age: list[int | None] = []
        for tv in post_t.tolist():
            if tv == t_h1:
                b_usable.append(True)
                b_reason.append(None)
                b_bid.append(102.0)  # buy=100 -> 200 bp rested
                b_bq.append(1.0)
                b_ask.append(103.0)  # sell=105 -> 20000/105 bp rested
                b_aq.append(1.0)
                b_age.append(100)
            elif tv == t_h2_d:
                b_usable.append(False)
                b_reason.append("old")
                b_bid.append(100.0)
                b_bq.append(1.0)
                b_ask.append(102.0)
                b_aq.append(1.0)
                b_age.append(6000)
            elif tv == t_h2_f:
                b_usable.append(True)
                b_reason.append(None)
                b_bid.append(106.0)  # buy=100 -> 600 bp rested
                b_bq.append(1.0)
                b_ask.append(101.0)
                b_aq.append(1.0)
                b_age.append(100)
            else:
                b_usable.append(True)
                b_reason.append(None)
                b_bid.append(100.0)
                b_bq.append(1.0)
                b_ask.append(102.0)
                b_aq.append(1.0)
                b_age.append(100)

        b_tbl = pa.Table.from_arrays(
            [
                pa.array(post_t, type=pa.int64()),
                pa.array(b_usable, type=pa.bool_()),
                pa.array(b_reason, type=pa.string()),
                pa.array(b_bid, type=pa.float64()),
                pa.array(b_bq, type=pa.float64()),
                pa.array(b_ask, type=pa.float64()),
                pa.array(b_aq, type=pa.float64()),
                pa.array(b_age, type=pa.int64()),
            ],
            schema=_BOOKS_SCHEMA,
        )
        b_bytes = quotes._table_to_zstd_bytes(b_tbl)
        (books_dir / f"books-{sym}.parquet").write_bytes(b_bytes)

        # Build mids table:
        # - t_h1 buy 60: mid_1=98.0 (mid loss 200, trade 100 -> diff +100), mid_5=97.0 (300 vs 200 -> +100)
        # - t_h1 buy 300: mid_1=96.0 (400 vs 300 -> +100), mid_5=95.0 (500 vs 400 -> +100)
        # - t_h1 sell 60: mid_1=105.525 (50 vs 100 -> diff -50), mid_5=106.05 (100 vs 200 -> -100)
        # - t_h1 sell 300: mid_1=107.1 (200 vs 300 -> -100), mid_5=108.15 (300 vs 400 -> -100)
        # - coin 0 t_h2_a buy 60: mid_1=94.94 (600 vs 400 -> +200), mid_5=93.93 (700 vs 500 -> +200)
        # - coin 0 t_h2_b buy 60: NO midpoint (usable=False)
        m_cols: dict[str, list[Any]] = {}
        for mk in MARK_MINUTES:
            m_cols[f"usable_{mk}"] = []
            m_cols[f"mid_{mk}"] = []
            m_cols[f"age_{mk}"] = []
        for tv, sv, wv in zip(fill_t.tolist(), fill_side.tolist(), fill_w.tolist(), strict=True):
            if tv == t_h2_b or (tv == t_24_mid and _c_idx == 0):
                for mk in MARK_MINUTES:
                    m_cols[f"usable_{mk}"].append(False)
                    m_cols[f"mid_{mk}"].append(None)
                    m_cols[f"age_{mk}"].append(None)
            elif tv == t_24_mid and sv == "buy" and wv == 300:
                vals = {1: 98.0, 5: 95.0, 15: 98.0, 60: 98.0}
                for mk in MARK_MINUTES:
                    m_cols[f"usable_{mk}"].append(True)
                    m_cols[f"mid_{mk}"].append(vals[mk])
                    m_cols[f"age_{mk}"].append(100)
            elif tv == t_h2_a and sv == "buy" and wv == 60:
                vals = {1: 94.94, 5: 93.93, 15: 94.94, 60: 94.94}
                for mk in MARK_MINUTES:
                    m_cols[f"usable_{mk}"].append(True)
                    m_cols[f"mid_{mk}"].append(vals[mk])
                    m_cols[f"age_{mk}"].append(100)
            elif tv == t_h1 and sv == "buy" and wv == 60:
                vals = {1: 98.0, 5: 97.0, 15: 98.0, 60: 98.0}
                for mk in MARK_MINUTES:
                    m_cols[f"usable_{mk}"].append(True)
                    m_cols[f"mid_{mk}"].append(vals[mk])
                    m_cols[f"age_{mk}"].append(100)
            elif tv == t_h1 and sv == "buy" and wv == 300:
                vals = {1: 96.0, 5: 95.0, 15: 96.0, 60: 96.0}
                for mk in MARK_MINUTES:
                    m_cols[f"usable_{mk}"].append(True)
                    m_cols[f"mid_{mk}"].append(vals[mk])
                    m_cols[f"age_{mk}"].append(100)
            elif tv == t_h1 and sv == "sell" and wv == 60:
                vals = {1: 105.525, 5: 106.05, 15: 105.525, 60: 105.525}
                for mk in MARK_MINUTES:
                    m_cols[f"usable_{mk}"].append(True)
                    m_cols[f"mid_{mk}"].append(vals[mk])
                    m_cols[f"age_{mk}"].append(100)
            else:
                vals = {1: 107.1, 5: 108.15, 15: 107.1, 60: 107.1}
                for mk in MARK_MINUTES:
                    m_cols[f"usable_{mk}"].append(True)
                    m_cols[f"mid_{mk}"].append(vals[mk])
                    m_cols[f"age_{mk}"].append(100)

        m_arrays = [
            pa.array(fill_t, type=pa.int64()),
            pa.array(fill_side.tolist(), type=pa.string()),
            pa.array(fill_w, type=pa.int16()),
        ]
        for mk in MARK_MINUTES:
            m_arrays.extend(
                [
                    pa.array(m_cols[f"usable_{mk}"], type=pa.bool_()),
                    pa.array(m_cols[f"mid_{mk}"], type=pa.float64()),
                    pa.array(m_cols[f"age_{mk}"], type=pa.int64()),
                ]
            )
        m_tbl = pa.Table.from_arrays(m_arrays, schema=_MIDS_SCHEMA)
        m_bytes = quotes._table_to_zstd_bytes(m_tbl)
        (books_dir / f"mids-{sym}.parquet").write_bytes(m_bytes)

        q_summary = {
            "symbol": sym,
            "dates": [
                {
                    "date": d,
                    "zip_sha256": None,
                    "rows": None,
                    "reason": "missing",
                    "clock_raised_rows": None,
                    "clock_raised_max_ms": None,
                    "exponent_rows": None,
                }
                for d in QUOTES_DATES
            ],
            "starts": 1,
            "retries": 0,
            "books_sha256": _sha256_bytes(b_bytes),
            "mids_sha256": _sha256_bytes(m_bytes),
            "scored_sha256": scored_sha,
            "quotes_py_sha256": _sha256_file(Path(quotes.__file__)),
        }
        (books_dir / f"quotes-{sym}.json").write_bytes(_json_bytes(q_summary))

    return {
        "record_path": rec_path,
        "data_dir": data_dir,
        "scored_dir": scored_dir,
        "scored_sha256": scored_sha,
        "books_dir": books_dir,
        "report_dir": report_dir,
    }


_NUMBER_RUN = re.compile(r"[0-9.eE+-]+")


def _values_in_text(values: list[str], text: str) -> list[str]:
    """The values that stand anywhere in `text`, the same answer as `value in text` for each of them.

    A value holds only characters of a number, so wherever it stands it lies inside one unbroken run of such
    characters. Each different run is searched once, which is fast when a long text repeats few of them.
    """
    assert all(_NUMBER_RUN.fullmatch(value) for value in values)
    runs = "\n".join(sorted(set(_NUMBER_RUN.findall(text))))
    return [value for value in values if value in runs]


def test_search_for_withheld_values_equals_the_plain_search() -> None:
    """Each way a withheld value can stand in a text: found, or missed, exactly as `value in text` does it."""
    count, rate, small, upper = "77000123", "0.3100001234567", "1.234567e-05", "1.234567E-05"
    planted = [
        # (text, value, does it stand in the text)
        (f'{{"touch_at": {count}}}', count, True),
        (f'{{"touch_at_rate": {rate}}}', rate, True),
        (f"rate {small} of all", small, True),
        (f"rate {upper} of all", upper, True),
        (f"-{count}", count, True),
        (f"+{rate}", rate, True),
        (f"{count}bp", count, True),
        (f"x{count}y", count, True),
        (f"e{count}e", count, True),
        (f"touches={rate}%", rate, True),
        (f"9{count}4", count, True),
        (f"{count}.0", count, True),
        (f"{rate}89", rate, True),
        (f"{count}e3", count, True),
        (f"{count},{rate}", rate, True),
        (f"{count}\n{rate}", count, True),
        (f"first line\n{rate}", rate, True),
        # Written in another way: the plain search does not find these either.
        ("77,000,123", count, False),
        ("77 000 123", count, False),
        ("7700\n0123", count, False),
        ("7.7000123e7", count, False),
        ("0.31000012", rate, False),
        ("0.0000123456700", small, False),
        (upper, small, False),
        ("", count, False),
    ]
    for text, value, stands in planted:
        assert (value in text) is stands, (text, value)
        assert _values_in_text([value], text) == ([value] if stands else []), (text, value)

    # A value that holds anything else than the characters of a number stops the test, it is never passed over.
    for value in ("", "NaN", "1,000", "12\n", "1 2"):
        with pytest.raises(AssertionError):
            _values_in_text([value], value)

    # Random texts of few characters, so that hits, near hits and values across the end of a run are frequent.
    rng = np.random.default_rng(68_410)
    letters = list("0123.eE-+ ,x\n")
    found = 0
    for _ in range(3000):
        text = "".join(rng.choice(letters, size=60))
        values = ["".join(rng.choice(letters[:9], size=int(rng.integers(1, 5)))) for _ in range(8)]
        plain = [value for value in values if value in text]
        assert _values_in_text(values, text) == plain, (text, values)
        found += len(plain)
    assert 2000 < found < 22_000


def test_ten_coin_tables_and_show_withholding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Items 18 and 19: full 10-coin assertions on tables 1-4 and exhaustive show withholding/refusals."""
    env = _build_ten_coin_env(tmp_path, monkeypatch)
    name, check_sha = quotecheck.run_check(
        record_path=env["record_path"],
        data_dir=env["data_dir"],
        scored_dir=env["scored_dir"],
        scored_sha256=env["scored_sha256"],
        books_dir=env["books_dir"],
        report_dir=env["report_dir"],
        code_commit=TEST_COMMIT,
    )
    assert name == "check.json"
    check_path = env["report_dir"] / "check.json"
    assert stat.S_IMODE(check_path.stat().st_mode) == 0o400
    check_data = json.loads(check_path.read_text())
    tables = check_data["tables"]

    # Table 1: own print yes/no, invalid status (seller_print, buyer_print), unusable book (old), 2023H1 & 2024H1.
    t1_c0_h1 = next(
        r for r in tables["table_1"] if r["coin"] == TEST_SYMBOLS[0] and r["side"] == "buy" and r["period"] == "2023H1"
    )
    assert t1_c0_h1["total"] == 1
    t1_all_buy_h1 = next(
        r for r in tables["table_1"] if r["coin"] == "all" and r["side"] == "buy" and r["period"] == "2023H1"
    )
    assert t1_all_buy_h1["total"] == 10
    t1_all_buy_24 = next(
        r for r in tables["table_1"] if r["coin"] == "all" and r["side"] == "buy" and r["period"] == "2024H1"
    )
    assert t1_all_buy_24["total"] == 17  # 10 t_24_mid + 7 coin0 buyer_print
    t1_all_buy_24_map = {
        (c["own_print"], c["part_a_status"], c["book_status"]): c["count"] for c in t1_all_buy_24["combinations"]
    }
    assert t1_all_buy_24_map == {
        (False, "buyer_print", "usable"): 7,
        (True, "valid", "usable"): 10,
    }
    t1_all_buy = next(
        r for r in tables["table_1"] if r["coin"] == "all" and r["side"] == "buy" and r["period"] == "all"
    )
    t1_buy_map = {
        (c["own_print"], c["part_a_status"], c["book_status"]): c["count"] for c in t1_all_buy["combinations"]
    }
    assert t1_buy_map[(True, "valid", "usable")] == 41  # 10*3 + coin0 t_h2_f + 10 t_24_mid
    assert t1_buy_map[(True, "valid", "old")] == 10
    assert t1_buy_map[(False, "seller_print", "usable")] == 11  # 10 + coin0 t_h2_e
    assert t1_buy_map[(False, "buyer_print", "usable")] == 7

    # Item 7: Table 1 for sells where own_print differs between buy (False) and sell (True) on seller_print.
    t1_all_sell = next(
        r for r in tables["table_1"] if r["coin"] == "all" and r["side"] == "sell" and r["period"] == "all"
    )
    t1_sell_map = {
        (c["own_print"], c["part_a_status"], c["book_status"]): c["count"] for c in t1_all_sell["combinations"]
    }
    assert t1_sell_map == {
        (False, "buyer_print", "usable"): 7,
        (True, "seller_print", "usable"): 11,
        (True, "valid", "old"): 10,
        (True, "valid", "usable"): 41,
    }

    # Table 2: buy and sell rested, improved, crossed, mean, median, p90, p99, plus 2023H1 & 2024H1.
    t2_all_buy_h1 = next(
        r for r in tables["table_2"] if r["coin"] == "all" and r["side"] == "buy" and r["period"] == "2023H1"
    )
    assert t2_all_buy_h1["total"] == 10 and t2_all_buy_h1["rested"] == 10
    assert t2_all_buy_h1["rested_distance_bps"]["mean"] == pytest.approx(200.0)
    t2_all_buy_24 = next(
        r for r in tables["table_2"] if r["coin"] == "all" and r["side"] == "buy" and r["period"] == "2024H1"
    )
    assert t2_all_buy_24["total"] == 10 and t2_all_buy_24["rested"] == 10
    assert t2_all_buy_24["rested_distance_bps"]["mean"] == pytest.approx(0.0)

    t2_all_buy = next(
        r for r in tables["table_2"] if r["coin"] == "all" and r["side"] == "buy" and r["period"] == "all"
    )
    assert t2_all_buy["rested"] == 21  # 10 at 200 bp + 1 (coin 0 t_h2_f) at 600 bp + 10 t_24_mid at 0 bp
    assert t2_all_buy["improved"] == 10
    assert t2_all_buy["crossed"] == 10
    buy_dists = np.array([200.0] * 10 + [600.0] + [0.0] * 10)
    assert t2_all_buy["rested_distance_bps"]["mean"] == pytest.approx(float(np.mean(buy_dists)))
    assert t2_all_buy["rested_distance_bps"]["median"] == pytest.approx(float(np.percentile(buy_dists, 50)))
    assert t2_all_buy["rested_distance_bps"]["p90"] == pytest.approx(float(np.percentile(buy_dists, 90)))
    assert t2_all_buy["rested_distance_bps"]["p99"] == pytest.approx(float(np.percentile(buy_dists, 99)))
    assert "mean_of_coin_means" not in t2_all_buy["rested_distance_bps"]

    t2_all_sell = next(
        r for r in tables["table_2"] if r["coin"] == "all" and r["side"] == "sell" and r["period"] == "all"
    )
    assert t2_all_sell["rested"] == 32  # 10 at t_h1 + 11 at t_h2_c/e + 1 at t_h2_f + 10 at t_24_mid
    assert t2_all_sell["improved"] == 10
    assert t2_all_sell["crossed"] == 10
    d_h1_s = (105.0 - 103.0) / 105.0 * 10000.0
    d_c_s = (105.0 - 102.0) / 105.0 * 10000.0
    d_f_s = (105.0 - 101.0) / 105.0 * 10000.0
    sell_dists = np.array([d_h1_s] * 10 + [d_c_s] * 11 + [d_f_s] + [d_c_s] * 10)
    assert t2_all_sell["rested_distance_bps"]["mean"] == pytest.approx(float(np.mean(sell_dists)))
    assert t2_all_sell["rested_distance_bps"]["median"] == pytest.approx(float(np.percentile(sell_dists, 50)))
    assert t2_all_sell["rested_distance_bps"]["p90"] == pytest.approx(float(np.percentile(sell_dists, 90)))
    assert t2_all_sell["rested_distance_bps"]["p99"] == pytest.approx(float(np.percentile(sell_dists, 99)))

    # Table 3: both outcomes, all 3 windows, buy/sell/both, seller_print, buyer_print (full), and all.
    def _t3(
        w_s: int,
        outcome: str,
        pa: str,
        side: str,
        period: str,
        coin: str = "all",
    ) -> dict[str, Any]:
        return next(
            r
            for r in tables["table_3"]
            if r["window_s"] == w_s
            and r["outcome"] == outcome
            and r["part_a_status"] == pa
            and r["coin"] == coin
            and r["side"] == side
            and r["period"] == period
        )

    for outcome in ("through", "queue"):
        for w_s in (10, 60, 300):
            # seller_print: all 10 coins fill at t_h2_c (+1s), coin 0 also fills at t_h2_e (+1s).
            c_buy = _t3(w_s, outcome, "seller_print", "buy", "all")
            c_sell = _t3(w_s, outcome, "seller_print", "sell", "all")
            c_both = _t3(w_s, outcome, "seller_print", "both", "all")
            assert c_buy["total"] == 11 and c_buy["filled"] == 11 and c_buy["unfilled"] == 0
            assert c_buy["fill_rate"] == 1.0 and c_buy["fill_of_valid"] == 1.0
            assert c_buy["touch_through"] == 11 and c_buy["touch_at"] == 0
            assert c_sell["total"] == 11 and c_sell["filled"] == 11
            assert c_both["total"] == 22 and c_both["filled"] == 22
            # mark 1 buy: 10 fills at (100 - 98)/100*10000 = 200 bp, 1 coin-0 fill at (100 - 85)/100*10000 = 1500 bp
            m1_b = c_buy["marks"]["1"]
            assert m1_b["pooled_mean"] == pytest.approx((10 * 200.0 + 1500.0) / 11.0)
            c0_mean = (200.0 + 1500.0) / 2.0
            assert m1_b["mean_of_coin_means"] == pytest.approx((9 * 200.0 + c0_mean) / 10.0)
            assert m1_b["pooled_mean"] != pytest.approx(m1_b["mean_of_coin_means"])
            assert m1_b["clean_count"] == 11
            assert m1_b["clean_mean"] == pytest.approx(m1_b["pooled_mean"])
            assert m1_b["clean_mean_of_coin_means"] == pytest.approx(m1_b["mean_of_coin_means"])
            assert m1_b["stale"] == 0 and m1_b["gap"] == 0
            assert m1_b["age_median"] == 0.0 and m1_b["age_p99"] == 0.0

            # part_a_status == "all"
            a_buy = _t3(w_s, outcome, "all", "buy", "all")
            a_sell = _t3(w_s, outcome, "all", "sell", "all")
            a_both = _t3(w_s, outcome, "all", "both", "all")
            assert a_buy["total"] == 59  # 31 valid usable + 11 seller_print + 10 t_24_mid + 7 buyer_print
            assert a_sell["total"] == 59
            assert a_both["total"] == 118
            exp_bp_fill = 3 if outcome == "through" else 4
            if w_s == 10:
                assert a_buy["filled"] == 11 + exp_bp_fill
            else:
                exp_fill = 22 + exp_bp_fill
                assert a_buy["filled"] == exp_fill
                assert a_buy["fill_rate"] == pytest.approx(exp_fill / 57.0)
                assert a_buy["fill_of_valid"] == pytest.approx(exp_fill / 59.0)
                assert a_buy["marks"]["1"]["pooled_mean"] != pytest.approx(a_buy["marks"]["1"]["mean_of_coin_means"])

        # Cell where coins 1..9 have NO fill: valid, 2023H2, window 60 -> only coin 0 fills (at t_h2_a).
        c_null_mom = _t3(60, outcome, "valid", "buy", "2023H2")
        assert c_null_mom["filled"] == 1
        assert c_null_mom["marks"]["1"]["pooled_mean"] == pytest.approx((100.0 - 90.0) / 100.0 * 10000.0)
        assert c_null_mom["marks"]["1"]["mean_of_coin_means"] is None
        assert c_null_mom["marks"]["1"]["clean_mean_of_coin_means"] is None

        # Item 5: 2023H1 posted / 2023H2 filled counted in 2023H1; 2024H1 isolated from 2023H1.
        h1_b60 = _t3(60, outcome, "all", "buy", "2023H1")
        assert h1_b60["total"] == 10 and h1_b60["filled"] == 10
        h24_val_b60 = _t3(60, outcome, "valid", "buy", "2024H1")
        assert h24_val_b60["total"] == 10 and h24_val_b60["filled"] == 0 and h24_val_b60["unfilled"] == 10

    # Item 4: Table 3 in full for coin 0, buyer_print, 2024H1, window 60, both outcomes, buy/sell/both.
    exp_bp_marks: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = {
        ("through", "buy", "1"): {
            "pooled_mean": 1300.0 / 3.0,
            "age_median": 3000.0,
            "age_p99": 4960.0,
            "stale": 0,
            "gap": 1,
            "clean_count": 2,
            "clean_mean": 200.0,
        },
        ("through", "buy", "5"): {
            "pooled_mean": 1000.0 / 3.0,
            "age_median": 4000.0,
            "age_p99": 69660.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 1,
            "clean_mean": -400.0,
        },
        ("through", "buy", "15"): {
            "pooled_mean": 400.0,
            "age_median": 5000.0,
            "age_p99": 69680.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 1,
            "clean_mean": -600.0,
        },
        ("through", "buy", "60"): {
            "pooled_mean": 1400.0 / 3.0,
            "age_median": 6000.0,
            "age_p99": 69700.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 1,
            "clean_mean": -800.0,
        },
        ("through", "sell", "1"): {
            "pooled_mean": -190000.0 / 306.0,
            "age_median": 3001.0,
            "age_p99": 4961.0,
            "stale": 0,
            "gap": 1,
            "clean_count": 2,
            "clean_mean": -80000.0 / 204.0,
        },
        ("through", "sell", "5"): {
            "pooled_mean": -160000.0 / 306.0,
            "age_median": 4001.0,
            "age_p99": 69661.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 1,
            "clean_mean": 20000.0 / 102.0,
        },
        ("through", "sell", "15"): {
            "pooled_mean": -180000.0 / 306.0,
            "age_median": 5001.0,
            "age_p99": 69681.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 1,
            "clean_mean": 40000.0 / 102.0,
        },
        ("through", "sell", "60"): {
            "pooled_mean": -200000.0 / 306.0,
            "age_median": 6001.0,
            "age_p99": 69701.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 1,
            "clean_mean": 60000.0 / 102.0,
        },
        ("through", "both", "1"): {
            "pooled_mean": (1300.0 - 190000.0 / 102.0) / 6.0,
            "age_median": 3000.5,
            "age_p99": 5000.95,
            "stale": 0,
            "gap": 2,
            "clean_count": 4,
            "clean_mean": (400.0 - 80000.0 / 102.0) / 4.0,
        },
        ("through", "both", "5"): {
            "pooled_mean": (1000.0 - 160000.0 / 102.0) / 6.0,
            "age_median": 4000.5,
            "age_p99": 71000.95,
            "stale": 2,
            "gap": 2,
            "clean_count": 2,
            "clean_mean": (-400.0 + 20000.0 / 102.0) / 2.0,
        },
        ("through", "both", "15"): {
            "pooled_mean": (1200.0 - 180000.0 / 102.0) / 6.0,
            "age_median": 5000.5,
            "age_p99": 71000.95,
            "stale": 2,
            "gap": 2,
            "clean_count": 2,
            "clean_mean": (-600.0 + 40000.0 / 102.0) / 2.0,
        },
        ("through", "both", "60"): {
            "pooled_mean": (1400.0 - 200000.0 / 102.0) / 6.0,
            "age_median": 6000.5,
            "age_p99": 71000.95,
            "stale": 2,
            "gap": 2,
            "clean_count": 2,
            "clean_mean": (-800.0 + 60000.0 / 102.0) / 2.0,
        },
        ("queue", "buy", "1"): {
            "pooled_mean": 325.0,
            "age_median": 2500.0,
            "age_p99": 4940.0,
            "stale": 0,
            "gap": 1,
            "clean_count": 3,
            "clean_mean": 400.0 / 3.0,
        },
        ("queue", "buy", "5"): {
            "pooled_mean": 175.0,
            "age_median": 3500.0,
            "age_p99": 68990.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 2,
            "clean_mean": -350.0,
        },
        ("queue", "buy", "15"): {
            "pooled_mean": 162.5,
            "age_median": 4500.0,
            "age_p99": 69020.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 2,
            "clean_mean": -575.0,
        },
        ("queue", "buy", "60"): {
            "pooled_mean": 150.0,
            "age_median": 5500.0,
            "age_p99": 69050.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 2,
            "clean_mean": -800.0,
        },
        ("queue", "sell", "1"): {
            "pooled_mean": -210000.0 / 408.0,
            "age_median": 2501.0,
            "age_p99": 4941.0,
            "stale": 0,
            "gap": 1,
            "clean_count": 3,
            "clean_mean": -100000.0 / 306.0,
        },
        ("queue", "sell", "5"): {
            "pooled_mean": -150000.0 / 408.0,
            "age_median": 3501.0,
            "age_p99": 68991.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 2,
            "clean_mean": 30000.0 / 204.0,
        },
        ("queue", "sell", "15"): {
            "pooled_mean": -145000.0 / 408.0,
            "age_median": 4501.0,
            "age_p99": 69021.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 2,
            "clean_mean": 75000.0 / 204.0,
        },
        ("queue", "sell", "60"): {
            "pooled_mean": -140000.0 / 408.0,
            "age_median": 5501.0,
            "age_p99": 69051.0,
            "stale": 1,
            "gap": 1,
            "clean_count": 2,
            "clean_mean": 120000.0 / 204.0,
        },
        ("queue", "both", "1"): {
            "pooled_mean": (1300.0 - 210000.0 / 102.0) / 8.0,
            "age_median": 2500.5,
            "age_p99": 5000.93,
            "stale": 0,
            "gap": 2,
            "clean_count": 6,
            "clean_mean": (400.0 - 100000.0 / 102.0) / 6.0,
        },
        ("queue", "both", "5"): {
            "pooled_mean": (700.0 - 150000.0 / 102.0) / 8.0,
            "age_median": 3500.5,
            "age_p99": 71000.93,
            "stale": 2,
            "gap": 2,
            "clean_count": 4,
            "clean_mean": (-700.0 + 30000.0 / 102.0) / 4.0,
        },
        ("queue", "both", "15"): {
            "pooled_mean": (650.0 - 145000.0 / 102.0) / 8.0,
            "age_median": 4500.5,
            "age_p99": 71000.93,
            "stale": 2,
            "gap": 2,
            "clean_count": 4,
            "clean_mean": (-1150.0 + 75000.0 / 102.0) / 4.0,
        },
        ("queue", "both", "60"): {
            "pooled_mean": (600.0 - 140000.0 / 102.0) / 8.0,
            "age_median": 5500.5,
            "age_p99": 71000.93,
            "stale": 2,
            "gap": 2,
            "clean_count": 4,
            "clean_mean": (-1600.0 + 120000.0 / 102.0) / 4.0,
        },
    }
    for outcome, exp_fi, exp_uf in (("through", 3, 2), ("queue", 4, 1)):
        for side_label, mult in (("buy", 1), ("sell", 1), ("both", 2)):
            cell = _t3(60, outcome, "buyer_print", side_label, "2024H1", coin=TEST_SYMBOLS[0])
            assert cell["total"] == 7 * mult
            assert cell["cut_off"] == 1 * mult
            assert cell["coverage_unknown"] == 1 * mult
            assert cell["filled"] == exp_fi * mult
            assert cell["unfilled"] == exp_uf * mult
            assert cell["fill_rate"] == pytest.approx(exp_fi / 5.0)
            assert cell["fill_of_valid"] == pytest.approx(exp_fi / 7.0)
            assert cell["fill_rate"] != pytest.approx(cell["fill_of_valid"])
            assert cell["touch_through"] == 4 * mult
            assert cell["touch_at"] == 1 * mult
            assert cell["touch_through_rate"] == pytest.approx(0.8)
            assert cell["touch_at_rate"] == pytest.approx(0.2)
            assert cell["cut_off_touch_through"] == 1 * mult
            assert cell["cut_off_touch_at"] == 1 * mult
            assert cell["coverage_unknown_touch_through"] == 1 * mult
            assert cell["coverage_unknown_touch_at"] == 1 * mult
            means_seen: list[float] = []
            for mk_s in ("1", "5", "15", "60"):
                got_mk = cell["marks"][mk_s]
                exp_mk = exp_bp_marks[(outcome, side_label, mk_s)]
                assert set(got_mk.keys()) == set(exp_mk.keys())
                assert got_mk["pooled_mean"] == pytest.approx(exp_mk["pooled_mean"])
                assert got_mk["age_median"] == pytest.approx(exp_mk["age_median"])
                assert got_mk["age_p99"] == pytest.approx(exp_mk["age_p99"])
                assert got_mk["stale"] == exp_mk["stale"]
                assert got_mk["gap"] == exp_mk["gap"]
                assert got_mk["clean_count"] == exp_mk["clean_count"]
                assert got_mk["clean_mean"] == pytest.approx(exp_mk["clean_mean"])
                assert got_mk["age_median"] > 0 and got_mk["gap"] > 0
                if mk_s != "1":
                    assert got_mk["stale"] > 0
                assert got_mk["clean_mean"] != pytest.approx(got_mk["pooled_mean"])
                means_seen.append(got_mk["pooled_mean"])
            assert len(set(round(v, 9) for v in means_seen)) == 4

    # Table 4: two windows (60, 300), two marks (1, 5), buy & sell, 2023H1 cross-half-year row, 2024H1 null mom.
    def _t4(w_s: int, mk: int, side: str, period: str) -> dict[str, Any]:
        return next(
            r
            for r in tables["table_4"]
            if r["window_s"] == w_s
            and r["mark_m"] == mk
            and r["coin"] == "all"
            and r["side"] == side
            and r["period"] == period
        )

    # Buy window 60 mark 1 period all: 11 with mid (10 at 200/100, coin0 extra at 600/400), 1 without mid (5000 bp)
    r_b60_1 = _t4(60, 1, "buy", "all")
    assert r_b60_1["count_with_mid"] == 11
    assert r_b60_1["count_without_mid"] == 1
    assert r_b60_1["pooled_mean_mid"] == pytest.approx((10 * 200.0 + 600.0) / 11.0)
    assert r_b60_1["pooled_mean_trade"] == pytest.approx((10 * 100.0 + 400.0) / 11.0)
    assert r_b60_1["pooled_diff"] == pytest.approx(r_b60_1["pooled_mean_mid"] - r_b60_1["pooled_mean_trade"])
    assert r_b60_1["pooled_diff"] > 0
    assert r_b60_1["mean_of_coin_means_mid"] == pytest.approx((9 * 200.0 + 400.0) / 10.0)
    assert r_b60_1["mean_of_coin_means_trade"] == pytest.approx((9 * 100.0 + 250.0) / 10.0)
    assert r_b60_1["mean_of_coin_means_diff"] == pytest.approx(
        r_b60_1["mean_of_coin_means_mid"] - r_b60_1["mean_of_coin_means_trade"]
    )
    assert r_b60_1["pooled_mean_mid"] != pytest.approx(r_b60_1["mean_of_coin_means_mid"])

    # Buy window 60 mark 5 period all (different values from mark 1)
    r_b60_5 = _t4(60, 5, "buy", "all")
    assert r_b60_5["pooled_mean_mid"] == pytest.approx((10 * 300.0 + 700.0) / 11.0)
    assert r_b60_5["pooled_mean_trade"] == pytest.approx((10 * 200.0 + 500.0) / 11.0)
    assert r_b60_5["pooled_diff"] > 0

    # Item 8 & Item 5: 2024H1 row in Table 4 (window 300) where coin 0 has a fill with no midpoint.
    r_b300_1_24 = _t4(300, 1, "buy", "2024H1")
    assert r_b300_1_24["count_with_mid"] == 9
    assert r_b300_1_24["count_without_mid"] == 1
    assert r_b300_1_24["pooled_mean_mid"] == pytest.approx(200.0)
    assert r_b300_1_24["pooled_mean_trade"] == pytest.approx(100.0)
    assert r_b300_1_24["pooled_diff"] == pytest.approx(100.0)
    assert r_b300_1_24["mean_of_coin_means_mid"] is None
    assert r_b300_1_24["mean_of_coin_means_trade"] is None
    assert r_b300_1_24["mean_of_coin_means_diff"] is None

    # Cross-half-year row: posted in 2023H1, filled in 2023H2 -> counted in 2023H1 (and excludes 2024H1)!
    r_b60_1_h1 = _t4(60, 1, "buy", "2023H1")
    assert r_b60_1_h1["count_with_mid"] == 10 and r_b60_1_h1["count_without_mid"] == 0
    r_b300_1_h1 = _t4(300, 1, "buy", "2023H1")
    assert r_b300_1_h1["count_with_mid"] == 10
    assert r_b300_1_h1["pooled_mean_mid"] == pytest.approx(400.0)
    assert r_b300_1_h1["pooled_mean_trade"] == pytest.approx(300.0)
    assert r_b300_1_h1["pooled_diff"] == pytest.approx(100.0)

    r_s60_1_h1 = _t4(60, 1, "sell", "2023H1")
    assert r_s60_1_h1["count_with_mid"] == 10
    assert r_s60_1_h1["pooled_mean_mid"] == pytest.approx(50.0)
    assert r_s60_1_h1["pooled_mean_trade"] == pytest.approx(100.0)
    assert r_s60_1_h1["pooled_diff"] == pytest.approx(-50.0)

    r_s300_5_h1 = _t4(300, 5, "sell", "2023H1")
    assert r_s300_5_h1["pooled_mean_mid"] == pytest.approx(300.0)
    assert r_s300_5_h1["pooled_mean_trade"] == pytest.approx(400.0)
    assert r_s300_5_h1["pooled_diff"] == pytest.approx(-100.0)

    # Item 19: `show` valid and invalid
    rec_valid = tmp_path / "rec_valid.json"
    rec_valid_raw = _json_bytes({"scored_sha256": env["scored_sha256"], "result": {"valid": True}})
    rec_valid.write_bytes(rec_valid_raw)
    valid_text = quotecheck.run_show(
        report_dir=env["report_dir"],
        check_sha256=check_sha,
        record_path=rec_valid,
        record_sha256=_sha256_bytes(rec_valid_raw),
    )
    valid_obj = json.loads(valid_text)
    assert valid_obj["seat_note"] == EXPECTED_SEAT_NOTE
    assert set(valid_obj.keys()) == {
        "check_file",
        "scored_sha256",
        "record_sha256",
        "valid",
        "seat_note",
        "seat_note_source",
        "primary_window_s",
        "secondary_windows_s",
        "table_1",
        "table_2",
        "table_3",
        "table_4",
    }
    assert all(c["touch_through"] is not None for c in valid_obj["table_3"])

    rec_invalid = tmp_path / "rec_invalid.json"
    rec_invalid_raw = _json_bytes(
        {
            "scored_sha256": env["scored_sha256"],
            "result": {"valid": False},
            "withheld_note": "Losses stay hidden until owner asks.",
        }
    )
    rec_invalid.write_bytes(rec_invalid_raw)
    invalid_text = quotecheck.run_show(
        report_dir=env["report_dir"],
        check_sha256=check_sha,
        record_path=rec_invalid,
        record_sha256=_sha256_bytes(rec_invalid_raw),
    )
    invalid_obj = json.loads(invalid_text)
    assert invalid_obj["seat_note"] == EXPECTED_SEAT_NOTE
    assert set(invalid_obj.keys()) == {
        "check_file",
        "scored_sha256",
        "record_sha256",
        "valid",
        "seat_note",
        "seat_note_source",
        "primary_window_s",
        "secondary_windows_s",
        "losses_withheld",
        "withheld_note",
        "withheld_message",
        "table_3",
    }
    assert invalid_obj["withheld_message"] == (
        "Only the counts of orders and fills of table 3 are shown. "
        "Tables 1, 2 and 4, the touches and the losses stay closed until the owner asks."
    )
    assert "table_1" not in invalid_obj
    assert "table_2" not in invalid_obj
    assert "table_4" not in invalid_obj
    assert "bytes" not in invalid_obj["check_file"]
    assert "size" not in invalid_obj["check_file"]
    assert str(check_path.stat().st_size) not in invalid_text
    touch_keys = (
        "touch_through",
        "touch_at",
        "touch_through_rate",
        "touch_at_rate",
        "cut_off_touch_through",
        "cut_off_touch_at",
        "coverage_unknown_touch_through",
        "coverage_unknown_touch_at",
    )
    check_orig_obj = json.loads(check_path.read_text(encoding="utf-8"))
    for got_cell, ref_cell in zip(invalid_obj["table_3"], check_orig_obj["tables"]["table_3"], strict=True):
        expected_cell = dict(ref_cell)
        for tk in touch_keys:
            expected_cell[tk] = None
        expected_cell["marks"] = {mk: dict.fromkeys(md, None) for mk, md in ref_cell["marks"].items()}
        assert got_cell == expected_cell

    # Put UNIQUE made-up values into EVERY loss, touch count, touch rate, and distance field, then check via main.
    rep2 = tmp_path / "report_loss_scan"
    rep2.mkdir()
    check_mod = json.loads(check_path.read_text())
    loss_vals: list[float] = []
    extra_secrets: list[str] = []
    ctr = 1
    for t2_row in check_mod["tables"]["table_2"]:
        for k in ("mean", "median", "p90", "p99"):
            v = 41.0 + ctr * 0.0001471471471
            t2_row["rested_distance_bps"][k] = v
            extra_secrets.append(json.dumps(v))
            ctr += 1
    for cell in check_mod["tables"]["table_3"]:
        for tk in (
            "touch_through",
            "touch_at",
            "cut_off_touch_through",
            "cut_off_touch_at",
            "coverage_unknown_touch_through",
            "coverage_unknown_touch_at",
        ):
            v_int = 77000000 + ctr
            cell[tk] = v_int
            extra_secrets.append(str(v_int))
            ctr += 1
        for tk in ("touch_through_rate", "touch_at_rate"):
            v_rate = 0.31 + ctr * 0.0000001234567
            cell[tk] = v_rate
            extra_secrets.append(json.dumps(v_rate))
            ctr += 1
        for mk_dict in cell["marks"].values():
            for k in ("pooled_mean", "clean_mean", "mean_of_coin_means", "clean_mean_of_coin_means"):
                if k in mk_dict:
                    v = 17.0 + ctr * 0.0001234567891
                    mk_dict[k] = v
                    loss_vals.append(v)
                    ctr += 1
    for row in check_mod["tables"]["table_4"]:
        for k in (
            "pooled_mean_mid",
            "pooled_mean_trade",
            "pooled_diff",
            "mean_of_coin_means_mid",
            "mean_of_coin_means_trade",
            "mean_of_coin_means_diff",
        ):
            if k in row:
                v = 29.0 + ctr * 0.0001357913579
                row[k] = v
                loss_vals.append(v)
                ctr += 1
    c2_raw = _json_bytes(check_mod)
    c2_text = c2_raw.decode("ascii")
    (rep2 / "check.json").write_bytes(c2_raw)
    # Extract exact serialized texts from check.json itself and verify none appear in show output via main.
    loss_texts = {json.dumps(v) for v in loss_vals}
    assert len(loss_texts) >= 100
    c2_nums = set(re.findall(r"-?\d+\.\d+(?:[eE][+-]?\d+)?", c2_text))
    assert loss_texts <= c2_nums
    capsys.readouterr()
    rc_inv_show = quotecheck.main(
        [
            "show",
            "--report",
            str(rep2),
            "--check-sha256",
            _sha256_bytes(c2_raw),
            "--record",
            str(rec_invalid),
            "--record-sha256",
            _sha256_bytes(rec_invalid_raw),
        ]
    )
    assert rc_inv_show == 0
    inv2_cap = capsys.readouterr()
    assert inv2_cap.err == ""
    inv2_text = inv2_cap.out
    inv2_nums = set(re.findall(r"-?\d+\.\d+(?:[eE][+-]?\d+)?", inv2_text))
    assert loss_texts.isdisjoint(inv2_nums)
    assert _values_in_text(extra_secrets, inv2_text) == []
    # The search is not blind: every one of these values stands in check.json.
    assert _values_in_text(extra_secrets, c2_text) == extra_secrets
    # check.json itself still holds everything.
    c2_loaded = json.loads((rep2 / "check.json").read_text(encoding="utf-8"))
    assert "table_1" in c2_loaded["tables"]
    assert "table_2" in c2_loaded["tables"]
    assert "table_4" in c2_loaded["tables"]

    # All refusals of `show` run through `main` and leave standard output empty.
    capsys.readouterr()
    with pytest.raises(SystemExit) as sys_ex:
        quotecheck.main(
            [
                "show",
                "--report",
                str(env["report_dir"]),
                "--check-sha256",
                check_sha,
                "--record",
                str(rec_invalid),
                "--record-sha256",
                _sha256_bytes(rec_invalid_raw),
                "--valid",
                "true",
            ]
        )
    assert sys_ex.value.code == 64
    assert capsys.readouterr().out == ""

    bad_records = [
        ("missing_record", tmp_path / "nope.json", "0" * 64),
        ("record_sha256_mismatch", rec_valid, "f" * 64),
    ]
    for label, content in [
        ("scored_sha256_mismatch", {"scored_sha256": "c" * 64, "result": {"valid": True}}),
        ("bad_valid", {"scored_sha256": env["scored_sha256"], "result": {"valid": "true"}}),
        ("missing_valid", {"scored_sha256": env["scored_sha256"], "result": {}}),
        ("missing_withheld_note", {"scored_sha256": env["scored_sha256"], "result": {"valid": False}}),
    ]:
        rp = tmp_path / f"bad_{label}.json"
        rr = _json_bytes(content)
        rp.write_bytes(rr)
        bad_records.append((label, rp, _sha256_bytes(rr)))

    for rule, rp, rsha in bad_records:
        rc = quotecheck.main(
            [
                "show",
                "--report",
                str(env["report_dir"]),
                "--check-sha256",
                check_sha,
                "--record",
                str(rp),
                "--record-sha256",
                rsha,
            ]
        )
        captured = capsys.readouterr()
        assert rc == 2, rule
        assert captured.out == "", rule
        assert rule in captured.err, rule

    # Item 6: check.json missing, wrong sha256, and not JSON through main (exit 2, empty stdout).
    missing_rep = tmp_path / "missing_check_rep"
    missing_rep.mkdir()
    not_json_rep = tmp_path / "not_json_check_rep"
    not_json_rep.mkdir()
    not_json_raw = b"{not json"
    (not_json_rep / "check.json").write_bytes(not_json_raw)
    bad_checks = [
        ("missing_check", missing_rep, "0" * 64),
        ("check_sha256_mismatch", env["report_dir"], "e" * 64),
        ("bad_check_json", not_json_rep, _sha256_bytes(not_json_raw)),
    ]
    for rule, rep_dir, csha in bad_checks:
        rc = quotecheck.main(
            [
                "show",
                "--report",
                str(rep_dir),
                "--check-sha256",
                csha,
                "--record",
                str(rec_valid),
                "--record-sha256",
                _sha256_bytes(rec_valid_raw),
            ]
        )
        captured = capsys.readouterr()
        assert rc == 2, rule
        assert captured.out == "", rule
        assert rule in captured.err, rule


def test_item20_check_and_quotes_no_leaks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Item 20: no price/loss/fill count in check stdout/stderr (even on error); no fill/needed count in quotes."""
    env = _build_ten_coin_env(tmp_path / "chk", monkeypatch)
    capsys.readouterr()
    rc = quotecheck.main(
        [
            "check",
            "--record",
            str(env["record_path"]),
            "--data",
            str(env["data_dir"]),
            "--scored-dir",
            str(env["scored_dir"]),
            "--scored-sha256",
            env["scored_sha256"],
            "--books",
            str(env["books_dir"]),
            "--report",
            str(env["report_dir"]),
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    cap = capsys.readouterr()
    assert rc == 0
    assert re.fullmatch(r"check\.json [0-9a-f]{64}\n", cap.out)
    assert cap.err == ""

    # Exception with loss, price, and fill count inside check -> never printed!
    rep_boom = tmp_path / "chk_boom_rep"
    rep_boom.mkdir()

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("secret_loss=1234.56789 price=987.654 fills=42")

    monkeypatch.setattr(quotecheck, "_score_best_quote_coin", _boom)
    rc_boom = quotecheck.main(
        [
            "check",
            "--record",
            str(env["record_path"]),
            "--data",
            str(env["data_dir"]),
            "--scored-dir",
            str(env["scored_dir"]),
            "--scored-sha256",
            env["scored_sha256"],
            "--books",
            str(env["books_dir"]),
            "--report",
            str(rep_boom),
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    cap_b = capsys.readouterr()
    assert rc_boom == 2
    assert cap_b.out == ""
    assert "1234.56789" not in cap_b.err
    assert "987.654" not in cap_b.err
    assert "42" not in cap_b.err
    assert "RuntimeError" in cap_b.err

    # Quotes: 37 filled orders + 6 unfilled posting times -> 37*4 + 37 + 6 = 191 distinct needed times.
    symbol = "BTCUSDT"
    t_base = QUOTES_FIRST_MS + 1000
    blocks: list[dict[str, Any]] = []
    for i in range(37):
        tp = t_base + i * 1000
        blocks.append(
            {
                "t": tp,
                "status": "valid",
                "buy": {"price": 100.0, 60: {"status": "filled", "fill_rt": tp + 500}},
            }
        )
    for i in range(6):
        blocks.append({"t": t_base + (37 + i) * 1000})
    o_tbl = _make_orders_table(0, blocks)
    _pt, fill_t, _fs, _fw, needed_x = extract_needed_times(o_tbl)
    assert len(fill_t) == 37
    assert len(needed_x) == 191
    sd, s_sha = _setup_scored_for_one_coin(tmp_path / "q_noleak", symbol, o_tbl)
    b_dir = tmp_path / "q_b"
    s_dir = tmp_path / "q_s"
    b_dir.mkdir()
    s_dir.mkdir()
    stdout = io.StringIO()
    stderr = io.StringIO()
    # Day 0 has 3 rows (neither 37 nor 191).
    objs = _make_empty_320_objects(
        symbol,
        {
            QUOTES_DATES[0]: [
                (1, "100.0", "1.0", "101.0", "1.0", t_base - 100, t_base - 100),
                (2, "100.0", "1.0", "101.0", "1.0", t_base - 50, t_base - 50),
                (3, "100.0", "1.0", "101.0", "1.0", t_base - 10, t_base - 10),
            ]
        },
    )
    rc_q = run_quotes(
        scored_dir=sd,
        scored_sha256=s_sha,
        books_dir=b_dir,
        scratch_dir=s_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        clock=lambda: datetime(2023, 5, 16, 12, 0, 0, tzinfo=UTC),
        free_bytes_fn=lambda _p: 10**12,
        stdout=stdout,
        stderr=stderr,
    )
    assert rc_q == 0
    out_text = stdout.getvalue()
    log_text = (b_dir / f"quotes-{symbol}.jsonl").read_text()
    # Mask 64-hex hashes before searching digits so a random sha substring cannot cause a false hit.
    out_no_hex = re.sub(r"\b[0-9a-f]{64}\b", "<HEX>", out_text)
    log_no_hex = re.sub(r"[0-9a-f]{64}", "<HEX>", log_text)
    assert not re.search(r"\b37\b", out_no_hex)
    assert not re.search(r"\b191\b", out_no_hex)
    assert not re.search(r"\b37\b", log_no_hex)
    assert not re.search(r"\b191\b", log_no_hex)


def test_item21_sync_dir_before_remove_on_existing_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 21 (change 6): when quotes-<SYMBOL>.json already exists, _sync_dir runs before first unlink."""
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_tbl = _make_orders_table(0, [{"t": t0}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)
    b_dir = tmp_path / "books"
    s_dir = tmp_path / "scratch"
    b_dir.mkdir()
    s_dir.mkdir()
    objs = _make_empty_320_objects(symbol, {QUOTES_DATES[0]: [(1, "100", "1", "101", "1", t0 - 10, 0)]})
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )
    # Recreate a leftover daily file to simulate crash after summary rename before removal.
    leftover = b_dir / f"day-{symbol}-{QUOTES_DATES[0]}.json"
    leftover.write_text("{}")

    calls: list[str] = []
    real_sync = quotes._sync_dir
    real_unlink = quotes._quiet_unlink

    def _spy_sync(path: Path) -> None:
        calls.append(f"sync:{path.name}")
        real_sync(path)

    def _spy_unlink(path: Path) -> None:
        if path.name.startswith("day-"):
            calls.append(f"unlink:{path.name}")
        real_unlink(path)

    monkeypatch.setattr(quotes, "_sync_dir", _spy_sync)
    monkeypatch.setattr(quotes, "_quiet_unlink", _spy_unlink)
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener({}),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )
    first_unlink = next(i for i, c in enumerate(calls) if c.startswith("unlink:"))
    sync_idxs = [i for i, c in enumerate(calls) if c.startswith("sync:")]
    assert sync_idxs and sync_idxs[0] < first_unlink
    assert not leftover.exists()


def test_check_refusals_7b(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _build_ten_coin_env(tmp_path, monkeypatch)
    sym = TEST_SYMBOLS[0]

    def _expect_refusal(expected_rule: str) -> None:
        with pytest.raises(RefusalError) as exc_info:
            quotecheck.run_check(
                record_path=env["record_path"],
                data_dir=env["data_dir"],
                scored_dir=env["scored_dir"],
                scored_sha256=env["scored_sha256"],
                books_dir=env["books_dir"],
                report_dir=env["report_dir"],
                code_commit=TEST_COMMIT,
            )
        assert exc_info.value.rule == expected_rule

    # Refusal file of quotes
    ref_p = env["books_dir"] / f"refused-quotes-{sym}.json"
    ref_p.write_text("{}")
    _expect_refusal("refusal_file_exists")
    ref_p.unlink()

    # Changed byte in record
    rec_orig = env["record_path"].read_bytes()
    env["record_path"].write_bytes(rec_orig + b" ")
    _expect_refusal("record_hash_mismatch")
    env["record_path"].write_bytes(rec_orig)

    # Changed byte in scored.json
    sc_p = env["scored_dir"] / "scored.json"
    sc_orig = sc_p.read_bytes()
    sc_p.write_bytes(sc_orig + b" ")
    _expect_refusal("scored_sha256_mismatch")
    sc_p.write_bytes(sc_orig)

    # Quote tables made for another scoring: everything else in the summary is right.
    qs_p = env["books_dir"] / f"quotes-{sym}.json"
    qs_orig = qs_p.read_bytes()
    qs_data = json.loads(qs_orig)
    assert qs_data["scored_sha256"] == env["scored_sha256"]
    qs_data["scored_sha256"] = "d" * 64
    qs_p.write_bytes(_json_bytes(qs_data))
    _expect_refusal("scored_sha256_mismatch")
    qs_p.write_bytes(qs_orig)

    # Changed byte in orders parquet
    o_p = env["scored_dir"] / f"orders-{sym}.parquet"
    o_orig = o_p.read_bytes()
    o_p.write_bytes(o_orig[:-1] + bytes([o_orig[-1] ^ 1]))
    _expect_refusal("orders_sha256_mismatch")
    o_p.write_bytes(o_orig)

    # Changed byte in trade manifest
    tm_p = env["data_dir"] / sym / f"{sym}-aggTrades-2023-06.json"
    tm_orig = tm_p.read_bytes()
    tm_data = json.loads(tm_orig)
    tm_data["rows"] = 999
    tm_p.write_bytes(_json_bytes(tm_data))
    _expect_refusal("sources_mismatch")
    tm_p.write_bytes(tm_orig)

    # Changed byte in trade parquet
    tp_p = env["data_dir"] / sym / f"{sym}-aggTrades-2023-06.parquet"
    tp_orig = tp_p.read_bytes()
    tp_p.write_bytes(tp_orig[:-1] + bytes([tp_orig[-1] ^ 1]))
    _expect_refusal("bad_trade_stream")
    tp_p.write_bytes(tp_orig)

    # Changed byte in books parquet
    b_p = env["books_dir"] / f"books-{sym}.parquet"
    b_orig = b_p.read_bytes()
    b_p.write_bytes(b_orig[:-1] + bytes([b_orig[-1] ^ 1]))
    _expect_refusal("books_sha256_mismatch")
    b_p.write_bytes(b_orig)

    # Changed byte in mids parquet
    m_p = env["books_dir"] / f"mids-{sym}.parquet"
    m_orig = m_p.read_bytes()
    m_p.write_bytes(m_orig[:-1] + bytes([m_orig[-1] ^ 1]))
    _expect_refusal("mids_sha256_mismatch")
    m_p.write_bytes(m_orig)

    # With all hashes right: quotes summary with 319 dates
    q_p = env["books_dir"] / f"quotes-{sym}.json"
    q_orig = q_p.read_bytes()

    # With all hashes right: quotes summary with wrong symbol (item 21 / change 7)
    q_sym = json.loads(q_orig)
    q_sym["symbol"] = TEST_SYMBOLS[1]
    q_p.write_bytes(_json_bytes(q_sym))
    _expect_refusal("symbol_mismatch")
    q_p.write_bytes(q_orig)

    q_319 = json.loads(q_orig)
    q_319["dates"] = q_319["dates"][:319]
    q_p.write_bytes(_json_bytes(q_319))
    _expect_refusal("bad_quotes_dates")

    # With all hashes right: quotes summary with 3 format days
    q_3f = json.loads(q_orig)
    for i in range(3):
        q_3f["dates"][i]["reason"] = "format"
    q_p.write_bytes(_json_bytes(q_3f))
    _expect_refusal("format_limit")
    q_p.write_bytes(q_orig)

    # With all hashes right: books table missing one posting time
    b_tbl = pq.read_table(b_p).slice(1)
    b_new = quotes._table_to_zstd_bytes(b_tbl)
    b_p.write_bytes(b_new)
    q_b = json.loads(q_orig)
    q_b["books_sha256"] = _sha256_bytes(b_new)
    q_p.write_bytes(_json_bytes(q_b))
    _expect_refusal("books_rows_mismatch")
    b_p.write_bytes(b_orig)
    q_p.write_bytes(q_orig)

    # With all hashes right: mids table missing one filled order
    m_tbl = pq.read_table(m_p).slice(1)
    m_new = quotes._table_to_zstd_bytes(m_tbl)
    m_p.write_bytes(m_new)
    q_m = json.loads(q_orig)
    q_m["mids_sha256"] = _sha256_bytes(m_new)
    q_p.write_bytes(_json_bytes(q_m))
    _expect_refusal("mids_rows_mismatch")


# --- Test 9 & Test 10: leaks, modes, locks, ENOSPC, crashes, log holes, post-closing ---


def test_quotes_no_leak_and_daily_file_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_tbl = _make_orders_table(
        0,
        [
            {
                "t": t0,
                "status": "valid",
                "buy": {"price": 100.0, 60: {"status": "filled", "fill_rt": t0 + 1000}},
            }
        ],
    )
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)
    books_dir = tmp_path / "books"
    scratch_dir = tmp_path / "scratch"
    books_dir.mkdir()
    scratch_dir.mkdir()

    seen_modes: list[int] = []
    real_write = quotes._write_via_tmp

    def _spy_write(final_path: Path, tmp_path_arg: Path, data: bytes, *, readonly: bool = True) -> None:
        real_write(final_path, tmp_path_arg, data, readonly=readonly)
        if final_path.name.startswith("day-"):
            seen_modes.append(stat.S_IMODE(final_path.stat().st_mode))

    monkeypatch.setattr(quotes, "_write_via_tmp", _spy_write)

    stdout = io.StringIO()
    stderr = io.StringIO()
    rc = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=books_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(
            _make_empty_320_objects(symbol, {QUOTES_DATES[0]: [(1, "100", "1", "101", "1", t0 - 10, 0)]})
        ),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=stdout,
        stderr=stderr,
    )
    assert rc == 0
    assert len(seen_modes) == 320 and all(m == 0o400 for m in seen_modes)
    assert not any(p.name.startswith("day-") for p in books_dir.iterdir())
    assert "fill" not in stdout.getvalue().lower()
    assert "mark" not in stdout.getvalue().lower()
    log_text = (books_dir / f"quotes-{symbol}.jsonl").read_text()
    assert "fill" not in log_text.lower()
    assert "mark" not in log_text.lower()

    # Exception with a loss value in its text must never print that loss on stderr!
    def _boom_opener(req: Any, timeout: float = 60.0) -> Any:
        raise ValueError("secret_loss=987.654321")

    b2 = tmp_path / "b2"
    s2 = tmp_path / "s2"
    b2.mkdir()
    s2.mkdir()
    err2 = io.StringIO()
    rc2 = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b2,
        scratch_dir=s2,
        min_free_bytes=0,
        symbol=symbol,
        opener=_boom_opener,
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=err2,
    )
    assert rc2 == 1
    assert "987.654321" not in err2.getvalue()
    assert "ValueError" in err2.getvalue()


def test_quotes_shared_rules_and_closing_crashes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_tbl = _make_orders_table(0, [{"t": t0}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)
    objs = _make_empty_320_objects(symbol, {QUOTES_DATES[0]: [(1, "100", "1", "101", "1", t0 - 10, 0)]})

    # 1. Second call while locked exits 1 and changes nothing
    b_lock = tmp_path / "b_lock"
    s_lock = tmp_path / "s_lock"
    b_lock.mkdir()
    s_lock.mkdir()
    fd = fillrun.take_lock(b_lock / f".quotes-{symbol}.lock")
    assert fd is not None
    try:
        err = io.StringIO()
        rc = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_lock,
            scratch_dir=s_lock,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=err,
        )
        assert rc == 1 and "locked" in err.getvalue()
    finally:
        os.close(fd)

    # 2. Full disk while writing a day file exits 4 and leaves NO refusal file
    b_sp = tmp_path / "b_sp"
    s_sp = tmp_path / "s_sp"
    b_sp.mkdir()
    s_sp.mkdir()
    real_write = quotes._write_via_tmp

    def _enospc_day(fp: Path, tp: Path, data: bytes, *, readonly: bool = True) -> None:
        if fp.name.startswith("day-"):
            raise OSError(errno.ENOSPC, "No space left")
        real_write(fp, tp, data, readonly=readonly)

    monkeypatch.setattr(quotes, "_write_via_tmp", _enospc_day)
    rc_sp = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_sp,
        scratch_dir=s_sp,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_sp == 4
    assert not (b_sp / f"refused-quotes-{symbol}.json").exists()
    monkeypatch.setattr(quotes, "_write_via_tmp", real_write)

    # 3. Log with a hole in its days is refused
    b_hole = tmp_path / "b_hole"
    s_hole = tmp_path / "s_hole"
    b_hole.mkdir()
    s_hole.mkdir()
    fillrun.append_jsonl_event(
        b_hole / f"quotes-{symbol}.jsonl",
        {
            "event": "finished_file",
            "period": QUOTES_DATES[1],
            "reason": "missing",
            "zip_sha256": None,
            "rows": None,
            "scored_sha256": scored_sha,
            "quotes_py_sha256": _sha256_file(Path(quotes.__file__)),
        },
    )
    err_h = io.StringIO()
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_hole,
            scratch_dir=s_hole,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=err_h,
        )
        == 2
    )
    assert "log_hole" in err_h.getvalue()

    # 4. Finished day file changed -> refused and NOT downloaded again
    b_chg = tmp_path / "b_chg"
    s_chg = tmp_path / "s_chg"
    b_chg.mkdir()
    s_chg.mkdir()
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_chg,
            scratch_dir=s_chg,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener({quote_key(symbol, QUOTES_DATES[1]): TimeoutError("cut")}),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 5
    )
    d0_path = b_chg / f"day-{symbol}-{QUOTES_DATES[0]}.json"
    os.chmod(d0_path, 0o600)
    d0_path.write_text("{}")
    op_chg = _FakeOpener(objs)
    err_chg = io.StringIO()
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_chg,
            scratch_dir=s_chg,
            min_free_bytes=0,
            symbol=symbol,
            opener=op_chg,
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=err_chg,
        )
        == 2
    )
    assert "day_sha256_mismatch" in err_chg.getvalue()
    assert op_chg.requested_keys == []

    # 5. All five closing crash points + post-closing wrong scored_sha256 check
    ref_b = tmp_path / "b_ref"
    ref_s = tmp_path / "s_ref"
    ref_b.mkdir()
    ref_s.mkdir()
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=ref_b,
            scratch_dir=ref_s,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )
    ref_books_bytes = (ref_b / f"books-{symbol}.parquet").read_bytes()
    ref_mids_bytes = (ref_b / f"mids-{symbol}.parquet").read_bytes()

    real_rm = quotes._remove_daily_files
    for crash_point in ("after_books", "after_mids", "mid_summary", "after_summary", "mid_remove"):
        cb = tmp_path / f"cb_{crash_point}"
        cs = tmp_path / f"cs_{crash_point}"
        cb.mkdir()
        cs.mkdir()

        def _crash_write(fp: Path, tp: Path, data: bytes, *, readonly: bool = True, cp: str = crash_point) -> None:
            if cp == "mid_summary" and fp.name == f"quotes-{symbol}.json":
                tp.write_bytes(data[:10])
                raise RuntimeError("crash mid summary")
            real_write(fp, tp, data, readonly=readonly)
            if cp == "after_books" and fp.name == f"books-{symbol}.parquet":
                raise RuntimeError("crash after books")
            if cp == "after_mids" and fp.name == f"mids-{symbol}.parquet":
                raise RuntimeError("crash after mids")
            if cp == "after_summary" and fp.name == f"quotes-{symbol}.json":
                raise RuntimeError("crash after summary")

        def _crash_rm(books_d: Path, sym_arg: str, cp: str = crash_point) -> None:
            if cp == "mid_remove":
                for d_str in QUOTES_DATES[:10]:
                    (books_d / f"day-{sym_arg}-{d_str}.json").unlink(missing_ok=True)
                raise RuntimeError("crash mid remove")
            real_rm(books_d, sym_arg)

        monkeypatch.setattr(quotes, "_write_via_tmp", _crash_write)
        monkeypatch.setattr(quotes, "_remove_daily_files", _crash_rm)
        assert (
            run_quotes(
                scored_dir=scored_dir,
                scored_sha256=scored_sha,
                books_dir=cb,
                scratch_dir=cs,
                min_free_bytes=0,
                symbol=symbol,
                opener=_FakeOpener(objs),
                sleep=lambda _s: None,
                free_bytes_fn=lambda _p: 10**12,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            == 1
        )
        if crash_point == "mid_summary":
            assert (cb / f".quotes-{symbol}.json.tmp").exists()

        monkeypatch.setattr(quotes, "_write_via_tmp", real_write)
        monkeypatch.setattr(quotes, "_remove_daily_files", real_rm)
        assert (
            run_quotes(
                scored_dir=scored_dir,
                scored_sha256=scored_sha,
                books_dir=cb,
                scratch_dir=cs,
                min_free_bytes=0,
                symbol=symbol,
                opener=_FakeOpener({}),
                sleep=lambda _s: None,
                free_bytes_fn=lambda _p: 10**12,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            == 0
        )
        assert (cb / f"books-{symbol}.parquet").read_bytes() == ref_books_bytes
        assert (cb / f"mids-{symbol}.parquet").read_bytes() == ref_mids_bytes
        assert not any(p.name.startswith("day-") or p.name.endswith(".tmp") for p in cb.iterdir())

    # After closing, another scored_sha256 is refused and leaves NO refusal file; right one exits 0.
    other_sd = tmp_path / "other_scored"
    other_sd.mkdir()
    o_size, o_sha = _write_orders_parquet(other_sd / f"orders-{symbol}.parquet", orders_tbl)
    other_raw = _json_bytes(
        {
            "symbols": [symbol],
            "files": [{"name": f"orders-{symbol}.parquet", "bytes": o_size, "sha256": o_sha}],
            "sources": [],
            "extra": 1,
        }
    )
    (other_sd / "scored.json").write_bytes(other_raw)
    err_wrong = io.StringIO()
    assert (
        run_quotes(
            scored_dir=other_sd,
            scored_sha256=_sha256_bytes(other_raw),
            books_dir=ref_b,
            scratch_dir=ref_s,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener({}),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=err_wrong,
        )
        == 2
    )
    assert "scored_sha256_mismatch" in err_wrong.getvalue()
    assert not (ref_b / f"refused-quotes-{symbol}.json").exists()
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=ref_b,
            scratch_dir=ref_s,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener({}),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )


# --- Brief 06c additions ---


def test_06c_first_line_rules(tmp_path: Path) -> None:
    """Item 1: only a digit-leading first line skips the 7-field whole-number check."""
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_tbl = _make_orders_table(0, [{"t": t0}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)

    quoted_header = ",".join(f'"{c}"' for c in CSV_COLUMNS) + "\n"
    spaced_header = " " + ",".join(CSV_COLUMNS) + "\n"
    bom_header = b"\xef\xbb\xbf" + (",".join(CSV_COLUMNS) + "\n").encode("ascii")
    for label, raw_csv in (
        ("quoted_header", quoted_header.encode("ascii")),
        ("leading_space_header", spaced_header.encode("ascii")),
        ("bom_header", bom_header),
    ):
        z_bytes = _make_book_zip_bytes(symbol, QUOTES_DATES[0], raw_csv)
        b_dir = tmp_path / f"wl_{label}"
        s_dir = tmp_path / f"ws_{label}"
        b_dir.mkdir()
        s_dir.mkdir()
        op = _FakeOpener(_make_empty_320_objects(symbol, {QUOTES_DATES[0]: z_bytes}))
        err = io.StringIO()
        rc = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=op,
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=err,
        )
        assert rc == 2, label
        assert "wrong_layout" in err.getvalue(), label
        assert (b_dir / f"refused-quotes-{symbol}.json").exists(), label
        assert all(QUOTES_DATES[1] not in k for k in op.requested_keys), label

    for label, first_row in (
        ("neg_id", f"-5,100.0,1.0,101.0,1.0,{t0},{t0}\n"),
        ("x1_id", f"x1,100.0,1.0,101.0,1.0,{t0},{t0}\n"),
    ):
        f_dir = tmp_path / f"fmt_{label}"
        f_dir.mkdir()
        zp, zsha = _write_book_zip(
            f_dir,
            symbol,
            QUOTES_DATES[0],
            [],
            csv_bytes=first_row.encode("ascii"),
        )
        db = parse_book_zip(
            zp,
            symbol=symbol,
            date_str=QUOTES_DATES[0],
            zip_sha256=zsha,
            carry_in=None,
            needed_x=np.array([], dtype=np.int64),
        )
        assert db.reason == "format", label


def test_06c_eio_in_header_and_drain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Item 9: EIO reading the first line and EIO draining after a 6-field row both exit 1 cleanly."""
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_tbl = _make_orders_table(0, [{"t": t0}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, orders_tbl)
    good_rows = [(1, "100.0", "1.0", "101.0", "1.0", t0 - 100, t0 - 100)]
    good_objs = _make_empty_320_objects(symbol, {QUOTES_DATES[0]: good_rows})
    six_field_zip = _make_book_zip_bytes(
        symbol,
        QUOTES_DATES[0],
        _make_csv_bytes([(1, "100.0", "1.0", "101.0", "1.0", t0 - 100)]),
    )
    bad_objs = _make_empty_320_objects(symbol, {QUOTES_DATES[0]: six_field_zip})
    real_zip_open = zipfile.ZipFile.open

    # Case 1: OSError(EIO) in readline() of the first line.
    def _eio_readline_open(self: zipfile.ZipFile, name: Any, mode: str = "r", pwd: bytes | None = None) -> Any:
        raw_stream = real_zip_open(self, name, mode, pwd=pwd)

        class _HeaderFailStream:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def readline(self, n: int = -1) -> bytes:
                raise OSError(errno.EIO, "simulated header i/o error")

            def read(self, n: int = -1) -> bytes:
                return self._inner.read(n)

            def close(self) -> None:
                self._inner.close()

            @property
            def closed(self) -> bool:
                return self._inner.closed

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *args: Any) -> None:
                self.close()

        return _HeaderFailStream(raw_stream)

    b_hdr = tmp_path / "b_hdr_eio"
    s_hdr = tmp_path / "s_hdr_eio"
    b_hdr.mkdir()
    s_hdr.mkdir()
    monkeypatch.setattr(zipfile.ZipFile, "open", _eio_readline_open)
    rc_hdr = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_hdr,
        scratch_dir=s_hdr,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(good_objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_hdr == 1
    assert not (b_hdr / f"day-{symbol}-{QUOTES_DATES[0]}.json").exists()
    assert not (b_hdr / f"refused-quotes-{symbol}.json").exists()
    monkeypatch.setattr(zipfile.ZipFile, "open", real_zip_open)
    rc_hdr_ok = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_hdr,
        scratch_dir=s_hdr,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(good_objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_hdr_ok == 0

    # Case 2: OSError(EIO) in _drain_member after a 6-field row (stream 3 of the member).
    drain_state = {"opens": 0}

    def _eio_drain_open(self: zipfile.ZipFile, name: Any, mode: str = "r", pwd: bytes | None = None) -> Any:
        drain_state["opens"] += 1
        raw_stream = real_zip_open(self, name, mode, pwd=pwd)
        if drain_state["opens"] < 3:
            return raw_stream

        class _DrainFailStream:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def read(self, n: int = -1) -> bytes:
                raise OSError(errno.EIO, "simulated drain i/o error")

            def close(self) -> None:
                self._inner.close()

            @property
            def closed(self) -> bool:
                return self._inner.closed

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *args: Any) -> None:
                self.close()

        return _DrainFailStream(raw_stream)

    b_drn = tmp_path / "b_drn_eio"
    s_drn = tmp_path / "s_drn_eio"
    b_drn.mkdir()
    s_drn.mkdir()
    monkeypatch.setattr(zipfile.ZipFile, "open", _eio_drain_open)
    rc_drn = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_drn,
        scratch_dir=s_drn,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(bad_objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert drain_state["opens"] == 3
    assert rc_drn == 1
    assert not (b_drn / f"day-{symbol}-{QUOTES_DATES[0]}.json").exists()
    assert not (b_drn / f"refused-quotes-{symbol}.json").exists()
    monkeypatch.setattr(zipfile.ZipFile, "open", real_zip_open)
    rc_drn_ok = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_drn,
        scratch_dir=s_drn,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(good_objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_drn_ok == 0


def test_06c_small_rules_of_quotes(tmp_path: Path) -> None:
    """Item 10: pre-start foreign_time, dup id differing in tx time, sort_limit_exceeded, ask_qty==0, mode 400."""
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    t_ask0 = QUOTES_FIRST_MS + DAY_MS + 1000

    # 1. Row stamped 1 ms before 2023-05-16 00:00 UTC -> foreign_time.
    f_dir = tmp_path / "ft_before"
    f_dir.mkdir()
    zp_ft, zsha_ft = _write_book_zip(
        f_dir,
        symbol,
        QUOTES_DATES[0],
        [(1, "100.0", "1.0", "101.0", "1.0", QUOTES_FIRST_MS - 1, QUOTES_FIRST_MS - 1)],
    )
    db_ft = parse_book_zip(
        zp_ft,
        symbol=symbol,
        date_str=QUOTES_DATES[0],
        zip_sha256=zsha_ft,
        carry_in=None,
        needed_x=np.array([], dtype=np.int64),
    )
    assert db_ft.reason == "foreign_time"

    # 2. Two rows with the same id differing only in transaction_time -> format.
    d_dir = tmp_path / "dup_tx"
    d_dir.mkdir()
    zp_dup, zsha_dup = _write_book_zip(
        d_dir,
        symbol,
        QUOTES_DATES[0],
        [
            (7, "100.0", "1.0", "101.0", "1.0", t0, t0),
            (7, "100.0", "1.0", "101.0", "1.0", t0 + 5, t0),
        ],
    )
    db_dup = parse_book_zip(
        zp_dup,
        symbol=symbol,
        date_str=QUOTES_DATES[0],
        zip_sha256=zsha_dup,
        carry_in=None,
        needed_x=np.array([], dtype=np.int64),
    )
    assert db_dup.reason == "format"

    # 3. Unordered file above sort_limit_rows stops with sort_limit_exceeded.
    u_dir = tmp_path / "unordered"
    u_dir.mkdir()
    unordered_rows = [
        (3, "100.0", "1.0", "101.0", "1.0", t0 + 2, t0 + 2),
        (1, "100.0", "1.0", "101.0", "1.0", t0, t0),
        (2, "100.0", "1.0", "101.0", "1.0", t0 + 1, t0 + 1),
    ]
    zp_u, zsha_u = _write_book_zip(u_dir, symbol, QUOTES_DATES[0], unordered_rows)
    with pytest.raises(RefusalError) as exc_sl:
        parse_book_zip(
            zp_u,
            symbol=symbol,
            date_str=QUOTES_DATES[0],
            zip_sha256=zsha_u,
            carry_in=None,
            needed_x=np.array([], dtype=np.int64),
            sort_limit_rows=2,
        )
    assert exc_sl.value.rule == "sort_limit_exceeded"

    # 4 & 5. Book with bid_qty > 0 and ask_qty == 0 -> not usable, reason "size"; closing files have mode 400.
    orders_tbl = _make_orders_table(0, [{"t": t0}, {"t": t_ask0}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path / "sc", symbol, orders_tbl)
    b_dir = tmp_path / "books"
    s_dir = tmp_path / "scratch"
    b_dir.mkdir()
    s_dir.mkdir()
    objs = _make_empty_320_objects(
        symbol,
        {
            QUOTES_DATES[0]: [(1, "100.0", "2.0", "101.0", "3.0", t0 - 10, t0 - 10)],
            QUOTES_DATES[1]: [(2, "100.0", "2.0", "101.0", "0", t_ask0 - 10, t_ask0 - 10)],
        },
    )
    rc = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b_dir,
        scratch_dir=s_dir,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc == 0
    books_tbl = pq.read_table(b_dir / f"books-{symbol}.parquet")
    assert books_tbl.column("usable")[0].as_py() is True
    assert books_tbl.column("usable")[1].as_py() is False
    assert books_tbl.column("reason")[1].as_py() == "size"
    for fname in (f"books-{symbol}.parquet", f"mids-{symbol}.parquet", f"quotes-{symbol}.json"):
        assert stat.S_IMODE((b_dir / fname).stat().st_mode) == 0o400, fname


def test_item8_quotes_py_sha256_all_three_places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Item 8: quotes_py_sha256 checked in take-over log, existing summary, and check."""
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    orders_tbl = _make_orders_table(0, [{"t": t0}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path / "sc", symbol, orders_tbl)
    real_q_sha = _sha256_file(Path(quotes.__file__))
    wrong_q_sha = ("0" if real_q_sha[0] != "0" else "1") + real_q_sha[1:]
    objs = _make_empty_320_objects(symbol, {QUOTES_DATES[0]: [(1, "100", "1", "101", "1", t0 - 10, 0)]})

    # Place 1: finished_file in log during take-over (other hash and missing hash, plus precedence of scored_sha256).
    b1 = tmp_path / "b1"
    s1 = tmp_path / "s1"
    b1.mkdir()
    s1.mkdir()
    cut_key = quote_key(symbol, QUOTES_DATES[1])
    cut_objs = dict(objs)
    cut_objs[cut_key] = TimeoutError("cut")
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b1,
            scratch_dir=s1,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(cut_objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 5
    )
    log1 = b1 / f"quotes-{symbol}.jsonl"
    orig_log1 = log1.read_bytes()
    d0_file = b1 / f"day-{symbol}-{QUOTES_DATES[0]}.json"
    orig_d0 = d0_file.read_bytes()
    for ev_raw in orig_log1.decode("ascii").splitlines():
        ev = json.loads(ev_raw)
        if ev.get("event") == "finished_file":
            assert ev["quotes_py_sha256"] == real_q_sha

    for mode in ("other", "missing"):
        new_lines = []
        for line in orig_log1.decode("ascii").splitlines():
            ev = json.loads(line)
            if ev.get("event") == "finished_file":
                if mode == "other":
                    ev["quotes_py_sha256"] = wrong_q_sha
                else:
                    del ev["quotes_py_sha256"]
            new_lines.append(json.dumps(ev, sort_keys=True) + "\n")
        log1.write_text("".join(new_lines), encoding="ascii")
        err1 = io.StringIO()
        op1 = _FakeOpener(objs)
        rc1 = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b1,
            scratch_dir=s1,
            min_free_bytes=0,
            symbol=symbol,
            opener=op1,
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=err1,
        )
        assert rc1 == 2, mode
        assert err1.getvalue() == f"REFUSED quotes take-over quotes_py_sha256_mismatch: {log1.name}\n", mode
        assert not (b1 / f"refused-quotes-{symbol}.json").exists(), mode
        assert d0_file.read_bytes() == orig_d0, mode
        assert op1.requested_keys == [], mode

    # scored_sha256_mismatch comes BEFORE quotes_py_sha256_mismatch (even when quotes_py fails on an earlier line).
    fillrun.append_jsonl_event(
        log1,
        {
            "event": "finished_file",
            "period": QUOTES_DATES[1],
            "reason": "missing",
            "zip_sha256": None,
            "rows": None,
            "clock_raised_rows": None,
            "clock_raised_max_ms": None,
            "day_sha256": "0" * 64,
            "scored_sha256": "f" * 64,
            "quotes_py_sha256": real_q_sha,
        },
    )
    err_prec = io.StringIO()
    rc_prec = run_quotes(
        scored_dir=scored_dir,
        scored_sha256=scored_sha,
        books_dir=b1,
        scratch_dir=s1,
        min_free_bytes=0,
        symbol=symbol,
        opener=_FakeOpener(objs),
        sleep=lambda _s: None,
        free_bytes_fn=lambda _p: 10**12,
        stdout=io.StringIO(),
        stderr=err_prec,
    )
    assert rc_prec == 2
    assert err_prec.getvalue() == f"REFUSED quotes take-over scored_sha256_mismatch: {log1.name}\n"
    assert not (b1 / f"refused-quotes-{symbol}.json").exists()

    # Restoring the right log lets the same command finish with exit 0.
    log1.write_bytes(orig_log1)
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b1,
            scratch_dir=s1,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )

    # Place 2: existing quotes-<SYMBOL>.json during summary-check.
    sum_path = b1 / f"quotes-{symbol}.json"
    orig_sum = sum_path.read_bytes()
    leftover = b1 / f"day-{symbol}-{QUOTES_DATES[0]}.json"
    leftover.write_text("{}", encoding="utf-8")
    leftover_tmp = b1 / f".quotes-{symbol}.json.tmp"
    leftover_tmp.write_text("tmp", encoding="utf-8")

    for mode in ("other", "missing", "both"):
        s_obj = json.loads(orig_sum.decode("utf-8"))
        if mode == "other":
            s_obj["quotes_py_sha256"] = wrong_q_sha
        elif mode == "missing":
            del s_obj["quotes_py_sha256"]
        else:
            s_obj["scored_sha256"] = "e" * 64
            s_obj["quotes_py_sha256"] = wrong_q_sha
        os.chmod(sum_path, 0o600)
        sum_path.write_bytes(_json_bytes(s_obj))
        os.chmod(sum_path, 0o400)
        err_s = io.StringIO()
        rc_s = run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b1,
            scratch_dir=s1,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener({}),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=err_s,
        )
        exp_rule = "scored_sha256_mismatch" if mode == "both" else "quotes_py_sha256_mismatch"
        assert rc_s == 2, mode
        assert err_s.getvalue() == f"REFUSED quotes summary-check {exp_rule}: {sum_path.name}\n", mode
        assert not (b1 / f"refused-quotes-{symbol}.json").exists(), mode
        assert leftover.exists(), mode
        assert leftover_tmp.exists(), mode

    # Restoring right hash finishes with exit 0 and cleans up leftovers.
    os.chmod(sum_path, 0o600)
    sum_path.write_bytes(orig_sum)
    os.chmod(sum_path, 0o400)
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b1,
            scratch_dir=s1,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener({}),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )
    assert not leftover.exists()
    assert not leftover_tmp.exists()

    # Place 3: quotecheck.run_check checks quotes_py_sha256 of each summary.
    env = _build_ten_coin_env(tmp_path / "chk", monkeypatch)
    c_sym = TEST_SYMBOLS[0]
    c_sum = env["books_dir"] / f"quotes-{c_sym}.json"
    orig_c_sum = c_sum.read_bytes()
    for mode in ("other", "missing"):
        s_obj = json.loads(orig_c_sum.decode("utf-8"))
        if mode == "other":
            s_obj["quotes_py_sha256"] = wrong_q_sha
        else:
            del s_obj["quotes_py_sha256"]
        c_sum.write_bytes(_json_bytes(s_obj))
        with pytest.raises(RefusalError) as exc_chk:
            quotecheck.run_check(
                record_path=env["record_path"],
                data_dir=env["data_dir"],
                scored_dir=env["scored_dir"],
                scored_sha256=env["scored_sha256"],
                books_dir=env["books_dir"],
                report_dir=env["report_dir"],
                code_commit=TEST_COMMIT,
            )
        assert exc_chk.value.rule == "quotes_py_sha256_mismatch", mode
        assert exc_chk.value.file_name == c_sum.name, mode
    c_sum.write_bytes(orig_c_sum)
    name, _sha = quotecheck.run_check(
        record_path=env["record_path"],
        data_dir=env["data_dir"],
        scored_dir=env["scored_dir"],
        scored_sha256=env["scored_sha256"],
        books_dir=env["books_dir"],
        report_dir=env["report_dir"],
        code_commit=TEST_COMMIT,
    )
    assert name == "check.json"


def _slow_ref_clock_raised(
    days_rows: list[list[tuple[int, float, float, float, float, int]] | None],
) -> list[tuple[int | None, int | None]]:
    """Plain-loop reference for clock_raised_rows and clock_raised_max_ms."""
    prev_last_id: int | None = None
    prev_last_clock: int | None = None
    out: list[tuple[int | None, int | None]] = []
    for rows in days_rows:
        if rows is None:
            out.append((None, None))
            prev_last_id = None
            prev_last_clock = None
            continue
        sorted_rows = sorted(rows, key=lambda r: r[0])
        dedup: list[tuple[int, float, float, float, float, int]] = []
        for r in sorted_rows:
            if dedup and dedup[-1][0] == r[0]:
                continue
            dedup.append(r)
        cur_clk: int | None = prev_last_clock if (prev_last_id is not None and dedup[0][0] > prev_last_id) else None
        raised = 0
        max_diff = 0
        for _uid, _bd, _bq, _ak, _aq, t_ms in dedup:
            cur_clk = t_ms if cur_clk is None else max(cur_clk, t_ms)
            diff = cur_clk - t_ms
            if diff > 0:
                raised += 1
                if diff > max_diff:
                    max_diff = diff
        out.append((raised, max_diff))
        prev_last_id = dedup[-1][0]
        prev_last_clock = cur_clk
    return out


def _exponent_day_rows(sizes: list[tuple[str, str]]) -> list[tuple[Any, ...]]:
    t0 = QUOTES_FIRST_MS + 1000
    return [(i, "0.07", b, "0.08", a, t0 + i, t0 + i) for i, (b, a) in enumerate(sizes, start=1)]


def test_quote_sizes_with_an_exponent_are_the_plain_numbers(tmp_path: Path) -> None:
    """Both passes, two block sizes: the same book as from plain sizes, and the rows are counted once each."""
    written = [
        ("1.2345678E7", "5"),
        ("3", "1.0E7"),
        ("2.5E8", "9.999999E7"),
        ("4.5", "0"),
        ("8.25", "9"),
        ("1.0E7", "7"),
    ]
    plain = [
        ("12345678", "5"),
        ("3", "10000000"),
        ("250000000", "99999990"),
        ("4.5", "0"),
        ("8.25", "9"),
        ("10000000", "7"),
    ]
    needed = np.array([QUOTES_FIRST_MS + 1000 + i for i in range(2, 8)], dtype=np.int64)
    for turned in (False, True):
        for block in (256, quotes.DEFAULT_BLOCK_BYTES):
            books = []
            for label, sizes in (("written", written), ("plain", plain)):
                rows = _exponent_day_rows(sizes)
                if turned:
                    rows = [rows[-1], *rows[:-1], rows[0]]  # out of order, the first row twice
                folder = tmp_path / f"{turned}_{block}_{label}"
                folder.mkdir()
                z_path, sha = _write_book_zip(folder, "DOGEUSDT", QUOTES_DATES[0], rows)
                books.append(
                    parse_book_zip(
                        z_path,
                        symbol="DOGEUSDT",
                        date_str=QUOTES_DATES[0],
                        zip_sha256=sha,
                        carry_in=None,
                        needed_x=needed,
                        block_bytes=block,
                    )
                )
            got, ref = books
            assert got.reason is None and ref.reason is None
            assert (got.rows, ref.rows) == (6, 6)
            assert (got.exponent_rows, ref.exponent_rows) == (4 + turned, 0)
            assert got.answers == ref.answers and got.last_row == ref.last_row
            assert got.answers is not None
            assert got.answers["bid_qty"] == [float(b) for b, _a in plain[:5]]
            assert got.answers["ask_qty"] == [float(a) for _b, a in plain[:5]]
            assert got.last_row is not None and got.last_row[1] == 10_000_000.0


def test_long_quote_sizes_with_zeros_at_the_end_are_the_plain_numbers(tmp_path: Path) -> None:
    """Eight decimals make a size from ten million up longer than 15 digits. Same book, and no exponent is counted."""
    written = [
        ("12345678.00000000", "5.00000000"),
        ("3.00000000", "10000000.00000000"),
        ("99999999.10000000", "0.00000000"),
    ]
    plain = [("12345678", "5"), ("3", "10000000"), ("99999999.1", "0")]
    needed = np.array([QUOTES_FIRST_MS + 1000 + i for i in (2, 3)], dtype=np.int64)
    for turned in (False, True):
        books = []
        for label, sizes in (("written", written), ("plain", plain)):
            rows = _exponent_day_rows(sizes)
            folder = tmp_path / f"{turned}_{label}"
            folder.mkdir()
            z_path, sha = _write_book_zip(
                folder, "DOGEUSDT", QUOTES_DATES[0], [rows[-1], *rows[:-1]] if turned else rows
            )
            books.append(
                parse_book_zip(
                    z_path,
                    symbol="DOGEUSDT",
                    date_str=QUOTES_DATES[0],
                    zip_sha256=sha,
                    carry_in=None,
                    needed_x=needed,
                )
            )
        got, ref = books
        assert (got.reason, got.rows, got.exponent_rows) == (ref.reason, ref.rows, ref.exponent_rows) == (None, 3, 0)
        assert got.answers == ref.answers and got.last_row == ref.last_row
        assert got.answers is not None and got.answers["bid_qty"] == [12_345_678.0, 3.0]
        assert got.last_row is not None and got.last_row[1:4:2] == (99_999_999.1, 0.0)


def test_quote_sizes_in_other_forms_and_prices_with_an_exponent_have_no_book(tmp_path: Path) -> None:
    good = ("0.07", "1.0E7", "0.08", "1.0E7")
    bad = [(col, text) for col in (1, 3) for text in ("1E7", "1.0e7", "1.0E+7", "1.0E-7", "1.0E15", "-1.0E7", "12.3E7")]
    bad += [(col, text) for col in (1, 3) for text in ("12345678.12345678", "1234567890123450", "12345678.000000000")]
    bad += [(col, text) for col in (0, 2) for text in ("1.0E7", "12345678.00000000")]
    for k, (col, text) in enumerate(bad):
        cells = [*good[:col], text, *good[col + 1 :]]
        t0 = QUOTES_FIRST_MS + 1000
        rows = [(1, *good, t0, t0), (2, *cells, t0 + 1, t0 + 1)]
        folder = tmp_path / str(k)
        folder.mkdir()
        z_path, sha = _write_book_zip(folder, "DOGEUSDT", QUOTES_DATES[0], rows)
        day = parse_book_zip(
            z_path,
            symbol="DOGEUSDT",
            date_str=QUOTES_DATES[0],
            zip_sha256=sha,
            carry_in=None,
            needed_x=np.array([], dtype=np.int64),
        )
        assert (day.reason, day.exponent_rows) == ("format", None), (col, text)


def test_exponent_rows_in_the_day_file_the_log_and_the_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    symbol = "BTCUSDT"
    t0 = QUOTES_FIRST_MS + 1000
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path, symbol, _make_orders_table(0, [{"t": t0 + 50}]))
    rows = _exponent_day_rows([("1.0E7", "1.0E7"), ("3", "1.0E7"), ("3", "4")])
    objs = _make_empty_320_objects(symbol, {QUOTES_DATES[0]: rows})
    books_dir, scratch_dir = tmp_path / "books", tmp_path / "scratch"
    books_dir.mkdir()
    scratch_dir.mkdir()

    def _run(objects: dict[str, Any]) -> int:
        return run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=books_dir,
            scratch_dir=scratch_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objects),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )

    assert _run({**objs, quote_key(symbol, QUOTES_DATES[1]): TimeoutError("cut")}) == 5
    day_path = books_dir / f"day-{symbol}-{QUOTES_DATES[0]}.json"
    day = json.loads(day_path.read_text(encoding="utf-8"))
    assert day["exponent_rows"] == 2
    assert quotes._load_and_verify_day_file(day_path, QUOTES_DATES[0]).exponent_rows == 2
    events = [json.loads(line) for line in (books_dir / f"quotes-{symbol}.jsonl").read_text().splitlines()]
    assert [ev["exponent_rows"] for ev in events if ev.get("event") == "finished_file"] == [2]

    nobook = {
        "date": QUOTES_DATES[1],
        "reason": "missing",
        "zip_sha256": None,
        "rows": None,
        "clock_raised_rows": None,
        "clock_raised_max_ms": None,
    }
    without = {k: v for k, v in day.items() if k != "exponent_rows"}
    changed = [(without, QUOTES_DATES[0]), (nobook, QUOTES_DATES[1]), ({**nobook, "exponent_rows": 0}, QUOTES_DATES[1])]
    path = tmp_path / "day_dropped_doubles.json"  # rows as read, so dropped doubles can make it more than the rows kept
    path.write_bytes(_json_bytes({**day, "exponent_rows": day["rows"] + 1}))
    assert quotes._load_and_verify_day_file(path, QUOTES_DATES[0]).exponent_rows == 4
    changed += [({**day, "exponent_rows": x}, QUOTES_DATES[0]) for x in (None, -1, True, 1.0, "2")]
    for k, (data, date_str) in enumerate(changed):
        path = tmp_path / f"day_{k}.json"
        path.write_bytes(_json_bytes(data))
        with pytest.raises(RefusalError) as exc:
            quotes._load_and_verify_day_file(path, date_str)
        assert (exc.value.rule, str(exc.value)) == ("bad_day_json", "invalid exponent_rows field"), k

    assert _run(objs) == 0
    summary = json.loads((books_dir / f"quotes-{symbol}.json").read_text(encoding="utf-8"))
    assert [d["exponent_rows"] for d in summary["dates"][:2]] == [2, None]

    # the check step holds the summary to the same rule
    env = _build_ten_coin_env(tmp_path / "check", monkeypatch)
    path = env["books_dir"] / f"quotes-{TEST_SYMBOLS[0]}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["dates"][3]["exponent_rows"]
    path.write_bytes(_json_bytes(data))
    with pytest.raises(RefusalError) as exc:
        quotecheck.run_check(
            record_path=env["record_path"],
            data_dir=env["data_dir"],
            scored_dir=env["scored_dir"],
            scored_sha256=env["scored_sha256"],
            books_dir=env["books_dir"],
            report_dir=env["report_dir"],
            code_commit=TEST_COMMIT,
        )
    assert (exc.value.rule, str(exc.value)) == ("bad_quotes_dates", "invalid exponent_rows field in dates")


def test_item9_clock_raised_counts_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Item 9: hand cases, ordered vs sorted, multi-block, random draws, day/summary validation."""
    symbol = "BTCUSDT"
    d0 = QUOTES_FIRST_MS
    empty_x = np.array([], dtype=np.int64)

    def _dir(name: str) -> Path:
        p = tmp_path / name
        p.mkdir()
        return p

    # 1. Hand case: in order with two raised rows of different sizes (100 ms and 350 ms).
    in_order_rows = [
        (1, "100.0", "1.0", "101.0", "1.0", d0 + 1000, d0 + 1000),
        (2, "100.0", "1.0", "101.0", "1.0", d0 + 900, d0 + 900),
        (3, "100.0", "1.0", "101.0", "1.0", d0 + 650, d0 + 650),
        (4, "100.0", "1.0", "101.0", "1.0", d0 + 1100, d0 + 1100),
    ]
    z_ord, sha_ord = _write_book_zip(_dir("ord"), symbol, QUOTES_DATES[0], in_order_rows)
    db_ord = parse_book_zip(
        z_ord,
        symbol=symbol,
        date_str=QUOTES_DATES[0],
        zip_sha256=sha_ord,
        carry_in=None,
        needed_x=empty_x,
    )
    assert db_ord.clock_raised_rows == 2
    assert db_ord.clock_raised_max_ms == 350

    # 2. Same rows out of order with one duplicate raised row -> sorted pass drops dup and gives same counts.
    dup_ooo_rows = [
        in_order_rows[2],
        in_order_rows[0],
        in_order_rows[2],
        in_order_rows[3],
        in_order_rows[1],
    ]
    z_sort, sha_sort = _write_book_zip(_dir("sort"), symbol, QUOTES_DATES[0], dup_ooo_rows)
    db_sort = parse_book_zip(
        z_sort,
        symbol=symbol,
        date_str=QUOTES_DATES[0],
        zip_sha256=sha_sort,
        carry_in=None,
        needed_x=empty_x,
    )
    assert db_sort.clock_raised_rows == 2
    assert db_sort.clock_raised_max_ms == 350

    # 3. Day whose first rows are raised only by carried-in clock (continues=True).
    carry_prev = quotes._carry_from_day(db_ord)
    assert carry_prev is not None
    cont_rows = [
        (5, "100.0", "1.0", "101.0", "1.0", d0 + 950, d0 + 950),
        (6, "100.0", "1.0", "101.0", "1.0", d0 + 1020, d0 + 1020),
        (7, "100.0", "1.0", "101.0", "1.0", d0 + 1200, d0 + 1200),
    ]
    z_cont, sha_cont = _write_book_zip(_dir("cont"), symbol, QUOTES_DATES[1], cont_rows)
    db_cont = parse_book_zip(
        z_cont, symbol=symbol, date_str=QUOTES_DATES[1], zip_sha256=sha_cont, carry_in=carry_prev, needed_x=empty_x
    )
    assert db_cont.continues is True
    assert db_cont.clock_raised_rows == 2
    assert db_cont.clock_raised_max_ms == 150

    # 4. Day that does NOT continue (min_id <= prev.max_id) -> not raised by carried clock.
    nocont_rows = [
        (4, "100.0", "1.0", "101.0", "1.0", d0 + 950, d0 + 950),
        (5, "100.0", "1.0", "101.0", "1.0", d0 + 1020, d0 + 1020),
        (6, "100.0", "1.0", "101.0", "1.0", d0 + 1200, d0 + 1200),
    ]
    z_nc, sha_nc = _write_book_zip(_dir("nc"), symbol, QUOTES_DATES[1], nocont_rows)
    db_nc = parse_book_zip(
        z_nc, symbol=symbol, date_str=QUOTES_DATES[1], zip_sha256=sha_nc, carry_in=carry_prev, needed_x=empty_x
    )
    assert db_nc.continues is False
    assert db_nc.clock_raised_rows == 0
    assert db_nc.clock_raised_max_ms == 0

    # 5. Day split over several blocks (block_bytes=192 -> 12 rows/block in sorted pass), ordered and sorted.
    many_rows: list[tuple[Any, ...]] = []
    t_cur = d0 + 10_000
    expected_raised = 0
    expected_max = 0
    run_clk = 0
    for i in range(40):
        if i in (5, 13, 25, 37):
            t_ms = t_cur - (100 + i * 10)
        else:
            t_cur += 100
            t_ms = t_cur
        run_clk = max(run_clk, t_ms)
        if run_clk > t_ms:
            expected_raised += 1
            expected_max = max(expected_max, run_clk - t_ms)
        many_rows.append((100 + i, "100.0", "1.0", "101.0", "1.0", t_ms, t_ms))
    z_mo, sha_mo = _write_book_zip(_dir("mo"), symbol, QUOTES_DATES[0], many_rows)
    db_mo = parse_book_zip(
        z_mo,
        symbol=symbol,
        date_str=QUOTES_DATES[0],
        zip_sha256=sha_mo,
        carry_in=None,
        needed_x=empty_x,
        block_bytes=192,
    )
    assert db_mo.clock_raised_rows == expected_raised == 4
    assert db_mo.clock_raised_max_ms == expected_max == 470
    many_ooo = list(reversed(many_rows)) + [many_rows[13], many_rows[25]]
    z_ms, sha_ms = _write_book_zip(_dir("ms"), symbol, QUOTES_DATES[0], many_ooo)
    db_ms = parse_book_zip(
        z_ms,
        symbol=symbol,
        date_str=QUOTES_DATES[0],
        zip_sha256=sha_ms,
        carry_in=None,
        needed_x=empty_x,
        block_bytes=192,
    )
    assert db_ms.clock_raised_rows == 4
    assert db_ms.clock_raised_max_ms == 470

    # The first row is stamped far ahead: the 29 later rows, over three blocks, are raised by it alone.
    # Their own times rise from 10,100 to 12,900 ms, so the largest difference is 50,000 - 10,100 ms.
    ahead_rows = [(200, "100.0", "1.0", "101.0", "1.0", d0 + 50_000, d0 + 50_000)]
    for i in range(1, 30):
        t_ms = d0 + 10_000 + i * 100
        ahead_rows.append((200 + i, "100.0", "1.0", "101.0", "1.0", t_ms, t_ms))
    for label, z_rows in (("ahead", ahead_rows), ("ahead_rev", ahead_rows[::-1])):
        z_ah, sha_ah = _write_book_zip(_dir(label), symbol, QUOTES_DATES[0], z_rows)
        db_ah = parse_book_zip(
            z_ah,
            symbol=symbol,
            date_str=QUOTES_DATES[0],
            zip_sha256=sha_ah,
            carry_in=None,
            needed_x=empty_x,
            block_bytes=192,
        )
        assert (db_ah.clock_raised_rows, db_ah.clock_raised_max_ms) == (29, 39_900), label
        assert db_ah.last_clock == d0 + 50_000, label

    # 6. Random draws (seeds 68400..68449) against slow reference, ordered and sorted, small blocks.
    for draw in range(50):
        rng = np.random.default_rng(68_400 + draw)
        days_rows: list[list[tuple[int, float, float, float, float, int]] | None] = []
        cur_id = int(rng.integers(50, 200))
        for d_idx in range(4):
            if rng.random() < 0.2:
                days_rows.append(None)
                continue
            if rng.random() < 0.35:
                cur_id = max(1, cur_id - int(rng.integers(1, 20)))
            rows_d: list[tuple[int, float, float, float, float, int]] = []
            t_v = d0 + d_idx * DAY_MS + 5000
            for _ in range(int(rng.integers(1, 30))):
                cur_id += int(rng.integers(1, 5))
                t_v = max(d0, min(QUOTES_END_MS - 1, t_v + int(rng.choice([-400, -50, 0, 100, 300]))))
                row = (cur_id, 100.0, 1.0, 101.0, 1.0, t_v)
                rows_d.append(row)
                if rng.random() < 0.15:
                    rows_d.append(row)
            if rng.random() < 0.5:
                rng.shuffle(rows_d)
            days_rows.append(rows_d)

        exp = _slow_ref_clock_raised(days_rows)
        carry = None
        for d_idx, rows_d in enumerate(days_rows):
            if rows_d is None:
                carry = None
                assert exp[d_idx] == (None, None)
                continue
            z_rows = [(u, str(b), str(bq), str(a), str(aq), t, t) for u, b, bq, a, aq, t in rows_d]
            zp, zsha = _write_book_zip(_dir(f"r{draw}_{d_idx}"), symbol, QUOTES_DATES[d_idx], z_rows)
            db_r = parse_book_zip(
                zp,
                symbol=symbol,
                date_str=QUOTES_DATES[d_idx],
                zip_sha256=zsha,
                carry_in=carry,
                needed_x=empty_x,
                block_bytes=192,
            )
            assert (db_r.clock_raised_rows, db_r.clock_raised_max_ms) == exp[d_idx], (draw, d_idx)
            carry = quotes._carry_from_day(db_r)

    # 7. Stored in day file, finished_file log line, and quotes-<SYMBOL>.json; stdout unchanged.
    orders_tbl = _make_orders_table(0, [{"t": d0 + 2000}])
    scored_dir, scored_sha = _setup_scored_for_one_coin(tmp_path / "run_sc", symbol, orders_tbl)
    b_dir = tmp_path / "run_b"
    s_dir = tmp_path / "run_s"
    b_dir.mkdir()
    s_dir.mkdir()
    objs = _make_empty_320_objects(
        symbol,
        {QUOTES_DATES[0]: in_order_rows},
    )
    out_buf = io.StringIO()
    cut_objs = dict(objs)
    cut_objs[quote_key(symbol, QUOTES_DATES[1])] = TimeoutError("cut")
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(cut_objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=out_buf,
            stderr=io.StringIO(),
        )
        == 5
    )
    out_lines = out_buf.getvalue().splitlines()
    assert out_lines[0] == f"{QUOTES_DATES[0]} rows=4 reason=ok"
    assert all(line.startswith("retry ") for line in out_lines[1:])
    d0_path = b_dir / f"day-{symbol}-{QUOTES_DATES[0]}.json"
    d0_json = json.loads(d0_path.read_text(encoding="utf-8"))
    assert d0_json["clock_raised_rows"] == 2
    assert d0_json["clock_raised_max_ms"] == 350
    fin_evs = [json.loads(line) for line in (b_dir / f"quotes-{symbol}.jsonl").read_text().splitlines()]
    fin0 = [ev for ev in fin_evs if ev.get("event") == "finished_file" and ev.get("period") == QUOTES_DATES[0]][0]
    assert fin0["clock_raised_rows"] == 2
    assert fin0["clock_raised_max_ms"] == 350

    out_end = io.StringIO()
    assert (
        run_quotes(
            scored_dir=scored_dir,
            scored_sha256=scored_sha,
            books_dir=b_dir,
            scratch_dir=s_dir,
            min_free_bytes=0,
            symbol=symbol,
            opener=_FakeOpener(objs),
            sleep=lambda _s: None,
            free_bytes_fn=lambda _p: 10**12,
            stdout=out_end,
            stderr=io.StringIO(),
        )
        == 0
    )
    q_sum = json.loads((b_dir / f"quotes-{symbol}.json").read_text(encoding="utf-8"))
    assert q_sum["dates"][0]["clock_raised_rows"] == 2
    assert q_sum["dates"][0]["clock_raised_max_ms"] == 350
    assert q_sum["dates"][1]["clock_raised_rows"] is None
    assert q_sum["dates"][1]["clock_raised_max_ms"] is None

    # 8. Validation rules on day file (bad_day_json) and summary entry (bad_quotes_dates).
    bad_book_cases: list[tuple[str, dict[str, Any]]] = [
        ("missing_rows", {"clock_raised_max_ms": 0}),
        ("missing_max", {"clock_raised_rows": 0}),
        ("null_rows", {"clock_raised_rows": None, "clock_raised_max_ms": 0}),
        ("null_max", {"clock_raised_rows": 0, "clock_raised_max_ms": None}),
        ("bool_rows", {"clock_raised_rows": True, "clock_raised_max_ms": 1}),
        ("bool_max", {"clock_raised_rows": 0, "clock_raised_max_ms": False}),
        ("float_rows", {"clock_raised_rows": 1.0, "clock_raised_max_ms": 5}),
        ("neg_rows", {"clock_raised_rows": -1, "clock_raised_max_ms": 5}),
        ("neg_max", {"clock_raised_rows": 1, "clock_raised_max_ms": -5}),
        ("rows_above_day_rows", {"clock_raised_rows": 5, "clock_raised_max_ms": 10}),
        ("zero_rows_pos_max", {"clock_raised_rows": 0, "clock_raised_max_ms": 5}),
        ("pos_rows_zero_max", {"clock_raised_rows": 1, "clock_raised_max_ms": 0}),
    ]
    bad_nobook_cases: list[tuple[str, dict[str, Any]]] = [
        ("nobook_missing_rows", {"clock_raised_max_ms": None}),
        ("nobook_missing_max", {"clock_raised_rows": None}),
        ("nobook_zero_both", {"clock_raised_rows": 0, "clock_raised_max_ms": 0}),
        ("nobook_zero_max", {"clock_raised_rows": None, "clock_raised_max_ms": 0}),
        ("nobook_zero_rows", {"clock_raised_rows": 0, "clock_raised_max_ms": None}),
    ]

    val_dir = tmp_path / "val_days"
    val_dir.mkdir()
    base_nobook = {"date": QUOTES_DATES[1], "reason": "missing", "zip_sha256": None, "rows": None}
    for label, patch in bad_book_cases:
        d = {k: v for k, v in d0_json.items() if k not in ("clock_raised_rows", "clock_raised_max_ms")}
        d.update(patch)
        dp = val_dir / f"book_{label}.json"
        dp.write_bytes(_json_bytes(d))
        with pytest.raises(RefusalError) as exc_d:
            quotes._load_and_verify_day_file(dp, QUOTES_DATES[0])
        assert exc_d.value.rule == "bad_day_json", label
    for label, patch in bad_nobook_cases:
        d = dict(base_nobook)
        d.update(patch)
        dp = val_dir / f"nobook_{label}.json"
        dp.write_bytes(_json_bytes(d))
        with pytest.raises(RefusalError) as exc_d:
            quotes._load_and_verify_day_file(dp, QUOTES_DATES[1])
        assert exc_d.value.rule == "bad_day_json", label

    # Summary entry checks through quotecheck.run_check (bad_quotes_dates).
    env = _build_ten_coin_env(tmp_path / "chk9", monkeypatch)
    c_sym = TEST_SYMBOLS[0]
    c_sum = env["books_dir"] / f"quotes-{c_sym}.json"
    orig_c_sum = c_sum.read_bytes()
    for label, patch in bad_book_cases:
        s_obj = json.loads(orig_c_sum.decode("utf-8"))
        s_obj["dates"][0] = {
            "date": QUOTES_DATES[0],
            "zip_sha256": None,
            "rows": 4,
            "reason": None,
            **patch,
        }
        c_sum.write_bytes(_json_bytes(s_obj))
        with pytest.raises(RefusalError) as exc_s:
            quotecheck.run_check(
                record_path=env["record_path"],
                data_dir=env["data_dir"],
                scored_dir=env["scored_dir"],
                scored_sha256=env["scored_sha256"],
                books_dir=env["books_dir"],
                report_dir=env["report_dir"],
                code_commit=TEST_COMMIT,
            )
        assert exc_s.value.rule == "bad_quotes_dates", label
    for label, patch in bad_nobook_cases:
        s_obj = json.loads(orig_c_sum.decode("utf-8"))
        s_obj["dates"][0] = {
            "date": QUOTES_DATES[0],
            "zip_sha256": None,
            "rows": None,
            "reason": "missing",
            **patch,
        }
        c_sum.write_bytes(_json_bytes(s_obj))
        with pytest.raises(RefusalError) as exc_s:
            quotecheck.run_check(
                record_path=env["record_path"],
                data_dir=env["data_dir"],
                scored_dir=env["scored_dir"],
                scored_sha256=env["scored_sha256"],
                books_dir=env["books_dir"],
                report_dir=env["report_dir"],
                code_commit=TEST_COMMIT,
            )
        assert exc_s.value.rule == "bad_quotes_dates", label
