"""Maker fill measurement, part 2: funnel figures, registered comparison, month bootstrap, and withholding.

WHAT IT DOES
Turns the ten coins' scored order tables from part 1 into the 495-cell funnel and mark summary, checks the measurement
validity rule, evaluates the registered 60-second / 60-minute mean-of-coin-means figure against 2.0 basis points (using
binary64 outside a 1e-6 band and exact Fraction arithmetic inside or on failed checks), and computes the 10,000-draw
month bootstrap 95% confidence interval. When the measurement fails its validity rule, losses, intervals, and the
comparison with 2.0 bp are withheld from `result` and placed in `withheld`.

This is the owner's addition of 2026-12-24 ("Hide until I decide (Recommended)") to the signed spec (sha256
dfbde1900f9309727130fd7666360aad82258b50521cc2fa403bbeb4e9f3ecf6), archive table 1.25. The signed file is not edited.

WHAT GOES IN
A sequence of ten `(symbol, CoinOrders)` pairs with symbols strictly rising A to Z, each table matching part 1's
schema with complete blocks of six rows per posting time (`buy` then `sell`, windows 10, 60, 300), valid statuses,
consistent prices, exact null placement, finite positive prices/references, valid fill/age bounds, and bit-exact losses.

WHAT IT REFUSES
Raises `InputError` on any violation of coin count, symbol order, schema, block layout, posting time bounds/order,
status consistency, null placement, non-finite/non-positive price or reference, fill/age bounds, or loss bit-identity.
No error message includes a price, a reference, or a loss. Writes no file, reads no file, and logs nothing.
"""

import math
import platform
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

import numpy as np
import pyarrow as pa

from horizon.st1.aggtrades import DESIGN_END_MS, DESIGN_FIRST_MS
from horizon.st1.fillorders import (
    HOUR_MS,
    HOURS_IN_DESIGN,
    MARK_MINUTES,
    REST_WINDOWS_S,
    CoinOrders,
    StreamSummary,
    posting_times,
)

BOOT_SEED = 20270402

_PRICE_MINIMUM = 1e-8
_LOSS_ABS_LIMIT = 10_000.0
_BAND_DISTANCE = Fraction(1, 1_000_000)
_N_COINS = 10
_N_MONTHS = 24
_N_BOOT_DRAWS = 10_000
_STALE_AGE_MS = 60_000
_BINARY64_NOTE = "There is no binary64 figure because a check failed."
_WITHHELD_REASON = (
    "The measurement is not valid. Its losses, their interval and the comparison with 2.0 bp "
    "are withheld until the owner asks for them. "
    "The touches and the counts of the trade stream are withheld as well."
)
_INVALID_FIRST_LINE = "Not valid: the measurement does not meet its own size rule. The losses are withheld."

_INVALID_STATUSES = ("seller_print", "buyer_print", "crossed", "gap")
_VALID_STATUSES = ("cut_off", "coverage_unknown", "filled", "unfilled")
_ALL_STATUSES = _INVALID_STATUSES + _VALID_STATUSES
_STATUS_TO_CODE = {s: idx for idx, s in enumerate(_ALL_STATUSES)}
_FILLED_CODE = _STATUS_TO_CODE["filled"]
_UNFILLED_CODE = _STATUS_TO_CODE["unfilled"]
_CUT_OFF_CODE = _STATUS_TO_CODE["cut_off"]
_COV_UNK_CODE = _STATUS_TO_CODE["coverage_unknown"]

_EXPECTED_BLOCK_SIDES = np.array(["buy", "buy", "buy", "sell", "sell", "sell"], dtype=object)
_EXPECTED_BLOCK_WINDOWS = np.array([10, 60, 300, 10, 60, 300], dtype=np.int16)

_PERIOD_NAMES = ("2023H1", "2023H2", "2024H1", "2024H2")
_MONTH_NAMES = tuple(f"{y:04d}-{m:02d}" for y in (2023, 2024) for m in range(1, 13))
_MONTH_STARTS_MS = np.array(
    [int(datetime(y, m, 1, tzinfo=UTC).timestamp() * 1000) for y in (2023, 2024) for m in range(1, 13)]
    + [DESIGN_END_MS],
    dtype=np.int64,
)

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

_REGISTERED_KEYS = (
    "line_met",
    "decided_by",
    "binary64",
    "binary64_note",
    "exact",
    "failed_checks",
    "figure_null_reason",
    "interval",
    "interval_null_reason",
    "holds_line",
    "coin_means",
)


class InputError(ValueError):
    """Invalid input structure, schema, ordering, bounds, or formula mismatch."""


@dataclass(frozen=True, slots=True)
class Decision:
    """Registered decision comparing the 60s/60m mean of coin means against 2.0 bp."""

    line_met: bool
    decided_by: str
    binary64: float | None
    binary64_note: str | None
    exact: dict[str, str] | None
    failed_checks: list[str]


@dataclass(frozen=True, slots=True)
class Measurement:
    """Complete measurement output, withholding losses from `result` when not valid."""

    result: dict[str, Any]
    withheld: dict[str, Any] | None = field(repr=False)


def _is_int(value: Any) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, bool)


def _is_real_number(value: Any) -> bool:
    return isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(value, bool)


def _safe_fsum_mean(values: Sequence[float] | np.ndarray) -> float | None:
    n = len(values)
    if n == 0:
        return None
    try:
        total = math.fsum(float(x) for x in values)
        mean = total / n
    except (OverflowError, ValueError):
        return None
    return mean if math.isfinite(mean) else None


def _safe_fsum(values: Sequence[float] | np.ndarray) -> float | None:
    try:
        total = math.fsum(float(x) for x in values)
    except (OverflowError, ValueError):
        return None
    return total if math.isfinite(total) else None


def _fraction_tree_sum(items: list[Fraction]) -> Fraction:
    if not items:
        return Fraction(0)
    cur = items
    while len(cur) > 1:
        nxt: list[Fraction] = []
        for i in range(0, len(cur) - 1, 2):
            nxt.append(cur[i] + cur[i + 1])
        if len(cur) % 2 == 1:
            nxt.append(cur[-1])
        cur = nxt
    return cur[0]


