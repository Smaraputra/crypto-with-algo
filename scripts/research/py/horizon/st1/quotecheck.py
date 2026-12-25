"""Maker fill measurement, Part B (comparison and display): best-quote orders, distances, midpoint check, and show.

WHAT IT DOES
- `check`: validates the coin list record, `scored.json`, all ten Part A order tables, all reduced trade manifests,
  and all ten coins' Part B quote summaries and tables (`books-*.parquet`, `mids-*.parquet`), streams each coin's
  reduced trades once (hashing every Parquet file via `iter_rows`), simulates buy-at-bid and sell-at-ask orders
  with both `through` and exact-integer `queue` fill rules across 10/60/300s rest windows, computes tables 1 to 4
  using NumPy arrays, and writes `check.json` exclusively with mode 400. Prints only its name and sha256.
- `show`: verifies `check.json` and the Part A record produced by `figures` by sha256, checks `scored_sha256`
  agreement and `result.valid`, always prints `seat_note`, and prints either all four tables (when valid) or
  only masked table 3 (counts of orders and fills, fill rates, no touches, no marks) with no tables 1, 2, or 4
  and no loss or `check.json` size (when not valid).

GUARDS
- Refuses if any `refused-quotes-<SYMBOL>.json` exists for any coin.
- Refuses before writing `check.json` on any changed byte in any input file, wrong date list, three `format` days,
  missing posting time in `books-*.parquet`, or missing filled order in `mids-*.parquet`.
- `show` has no option, default, or environment variable to override validity.
- Error lines follow the brief: command, step, rule and file name for a refusal; command, step and type otherwise.
  Never prints exception text, tracebacks, prices, losses, or fill counts on stderr.
"""

import json
import platform
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from horizon.st1 import aggtrades, coinlist, fillfigures, fillorders, fillrun, quotes
from horizon.st1.aggtrades import FormatError, RefusedPeriod, _decimal_to_e8
from horizon.st1.fillfigures import (
    _COV_UNK_CODE,
    _CUT_OFF_CODE,
    _FILLED_CODE,
    _MONTH_STARTS_MS,
    _UNFILLED_CODE,
    _compute_mark_block,
    _mask_cell_for_result,
    _safe_fsum_mean,
)
from horizon.st1.fillorders import (
    MARK_MINUTES,
    MARK_OFFSETS_MS,
    MAX_MARK_MS,
    MAX_REST_MS,
    REST_WINDOWS_S,
    StreamError,
    _load_and_check_manifest,
    _StreamTracker,
    coin_files,
    iter_rows,
)
from horizon.st1.fillrun import (
    _COMMIT_RE,
    _N_COINS,
    _SHA256_RE,
    _SOURCE_KEYS,
    EXPECTED_NUMPY_VERSION,
    RefusalError,
    _cause,
    _is_int,
    _json_bytes,
    _module_sha256s,
    _Parser,
    _present,
    _say,
    _sha256_bytes,
    _silence_stdout,
    _validate_symbol,
    _write_exclusive_json,
    load_coins,
)
from horizon.st1.quotes import (
    _BOOKS_SCHEMA,
    _MIDS_SCHEMA,
    MAX_FORMAT_DAYS,
    NO_BOOK_REASONS,
    QUOTES_DATES,
    QUOTES_FIRST_MS,
    QUOTES_NUM_DAYS,
    QUOTES_POST_LIMIT_MS,
    _parse_and_check_orders_bytes,
    _valid_clock_raised,
    _valid_exponent_rows,
    extract_needed_times,
)

PRIMARY_WINDOW_S = 60
SECONDARY_WINDOWS_S = (10, 300)
CHECK_PERIOD_NAMES = ("2023H1", "2023H2", "2024H1")
PART_A_STATUSES = ("valid", "seller_print", "buyer_print", "crossed", "gap")
_PART_A_TO_CODE = {name: i for i, name in enumerate(PART_A_STATUSES)}
OUTCOMES = ("through", "queue")
_INVALID_PART_A = frozenset({"seller_print", "buyer_print", "crossed", "gap"})

