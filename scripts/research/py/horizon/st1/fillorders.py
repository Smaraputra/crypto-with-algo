"""Maker fill measurement, part 1: stream validation and order scoring for one coin.

WHAT IT DOES
Reads a coin's reduced Binance USDT-M aggregate trade Parquet files (monthly or daily across the 2023-2024 design
years) in a single streaming pass, computes replay time `rt` and id-gap flags, records stream counts and the exact
inter-trade `rt` distribution, and scores resting buy/sell orders at six randomly drawn seconds per hour across rest
windows of 10, 60, and 300 seconds with 1-, 5-, 15-, and 60-minute post-fill marks.

WHAT IT MAY READ
Only the reduced Parquet files and their sibling `.json` manifests passed to it or found in the given folder. No
network access, no raw zip files, and no files outside the caller's paths.

GUARDS
- `coin_files` requires complete 24-month coverage (2023-01 to 2024-12), each month wholly monthly or wholly daily,
  raising `CoverageError` on any missing period, partial month, or mixed cadence.
- `iter_rows` opens each Parquet file once, hashes its bytes against the manifest's `output_sha256`, verifies the
  manifest (`output_name`, `parse_source_name`, symbol, `rows`), schema, non-null columns, design-year timestamps, and
  strictly rising ids across chunks and file borders, reading at most one row group at a time.
"""

import calendar
import hashlib
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from horizon.st1.aggtrades import (
    DESIGN_END_MS,
    DESIGN_FIRST_MS,
    TRADE_COLUMNS,
    FormatError,
    RefusedPeriod,
    parse_source_name,
)

POST_SEED = 20270401
REST_WINDOWS_S = (10, 60, 300)
MARK_OFFSETS_MS = (60_000, 300_000, 900_000, 3_600_000)
MARK_MINUTES = (1, 5, 15, 60)
LOOKBACK_MS = 10_000
HOUR_MS = 3_600_000
HOURS_IN_DESIGN = 17_544
POSTS_PER_HOUR = 6
MAX_REST_MS = 300_000
MAX_MARK_MS = 3_600_000

_CHUNK_BYTES = 1024 * 1024
_MAX_SMALL_DT_MS = 60_000
_PERCENTILE_BPS = (5000, 9000, 9900, 9990, 9999)
_TRADE_DTYPES = (pa.int64(), pa.int64(), pa.float64(), pa.float64(), pa.bool_())
_TRADE_SCHEMA = pa.schema(list(zip(TRADE_COLUMNS, _TRADE_DTYPES, strict=True)))
_ORDERS_SCHEMA = pa.schema(
    [
        ("coin", pa.int8()),
        ("t", pa.int64()),
        ("side", pa.string()),
        ("window_s", pa.int16()),
        ("status", pa.string()),
        ("price", pa.float64()),
        ("touch_through", pa.bool_()),
        ("touch_at", pa.bool_()),
        ("fill_rt", pa.int64()),
        ("ref_1", pa.float64()),
        ("age_1", pa.int64()),
        ("gap_1", pa.bool_()),
        ("loss_1", pa.float64()),
        ("ref_5", pa.float64()),
        ("age_5", pa.int64()),
        ("gap_5", pa.bool_()),
        ("loss_5", pa.float64()),
        ("ref_15", pa.float64()),
        ("age_15", pa.int64()),
        ("gap_15", pa.bool_()),
        ("loss_15", pa.float64()),
        ("ref_60", pa.float64()),
        ("age_60", pa.int64()),
        ("gap_60", pa.bool_()),
        ("loss_60", pa.float64()),
    ]
)

ChunkArrays = tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]
_BufArrays = tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]


class CoverageError(Exception):
    """Missing month, partial daily month, or mixed monthly/daily files for one coin."""


class StreamError(Exception):
    """Wrong symbol, empty file list, or non-rising trade ids within or across files."""


@dataclass(frozen=True, slots=True)
class LongestInterval:
    """One of the longest inter-trade replay-time differences and the `rt` of its ending trade."""

    dt_ms: int
    end_rt: int


@dataclass(frozen=True, slots=True)
class RtDiffDistribution:
    """Exact distribution of consecutive inter-trade `rt` differences in milliseconds."""

    count: int
    p50: int | None
    p90: int | None
    p99: int | None
    p99_9: int | None
    p99_99: int | None
    longest: tuple[LongestInterval, ...]