def _format_fraction_decimal(val: Fraction, digits: int) -> str:
    """Format a Fraction rounded half-to-even to `digits` decimal places without float or Decimal division."""
    sign = "-" if val < 0 else ""
    aval = abs(val)
    scale = 10**digits
    num = aval.numerator
    den = aval.denominator
    quot, rem = divmod(num * scale, den)
    twice_rem = 2 * rem
    if twice_rem > den or (twice_rem == den and (quot & 1) == 1):
        quot += 1
    if quot == 0:
        sign = ""
    int_part, frac_part = divmod(quot, scale)
    return f"{sign}{int_part}.{frac_part:0{digits}d}"


def check_posting_times(
    table: pa.Table,
    *,
    seed: int,
    coin_index: int,
    first_hour: int = 0,
    last_hour: int = HOURS_IN_DESIGN - 1,
) -> None:
    """Verify that `table`'s posting times equal part 1's `posting_times` for `seed`, `coin_index`, and hours."""
    if not _is_int(coin_index) or not (-128 <= int(coin_index) <= 127):
        raise InputError(f"coin {coin_index!r}, row 0: invalid coin_index")
    c_idx = int(coin_index)
    if not _is_int(seed):
        raise InputError(f"coin {c_idx}, row 0: seed must be an integer")
    if (
        not _is_int(first_hour)
        or not _is_int(last_hour)
        or int(first_hour) < 0
        or int(last_hour) >= HOURS_IN_DESIGN
        or int(first_hour) > int(last_hour)
    ):
        raise InputError(f"coin {c_idx}, row 0: invalid hour range")
    if not isinstance(table, pa.Table) or table.schema != _ORDERS_SCHEMA:
        raise InputError(f"coin {c_idx}, row 0: table does not match part 1 schema")

    n_rows = table.num_rows
    if n_rows % 6 != 0:
        raise InputError(f"coin {c_idx}, row {n_rows - (n_rows % 6)}: row count is not a multiple of 6")

    t_col = table.column("t")
    if t_col.null_count > 0:
        null_idx = int(np.flatnonzero(t_col.is_null().to_numpy(zero_copy_only=False))[0])
        raise InputError(f"coin {c_idx}, row {null_idx}: null posting time")

    t_arr = t_col.to_numpy(zero_copy_only=False)
    if n_rows > 0:
        t_blocks = t_arr.reshape(-1, 6)
        mismatch = np.any(t_blocks[:, 1:] != t_blocks[:, :1], axis=1)
        if np.any(mismatch):
            bad_block = int(np.flatnonzero(mismatch)[0])
            raise InputError(f"coin {c_idx}, row {bad_block * 6}: posting time differs within block of 6")
        actual_times = t_blocks[:, 0].tolist()
    else:
        actual_times = []

    limit = DESIGN_END_MS - 300_000 - 3_600_000
    expected_times: list[int] = []
    for hour in range(int(first_hour), int(last_hour) + 1):
        hour_start = DESIGN_FIRST_MS + hour * HOUR_MS
        for sec in posting_times(int(seed), c_idx, hour):
            t_ms = hour_start + int(sec) * 1000
            if t_ms < limit:
                expected_times.append(t_ms)

    if actual_times != expected_times:
        min_len = min(len(actual_times), len(expected_times))
        diff_block = min_len
        for idx in range(min_len):
            if actual_times[idx] != expected_times[idx]:
                diff_block = idx
                break
        raise InputError(f"coin {c_idx}, row {diff_block * 6}: posting times do not match part 1 posting_times rule")