SEAT_NOTE = (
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
SEAT_NOTE_SOURCE = "Seat's addition, not part of the signed spec."


class _QuoteTradeBuffer:
    """Sliding buffer over one coin's trade stream carrying `rt`, `price`, `qty`, `buyer_maker`, and `gap`."""

    def __init__(self, paths: list[Path], symbol: str) -> None:
        self._iter = iter(iter_rows(paths, symbol=symbol))
        self._tracker = _StreamTracker()
        self._pending: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None
        self._eof = False
        self.rt = np.empty(0, dtype=np.int64)
        self.price = np.empty(0, dtype=np.float64)
        self.qty = np.empty(0, dtype=np.float64)
        self.maker = np.empty(0, dtype=np.bool_)
        self.gap = np.empty(0, dtype=np.bool_)

    def _slice_from(self, start: int) -> None:
        self.rt = self.rt[start:].copy()
        self.price = self.price[start:].copy()
        self.qty = self.qty[start:].copy()
        self.maker = self.maker[start:].copy()
        self.gap = self.gap[start:].copy()

    def _clear(self) -> None:
        self.rt = np.empty(0, dtype=np.int64)
        self.price = np.empty(0, dtype=np.float64)
        self.qty = np.empty(0, dtype=np.float64)
        self.maker = np.empty(0, dtype=np.bool_)
        self.gap = np.empty(0, dtype=np.bool_)

    def prepare(self, need_start_rt: int, target_rt: int) -> None:
        """Drop rows with `rt < need_start_rt` and pull until first row with `rt > target_rt` or EOF."""
        if len(self.rt) > 0:
            drop = int(np.searchsorted(self.rt, need_start_rt, side="left"))
            if drop == len(self.rt):
                self._clear()
            elif drop > 0:
                self._slice_from(drop)

        if len(self.rt) > 0 and int(self.rt[-1]) > target_rt:
            return

        new_rt: list[np.ndarray] = [self.rt] if len(self.rt) > 0 else []
        new_price: list[np.ndarray] = [self.price] if len(self.rt) > 0 else []
        new_qty: list[np.ndarray] = [self.qty] if len(self.rt) > 0 else []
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
                c_rt, c_price, c_maker, c_gap = self._tracker.process_chunk(raw)
                chunk = (c_rt, c_price, raw[3], c_maker, c_gap)

            c_rt, c_price, c_qty, c_maker, c_gap = chunk
            start_idx = int(np.searchsorted(c_rt, need_start_rt, side="left"))
            if start_idx >= len(c_rt):
                continue

            past_target = int(c_rt[-1]) > target_rt
            if past_target:
                cut_idx = int(np.searchsorted(c_rt, target_rt, side="right")) + 1
                if cut_idx < len(c_rt):
                    self._pending = (
                        c_rt[cut_idx:],
                        c_price[cut_idx:],
                        c_qty[cut_idx:],
                        c_maker[cut_idx:],
                        c_gap[cut_idx:],
                    )
                end_idx = cut_idx
            else:
                end_idx = len(c_rt)

            new_rt.append(c_rt[start_idx:end_idx])
            new_price.append(c_price[start_idx:end_idx])
            new_qty.append(c_qty[start_idx:end_idx])
            new_maker.append(c_maker[start_idx:end_idx])
            new_gap.append(c_gap[start_idx:end_idx])
            if past_target:
                break

        if not new_rt:
            self._clear()
        elif len(new_rt) == 1:
            self.rt, self.price, self.qty, self.maker, self.gap = (
                new_rt[0],
                new_price[0],
                new_qty[0],
                new_maker[0],
                new_gap[0],
            )
        else:
            self.rt = np.concatenate(new_rt)
            self.price = np.concatenate(new_price)
            self.qty = np.concatenate(new_qty)
            self.maker = np.concatenate(new_maker)
            self.gap = np.concatenate(new_gap)

    def drain(self) -> None:
        """Consume any remaining chunks so every trade Parquet file is hashed and validated."""
        for raw in self._iter:
            self._tracker.process_chunk(raw)


def _qty_e8(value: float) -> int:
    return _decimal_to_e8(Decimal(repr(float(value))))


def _period_code(t_arr: np.ndarray) -> np.ndarray:
    """Return 0 for 2023H1, 1 for 2023H2, 2 for 2024H1."""
    month_arr = np.searchsorted(_MONTH_STARTS_MS, t_arr, side="right") - 1
    return (month_arr // 6).astype(np.int8, copy=False)


def _eval_marks_for_fill(
    rt: np.ndarray,
    prices: np.ndarray,
    gaps: np.ndarray,
    fill_idx: int,
    order_price: float,
    is_buy: bool,
) -> tuple[list[float], list[int], list[bool]]:
    fill_rt = int(rt[fill_idx])
    losses: list[float] = []
    ages: list[int] = []
    gap_flags: list[bool] = []
    for off_ms in MARK_OFFSETS_MS:
        mark = fill_rt + off_ms
        ref_idx = int(np.searchsorted(rt, mark, side="right")) - 1
        ref_price = float(prices[ref_idx])
        ages.append(mark - int(rt[ref_idx]))
        gap_flags.append(bool(np.any(gaps[fill_idx + 1 : ref_idx + 1])))
        loss = (
            (order_price - ref_price) / order_price * 10000.0
            if is_buy
            else ((ref_price - order_price) / order_price * 10000.0)
        )
        losses.append(loss)
    return (losses, ages, gap_flags)


def _eval_touches(
    makers: np.ndarray,
    prices: np.ndarray,
    w_start: int,
    touch_end: int,
    order_price: float,
    is_buy: bool,
) -> tuple[bool, bool]:
    t_makers = makers[w_start:touch_end]
    t_prices = prices[w_start:touch_end]
    t_match = t_makers if is_buy else ~t_makers
    touch_through = bool(np.any(t_match & (t_prices <= order_price if is_buy else t_prices >= order_price)))
    touch_at = bool(np.any(t_match & (t_prices == order_price)))
    return (touch_through, touch_at)


def _score_best_quote_coin(
    trade_paths: list[Path],
    symbol: str,
    post_t: np.ndarray,
    part_a_codes: np.ndarray,
    usable: np.ndarray,
    bids: np.ndarray,
    bid_qtys: np.ndarray,
    asks: np.ndarray,
    ask_qtys: np.ndarray,
) -> dict[str, np.ndarray]:
    """Score one coin's best-quote buy and sell orders across all windows and both outcomes in numpy arrays."""
    out_win: list[int] = []
    out_outcome: list[int] = []  # 0 = through, 1 = queue
    out_pa: list[int] = []
    out_is_buy: list[bool] = []
    out_period: list[int] = []
    out_status: list[int] = []
    out_tt: list[bool] = []
    out_ta: list[bool] = []
    mark_losses: dict[int, list[float]] = {m: [] for m in MARK_MINUTES}
    mark_ages: dict[int, list[int]] = {m: [] for m in MARK_MINUTES}
    mark_gaps: dict[int, list[bool]] = {m: [] for m in MARK_MINUTES}

    def _append_row(
        *,
        window_s: int,
        outcome_code: int,
        pa_code: int,
        is_buy: bool,
        p_code: int,
        status_code: int,
        tt: bool,
        ta: bool,
        m_res: tuple[list[float], list[int], list[bool]] | None = None,
    ) -> None:
        out_win.append(window_s)
        out_outcome.append(outcome_code)
        out_pa.append(pa_code)
        out_is_buy.append(is_buy)
        out_period.append(p_code)
        out_status.append(status_code)
        out_tt.append(tt)
        out_ta.append(ta)
        if m_res is None:
            for m in MARK_MINUTES:
                mark_losses[m].append(np.nan)
                mark_ages[m].append(0)
                mark_gaps[m].append(False)
        else:
            ml, ma, mg = m_res
            for m, lv, av, gv in zip(MARK_MINUTES, ml, ma, mg, strict=True):
                mark_losses[m].append(lv)
                mark_ages[m].append(av)
                mark_gaps[m].append(gv)

    buf = _QuoteTradeBuffer(trade_paths, symbol)
    usable_idx = np.flatnonzero(usable)
    period_codes = _period_code(post_t) if len(post_t) > 0 else np.empty(0, dtype=np.int8)

    for idx_i in usable_idx.tolist():
        t_post = int(post_t[idx_i])
        pa_code = int(part_a_codes[idx_i])
        p_code = int(period_codes[idx_i])
        buf.prepare(t_post, t_post + MAX_REST_MS + MAX_MARK_MS)

        rt = buf.rt
        prices = buf.price
        qtys = buf.qty
        makers = buf.maker
        gaps = buf.gap
        n = len(rt)

        at_t_start = int(np.searchsorted(rt, t_post, side="left"))
        w_start = int(np.searchsorted(rt, t_post, side="right"))
        cutoff_at_t = bool(np.any(gaps[at_t_start:w_start]))

        for is_buy, order_price, order_qty in (
            (True, float(bids[idx_i]), float(bid_qtys[idx_i])),
            (False, float(asks[idx_i]), float(ask_qtys[idx_i])),
        ):
            if cutoff_at_t:
                for w_s in REST_WINDOWS_S:
                    _append_row(
                        window_s=w_s,
                        outcome_code=0,
                        pa_code=pa_code,
                        is_buy=is_buy,
                        p_code=p_code,
                        status_code=_CUT_OFF_CODE,
                        tt=False,
                        ta=False,
                    )
                    _append_row(
                        window_s=w_s,
                        outcome_code=1,
                        pa_code=pa_code,
                        is_buy=is_buy,
                        p_code=p_code,
                        status_code=_CUT_OFF_CODE,
                        tt=False,
                        ta=False,
                    )
                continue

            target_e8 = _qty_e8(order_qty)
            for w_s in REST_WINDOWS_S:
                w_end = int(np.searchsorted(rt, t_post + w_s * 1000, side="right"))
                w_gaps = gaps[w_start:w_end]
                w_makers = makers[w_start:w_end]
                w_prices = prices[w_start:w_end]

                side_match = w_makers if is_buy else ~w_makers
                is_through = side_match & (w_prices < order_price if is_buy else w_prices > order_price)
                events = w_gaps | is_through
                has_event = bool(np.any(events))
                stop_rel = int(np.argmax(events)) if has_event else len(events)

                # Outcome 0: through
                if has_event:
                    dec_idx = w_start + stop_rel
                    th_touch_end = dec_idx + 1
                    if bool(w_gaps[stop_rel]):
                        th_status = _CUT_OFF_CODE
                        th_fill_idx: int | None = None
                    else:
                        th_status = _FILLED_CODE
                        th_fill_idx = dec_idx
                else:
                    th_touch_end = w_end
                    th_fill_idx = None
                    th_status = _COV_UNK_CODE if (w_end < n and bool(gaps[w_end])) else _UNFILLED_CODE
                th_tt, th_ta = _eval_touches(makers, prices, w_start, th_touch_end, order_price, is_buy)
                th_marks = (
                    _eval_marks_for_fill(rt, prices, gaps, th_fill_idx, order_price, is_buy)
                    if th_fill_idx is not None
                    else None
                )
                _append_row(
                    window_s=w_s,
                    outcome_code=0,
                    pa_code=pa_code,
                    is_buy=is_buy,
                    p_code=p_code,
                    status_code=th_status,
                    tt=th_tt,
                    ta=th_ta,
                    m_res=th_marks,
                )

                # Outcome 1: queue (exact whole-number units of 1e-8)
                at_rel_idxs = np.flatnonzero(side_match[:stop_rel] & (w_prices[:stop_rel] == order_price))
                cum_e8 = 0
                q_fill_idx: int | None = None
                for rel_j in at_rel_idxs.tolist():
                    abs_j = w_start + rel_j
                    cum_e8 += _qty_e8(float(qtys[abs_j]))
                    if cum_e8 >= target_e8:
                        q_fill_idx = abs_j
                        break

                if q_fill_idx is not None:
                    q_status = _FILLED_CODE
                    q_touch_end = q_fill_idx + 1
                elif has_event:
                    dec_idx = w_start + stop_rel
                    q_touch_end = dec_idx + 1
                    if bool(w_gaps[stop_rel]):
                        q_status = _CUT_OFF_CODE
                    else:
                        q_status = _FILLED_CODE
                        q_fill_idx = dec_idx
                else:
                    q_touch_end = w_end
                    q_status = _COV_UNK_CODE if (w_end < n and bool(gaps[w_end])) else _UNFILLED_CODE
                q_tt, q_ta = _eval_touches(makers, prices, w_start, q_touch_end, order_price, is_buy)
                q_marks = (
                    _eval_marks_for_fill(rt, prices, gaps, q_fill_idx, order_price, is_buy)
                    if q_fill_idx is not None
                    else None
                )
                _append_row(
                    window_s=w_s,
                    outcome_code=1,
                    pa_code=pa_code,
                    is_buy=is_buy,
                    p_code=p_code,
                    status_code=q_status,
                    tt=q_tt,
                    ta=q_ta,
                    m_res=q_marks,
                )

    buf.drain()

    result: dict[str, np.ndarray] = {
        "window_s": np.asarray(out_win, dtype=np.int16),
        "outcome": np.asarray(out_outcome, dtype=np.int8),
        "part_a": np.asarray(out_pa, dtype=np.int8),
        "is_buy": np.asarray(out_is_buy, dtype=np.bool_),
        "period": np.asarray(out_period, dtype=np.int8),
        "status": np.asarray(out_status, dtype=np.int8),
        "touch_through": np.asarray(out_tt, dtype=np.bool_),
        "touch_at": np.asarray(out_ta, dtype=np.bool_),
    }
    for m in MARK_MINUTES:
        result[f"loss_{m}"] = np.asarray(mark_losses[m], dtype=np.float64)
        result[f"age_{m}"] = np.asarray(mark_ages[m], dtype=np.int64)
        result[f"gap_{m}"] = np.asarray(mark_gaps[m], dtype=np.bool_)
    return result


def _validate_quotes_summary_and_tables(
    books_dir: Path,
    symbol: str,
    scored_sha256: str,
    orders_table: pa.Table,
) -> tuple[str, pa.Table, pa.Table]:
    """Validate `quotes-<SYMBOL>.json`, `books-<SYMBOL>.parquet`, and `mids-<SYMBOL>.parquet`."""
    summary_path = books_dir / f"quotes-{symbol}.json"
    books_path = books_dir / f"books-{symbol}.parquet"
    mids_path = books_dir / f"mids-{symbol}.parquet"

    if summary_path.is_symlink() or not summary_path.is_file():
        raise RefusalError("missing_quotes_summary", summary_path.name, "quotes summary missing")
    summary_raw = summary_path.read_bytes()
    summary_sha = _sha256_bytes(summary_raw)
    try:
        summary = json.loads(summary_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError("bad_quotes_summary", summary_path.name, "invalid quotes summary json") from exc
    if not isinstance(summary, dict):
        raise RefusalError("bad_quotes_summary", summary_path.name, "quotes summary must be object")

    if summary.get("symbol") != symbol:
        raise RefusalError("symbol_mismatch", summary_path.name, "quotes summary symbol mismatch")

    if summary.get("scored_sha256") != scored_sha256:
        raise RefusalError("scored_sha256_mismatch", summary_path.name, "quotes summary scored_sha256 mismatch")

    expected_quotes_py_sha = _module_sha256s((("quotes.py", quotes),))["quotes.py"]
    if summary.get("quotes_py_sha256") != expected_quotes_py_sha:
        raise RefusalError("quotes_py_sha256_mismatch", summary_path.name, "quotes summary quotes_py_sha256 mismatch")

    dates_list = summary.get("dates")
    if not isinstance(dates_list, list) or len(dates_list) != QUOTES_NUM_DAYS:
        raise RefusalError("bad_quotes_dates", summary_path.name, "quotes summary must have 320 dates")

    format_days = 0
    for idx, entry in enumerate(dates_list):
        if not isinstance(entry, dict) or entry.get("date") != QUOTES_DATES[idx]:
            raise RefusalError("bad_quotes_dates", summary_path.name, "dates must be exact 320 dates in order")
        reason = entry.get("reason")
        if reason is not None and reason not in NO_BOOK_REASONS:
            raise RefusalError("bad_quotes_dates", summary_path.name, "invalid date reason")
        if reason == "format":
            format_days += 1
        z_sha = entry.get("zip_sha256")
        if z_sha is not None and (not isinstance(z_sha, str) or _SHA256_RE.fullmatch(z_sha) is None):
            raise RefusalError("bad_quotes_dates", summary_path.name, "invalid zip_sha256 in dates")
        rows = entry.get("rows")
        if rows is not None and (not _is_int(rows) or rows < 0):
            raise RefusalError("bad_quotes_dates", summary_path.name, "invalid rows in dates")
        if not _valid_clock_raised(entry, has_book=(reason is None), rows=rows):
            raise RefusalError("bad_quotes_dates", summary_path.name, "invalid clock_raised fields in dates")
        if not _valid_exponent_rows(entry, has_book=(reason is None), rows=rows):
            raise RefusalError("bad_quotes_dates", summary_path.name, "invalid exponent_rows field in dates")
    if format_days >= MAX_FORMAT_DAYS:
        raise RefusalError("format_limit", summary_path.name, "quotes summary has three or more format days")

    books_sha = summary.get("books_sha256")
    mids_sha = summary.get("mids_sha256")
    if not isinstance(books_sha, str) or _SHA256_RE.fullmatch(books_sha) is None:
        raise RefusalError("bad_quotes_summary", summary_path.name, "invalid books_sha256")
    if not isinstance(mids_sha, str) or _SHA256_RE.fullmatch(mids_sha) is None:
        raise RefusalError("bad_quotes_summary", summary_path.name, "invalid mids_sha256")

    if books_path.is_symlink() or not books_path.is_file():
        raise RefusalError("missing_books_table", books_path.name, "books table missing")
    b_bytes = books_path.read_bytes()
    if _sha256_bytes(b_bytes) != books_sha:
        raise RefusalError("books_sha256_mismatch", books_path.name, "books table sha256 mismatch")
    try:
        books_table = pq.read_table(pa.BufferReader(b_bytes))
    except (pa.ArrowException, OSError) as exc:
        raise RefusalError("bad_books_parquet", books_path.name, "cannot parse books parquet") from exc
    if books_table.schema != _BOOKS_SCHEMA:
        raise RefusalError("bad_books_schema", books_path.name, "books table schema mismatch")

    if mids_path.is_symlink() or not mids_path.is_file():
        raise RefusalError("missing_mids_table", mids_path.name, "mids table missing")
    m_bytes = mids_path.read_bytes()
    if _sha256_bytes(m_bytes) != mids_sha:
        raise RefusalError("mids_sha256_mismatch", mids_path.name, "mids table sha256 mismatch")
    try:
        mids_table = pq.read_table(pa.BufferReader(m_bytes))
    except (pa.ArrowException, OSError) as exc:
        raise RefusalError("bad_mids_parquet", mids_path.name, "cannot parse mids parquet") from exc
    if mids_table.schema != _MIDS_SCHEMA:
        raise RefusalError("bad_mids_schema", mids_path.name, "mids table schema mismatch")

    post_t, fill_t, fill_side, fill_window_s, _needed_x = extract_needed_times(orders_table)
    if books_table.column("t").null_count > 0 or not np.array_equal(
        books_table.column("t").to_numpy(zero_copy_only=False), post_t
    ):
        raise RefusalError("books_rows_mismatch", books_path.name, "books rows do not match posting times")

    if (
        mids_table.column("t").null_count > 0
        or mids_table.column("side").null_count > 0
        or mids_table.column("window_s").null_count > 0
        or not np.array_equal(mids_table.column("t").to_numpy(zero_copy_only=False), fill_t)
        or not np.array_equal(mids_table.column("side").to_numpy(zero_copy_only=False), fill_side)
        or not np.array_equal(mids_table.column("window_s").to_numpy(zero_copy_only=False), fill_window_s)
    ):
        raise RefusalError("mids_rows_mismatch", mids_path.name, "mids rows do not match filled orders")

    return (summary_sha, books_table, mids_table)


def _build_table_1(symbols: tuple[str, ...], t1_data: list[dict[str, np.ndarray]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    period_labels = (*CHECK_PERIOD_NAMES, "all")
    for coin_pos in range(len(symbols) + 1):
        is_all = coin_pos == len(symbols)
        coin_label = "all" if is_all else symbols[coin_pos]
        idxs = range(len(symbols)) if is_all else (coin_pos,)
        for side_label in ("buy", "sell", "both"):
            for period_label in period_labels:
                counts: dict[tuple[bool, str, str], int] = {}
                total = 0
                for ci in idxs:
                    d = t1_data[ci]
                    m = np.ones(len(d["period"]), dtype=np.bool_)
                    if side_label == "buy":
                        m &= d["is_buy"]
                    elif side_label == "sell":
                        m &= ~d["is_buy"]
                    if period_label != "all":
                        m &= d["period"] == CHECK_PERIOD_NAMES.index(period_label)
                    if not np.any(m):
                        continue
                    op = d["own_print"][m]
                    pa_c = d["part_a"][m]
                    bk = d["book_status"][m]
                    keys = np.stack((op.astype(np.int64), pa_c.astype(np.int64), bk.astype(np.int64)), axis=1)
                    uniq, cnts = np.unique(keys, axis=0, return_counts=True)
                    for (op_v, pa_v, bk_v), cnt in zip(uniq.tolist(), cnts.tolist(), strict=True):
                        k = (bool(op_v), PART_A_STATUSES[pa_v], _BOOK_STATUS_NAMES[bk_v])
                        counts[k] = counts.get(k, 0) + int(cnt)
                        total += int(cnt)
                combos = [
                    {
                        "own_print": k[0],
                        "part_a_status": k[1],
                        "book_status": k[2],
                        "count": counts[k],
                    }
                    for k in sorted(counts)
                ]
                rows.append(
                    {
                        "coin": coin_label,
                        "side": side_label,
                        "period": period_label,
                        "total": total,
                        "combinations": combos,
                    }
                )
    return rows


_BOOK_STATUS_NAMES = (
    "usable",
    "day_missing",
    "day_checksum",
    "day_foreign_time",
    "day_format",
    "no_row",
    "old",
    "crossed",
    "size",
)
_BOOK_STATUS_TO_CODE = {name: i for i, name in enumerate(_BOOK_STATUS_NAMES)}


def _build_table_2(symbols: tuple[str, ...], t2_data: list[dict[str, np.ndarray]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    period_labels = (*CHECK_PERIOD_NAMES, "all")
    for coin_pos in range(len(symbols) + 1):
        is_all = coin_pos == len(symbols)
        coin_label = "all" if is_all else symbols[coin_pos]
        idxs = range(len(symbols)) if is_all else (coin_pos,)
        for side_label in ("buy", "sell", "both"):
            for period_label in period_labels:
                c_rested = 0
                c_improved = 0
                c_crossed = 0
                dist_parts: list[np.ndarray] = []
                for ci in idxs:
                    d = t2_data[ci]
                    m = np.ones(len(d["period"]), dtype=np.bool_)
                    if side_label == "buy":
                        m &= d["is_buy"]
                    elif side_label == "sell":
                        m &= ~d["is_buy"]
                    if period_label != "all":
                        m &= d["period"] == CHECK_PERIOD_NAMES.index(period_label)
                    if not np.any(m):
                        continue
                    pos = d["standing"][m]
                    rm = pos == 0
                    c_rested += int(np.count_nonzero(rm))
                    c_improved += int(np.count_nonzero(pos == 1))
                    c_crossed += int(np.count_nonzero(pos == 2))
                    if np.any(rm):
                        dist_parts.append(d["dist_bps"][m][rm])
                if dist_parts:
                    all_dists = dist_parts[0] if len(dist_parts) == 1 else np.concatenate(dist_parts)
                    dist_block: dict[str, Any] = {
                        "count": c_rested,
                        "mean": _safe_fsum_mean(all_dists),
                        "median": float(np.percentile(all_dists, 50)),
                        "p90": float(np.percentile(all_dists, 90)),
                        "p99": float(np.percentile(all_dists, 99)),
                    }
                else:
                    dist_block = {"count": 0, "mean": None, "median": None, "p90": None, "p99": None}
                rows.append(
                    {
                        "coin": coin_label,
                        "side": side_label,
                        "period": period_label,
                        "total": c_rested + c_improved + c_crossed,
                        "rested": c_rested,
                        "improved": c_improved,
                        "crossed": c_crossed,
                        "rested_distance_bps": dist_block,
                    }
                )
    return rows


def _build_table_3(symbols: tuple[str, ...], t3_data: list[dict[str, np.ndarray]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    period_labels = (*CHECK_PERIOD_NAMES, "all")
    pa_labels = (*PART_A_STATUSES, "all")
    for w_s in REST_WINDOWS_S:
        primary = w_s == PRIMARY_WINDOW_S
        for o_code, o_label in enumerate(OUTCOMES):
            for pa_label in pa_labels:
                for coin_pos in range(len(symbols) + 1):
                    is_all = coin_pos == len(symbols)
                    coin_label = "all" if is_all else symbols[coin_pos]
                    idxs = range(len(symbols)) if is_all else (coin_pos,)
                    for side_label in ("buy", "sell", "both"):
                        for period_label in period_labels:
                            c_co = c_cu = c_fi = c_uf = 0
                            tt_fu = ta_fu = tt_co = ta_co = tt_cu = ta_cu = 0
                            f_indices: list[tuple[int, np.ndarray]] = []
                            for ci in idxs:
                                d = t3_data[ci]
                                m = (d["window_s"] == w_s) & (d["outcome"] == o_code)
                                if pa_label != "all":
                                    m &= d["part_a"] == _PART_A_TO_CODE[pa_label]
                                if side_label == "buy":
                                    m &= d["is_buy"]
                                elif side_label == "sell":
                                    m &= ~d["is_buy"]
                                if period_label != "all":
                                    m &= d["period"] == CHECK_PERIOD_NAMES.index(period_label)
                                st = d["status"][m]
                                if len(st) == 0:
                                    f_indices.append((ci, np.empty(0, dtype=np.int64)))
                                    continue
                                co_m = st == _CUT_OFF_CODE
                                cu_m = st == _COV_UNK_CODE
                                fi_m = st == _FILLED_CODE
                                uf_m = st == _UNFILLED_CODE
                                fu_m = fi_m | uf_m
                                c_co += int(np.count_nonzero(co_m))
                                c_cu += int(np.count_nonzero(cu_m))
                                c_fi += int(np.count_nonzero(fi_m))
                                c_uf += int(np.count_nonzero(uf_m))
                                tt = d["touch_through"][m]
                                ta = d["touch_at"][m]
                                tt_fu += int(np.count_nonzero(tt[fu_m]))
                                ta_fu += int(np.count_nonzero(ta[fu_m]))
                                tt_co += int(np.count_nonzero(tt[co_m]))
                                ta_co += int(np.count_nonzero(ta[co_m]))
                                tt_cu += int(np.count_nonzero(tt[cu_m]))
                                ta_cu += int(np.count_nonzero(ta[cu_m]))
                                f_indices.append((ci, np.flatnonzero(m)[fi_m]))

                            total = c_co + c_cu + c_fi + c_uf
                            fu_cnt = c_fi + c_uf
                            marks_out: dict[str, dict[str, Any]] = {}
                            for mk in MARK_MINUTES:
                                losses_list = [t3_data[ci][f"loss_{mk}"][fi] for ci, fi in f_indices]
                                ages_list = [t3_data[ci][f"age_{mk}"][fi] for ci, fi in f_indices]
                                gaps_list = [t3_data[ci][f"gap_{mk}"][fi] for ci, fi in f_indices]
                                marks_out[str(mk)] = _compute_mark_block(
                                    losses_list=losses_list,
                                    ages_list=ages_list,
                                    gaps_list=gaps_list,
                                    include_coin_means=is_all,
                                )

                            rows.append(
                                {
                                    "window_s": w_s,
                                    "primary": primary,
                                    "outcome": o_label,
                                    "part_a_status": pa_label,
                                    "coin": coin_label,
                                    "side": side_label,
                                    "period": period_label,
                                    "total": total,
                                    "cut_off": c_co,
                                    "coverage_unknown": c_cu,
                                    "filled": c_fi,
                                    "unfilled": c_uf,
                                    "fill_rate": (c_fi / fu_cnt) if fu_cnt > 0 else None,
                                    "fill_of_valid": (c_fi / total) if total > 0 else None,
                                    "touch_through": tt_fu,
                                    "touch_at": ta_fu,
                                    "touch_through_rate": (tt_fu / fu_cnt) if fu_cnt > 0 else None,
                                    "touch_at_rate": (ta_fu / fu_cnt) if fu_cnt > 0 else None,
                                    "cut_off_touch_through": tt_co,
                                    "cut_off_touch_at": ta_co,
                                    "coverage_unknown_touch_through": tt_cu,
                                    "coverage_unknown_touch_at": ta_cu,
                                    "marks": marks_out,
                                }
                            )
    return rows


def _build_table_4(symbols: tuple[str, ...], t4_data: list[dict[str, np.ndarray]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    period_labels = (*CHECK_PERIOD_NAMES, "all")
    for w_s in REST_WINDOWS_S:
        primary = w_s == PRIMARY_WINDOW_S
        for mk in MARK_MINUTES:
            u_key = f"usable_{mk}"
            lm_key = f"loss_mid_{mk}"
            lt_key = f"loss_trade_{mk}"
            for coin_pos in range(len(symbols) + 1):
                is_all = coin_pos == len(symbols)
                coin_label = "all" if is_all else symbols[coin_pos]
                idxs = range(len(symbols)) if is_all else (coin_pos,)
                for side_label in ("buy", "sell", "both"):
                    for period_label in period_labels:
                        mid_parts: list[np.ndarray] = []
                        tr_parts: list[np.ndarray] = []
                        c_with = 0
                        c_without = 0
                        for ci in idxs:
                            d = t4_data[ci]
                            m = d["window_s"] == w_s
                            if side_label == "buy":
                                m &= d["is_buy"]
                            elif side_label == "sell":
                                m &= ~d["is_buy"]
                            if period_label != "all":
                                m &= d["period"] == CHECK_PERIOD_NAMES.index(period_label)
                            if not np.any(m):
                                mid_parts.append(np.empty(0, dtype=np.float64))
                                tr_parts.append(np.empty(0, dtype=np.float64))
                                continue
                            has_mid = d[u_key][m]
                            n_w = int(np.count_nonzero(has_mid))
                            c_with += n_w
                            c_without += int(len(has_mid)) - n_w
                            mid_parts.append(d[lm_key][m][has_mid])
                            tr_parts.append(d[lt_key][m][has_mid])

                        if c_with > 0:
                            all_mid = mid_parts[0] if len(mid_parts) == 1 else np.concatenate(mid_parts)
                            all_tr = tr_parts[0] if len(tr_parts) == 1 else np.concatenate(tr_parts)
                            p_mid = _safe_fsum_mean(all_mid)
                            p_tr = _safe_fsum_mean(all_tr)
                            p_diff = (p_mid - p_tr) if (p_mid is not None and p_tr is not None) else None
                        else:
                            p_mid = None
                            p_tr = None
                            p_diff = None

                        row: dict[str, Any] = {
                            "window_s": w_s,
                            "primary": primary,
                            "mark_m": mk,
                            "coin": coin_label,
                            "side": side_label,
                            "period": period_label,
                            "count_with_mid": c_with,
                            "count_without_mid": c_without,
                            "pooled_mean_mid": p_mid,
                            "pooled_mean_trade": p_tr,
                            "pooled_diff": p_diff,
                        }
                        if is_all:
                            cm_mid: list[float] = []
                            cm_tr: list[float] = []
                            ok_mid = True
                            ok_tr = True
                            for mp, tp in zip(mid_parts, tr_parts, strict=True):
                                if ok_mid:
                                    v = _safe_fsum_mean(mp)
                                    if v is None:
                                        ok_mid = False
                                    else:
                                        cm_mid.append(v)
                                if ok_tr:
                                    v = _safe_fsum_mean(tp)
                                    if v is None:
                                        ok_tr = False
                                    else:
                                        cm_tr.append(v)
                            mom_mid = _safe_fsum_mean(cm_mid) if ok_mid else None
                            mom_tr = _safe_fsum_mean(cm_tr) if ok_tr else None
                            mom_diff = (mom_mid - mom_tr) if (mom_mid is not None and mom_tr is not None) else None
                            row["mean_of_coin_means_mid"] = mom_mid
                            row["mean_of_coin_means_trade"] = mom_tr
                            row["mean_of_coin_means_diff"] = mom_diff
                        rows.append(row)
    return rows


def _prepare_coin_table_arrays(
    orders_table: pa.Table,
    books_table: pa.Table,
    mids_table: pa.Table,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], dict[str, np.ndarray], np.ndarray, np.ndarray]:
    """Build per-coin numpy arrays for tables 1, 2, 4 plus `(post_t, part_a_codes)`."""
    post_t, fill_t, fill_side, _fill_w, _needed_x = extract_needed_times(orders_table)
    n_post = len(post_t)

    b_usable = books_table.column("usable").to_numpy(zero_copy_only=False)
    b_reason = books_table.column("reason").to_numpy(zero_copy_only=False)
    b_bid = books_table.column("bid").fill_null(np.nan).to_numpy(zero_copy_only=False)
    b_ask = books_table.column("ask").fill_null(np.nan).to_numpy(zero_copy_only=False)

    bk_codes = np.empty(n_post, dtype=np.int8)
    for i in range(n_post):
        if bool(b_usable[i]):
            bk_codes[i] = 0
        else:
            r_val = b_reason[i]
            code = _BOOK_STATUS_TO_CODE.get(r_val)
            if code is None or code == 0:
                raise RefusalError("bad_books_reason", "books", "invalid book reason")
            bk_codes[i] = code

    if orders_table.num_rows > 0:
        t_all = orders_table.column("t").to_numpy(zero_copy_only=False)
        t_blocks = t_all.reshape(-1, 6)[:, 0]
        in_range = (t_blocks >= QUOTES_FIRST_MS) & (t_blocks < QUOTES_POST_LIMIT_MS)
        st_blocks = orders_table.column("status").to_numpy(zero_copy_only=False).reshape(-1, 6)[in_range]
        pr_null_blocks = orders_table.column("price").is_null().to_numpy(zero_copy_only=False).reshape(-1, 6)[in_range]
        pr_blocks = (
            orders_table.column("price").fill_null(np.nan).to_numpy(zero_copy_only=False).reshape(-1, 6)[in_range]
        )
        pa_codes = np.empty(n_post, dtype=np.int8)
        for i in range(n_post):
            s0 = st_blocks[i, 0]
            pa_codes[i] = _PART_A_TO_CODE[s0] if s0 in _INVALID_PART_A else 0
        buy_own = ~pr_null_blocks[:, 0]
        sell_own = ~pr_null_blocks[:, 3]
        buy_price = pr_blocks[:, 0]
        sell_price = pr_blocks[:, 3]
    else:
        pa_codes = np.empty(0, dtype=np.int8)
        buy_own = np.empty(0, dtype=np.bool_)
        sell_own = np.empty(0, dtype=np.bool_)
        buy_price = np.empty(0, dtype=np.float64)
        sell_price = np.empty(0, dtype=np.float64)

    p_codes = _period_code(post_t) if n_post > 0 else np.empty(0, dtype=np.int8)
    t1 = {
        "is_buy": np.concatenate((np.ones(n_post, dtype=np.bool_), np.zeros(n_post, dtype=np.bool_))),
        "period": np.concatenate((p_codes, p_codes)),
        "own_print": np.concatenate((buy_own, sell_own)),
        "part_a": np.concatenate((pa_codes, pa_codes)),
        "book_status": np.concatenate((bk_codes, bk_codes)),
    }

    # Table 2: orders with own print and usable book
    t2_buy_mask = buy_own & b_usable
    t2_sell_mask = sell_own & b_usable
    buy_standing = np.empty(int(np.count_nonzero(t2_buy_mask)), dtype=np.int8)
    buy_dist = np.zeros(len(buy_standing), dtype=np.float64)
    if len(buy_standing) > 0:
        bp = buy_price[t2_buy_mask]
        bd = b_bid[t2_buy_mask]
        ak = b_ask[t2_buy_mask]
        rested = bp <= bd
        crossed = bp >= ak
        buy_standing[:] = np.where(rested, 0, np.where(crossed, 2, 1))
        buy_dist[rested] = (bd[rested] - bp[rested]) / bp[rested] * 10000.0

    sell_standing = np.empty(int(np.count_nonzero(t2_sell_mask)), dtype=np.int8)
    sell_dist = np.zeros(len(sell_standing), dtype=np.float64)
    if len(sell_standing) > 0:
        ap = sell_price[t2_sell_mask]
        bd = b_bid[t2_sell_mask]
        ak = b_ask[t2_sell_mask]
        rested = ap >= ak
        crossed = ap <= bd
        sell_standing[:] = np.where(rested, 0, np.where(crossed, 2, 1))
        sell_dist[rested] = (ap[rested] - ak[rested]) / ap[rested] * 10000.0

    t2 = {
        "is_buy": np.concatenate(
            (np.ones(len(buy_standing), dtype=np.bool_), np.zeros(len(sell_standing), dtype=np.bool_))
        ),
        "period": np.concatenate((p_codes[t2_buy_mask], p_codes[t2_sell_mask])),
        "standing": np.concatenate((buy_standing, sell_standing)),
        "dist_bps": np.concatenate((buy_dist, sell_dist)),
    }

    # Table 4: filled orders of Part A joined with mids table
    if len(fill_t) > 0:
        t_all = orders_table.column("t").to_numpy(zero_copy_only=False)
        row_in_range = (t_all >= QUOTES_FIRST_MS) & (t_all < QUOTES_POST_LIMIT_MS)
        status_all = orders_table.column("status").to_numpy(zero_copy_only=False)
        fill_idx = np.flatnonzero(row_in_range & (status_all == "filled"))
        f_price = orders_table.column("price").to_numpy(zero_copy_only=False)[fill_idx]
        f_win = orders_table.column("window_s").to_numpy(zero_copy_only=False)[fill_idx]
        f_is_buy = fill_side == "buy"
        f_period = _period_code(fill_t)

        t4: dict[str, np.ndarray] = {
            "window_s": f_win.astype(np.int16, copy=False),
            "is_buy": f_is_buy,
            "period": f_period,
        }
        for mk in MARK_MINUTES:
            u_m = mids_table.column(f"usable_{mk}").to_numpy(zero_copy_only=False)
            mid_m = mids_table.column(f"mid_{mk}").fill_null(np.nan).to_numpy(zero_copy_only=False)
            tr_m = orders_table.column(f"loss_{mk}").fill_null(np.nan).to_numpy(zero_copy_only=False)[fill_idx]
            loss_mid = np.full(len(fill_t), np.nan, dtype=np.float64)
            if np.any(u_m):
                loss_mid[u_m] = np.where(
                    f_is_buy[u_m],
                    (f_price[u_m] - mid_m[u_m]) / f_price[u_m] * 10000.0,
                    (mid_m[u_m] - f_price[u_m]) / f_price[u_m] * 10000.0,
                )
            t4[f"usable_{mk}"] = u_m
            t4[f"loss_mid_{mk}"] = loss_mid
            t4[f"loss_trade_{mk}"] = tr_m
    else:
        t4 = {
            "window_s": np.empty(0, dtype=np.int16),
            "is_buy": np.empty(0, dtype=np.bool_),
            "period": np.empty(0, dtype=np.int8),
        }
        for mk in MARK_MINUTES:
            t4[f"usable_{mk}"] = np.empty(0, dtype=np.bool_)
            t4[f"loss_mid_{mk}"] = np.empty(0, dtype=np.float64)
            t4[f"loss_trade_{mk}"] = np.empty(0, dtype=np.float64)

    return (t1, t2, t4, post_t, pa_codes)


def run_check(
    *,
    record_path: Path,
    data_dir: Path,
    scored_dir: Path,
    scored_sha256: str,
    books_dir: Path,
    report_dir: Path,
    code_commit: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    step_out: list[str] | None = None,
) -> tuple[str, str]:
    """Validate all inputs, compute tables 1 to 4, write mode-400 `check.json`, return `(name, sha256)`."""

    def _set_step(name: str) -> None:
        if step_out is not None:
            if step_out:
                step_out[0] = name
            else:
                step_out.append(name)

    _set_step("pre-check")
    if _SHA256_RE.fullmatch(scored_sha256) is None:
        raise RefusalError("bad_scored_sha256", "scored.json", "scored_sha256 must be 64 hex chars")
    if _COMMIT_RE.fullmatch(code_commit) is None:
        raise RefusalError("bad_code_commit", "commit", "code_commit must be 40 hex chars")
    if np.__version__ != EXPECTED_NUMPY_VERSION:
        raise RefusalError("bad_numpy_version", "numpy", "unexpected numpy version")
    for p, label in ((data_dir, "data"), (scored_dir, "scored"), (books_dir, "books"), (report_dir, "report")):
        if not p.is_dir():
            raise RefusalError(f"missing_{label}_dir", p.name, f"{label} directory missing")
    check_path = report_dir / "check.json"
    if _present(check_path):
        raise RefusalError("output_exists", check_path.name, "check.json already exists")

    symbols = load_coins(record_path)
    record_sha256 = _sha256_bytes(record_path.read_bytes())

    for sym in symbols:
        ref_path = books_dir / f"refused-quotes-{sym}.json"
        if _present(ref_path):
            raise RefusalError("refusal_file_exists", ref_path.name, "quotes refusal file exists")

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
        raise RefusalError("bad_scored_json", "scored.json", "scored.json must be object")

    scored_symbols = scored_data.get("symbols")
    if not isinstance(scored_symbols, list) or tuple(scored_symbols) != symbols:
        raise RefusalError("symbols_mismatch", "scored.json", "scored.json symbols differ from record")

    files_meta = scored_data.get("files")
    if not isinstance(files_meta, list) or len(files_meta) != 2 * _N_COINS:
        raise RefusalError("bad_scored_files", "scored.json", "scored.json files must have 20 entries")
    by_name: dict[str, dict[str, Any]] = {}
    for entry in files_meta:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise RefusalError("bad_scored_files", "scored.json", "invalid file entry")
        by_name[entry["name"]] = entry

    scored_sources = scored_data.get("sources")
    if not isinstance(scored_sources, list):
        raise RefusalError("bad_scored_sources", "scored.json", "scored.json sources must be list")

    orders_tables: dict[str, pa.Table] = {}
    books_tables: dict[str, pa.Table] = {}
    mids_tables: dict[str, pa.Table] = {}
    trade_paths_by_coin: dict[str, list[Path]] = {}
    quotes_manifest_shas: dict[str, str] = {}
    actual_sources: list[dict[str, Any]] = []

    for sym in symbols:
        _set_step(f"verify {sym}")
        _validate_symbol(sym)
        orders_name = f"orders-{sym}.parquet"
        if orders_name not in by_name:
            raise RefusalError("missing_file_entry", orders_name, "orders entry missing in scored.json")
        o_meta = by_name[orders_name]
        o_path = scored_dir / orders_name
        if o_path.is_symlink() or not o_path.is_file():
            raise RefusalError("missing_orders_file", orders_name, "orders file missing")
        o_bytes = o_path.read_bytes()
        if (
            not isinstance(o_bytes, bytes)
            or len(o_bytes) != o_meta.get("bytes")
            or _sha256_bytes(o_bytes) != o_meta.get("sha256")
        ):
            raise RefusalError("orders_sha256_mismatch", orders_name, "orders file hash or size mismatch")
        orders_tables[sym] = _parse_and_check_orders_bytes(o_bytes, orders_name, sym)

        try:
            c_paths = coin_files(data_dir / sym, sym)
        except (FormatError, RefusedPeriod, StreamError, OSError) as exc:
            raise RefusalError("bad_trade_files", sym, type(exc).__name__) from exc
        except Exception as exc:
            raise RefusalError("bad_trade_files", sym, type(exc).__name__) from exc
        trade_paths_by_coin[sym] = c_paths
        for pq_path in c_paths:
            try:
                manifest, _m_sym = _load_and_check_manifest(pq_path, sym)
            except (FormatError, RefusedPeriod, StreamError) as exc:
                raise RefusalError("bad_manifest", pq_path.with_suffix(".json").name, type(exc).__name__) from exc
            for req_key in _SOURCE_KEYS:
                if req_key not in manifest:
                    raise RefusalError("bad_manifest", pq_path.with_suffix(".json").name, f"missing {req_key}")
            actual_sources.append({key: manifest[key] for key in _SOURCE_KEYS})

        q_sha, b_table, m_table = _validate_quotes_summary_and_tables(books_dir, sym, scored_sha256, orders_tables[sym])
        quotes_manifest_shas[sym] = q_sha
        books_tables[sym] = b_table
        mids_tables[sym] = m_table

    if actual_sources != scored_sources:
        raise RefusalError("sources_mismatch", "scored.json", "trade manifests differ from scored.json sources")

    t1_data: list[dict[str, np.ndarray]] = []
    t2_data: list[dict[str, np.ndarray]] = []
    t3_data: list[dict[str, np.ndarray]] = []
    t4_data: list[dict[str, np.ndarray]] = []

    for sym in symbols:
        _set_step(f"check {sym}")
        t1, t2, t4, post_t, pa_codes = _prepare_coin_table_arrays(
            orders_tables[sym], books_tables[sym], mids_tables[sym]
        )
        t1_data.append(t1)
        t2_data.append(t2)
        t4_data.append(t4)

        b_table = books_tables[sym]
        try:
            t3 = _score_best_quote_coin(
                trade_paths_by_coin[sym],
                sym,
                post_t,
                pa_codes,
                b_table.column("usable").to_numpy(zero_copy_only=False),
                b_table.column("bid").fill_null(np.nan).to_numpy(zero_copy_only=False),
                b_table.column("bid_qty").fill_null(np.nan).to_numpy(zero_copy_only=False),
                b_table.column("ask").fill_null(np.nan).to_numpy(zero_copy_only=False),
                b_table.column("ask_qty").fill_null(np.nan).to_numpy(zero_copy_only=False),
            )
        except (FormatError, RefusedPeriod, StreamError) as exc:
            raise RefusalError("bad_trade_stream", sym, type(exc).__name__) from exc
        t3_data.append(t3)

    _set_step("tables")
    table_1 = _build_table_1(symbols, t1_data)
    table_2 = _build_table_2(symbols, t2_data)
    table_3 = _build_table_3(symbols, t3_data)
    table_4 = _build_table_4(symbols, t4_data)

    _set_step("write")
    code_hashes = _module_sha256s(
        (
            ("aggtrades.py", aggtrades),
            ("coinlist.py", coinlist),
            ("fillorders.py", fillorders),
            ("fillfigures.py", fillfigures),
            ("fillrun.py", fillrun),
            ("quotes.py", quotes),
            ("quotecheck.py", sys.modules[__name__]),
        )
    )
    payload = {
        "code": {"commit": code_commit, "modules": code_hashes},
        "scored_sha256": scored_sha256,
        "record_sha256": record_sha256,
        "symbols": list(symbols),
        "quotes_manifests": quotes_manifest_shas,
        "primary_window_s": PRIMARY_WINDOW_S,
        "secondary_windows_s": list(SECONDARY_WINDOWS_S),
        "tables": {
            "table_1": table_1,
            "table_2": table_2,
            "table_3": table_3,
            "table_4": table_4,
        },
        "time": clock().astimezone(UTC).isoformat(),
        "versions": {
            "numpy": np.__version__,
            "pyarrow": pa.__version__,
            "python": platform.python_version(),
        },
    }
    _n_bytes, check_sha = _write_exclusive_json(check_path, payload, readonly=True)
    return (check_path.name, check_sha)


def run_show(
    *,
    report_dir: Path,
    check_sha256: str,
    record_path: Path,
    record_sha256: str,
) -> str:
    """Validate `check.json` and Part A's printed record, then return the formatted JSON output string."""
    if _SHA256_RE.fullmatch(check_sha256) is None:
        raise RefusalError("bad_check_sha256", "check.json", "check_sha256 must be 64 hex chars")
    if _SHA256_RE.fullmatch(record_sha256) is None:
        raise RefusalError("bad_record_sha256", record_path.name, "record_sha256 must be 64 hex chars")

    check_path = report_dir / "check.json"
    if check_path.is_symlink() or not check_path.is_file():
        raise RefusalError("missing_check", check_path.name, "check.json missing")
    check_raw = check_path.read_bytes()
    if _sha256_bytes(check_raw) != check_sha256:
        raise RefusalError("check_sha256_mismatch", check_path.name, "check.json sha256 mismatch")
    try:
        check_data = json.loads(check_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError("bad_check_json", check_path.name, "check.json invalid JSON") from exc
    if not isinstance(check_data, dict):
        raise RefusalError("bad_check_json", check_path.name, "check.json must be object")

    if record_path.is_symlink() or not record_path.is_file():
        raise RefusalError("missing_record", record_path.name, "Part A record missing")
    rec_raw = record_path.read_bytes()
    if _sha256_bytes(rec_raw) != record_sha256:
        raise RefusalError("record_sha256_mismatch", record_path.name, "Part A record sha256 mismatch")
    try:
        rec_data = json.loads(rec_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError("bad_record_json", record_path.name, "Part A record invalid JSON") from exc
    if not isinstance(rec_data, dict):
        raise RefusalError("bad_record_json", record_path.name, "Part A record must be object")

    check_scored = check_data.get("scored_sha256")
    rec_scored = rec_data.get("scored_sha256")
    if not isinstance(check_scored, str) or _SHA256_RE.fullmatch(check_scored) is None or rec_scored != check_scored:
        raise RefusalError("scored_sha256_mismatch", record_path.name, "record scored_sha256 disagrees with check.json")

    result_obj = rec_data.get("result")
    if not isinstance(result_obj, dict) or "valid" not in result_obj:
        raise RefusalError("missing_valid", record_path.name, "record result.valid missing")
    valid = result_obj["valid"]
    if not isinstance(valid, bool):
        raise RefusalError("bad_valid", record_path.name, "record result.valid must be JSON boolean")

    tables = check_data.get("tables")
    if not isinstance(tables, dict):
        raise RefusalError("bad_check_json", check_path.name, "check.json missing tables")

    out: dict[str, Any] = {
        "check_file": {"name": "check.json", "sha256": check_sha256},
        "scored_sha256": check_scored,
        "record_sha256": record_sha256,
        "valid": valid,
        "seat_note": SEAT_NOTE,
        "seat_note_source": SEAT_NOTE_SOURCE,
        "primary_window_s": PRIMARY_WINDOW_S,
        "secondary_windows_s": list(SECONDARY_WINDOWS_S),
    }
    if valid:
        out["table_1"] = tables["table_1"]
        out["table_2"] = tables["table_2"]
        out["table_3"] = tables["table_3"]
        out["table_4"] = tables["table_4"]
    else:
        withheld_note = rec_data.get("withheld_note")
        if not isinstance(withheld_note, str) or not withheld_note.strip():
            raise RefusalError("missing_withheld_note", record_path.name, "invalid record lacks withheld_note")
        out["losses_withheld"] = True
        out["withheld_note"] = withheld_note
        out["withheld_message"] = (
            "Only the counts of orders and fills of table 3 are shown. "
            "Tables 1, 2 and 4, the touches and the losses stay closed until the owner asks."
        )
        out["table_3"] = [_mask_cell_for_result(c) for c in tables["table_3"]]

    return _json_bytes(out).decode("ascii")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `check` and `show`."""
    parser = _Parser(prog="quotecheck")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_cmd = subparsers.add_parser("check")
    check_cmd.add_argument("--record", required=True, type=Path, dest="record_path")
    check_cmd.add_argument("--data", required=True, type=Path, dest="data_dir")
    check_cmd.add_argument("--scored-dir", required=True, type=Path, dest="scored_dir")
    check_cmd.add_argument("--scored-sha256", required=True, dest="scored_sha256")
    check_cmd.add_argument("--books", required=True, type=Path, dest="books_dir")
    check_cmd.add_argument("--report", required=True, type=Path, dest="report_dir")
    check_cmd.add_argument("--code-commit", required=True, dest="code_commit")

    show_cmd = subparsers.add_parser("show")
    show_cmd.add_argument("--report", required=True, type=Path, dest="report_dir")
    show_cmd.add_argument("--check-sha256", required=True, dest="check_sha256")
    show_cmd.add_argument("--record", required=True, type=Path, dest="record_path")
    show_cmd.add_argument("--record-sha256", required=True, dest="record_sha256")

    args = parser.parse_args(argv)

    if args.command == "check":
        step = ["pre-check"]
        try:
            name, sha = run_check(
                record_path=args.record_path,
                data_dir=args.data_dir,
                scored_dir=args.scored_dir,
                scored_sha256=args.scored_sha256,
                books_dir=args.books_dir,
                report_dir=args.report_dir,
                code_commit=args.code_commit,
                step_out=step,
            )
        except (Exception, KeyboardInterrupt) as exc:
            _say(sys.stderr, f"STOPPED check {step[0]} {_cause(exc)}")
            return 2

        try:
            sys.stdout.write(f"{name} {sha}\n")
            sys.stdout.flush()
        except (OSError, ValueError) as exc:
            _silence_stdout()
            _say(sys.stderr, f"STOPPED check print {type(exc).__name__}")
            return 1
        return 0

    if args.command == "show":
        try:
            text = run_show(
                report_dir=args.report_dir,
                check_sha256=args.check_sha256,
                record_path=args.record_path,
                record_sha256=args.record_sha256,
            )
        except (Exception, KeyboardInterrupt) as exc:
            _say(sys.stderr, f"STOPPED show run {_cause(exc)}")
            return 2

        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError) as exc:
            _silence_stdout()
            _say(sys.stderr, f"STOPPED show print {type(exc).__name__}")
            return 1
        return 0

    return 64


if __name__ == "__main__":
    raise SystemExit(main())