@dataclass(frozen=True, slots=True)
class StreamSummary:
    """Stream-level quality counts and inter-trade `rt` distribution for one coin."""

    rows: int
    gap_rows: int
    missing_ids: int
    rows_rt_above_t: int
    dt_distribution: RtDiffDistribution


@dataclass(frozen=True, slots=True)
class CoinOrders:
    """Scored order table and stream summary returned by `score_coin`."""

    orders: pa.Table
    stream: StreamSummary


def coin_files(folder: Path, symbol: str) -> list[Path]:
    """Return the reduced Parquet files for `symbol` across 2023-01..2024-12 in time order."""
    parse_source_name(f"{symbol}-aggTrades-2023-01.zip")
    if not folder.is_dir():
        raise CoverageError(f"Folder does not exist: {folder}")

    result: list[Path] = []
    for year in (2023, 2024):
        for month in range(1, 13):
            monthly = folder / f"{symbol}-aggTrades-{year:04d}-{month:02d}.parquet"
            n_days = calendar.monthrange(year, month)[1]
            dailies = [
                folder / f"{symbol}-aggTrades-{year:04d}-{month:02d}-{day:02d}.parquet" for day in range(1, n_days + 1)
            ]
            has_monthly = monthly.exists() or monthly.is_symlink()
            present_dailies = [p for p in dailies if p.exists() or p.is_symlink()]
            if has_monthly and present_dailies:
                raise CoverageError(f"Both monthly and daily files present for {symbol} {year:04d}-{month:02d}")
            if has_monthly:
                if not monthly.is_file():
                    raise CoverageError(f"Monthly entry is not a regular file: {monthly}")
                result.append(monthly)
            elif len(present_dailies) == n_days:
                for p in dailies:
                    if not p.is_file():
                        raise CoverageError(f"Daily entry is not a regular file: {p}")
                result.extend(dailies)
            else:
                raise CoverageError(
                    f"Incomplete coverage for {symbol} {year:04d}-{month:02d}: "
                    f"{len(present_dailies)}/{n_days} daily files"
                )
    return result