def _decide_with_figure(
    prices_by_coin: Sequence[Sequence[float]],
    refs_by_coin: Sequence[Sequence[float]],
    is_buy_by_coin: Sequence[Sequence[bool]],
) -> tuple[Decision, Fraction]:
    """Return the Decision together with the exact or binary64 deciding figure as a Fraction."""
    for name, seq in (
        ("prices_by_coin", prices_by_coin),
        ("refs_by_coin", refs_by_coin),
        ("is_buy_by_coin", is_buy_by_coin),
    ):
        if isinstance(seq, (str, bytes, bytearray)) or not isinstance(seq, Sequence) or len(seq) != _N_COINS:
            raise InputError(f"coin 0, row 0: {name} must be a sequence of length {_N_COINS}")

    clean_prices: list[list[float]] = []
    clean_refs: list[list[float]] = []
    clean_buys: list[list[bool]] = []

    for c_idx in range(_N_COINS):
        ps = prices_by_coin[c_idx]
        rs = refs_by_coin[c_idx]
        bs = is_buy_by_coin[c_idx]
        if (
            isinstance(ps, (str, bytes, bytearray))
            or isinstance(rs, (str, bytes, bytearray))
            or isinstance(bs, (str, bytes, bytearray))
            or not isinstance(ps, Sequence)
            or not isinstance(rs, Sequence)
            or not isinstance(bs, Sequence)
        ):
            raise InputError(f"coin {c_idx}, row 0: coin entries must be sequences")
        n_orders = len(ps)
        if n_orders == 0:
            raise InputError(f"coin {c_idx}, row 0: coin has no filled orders")
        if len(rs) != n_orders or len(bs) != n_orders:
            raise InputError(f"coin {c_idx}, row 0: mismatched sequence lengths")

        c_p: list[float] = []
        c_r: list[float] = []
        c_b: list[bool] = []
        for r_idx in range(n_orders):
            p_raw = ps[r_idx]
            r_raw = rs[r_idx]
            b_raw = bs[r_idx]
            if not _is_real_number(p_raw):
                raise InputError(f"coin {c_idx}, row {r_idx}: price is not a real number")
            if not _is_real_number(r_raw):
                raise InputError(f"coin {c_idx}, row {r_idx}: reference is not a real number")
            p = float(p_raw)
            r = float(r_raw)
            if not math.isfinite(p) or p <= 0.0:
                raise InputError(f"coin {c_idx}, row {r_idx}: price must be finite and above 0")
            if not math.isfinite(r) or r <= 0.0:
                raise InputError(f"coin {c_idx}, row {r_idx}: reference must be finite and above 0")
            if not isinstance(b_raw, (bool, np.bool_)):
                raise InputError(f"coin {c_idx}, row {r_idx}: is_buy must be a bool")
            c_p.append(p)
            c_r.append(r)
            c_b.append(bool(b_raw))
        clean_prices.append(c_p)
        clean_refs.append(c_r)
        clean_buys.append(c_b)

    price_min_failed = False
    loss_size_failed = False
    float_err_failed = False
    losses_by_coin: list[list[float]] = []

    for c_idx in range(_N_COINS):
        c_losses: list[float] = []
        for p, r, is_buy in zip(clean_prices[c_idx], clean_refs[c_idx], clean_buys[c_idx], strict=True):
            if p < _PRICE_MINIMUM or r < _PRICE_MINIMUM:
                price_min_failed = True
            try:
                loss = (p - r) / p * 10000 if is_buy else (r - p) / p * 10000
            except (ArithmeticError, ValueError):
                float_err_failed = True
                loss = math.nan
            else:
                if not math.isfinite(loss) or abs(loss) >= _LOSS_ABS_LIMIT:
                    loss_size_failed = True
            c_losses.append(loss)
        losses_by_coin.append(c_losses)

    binary64_val: float | None = None
    if not price_min_failed and not loss_size_failed and not float_err_failed:
        try:
            coin_means = [math.fsum(c_losses) / len(c_losses) for c_losses in losses_by_coin]
            cand = math.fsum(coin_means) / _N_COINS
            if not math.isfinite(cand):
                float_err_failed = True
            else:
                binary64_val = cand
        except (ArithmeticError, ValueError):
            float_err_failed = True

    failed_checks: list[str] = []
    if price_min_failed:
        failed_checks.append("price_minimum")
    if loss_size_failed:
        failed_checks.append("loss_size")
    if float_err_failed:
        failed_checks.append("float_error")

    binary64_note = _BINARY64_NOTE if failed_checks else None
    if binary64_val is not None and abs(Fraction(binary64_val) - 2) > _BAND_DISTANCE:
        return (
            Decision(
                line_met=(binary64_val <= 2.0),
                decided_by="binary64",
                binary64=binary64_val,
                binary64_note=None,
                exact=None,
                failed_checks=failed_checks,
            ),
            Fraction(binary64_val),
        )

    coin_exact_means: list[Fraction] = []
    for c_idx in range(_N_COINS):
        terms: list[Fraction] = []
        for p, r, is_buy in zip(clean_prices[c_idx], clean_refs[c_idx], clean_buys[c_idx], strict=True):
            fp = Fraction(Decimal(repr(p)))
            fr = Fraction(Decimal(repr(r)))
            loss_frac = (fp - fr) / fp * 10000 if is_buy else (fr - fp) / fp * 10000
            terms.append(loss_frac)
        coin_exact_means.append(_fraction_tree_sum(terms) / len(terms))

    exact_figure = _fraction_tree_sum(coin_exact_means) / _N_COINS
    p_text = str(Decimal(exact_figure.numerator))
    q_text = str(Decimal(exact_figure.denominator))
    return (
        Decision(
            line_met=(exact_figure <= 2),
            decided_by="exact",
            binary64=binary64_val,
            binary64_note=binary64_note,
            exact={
                "fraction": f"{p_text}/{q_text}",
                "decimal": _format_fraction_decimal(exact_figure, 15),
            },
            failed_checks=failed_checks,
        ),
        exact_figure,
    )


def decide(
    prices_by_coin: Sequence[Sequence[float]],
    refs_by_coin: Sequence[Sequence[float]],
    is_buy_by_coin: Sequence[Sequence[bool]],
) -> Decision:
    """Decide whether the 60s/60m mean of coin means meets 2.0 bp using binary64 or exact Fraction arithmetic."""
    dec, _ = _decide_with_figure(prices_by_coin, refs_by_coin, is_buy_by_coin)
    return dec


def month_interval(
    sums: Any,
    counts: Any,
    *,
    seed: int,
) -> tuple[tuple[float, float] | None, str | None]:
    """Compute the 10,000-draw month bootstrap 95% confidence interval for the registered figure."""
    if not _is_int(seed):
        raise InputError("coin 0, row 0: seed must be an integer")

    try:
        sums_arr = np.asarray(sums, dtype=np.float64)
        counts_raw = np.asarray(counts)
    except (TypeError, ValueError) as exc:
        raise InputError("coin 0, row 0: sums and counts must be convertible to arrays") from exc

    if sums_arr.shape != (_N_COINS, _N_MONTHS):
        raise InputError("coin 0, row 0: sums must have shape (10, 24)")
    if counts_raw.shape != (_N_COINS, _N_MONTHS):
        raise InputError("coin 0, row 0: counts must have shape (10, 24)")
    if counts_raw.dtype == np.bool_ or not np.issubdtype(counts_raw.dtype, np.integer):
        raise InputError("coin 0, row 0: counts must be an integer array")
    counts_arr = counts_raw.astype(np.int64, copy=False)
    if np.any(counts_arr < 0):
        raise InputError("coin 0, row 0: counts must be non-negative")

    if not np.all(np.isfinite(sums_arr)):
        return (None, "a sum is not finite")

    draws = np.random.default_rng([int(seed)]).integers(0, _N_MONTHS, size=(_N_BOOT_DRAWS, _N_MONTHS))
    coin_draw_counts = counts_arr[:, draws].sum(axis=2)
    if np.any(coin_draw_counts == 0):
        return (None, "a coin has no fill in a draw")

    sums_py = [[float(sums_arr[c, m]) for m in range(_N_MONTHS)] for c in range(_N_COINS)]
    counts_py = coin_draw_counts.tolist()
    draws_py = draws.tolist()
    fsum = math.fsum
    isfinite = math.isfinite

    values: list[float] = []
    for d_idx, draw in enumerate(draws_py):
        coin_means: list[float] = []
        for c in range(_N_COINS):
            s_c = sums_py[c]
            try:
                c_sum = fsum([s_c[m] for m in draw])
                c_mean = c_sum / counts_py[c][d_idx]
            except (OverflowError, ValueError):
                return (None, "a sum is not finite")
            if not isfinite(c_mean):
                return (None, "a sum is not finite")
            coin_means.append(c_mean)
        try:
            d_mean = fsum(coin_means) / _N_COINS
        except (OverflowError, ValueError):
            return (None, "a sum is not finite")
        if not isfinite(d_mean):
            return (None, "a sum is not finite")
        values.append(d_mean)

    lo, hi = np.percentile(values, [2.5, 97.5])
    lo_f = float(lo)
    hi_f = float(hi)
    if not (isfinite(lo_f) and isfinite(hi_f)):
        return (None, "a sum is not finite")
    return ((lo_f, hi_f), None)


def _extract_and_validate_coin_table(coin_idx: int, table: pa.Table) -> dict[str, Any]:
    """Validate one coin's Arrow table against all section 1 rules and return NumPy arrays for aggregation."""
    if not isinstance(table, pa.Table) or table.schema != _ORDERS_SCHEMA:
        raise InputError(f"coin {coin_idx}, row 0: table does not match part 1 schema")

    n_rows = table.num_rows
    if n_rows == 0:
        raise InputError(f"coin {coin_idx}, row 0: table must have at least one row")
    if n_rows % 6 != 0:
        raise InputError(f"coin {coin_idx}, row {n_rows - (n_rows % 6)}: row count must be a multiple of 6")

    coin_col = table.column("coin")
    if coin_col.null_count > 0:
        bad = int(np.flatnonzero(coin_col.is_null().to_numpy(zero_copy_only=False))[0])
        raise InputError(f"coin {coin_idx}, row {bad}: null coin value")
    coin_arr = coin_col.to_numpy(zero_copy_only=False)
    bad_coin = coin_arr != coin_idx
    if np.any(bad_coin):
        bad = int(np.flatnonzero(bad_coin)[0])
        raise InputError(f"coin {coin_idx}, row {bad}: row coin number does not match coin index")

    t_col = table.column("t")
    if t_col.null_count > 0:
        bad = int(np.flatnonzero(t_col.is_null().to_numpy(zero_copy_only=False))[0])
        raise InputError(f"coin {coin_idx}, row {bad}: null posting time")
    t_arr = t_col.to_numpy(zero_copy_only=False)
    t_blocks = t_arr.reshape(-1, 6)
    t_mismatch = np.any(t_blocks[:, 1:] != t_blocks[:, :1], axis=1)
    if np.any(t_mismatch):
        bad_blk = int(np.flatnonzero(t_mismatch)[0])
        raise InputError(f"coin {coin_idx}, row {bad_blk * 6}: posting time differs inside block of 6")
    t_posts = t_blocks[:, 0]
    out_of_range = (t_posts < DESIGN_FIRST_MS) | (t_posts >= DESIGN_END_MS)
    if np.any(out_of_range):
        bad_blk = int(np.flatnonzero(out_of_range)[0])
        raise InputError(f"coin {coin_idx}, row {bad_blk * 6}: posting time outside 2023-2024")
    if len(t_posts) > 1:
        non_rising = t_posts[1:] <= t_posts[:-1]
        if np.any(non_rising):
            bad_blk = int(np.flatnonzero(non_rising)[0]) + 1
            raise InputError(f"coin {coin_idx}, row {bad_blk * 6}: posting times must strictly rise")

    side_col = table.column("side")
    if side_col.null_count > 0:
        bad = int(np.flatnonzero(side_col.is_null().to_numpy(zero_copy_only=False))[0])
        raise InputError(f"coin {coin_idx}, row {bad}: null side")
    side_arr = side_col.to_numpy(zero_copy_only=False)
    side_blocks = side_arr.reshape(-1, 6)
    side_bad = side_blocks != _EXPECTED_BLOCK_SIDES
    if np.any(side_bad):
        bad = int(np.flatnonzero(side_bad.ravel())[0])
        raise InputError(f"coin {coin_idx}, row {bad}: unexpected side in block of 6")

    win_col = table.column("window_s")
    if win_col.null_count > 0:
        bad = int(np.flatnonzero(win_col.is_null().to_numpy(zero_copy_only=False))[0])
        raise InputError(f"coin {coin_idx}, row {bad}: null window_s")
    win_arr = win_col.to_numpy(zero_copy_only=False)
    win_blocks = win_arr.reshape(-1, 6)
    win_bad = win_blocks != _EXPECTED_BLOCK_WINDOWS
    if np.any(win_bad):
        bad = int(np.flatnonzero(win_bad.ravel())[0])
        raise InputError(f"coin {coin_idx}, row {bad}: unexpected window_s in block of 6")

    status_col = table.column("status")
    if status_col.null_count > 0:
        bad = int(np.flatnonzero(status_col.is_null().to_numpy(zero_copy_only=False))[0])
        raise InputError(f"coin {coin_idx}, row {bad}: null status")
    status_arr = status_col.to_numpy(zero_copy_only=False)
    status_codes = np.empty(n_rows, dtype=np.int8)
    for row_idx, st_val in enumerate(status_arr):
        code = _STATUS_TO_CODE.get(st_val)
        if code is None:
            raise InputError(f"coin {coin_idx}, row {row_idx}: unknown status")
        status_codes[row_idx] = code

    status_blocks = status_codes.reshape(-1, 6)
    has_invalid = np.any(status_blocks < 4, axis=1)
    if np.any(has_invalid):
        inv_blocks = status_blocks[has_invalid]
        mixed = np.any(inv_blocks[:, 1:] != inv_blocks[:, :1], axis=1)
        if np.any(mixed):
            bad_blk = int(np.flatnonzero(has_invalid)[int(np.flatnonzero(mixed)[0])])
            raise InputError(
                f"coin {coin_idx}, row {bad_blk * 6}: all six rows of a posting time must share an invalid verdict"
            )

    is_invalid = status_codes < 4
    is_valid = ~is_invalid
    is_filled = status_codes == _FILLED_CODE

    price_col = table.column("price")
    price_null = price_col.is_null().to_numpy(zero_copy_only=False)
    valid_null_price = is_valid & price_null
    if np.any(valid_null_price):
        bad = int(np.flatnonzero(valid_null_price)[0])
        raise InputError(f"coin {coin_idx}, row {bad}: valid order cannot have null price")
    price_arr = price_col.to_numpy(zero_copy_only=False)
    non_null_price = ~price_null
    if np.any(non_null_price):
        bad_p = non_null_price & (~np.isfinite(price_arr) | (price_arr <= 0.0))
        if np.any(bad_p):
            bad = int(np.flatnonzero(bad_p)[0])
            raise InputError(f"coin {coin_idx}, row {bad}: non-null price must be finite and above 0")

    p_blocks = price_arr.reshape(-1, 6)
    p_null_blocks = price_null.reshape(-1, 6)
    for side_offset in (0, 3):
        s_null = p_null_blocks[:, side_offset : side_offset + 3]
        s_val = p_blocks[:, side_offset : side_offset + 3]
        mixed_null = np.any(s_null, axis=1) & ~np.all(s_null, axis=1)
        if np.any(mixed_null):
            bad_blk = int(np.flatnonzero(mixed_null)[0])
            raise InputError(f"coin {coin_idx}, row {bad_blk * 6 + side_offset}: side price nullability differs")
        both_non_null = ~np.any(s_null, axis=1)
        diff_price = both_non_null & ((s_val[:, 0] != s_val[:, 1]) | (s_val[:, 0] != s_val[:, 2]))
        if np.any(diff_price):
            bad_blk = int(np.flatnonzero(diff_price)[0])
            raise InputError(f"coin {coin_idx}, row {bad_blk * 6 + side_offset}: side price differs in posting block")

    tt_col = table.column("touch_through")
    ta_col = table.column("touch_at")
    tt_null = tt_col.is_null().to_numpy(zero_copy_only=False)
    ta_null = ta_col.is_null().to_numpy(zero_copy_only=False)
    if np.any(tt_null != is_invalid):
        bad = int(np.flatnonzero(tt_null != is_invalid)[0])
        raise InputError(f"coin {coin_idx}, row {bad}: touch_through nullability must match invalid status")
    if np.any(ta_null != is_invalid):
        bad = int(np.flatnonzero(ta_null != is_invalid)[0])
        raise InputError(f"coin {coin_idx}, row {bad}: touch_at nullability must match invalid status")

    fill_rt_col = table.column("fill_rt")
    fill_rt_null = fill_rt_col.is_null().to_numpy(zero_copy_only=False)
    if np.any(fill_rt_null != ~is_filled):
        bad = int(np.flatnonzero(fill_rt_null != ~is_filled)[0])
        raise InputError(f"coin {coin_idx}, row {bad}: fill_rt must be non-null only for filled orders")

    mark_arrays: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
    for m in MARK_MINUTES:
        for prefix in ("ref", "age", "gap", "loss"):
            col = table.column(f"{prefix}_{m}")
            col_null = col.is_null().to_numpy(zero_copy_only=False)
            if np.any(col_null != ~is_filled):
                bad = int(np.flatnonzero(col_null != ~is_filled)[0])
                raise InputError(f"coin {coin_idx}, row {bad}: {prefix}_{m} must be non-null only for filled orders")
        mark_arrays[m] = (
            table.column(f"ref_{m}").fill_null(0.0).to_numpy(zero_copy_only=False),
            table.column(f"age_{m}").fill_null(0).to_numpy(zero_copy_only=False),
            table.column(f"gap_{m}").fill_null(False).to_numpy(zero_copy_only=False),
            table.column(f"loss_{m}").fill_null(0.0).to_numpy(zero_copy_only=False),
        )

    filled_idx = np.flatnonzero(is_filled)
    if len(filled_idx) > 0:
        fill_rt_arr = fill_rt_col.fill_null(0).to_numpy(zero_copy_only=False)
        f_t = t_arr[filled_idx]
        f_w = win_arr[filled_idx].astype(np.int64)
        f_rt = fill_rt_arr[filled_idx]
        bad_rt = (f_rt <= f_t) | (f_rt > f_t + f_w * 1000)
        if np.any(bad_rt):
            bad = int(filled_idx[int(np.flatnonzero(bad_rt)[0])])
            raise InputError(f"coin {coin_idx}, row {bad}: fill_rt outside (t, t + window_s * 1000]")

        f_price = price_arr[filled_idx]
        f_is_buy = side_arr[filled_idx] == "buy"
        for m in MARK_MINUTES:
            ref_arr, age_arr, _gap_arr, loss_arr = mark_arrays[m]
            f_ref = ref_arr[filled_idx]
            bad_ref = (~np.isfinite(f_ref)) | (f_ref <= 0.0)
            if np.any(bad_ref):
                bad = int(filled_idx[int(np.flatnonzero(bad_ref)[0])])
                raise InputError(f"coin {coin_idx}, row {bad}: ref_{m} must be finite and above 0")

            f_age = age_arr[filled_idx]
            max_age = m * 60_000
            bad_age = (f_age < 0) | (f_age > max_age)
            if np.any(bad_age):
                bad = int(filled_idx[int(np.flatnonzero(bad_age)[0])])
                raise InputError(f"coin {coin_idx}, row {bad}: age_{m} outside [0, {max_age}]")

            f_loss = loss_arr[filled_idx]
            with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
                expected_loss = np.where(
                    f_is_buy,
                    (f_price - f_ref) / f_price * 10000.0,
                    (f_ref - f_price) / f_price * 10000.0,
                )
            bad_loss = f_loss.view(np.uint64) != expected_loss.view(np.uint64)
            if np.any(bad_loss):
                bad = int(filled_idx[int(np.flatnonzero(bad_loss)[0])])
                raise InputError(f"coin {coin_idx}, row {bad}: loss_{m} does not match exact float64 loss formula")

    month_arr = np.searchsorted(_MONTH_STARTS_MS, t_arr, side="right") - 1
    return {
        "window_s": win_arr,
        "is_buy": side_arr == "buy",
        "status": status_codes,
        "month": month_arr,
        "period": month_arr // 6,
        "price": price_arr,
        "touch_through": tt_col.fill_null(False).to_numpy(zero_copy_only=False),
        "touch_at": ta_col.fill_null(False).to_numpy(zero_copy_only=False),
        "marks": mark_arrays,
    }