def _load_and_check_manifest(parquet_path: Path, expected_symbol: str | None) -> tuple[dict[str, Any], str]:
    manifest_path = parquet_path.with_suffix(".json")
    if not manifest_path.is_file():
        raise FormatError(f"Missing manifest file: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FormatError(f"Cannot parse manifest {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise FormatError(f"Manifest is not a JSON object: {manifest_path}")

    source_name = manifest.get("source_name")
    if not isinstance(source_name, str):
        raise FormatError(f"Missing or invalid source_name in {manifest_path}")
    src = parse_source_name(source_name)

    if expected_symbol is not None and src.symbol != expected_symbol:
        raise StreamError(f"Expected symbol {expected_symbol}, got {src.symbol} in {manifest_path}")
    if "symbol" in manifest and manifest["symbol"] != src.symbol:
        raise FormatError(f"Manifest symbol {manifest['symbol']!r} disagrees with source_name {src.symbol!r}")
    expected_parquet_name = f"{src.symbol}-aggTrades-{src.period}.parquet"
    if parquet_path.name != expected_parquet_name:
        raise FormatError(
            f"Parquet file name {parquet_path.name!r} does not match source_name {source_name!r} "
            f"(expected {expected_parquet_name!r})"
        )
    if manifest.get("output_name") != parquet_path.name:
        raise FormatError(f"Manifest output_name {manifest.get('output_name')!r} != {parquet_path.name!r}")

    output_sha256 = manifest.get("output_sha256")
    if not isinstance(output_sha256, str):
        raise FormatError(f"Missing output_sha256 in {manifest_path}")

    rows = manifest.get("rows")
    if isinstance(rows, bool) or not isinstance(rows, int) or rows <= 0:
        raise FormatError(f"Invalid manifest row count {rows!r} in {manifest_path}")

    return manifest, src.symbol


def iter_rows(paths: Iterable[Path], *, symbol: str | None = None) -> Iterator[ChunkArrays]:
    """Stream validated reduced Parquet files one row group at a time as 5 numpy arrays."""
    expected_symbol = symbol
    prev_id: int | None = None

    for parquet_path in paths:
        manifest, file_symbol = _load_and_check_manifest(parquet_path, expected_symbol)
        if expected_symbol is None:
            expected_symbol = file_symbol

        try:
            fh = parquet_path.open("rb")
        except OSError as exc:
            raise FormatError(f"Cannot open Parquet file {parquet_path}: {exc}") from exc

        with fh:
            digest = hashlib.sha256()
            while block := fh.read(_CHUNK_BYTES):
                digest.update(block)
            if digest.hexdigest() != manifest["output_sha256"]:
                raise FormatError(f"Parquet sha256 mismatch for {parquet_path.name}")
            fh.seek(0)
            try:
                pf = pq.ParquetFile(fh)
            except (pa.ArrowException, OSError) as exc:
                raise FormatError(f"Cannot read Parquet metadata for {parquet_path.name}: {exc}") from exc

            if pf.schema_arrow != _TRADE_SCHEMA:
                raise FormatError(f"Unexpected schema in {parquet_path.name}")
            if pf.metadata.num_rows != manifest["rows"]:
                raise FormatError(
                    f"Row count {pf.metadata.num_rows} != manifest rows {manifest['rows']} in {parquet_path.name}"
                )

            for rg_idx in range(pf.num_row_groups):
                try:
                    rg = pf.read_row_group(rg_idx)
                except (pa.ArrowException, OSError) as exc:
                    raise FormatError(f"Cannot read row group {rg_idx} in {parquet_path.name}: {exc}") from exc
                if any(col.null_count > 0 for col in rg.columns):
                    raise FormatError(f"Null value in {parquet_path.name} row group {rg_idx}")

                ids = rg.column(0).to_numpy(zero_copy_only=False)
                if len(ids) == 0:
                    continue
                t_ms = rg.column(1).to_numpy(zero_copy_only=False)
                price = rg.column(2).to_numpy(zero_copy_only=False)
                qty = rg.column(3).to_numpy(zero_copy_only=False)
                buyer_maker = rg.column(4).to_numpy(zero_copy_only=False)

                if np.any((t_ms < DESIGN_FIRST_MS) | (t_ms >= DESIGN_END_MS)):
                    raise RefusedPeriod(f"Row time outside design years 2023-2024 in {parquet_path.name}")
                if prev_id is not None and int(ids[0]) <= prev_id:
                    raise StreamError(f"Non-rising id across chunk/file border in {parquet_path.name}")
                if len(ids) > 1 and np.any(ids[1:] <= ids[:-1]):
                    raise StreamError(f"Non-rising id within {parquet_path.name}")
                prev_id = int(ids[-1])
                yield (ids, t_ms, price, qty, buyer_maker)


@dataclass(slots=True)
class _StreamTracker:
    """Maintains stream state (`rt`, `prev_id`) and exact summary statistics over chunks."""

    rows: int = 0
    gap_rows: int = 0
    rows_rt_above_t: int = 0
    first_id: int | None = None
    last_id: int | None = None
    prev_rt: int | None = None
    small_counts: np.ndarray = field(default_factory=lambda: np.zeros(_MAX_SMALL_DT_MS + 1, dtype=np.int64))
    large_counts: dict[int, int] = field(default_factory=dict)
    top_longest: list[tuple[int, int, int]] = field(default_factory=list)

    def _record_dts(self, dt_arr: np.ndarray, end_rt_arr: np.ndarray, start_pos: int) -> None:
        m = len(dt_arr)
        if m == 0:
            return
        small_mask = dt_arr <= _MAX_SMALL_DT_MS
        if np.any(small_mask):
            counts = np.bincount(dt_arr[small_mask], minlength=len(self.small_counts))
            self.small_counts += counts[: len(self.small_counts)]
        if not np.all(small_mask):
            vals, counts = np.unique(dt_arr[~small_mask], return_counts=True)
            for val, cnt in zip(vals, counts, strict=True):
                iv = int(val)
                self.large_counts[iv] = self.large_counts.get(iv, 0) + int(cnt)

        if len(self.top_longest) < 10:
            order = np.lexsort((np.arange(m, dtype=np.int64), -dt_arr))[:10]
            for idx in order:
                i = int(idx)
                self.top_longest.append((int(dt_arr[i]), start_pos + i, int(end_rt_arr[i])))
            self.top_longest.sort(key=lambda x: (-x[0], x[1]))
            del self.top_longest[10:]
        else:
            cutoff = self.top_longest[-1][0]
            cand_idx = np.flatnonzero(dt_arr > cutoff)
            if len(cand_idx) > 0:
                cand_dt = dt_arr[cand_idx]
                order = np.lexsort((cand_idx, -cand_dt))[:10]
                for idx in cand_idx[order]:
                    i = int(idx)
                    self.top_longest.append((int(dt_arr[i]), start_pos + i, int(end_rt_arr[i])))
                self.top_longest.sort(key=lambda x: (-x[0], x[1]))
                del self.top_longest[10:]

    def process_chunk(self, chunk: ChunkArrays) -> _BufArrays:
        ids, t_ms, price, _qty, buyer_maker = chunk
        n = len(ids)

        rt = np.maximum.accumulate(t_ms)
        if self.prev_rt is not None:
            rt = np.maximum(self.prev_rt, rt)

        gap = np.empty(n, dtype=np.bool_)
        if self.last_id is None:
            gap[0] = False
            self.first_id = int(ids[0])
        else:
            gap[0] = int(ids[0]) != self.last_id + 1
        if n > 1:
            gap[1:] = ids[1:] != (ids[:-1] + 1)

        self.gap_rows += int(np.count_nonzero(gap))
        self.rows_rt_above_t += int(np.count_nonzero(rt > t_ms))

        if self.prev_rt is None:
            if n > 1:
                self._record_dts(rt[1:] - rt[:-1], rt[1:], 1)
        else:
            dt_arr = np.empty(n, dtype=np.int64)
            dt_arr[0] = int(rt[0]) - self.prev_rt
            if n > 1:
                dt_arr[1:] = rt[1:] - rt[:-1]
            self._record_dts(dt_arr, rt, self.rows)

        self.rows += n
        self.last_id = int(ids[-1])
        self.prev_rt = int(rt[-1])
        return (rt, price, buyer_maker, gap)

    def summary(self) -> StreamSummary:
        if self.rows == 0 or self.first_id is None or self.last_id is None:
            dist = RtDiffDistribution(count=0, p50=None, p90=None, p99=None, p99_9=None, p99_99=None, longest=())
            return StreamSummary(rows=0, gap_rows=0, missing_ids=0, rows_rt_above_t=0, dt_distribution=dist)

        missing_ids = (self.last_id - self.first_id + 1) - self.rows
        dt_count = self.rows - 1
        if dt_count == 0:
            dist = RtDiffDistribution(count=0, p50=None, p90=None, p99=None, p99_9=None, p99_99=None, longest=())
        else:
            small_total = int(np.sum(self.small_counts))
            cum_small = np.cumsum(self.small_counts)
            sorted_large = sorted(self.large_counts.items()) if self.large_counts else []
            pct_vals: list[int] = []
            for bps in _PERCENTILE_BPS:
                target = (dt_count * bps + 9_999) // 10_000
                if target <= small_total:
                    pct_vals.append(int(np.searchsorted(cum_small, target, side="left")))
                else:
                    cum = small_total
                    for val, cnt in sorted_large:
                        cum += cnt
                        if cum >= target:
                            pct_vals.append(val)
                            break
            longest = tuple(LongestInterval(dt_ms=dt_val, end_rt=end_rt) for dt_val, _pos, end_rt in self.top_longest)
            dist = RtDiffDistribution(
                count=dt_count,
                p50=pct_vals[0],
                p90=pct_vals[1],
                p99=pct_vals[2],
                p99_9=pct_vals[3],
                p99_99=pct_vals[4],
                longest=longest,
            )
        return StreamSummary(
            rows=self.rows,
            gap_rows=self.gap_rows,
            missing_ids=missing_ids,
            rows_rt_above_t=self.rows_rt_above_t,
            dt_distribution=dist,
        )


def posting_times(seed: int, coin_index: int, hour: int) -> np.ndarray:
    """Return 6 sorted seconds of `hour` drawn without replacement from `[0, 3600)`."""
    rng = np.random.default_rng([seed, coin_index, hour])
    return np.sort(rng.choice(3600, size=POSTS_PER_HOUR, replace=False)).astype(np.int64, copy=False)


def _kept_posting_ms(seed: int, coin_index: int, hour: int) -> list[int]:
    hour_start = DESIGN_FIRST_MS + hour * HOUR_MS
    limit = DESIGN_END_MS - MAX_REST_MS - MAX_MARK_MS
    return [
        hour_start + int(sec) * 1000
        for sec in posting_times(seed, coin_index, hour)
        if hour_start + int(sec) * 1000 < limit
    ]


class _HourBuffer:
    """Streams chunks once and maintains a sliding window of rows required for the active hour."""

    def __init__(self, paths: list[Path], symbol: str, tracker: _StreamTracker) -> None:
        self._iter = iter(iter_rows(paths, symbol=symbol))
        self._tracker = tracker
        self._pending: _BufArrays | None = None
        self._eof = False
        self.rt = np.empty(0, dtype=np.int64)
        self.price = np.empty(0, dtype=np.float64)
        self.maker = np.empty(0, dtype=np.bool_)
        self.gap = np.empty(0, dtype=np.bool_)

    def _slice_buf(self, start: int) -> None:
        self.rt = self.rt[start:].copy()
        self.price = self.price[start:].copy()
        self.maker = self.maker[start:].copy()
        self.gap = self.gap[start:].copy()

    def prepare(self, need_start_rt: int, target_rt: int) -> None:
        """Drop rows with `rt < need_start_rt` and pull until first row with `rt > target_rt` or EOF."""
        if len(self.rt) > 0:
            drop = int(np.searchsorted(self.rt, need_start_rt, side="left"))
            if drop == len(self.rt):
                self.rt = np.empty(0, dtype=np.int64)
                self.price = np.empty(0, dtype=np.float64)
                self.maker = np.empty(0, dtype=np.bool_)
                self.gap = np.empty(0, dtype=np.bool_)
            elif drop > 0:
                self._slice_buf(drop)

        if len(self.rt) > 0 and int(self.rt[-1]) > target_rt:
            return

        new_rt: list[np.ndarray] = [self.rt] if len(self.rt) > 0 else []
        new_price: list[np.ndarray] = [self.price] if len(self.rt) > 0 else []
        new_maker: list[np.ndarray] = [self.maker] if len(self.rt) > 0 else []
        new_gap: list[np.ndarray] = [self.gap] if len(self.rt) > 0 else []

        while not self._eof:
            if self._pending is not None:
                chunk = self._pending
                self._pending = None
            else:
                raw = next(self._iter, None)
                if raw is None:
                    self._eof = True
                    break
                chunk = self._tracker.process_chunk(raw)

            c_rt, c_price, c_maker, c_gap = chunk
            start_idx = int(np.searchsorted(c_rt, need_start_rt, side="left"))
            if start_idx >= len(c_rt):
                continue

            past_target = int(c_rt[-1]) > target_rt
            if past_target:
                cut_idx = int(np.searchsorted(c_rt, target_rt, side="right")) + 1
                if cut_idx < len(c_rt):
                    self._pending = (c_rt[cut_idx:], c_price[cut_idx:], c_maker[cut_idx:], c_gap[cut_idx:])
                end_idx = cut_idx
            else:
                end_idx = len(c_rt)

            new_rt.append(c_rt[start_idx:end_idx])
            new_price.append(c_price[start_idx:end_idx])
            new_maker.append(c_maker[start_idx:end_idx])
            new_gap.append(c_gap[start_idx:end_idx])
            if past_target:
                break

        if not new_rt:
            self.rt = np.empty(0, dtype=np.int64)
            self.price = np.empty(0, dtype=np.float64)
            self.maker = np.empty(0, dtype=np.bool_)
            self.gap = np.empty(0, dtype=np.bool_)
        elif len(new_rt) == 1:
            self.rt = new_rt[0]
            self.price = new_price[0]
            self.maker = new_maker[0]
            self.gap = new_gap[0]
        else:
            self.rt = np.concatenate(new_rt)
            self.price = np.concatenate(new_price)
            self.maker = np.concatenate(new_maker)
            self.gap = np.concatenate(new_gap)

    def drain(self) -> None:
        """Consume any remaining chunks in the stream so file validation and stream counts are complete."""
        for raw in self._iter:
            self._tracker.process_chunk(raw)


class _OrderCollector:
    """Columnar accumulator for scored orders, materialized into the output Arrow table."""

    def __init__(self, coin_index: int) -> None:
        self._coin = coin_index
        self._cols: dict[str, list[Any]] = {field.name: [] for field in _ORDERS_SCHEMA}

    def append(
        self,
        *,
        t_post: int,
        side: str,
        window_s: int,
        status: str,
        price: float | None,
        touch_through: bool | None,
        touch_at: bool | None,
        fill_rt: int | None = None,
        marks: tuple[tuple[float, int, bool, float], ...] | None = None,
    ) -> None:
        c = self._cols
        c["coin"].append(self._coin)
        c["t"].append(t_post)
        c["side"].append(side)
        c["window_s"].append(window_s)
        c["status"].append(status)
        c["price"].append(price)
        c["touch_through"].append(touch_through)
        c["touch_at"].append(touch_at)
        c["fill_rt"].append(fill_rt)
        if marks is None:
            for m in MARK_MINUTES:
                c[f"ref_{m}"].append(None)
                c[f"age_{m}"].append(None)
                c[f"gap_{m}"].append(None)
                c[f"loss_{m}"].append(None)
        else:
            for m, (ref_p, age, gap_b, loss) in zip(MARK_MINUTES, marks, strict=True):
                c[f"ref_{m}"].append(ref_p)
                c[f"age_{m}"].append(age)
                c[f"gap_{m}"].append(gap_b)
                c[f"loss_{m}"].append(loss)

    def to_table(self) -> pa.Table:
        arrays = [pa.array(self._cols[field.name], type=field.type) for field in _ORDERS_SCHEMA]
        return pa.Table.from_arrays(arrays, schema=_ORDERS_SCHEMA)


def _score_posting_time(buf: _HourBuffer, t_post: int, out: _OrderCollector) -> None:
    rt = buf.rt
    prices = buf.price
    makers = buf.maker
    gaps = buf.gap
    n = len(rt)

    lb_start = int(np.searchsorted(rt, t_post - LOOKBACK_MS, side="left"))
    lb_end = int(np.searchsorted(rt, t_post, side="left"))

    lb_makers = makers[lb_start:lb_end]
    lb_prices = prices[lb_start:lb_end]
    seller_idx = np.flatnonzero(lb_makers)
    buyer_idx = np.flatnonzero(~lb_makers)
    b = float(lb_prices[seller_idx[-1]]) if len(seller_idx) > 0 else None
    a = float(lb_prices[buyer_idx[-1]]) if len(buyer_idx) > 0 else None

    if b is None:
        invalid_status: str | None = "seller_print"
    elif a is None:
        invalid_status = "buyer_print"
    elif b >= a:
        invalid_status = "crossed"
    elif bool(np.any(gaps[lb_start:lb_end])):
        invalid_status = "gap"
    else:
        invalid_status = None

    w_start = int(np.searchsorted(rt, t_post, side="right"))
    cutoff_at_t = bool(np.any(gaps[lb_end:w_start])) if invalid_status is None else False

    for side, order_price in (("buy", b), ("sell", a)):
        if invalid_status is not None:
            for window_s in REST_WINDOWS_S:
                out.append(
                    t_post=t_post,
                    side=side,
                    window_s=window_s,
                    status=invalid_status,
                    price=order_price,
                    touch_through=None,
                    touch_at=None,
                )
            continue

        assert order_price is not None
        if cutoff_at_t:
            for window_s in REST_WINDOWS_S:
                out.append(
                    t_post=t_post,
                    side=side,
                    window_s=window_s,
                    status="cut_off",
                    price=order_price,
                    touch_through=False,
                    touch_at=False,
                )
            continue

        is_buy = side == "buy"
        for window_s in REST_WINDOWS_S:
            w_end = int(np.searchsorted(rt, t_post + window_s * 1000, side="right"))
            w_gaps = gaps[w_start:w_end]
            w_makers = makers[w_start:w_end]
            w_prices = prices[w_start:w_end]

            side_match = w_makers if is_buy else ~w_makers
            is_fill = side_match & (w_prices < order_price if is_buy else w_prices > order_price)
            events = w_gaps | is_fill

            fill_idx: int | None = None
            if np.any(events):
                rel_k = int(np.argmax(events))
                deciding_idx = w_start + rel_k
                touch_end = deciding_idx + 1
                if w_gaps[rel_k]:
                    status = "cut_off"
                else:
                    status = "filled"
                    fill_idx = deciding_idx
            else:
                touch_end = w_end
                status = "coverage_unknown" if (w_end < n and bool(gaps[w_end])) else "unfilled"

            t_makers = makers[w_start:touch_end]
            t_prices = prices[w_start:touch_end]
            t_match = t_makers if is_buy else ~t_makers
            touch_through = bool(np.any(t_match & (t_prices <= order_price if is_buy else t_prices >= order_price)))
            touch_at = bool(np.any(t_match & (t_prices == order_price)))

            if fill_idx is None:
                out.append(
                    t_post=t_post,
                    side=side,
                    window_s=window_s,
                    status=status,
                    price=order_price,
                    touch_through=touch_through,
                    touch_at=touch_at,
                )
            else:
                fill_rt = int(rt[fill_idx])
                marks: list[tuple[float, int, bool, float]] = []
                for off_ms in MARK_OFFSETS_MS:
                    mark = fill_rt + off_ms
                    ref_idx = int(np.searchsorted(rt, mark, side="right")) - 1
                    ref_price = float(prices[ref_idx])
                    age = mark - int(rt[ref_idx])
                    gap_between = bool(np.any(gaps[fill_idx + 1 : ref_idx + 1]))
                    loss = (
                        (order_price - ref_price) / order_price * 10000
                        if is_buy
                        else (ref_price - order_price) / order_price * 10000
                    )
                    marks.append((ref_price, age, gap_between, loss))
                out.append(
                    t_post=t_post,
                    side=side,
                    window_s=window_s,
                    status="filled",
                    price=order_price,
                    touch_through=touch_through,
                    touch_at=touch_at,
                    fill_rt=fill_rt,
                    marks=tuple(marks),
                )


def score_coin(
    paths: Iterable[Path],
    *,
    symbol: str,
    coin_index: int,
    seed: int,
    first_hour: int = 0,
    last_hour: int = HOURS_IN_DESIGN - 1,
    partial: bool = False,
) -> CoinOrders:
    """Score one coin's orders across `[first_hour, last_hour]` in a single stream pass.

    Only tests pass `partial=True`. A measurement never does, because a missing day would otherwise be
    scored as hours without prints and marks would silently use an older trade.
    """
    path_list = list(paths)
    if not path_list:
        raise StreamError("No input Parquet paths provided")
    if isinstance(coin_index, bool) or not isinstance(coin_index, int) or not (-128 <= coin_index <= 127):
        raise ValueError(f"coin_index must fit in int8: {coin_index!r}")
    if first_hour < 0 or last_hour >= HOURS_IN_DESIGN or first_hour > last_hour:
        raise ValueError(f"Invalid hour range [{first_hour}, {last_hour}]")
    if not partial:
        if first_hour != 0 or last_hour != HOURS_IN_DESIGN - 1:
            raise ValueError(
                f"Full measurement requires first_hour=0 and last_hour={HOURS_IN_DESIGN - 1}, "
                f"got [{first_hour}, {last_hour}]"
            )
        folders = {p.parent for p in path_list}
        if len(folders) != 1:
            raise CoverageError(f"All paths must lie in one folder, got {len(folders)} folders")
        folder = next(iter(folders))
        if path_list != coin_files(folder, symbol):
            raise CoverageError(
                f"Input paths do not match full 24-month coin_files({folder}, {symbol!r}) coverage in order"
            )

    tracker = _StreamTracker()
    buf = _HourBuffer(path_list, symbol, tracker)
    collector = _OrderCollector(coin_index)

    for hour in range(first_hour, last_hour + 1):
        times = _kept_posting_ms(seed, coin_index, hour)
        if not times:
            continue
        hour_start = DESIGN_FIRST_MS + hour * HOUR_MS
        hour_end = hour_start + HOUR_MS
        buf.prepare(hour_start - LOOKBACK_MS, hour_end + MAX_REST_MS + MAX_MARK_MS)
        for t_post in times:
            _score_posting_time(buf, t_post, collector)

    buf.drain()
    return CoinOrders(orders=collector.to_table(), stream=tracker.summary())