def _compute_mark_block(
    *,
    losses_list: list[np.ndarray],
    ages_list: list[np.ndarray],
    gaps_list: list[np.ndarray],
    include_coin_means: bool,
) -> dict[str, Any]:
    total_filled = sum(len(x) for x in losses_list)
    if total_filled == 0:
        out: dict[str, Any] = {
            "pooled_mean": None,
            "age_median": None,
            "age_p99": None,
            "stale": 0,
            "gap": 0,
            "clean_count": 0,
            "clean_mean": None,
        }
        if include_coin_means:
            out["mean_of_coin_means"] = None
            out["clean_mean_of_coin_means"] = None
        return out

    all_losses = losses_list[0] if len(losses_list) == 1 else np.concatenate(losses_list)
    all_ages = ages_list[0] if len(ages_list) == 1 else np.concatenate(ages_list)
    all_gaps = gaps_list[0] if len(gaps_list) == 1 else np.concatenate(gaps_list)

    pooled_mean = _safe_fsum_mean(all_losses)
    age_median = float(np.percentile(all_ages, 50))
    age_p99 = float(np.percentile(all_ages, 99))
    stale_mask = all_ages > _STALE_AGE_MS
    stale_cnt = int(np.count_nonzero(stale_mask))
    gap_cnt = int(np.count_nonzero(all_gaps))

    clean_mask = (~stale_mask) & (~all_gaps)
    clean_cnt = int(np.count_nonzero(clean_mask))
    clean_mean = _safe_fsum_mean(all_losses[clean_mask]) if clean_cnt > 0 else None

    out = {
        "pooled_mean": pooled_mean,
        "age_median": age_median,
        "age_p99": age_p99,
        "stale": stale_cnt,
        "gap": gap_cnt,
        "clean_count": clean_cnt,
        "clean_mean": clean_mean,
    }
    if include_coin_means:
        coin_means: list[float] = []
        mom: float | None = None
        all_ok = True
        clean_coin_means: list[float] = []
        clean_mom: float | None = None
        clean_all_ok = True
        for c_losses, c_ages, c_gaps in zip(losses_list, ages_list, gaps_list, strict=True):
            if all_ok:
                cm = _safe_fsum_mean(c_losses)
                if cm is None:
                    all_ok = False
                else:
                    coin_means.append(cm)
            if clean_all_ok:
                c_clean_mask = (c_ages <= _STALE_AGE_MS) & (~c_gaps)
                c_cm = _safe_fsum_mean(c_losses[c_clean_mask])
                if c_cm is None:
                    clean_all_ok = False
                else:
                    clean_coin_means.append(c_cm)
        if all_ok:
            mom = _safe_fsum_mean(coin_means)
        if clean_all_ok:
            clean_mom = _safe_fsum_mean(clean_coin_means)
        out["mean_of_coin_means"] = mom
        out["clean_mean_of_coin_means"] = clean_mom
    return out


def _build_cell(
    *,
    window_s: int,
    coin_label: str,
    side_label: str,
    period_label: str,
    coin_arrays: list[dict[str, Any]],
    coin_masks: list[np.ndarray],
    include_coin_means: bool,
) -> dict[str, Any]:
    counts = np.zeros(len(_ALL_STATUSES), dtype=np.int64)
    tt_fu = 0
    ta_fu = 0
    tt_co = 0
    ta_co = 0
    tt_cu = 0
    ta_cu = 0

    filled_masks: list[np.ndarray] = []
    for arr, mask in zip(coin_arrays, coin_masks, strict=True):
        st = arr["status"][mask]
        if len(st) == 0:
            filled_masks.append(np.empty(0, dtype=np.int64))
            continue
        counts += np.bincount(st, minlength=len(_ALL_STATUSES))
        tt = arr["touch_through"][mask]
        ta = arr["touch_at"][mask]
        fu_m = (st == _FILLED_CODE) | (st == _UNFILLED_CODE)
        co_m = st == _CUT_OFF_CODE
        cu_m = st == _COV_UNK_CODE
        tt_fu += int(np.count_nonzero(tt[fu_m]))
        ta_fu += int(np.count_nonzero(ta[fu_m]))
        tt_co += int(np.count_nonzero(tt[co_m]))
        ta_co += int(np.count_nonzero(ta[co_m]))
        tt_cu += int(np.count_nonzero(tt[cu_m]))
        ta_cu += int(np.count_nonzero(ta[cu_m]))
        filled_masks.append(np.flatnonzero(mask)[st == _FILLED_CODE])

    scheduled = int(counts.sum())
    c_sp, c_bp, c_cr, c_gp, c_co, c_cu, c_fi, c_uf = (int(x) for x in counts)
    valid_cnt = c_co + c_cu + c_fi + c_uf
    fu_cnt = c_fi + c_uf

    marks_out: dict[str, dict[str, Any]] = {}
    for m in MARK_MINUTES:
        losses_list = [arr["marks"][m][3][f_idx] for arr, f_idx in zip(coin_arrays, filled_masks, strict=True)]
        ages_list = [arr["marks"][m][1][f_idx] for arr, f_idx in zip(coin_arrays, filled_masks, strict=True)]
        gaps_list = [arr["marks"][m][2][f_idx] for arr, f_idx in zip(coin_arrays, filled_masks, strict=True)]
        marks_out[str(m)] = _compute_mark_block(
            losses_list=losses_list,
            ages_list=ages_list,
            gaps_list=gaps_list,
            include_coin_means=include_coin_means,
        )

    return {
        "window_s": window_s,
        "coin": coin_label,
        "side": side_label,
        "period": period_label,
        "scheduled": scheduled,
        "seller_print": c_sp,
        "buyer_print": c_bp,
        "crossed": c_cr,
        "gap": c_gp,
        "valid": valid_cnt,
        "cut_off": c_co,
        "coverage_unknown": c_cu,
        "filled": c_fi,
        "unfilled": c_uf,
        "fill_rate": (c_fi / fu_cnt) if fu_cnt > 0 else None,
        "fill_of_valid": (c_fi / valid_cnt) if valid_cnt > 0 else None,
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


_MASKED_TOUCH_KEYS = (
    "touch_through",
    "touch_at",
    "touch_through_rate",
    "touch_at_rate",
    "cut_off_touch_through",
    "cut_off_touch_at",
    "coverage_unknown_touch_through",
    "coverage_unknown_touch_at",
)


def _mask_cell_for_result(cell: dict[str, Any]) -> dict[str, Any]:
    masked = dict(cell)
    for key in _MASKED_TOUCH_KEYS:
        masked[key] = None
    masked_marks: dict[str, dict[str, Any]] = {}
    for m_str, mk_dict in cell["marks"].items():
        masked_marks[m_str] = dict.fromkeys(mk_dict, None)
    masked["marks"] = masked_marks
    return masked


def measure(
    coins: Sequence[tuple[str, CoinOrders]],
    *,
    boot_seed: int,
    min_fills: int = 20_000,
) -> Measurement:
    """Validate ten coins' scored order tables and produce all funnel, mark, decision, and interval figures.

    Note: `measure` does NOT call `check_posting_times` (small test tables would fail).
    """
    if not _is_int(boot_seed):
        raise InputError("coin 0, row 0: boot_seed must be an integer")
    if not _is_int(min_fills) or int(min_fills) < 0:
        raise InputError("coin 0, row 0: min_fills must be a non-negative integer")
    boot_seed_int = int(boot_seed)
    min_fills_int = int(min_fills)

    if isinstance(coins, (str, bytes, bytearray)) or not isinstance(coins, Sequence) or len(coins) != _N_COINS:
        raise InputError(f"coin 0, row 0: coins must be a sequence of {_N_COINS} (symbol, CoinOrders) pairs")

    symbols: list[str] = []
    coin_orders_list: list[CoinOrders] = []
    coin_arrays: list[dict[str, Any]] = []
    prev_symbol: str | None = None

    for c_idx, item in enumerate(coins):
        if isinstance(item, (str, bytes, bytearray)) or not isinstance(item, Sequence) or len(item) != 2:
            raise InputError(f"coin {c_idx}, row 0: entry must be a (symbol, CoinOrders) pair")
        sym, co = item
        if not isinstance(sym, str) or sym == "":
            raise InputError(f"coin {c_idx}, row 0: symbol must be a non-empty string")
        if prev_symbol is not None and sym <= prev_symbol:
            raise InputError(f"coin {c_idx}, row 0: coin symbols must strictly rise A to Z")
        if not isinstance(co, CoinOrders) or not isinstance(co.stream, StreamSummary):
            raise InputError(f"coin {c_idx}, row 0: second element must be a CoinOrders instance")
        prev_symbol = sym
        symbols.append(sym)
        coin_orders_list.append(co)
        coin_arrays.append(_extract_and_validate_coin_table(c_idx, co.orders))

    # Fills a month across windows (10, 60, 300), 10 coins, 24 months.
    fills_a_month: dict[str, dict[str, dict[str, int]]] = {}
    month_counts_by_window: dict[int, list[np.ndarray]] = {}
    for w in REST_WINDOWS_S:
        w_dict: dict[str, dict[str, int]] = {}
        w_counts_list: list[np.ndarray] = []
        for c_idx, sym in enumerate(symbols):
            arr = coin_arrays[c_idx]
            mask = (arr["window_s"] == w) & (arr["status"] == _FILLED_CODE)
            cnts = np.bincount(arr["month"][mask], minlength=_N_MONTHS)
            w_counts_list.append(cnts)
            w_dict[sym] = {_MONTH_NAMES[m]: int(cnts[m]) for m in range(_N_MONTHS)}
        fills_a_month[str(w)] = w_dict
        month_counts_by_window[w] = w_counts_list

    # Precompute base boolean masks per coin for window, side, and period.
    win_masks = {w: [arr["window_s"] == w for arr in coin_arrays] for w in REST_WINDOWS_S}
    side_masks = {
        "buy": [arr["is_buy"] for arr in coin_arrays],
        "sell": [~arr["is_buy"] for arr in coin_arrays],
        "both": [np.ones(len(arr["window_s"]), dtype=np.bool_) for arr in coin_arrays],
    }
    period_masks: dict[str, list[np.ndarray]] = {
        p: [arr["period"] == p_idx for arr in coin_arrays] for p_idx, p in enumerate(_PERIOD_NAMES)
    }
    period_masks["all"] = [np.ones(len(arr["window_s"]), dtype=np.bool_) for arr in coin_arrays]

    # Build 495 cells in exact order: windows (10, 60, 300), coins (A..Z, all), sides (buy, sell, both), periods.
    cells: list[dict[str, Any]] = []
    for w in REST_WINDOWS_S:
        wm = win_masks[w]
        for coin_pos in range(_N_COINS + 1):
            is_all = coin_pos == _N_COINS
            coin_label = "all" if is_all else symbols[coin_pos]
            c_indices = range(_N_COINS) if is_all else (coin_pos,)
            sub_arrays = [coin_arrays[ci] for ci in c_indices]
            for side_label in ("buy", "sell", "both"):
                sm = side_masks[side_label]
                for period_label in (*_PERIOD_NAMES, "all"):
                    pm = period_masks[period_label]
                    sub_masks = [wm[ci] & sm[ci] & pm[ci] for ci in c_indices]
                    cells.append(
                        _build_cell(
                            window_s=w,
                            coin_label=coin_label,
                            side_label=side_label,
                            period_label=period_label,
                            coin_arrays=sub_arrays,
                            coin_masks=sub_masks,
                            include_coin_means=is_all,
                        )
                    )

    # Validity rule (60s window).
    counts_60 = month_counts_by_window[60]
    coins_below_min_fills: list[dict[str, Any]] = []
    empty_coin_months: list[dict[str, Any]] = []
    for c_idx, sym in enumerate(symbols):
        c_cnts = counts_60[c_idx]
        total_60 = int(c_cnts.sum())
        if total_60 < min_fills_int:
            coins_below_min_fills.append({"coin": sym, "filled": total_60, "min_fills": min_fills_int})
        for m in range(_N_MONTHS):
            if int(c_cnts[m]) == 0:
                empty_coin_months.append({"coin": sym, "month": _MONTH_NAMES[m], "month_index": m, "filled": 0})
    is_valid = (len(coins_below_min_fills) == 0) and (len(empty_coin_months) == 0)
    validity_failures = {
        "coins_below_min_fills": coins_below_min_fills,
        "empty_coin_months": empty_coin_months,
    }

    # Registered figure: window 60s, mark 60m, both sides, all 24 months.
    sums_2d = np.zeros((_N_COINS, _N_MONTHS), dtype=np.float64)
    counts_2d = np.zeros((_N_COINS, _N_MONTHS), dtype=np.int64)
    prices_by_coin: list[list[float]] = []
    refs_by_coin: list[list[float]] = []
    is_buy_by_coin: list[list[bool]] = []
    coin_means_out: list[dict[str, Any]] = []
    any_coin_no_fill = False

    for c_idx, sym in enumerate(symbols):
        arr = coin_arrays[c_idx]
        f_mask = (arr["window_s"] == 60) & (arr["status"] == _FILLED_CODE)
        f_idx = np.flatnonzero(f_mask)
        n_filled = len(f_idx)
        if n_filled == 0:
            any_coin_no_fill = True
            coin_means_out.append({"coin": sym, "filled": 0, "mean": None})
            prices_by_coin.append([])
            refs_by_coin.append([])
            is_buy_by_coin.append([])
            continue

        c_prices = arr["price"][f_idx]
        c_refs = arr["marks"][60][0][f_idx]
        c_losses = arr["marks"][60][3][f_idx]
        c_buys = arr["is_buy"][f_idx]
        c_months = arr["month"][f_idx]

        prices_by_coin.append([float(x) for x in c_prices])
        refs_by_coin.append([float(x) for x in c_refs])
        is_buy_by_coin.append([bool(x) for x in c_buys])
        coin_means_out.append({"coin": sym, "filled": n_filled, "mean": _safe_fsum_mean(c_losses)})

        for m in range(_N_MONTHS):
            m_mask = c_months == m
            m_cnt = int(np.count_nonzero(m_mask))
            counts_2d[c_idx, m] = m_cnt
            if m_cnt > 0:
                m_sum = _safe_fsum(c_losses[m_mask])
                sums_2d[c_idx, m] = m_sum if m_sum is not None else math.nan

    interval, interval_null_reason = month_interval(sums_2d, counts_2d, seed=boot_seed_int)
    holds_line = None if interval is None else (interval[0] <= 2.0 <= interval[1])

    if any_coin_no_fill:
        registered = {
            "line_met": None,
            "decided_by": None,
            "binary64": None,
            "binary64_note": None,
            "exact": None,
            "failed_checks": None,
            "figure_null_reason": "a coin has no fill",
            "interval": list(interval) if interval is not None else None,
            "interval_null_reason": interval_null_reason,
            "holds_line": holds_line,
            "coin_means": coin_means_out,
        }
        decision_sentence = "there is no figure."
    else:
        dec, fig_fraction = _decide_with_figure(prices_by_coin, refs_by_coin, is_buy_by_coin)
        fig_6 = _format_fraction_decimal(fig_fraction, 6)
        dec_text = "decided by binary64." if dec.decided_by == "binary64" else "decided by exact arithmetic."
        prefix = "Line met: " if dec.line_met else "Line not met: "
        suffix = " The 95% month interval holds 2.0 bp." if holds_line else ""
        decision_sentence = f"{prefix}{fig_6} bp against 2.0 bp, {dec_text}{suffix}"
        registered = {
            "line_met": dec.line_met,
            "decided_by": dec.decided_by,
            "binary64": dec.binary64,
            "binary64_note": dec.binary64_note,
            "exact": dec.exact,
            "failed_checks": dec.failed_checks,
            "figure_null_reason": None,
            "interval": list(interval) if interval is not None else None,
            "interval_null_reason": interval_null_reason,
            "holds_line": holds_line,
            "coin_means": coin_means_out,
        }

    stream_dict = {sym: asdict(co.stream) for sym, co in zip(symbols, coin_orders_list, strict=True)}
    inputs_dict = {
        "boot_seed": boot_seed_int,
        "min_fills": min_fills_int,
        "numpy_version": np.__version__,
        "python_version": platform.python_version(),
    }

    full_first_line = (
        decision_sentence if is_valid else f"Not valid, withheld until the owner asks: {decision_sentence}"
    )
    full_dict = {
        "first_line": full_first_line,
        "valid": is_valid,
        "validity_failures": validity_failures,
        "losses_withheld": False,
        "withheld_reason": None,
        "registered": registered,
        "cells": cells,
        "fills_a_month": fills_a_month,
        "stream": stream_dict,
        "inputs": inputs_dict,
    }

    if is_valid:
        return Measurement(result=full_dict, withheld=None)

    masked_result = {
        "first_line": _INVALID_FIRST_LINE,
        "valid": False,
        "validity_failures": validity_failures,
        "losses_withheld": True,
        "withheld_reason": _WITHHELD_REASON,
        "registered": dict.fromkeys(_REGISTERED_KEYS, None),
        "cells": [_mask_cell_for_result(c) for c in cells],
        "fills_a_month": fills_a_month,
        "stream": None,
        "inputs": inputs_dict,
    }
    return Measurement(result=masked_result, withheld=full_dict)
