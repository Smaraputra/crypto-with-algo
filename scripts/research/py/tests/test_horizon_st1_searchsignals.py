"""Tests for horizon.st1.searchdata and horizon.st1.searchsignals (the exact rules of the search)."""

import bisect
import builtins
import itertools
import logging
import math
import statistics
import time
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import horizon.st1.searchsignals as searchsignals_mod
from horizon.st1.aggtrades import DESIGN_FIRST_MS
from horizon.st1.searchdata import (
    CHECK,
    DAY_S,
    LOOK,
    PREFIX_S,
    TOTAL_S,
    DailyFigures,
    Day,
    PartClosedError,
    days_from_chunks,
    part_files,
    round_down,
    round_up,
)
from horizon.st1.searchsignals import (
    IDEA8_STAND_IN,
    IDEAS,
    FundingHistory,
    OnHoldError,
    Signal,
    cross_coin,
    features,
    fill_chance,
    posting_valid,
    signals,
)

LOGGER = logging.getLogger(__name__)

BASE_DAY_S = DESIGN_FIRST_MS // 1000
DEC_PREC = 50


def _slow_round_down(level: Decimal, step: Decimal) -> Decimal:
    _, dl, el = level.as_tuple()
    _, ds, es = step.as_tuple()
    assert isinstance(el, int) and isinstance(es, int)
    scale = max(-el, -es, 0)
    nl = int("".join(map(str, dl)) or "0") * (10 ** (el + scale))
    if level < 0:
        nl = -nl
    ns = int("".join(map(str, ds)) or "0") * (10 ** (es + scale))
    with localcontext() as ctx:
        ctx.prec = DEC_PREC
        return Decimal(nl // ns) * step


def _slow_round_up(level: Decimal, step: Decimal) -> Decimal:
    _, dl, el = level.as_tuple()
    _, ds, es = step.as_tuple()
    assert isinstance(el, int) and isinstance(es, int)
    scale = max(-el, -es, 0)
    nl = int("".join(map(str, dl)) or "0") * (10 ** (el + scale))
    if level < 0:
        nl = -nl
    ns = int("".join(map(str, ds)) or "0") * (10 ** (es + scale))
    with localcontext() as ctx:
        ctx.prec = DEC_PREC
        return Decimal(-((-nl) // ns)) * step


def _slow_price_e8(price: float) -> int:
    val = Decimal(repr(float(price)))
    _, digits, exp = val.as_tuple()
    assert isinstance(exp, int)
    return int("".join(map(str, digits)) or "0") * (10 ** (exp + 8))


def _slow_stop_ok(is_buy: bool, order_d: Decimal, target_d: Decimal, stop_d: Decimal) -> bool:
    with localcontext() as ctx:
        ctx.prec = DEC_PREC
        if is_buy:
            return target_d > order_d and stop_d < order_d and (order_d - stop_d) * 10_000 >= order_d * 20
        return target_d < order_d and stop_d > order_d and (stop_d - order_d) * 10_000 >= order_d * 20


def _slow_width_ok(prices: list[float], min_w: float) -> bool:
    hi_d = Decimal(repr(max(prices)))
    lo_d = Decimal(repr(min(prices)))
    with localcontext() as ctx:
        ctx.prec = DEC_PREC
        return lo_d > 0 and (hi_d - lo_d) * Decimal(10_000) >= lo_d * Decimal(repr(min_w))


def _slow_replay(trades: list[tuple[int, int, float, float, bool]]) -> list[tuple[int, float, float, bool]]:
    """Replay trades `(id, t_ms, price, qty, buyer_maker)` into `(rt, price, value, buyer_crossed)`."""
    out: list[tuple[int, float, float, bool]] = []
    prev_rt: int | None = None
    for _tid, t_ms, price, qty, buyer_maker in trades:
        rt = t_ms if prev_rt is None or t_ms >= prev_rt else prev_rt
        prev_rt = rt
        out.append((rt, float(price), float(price) * float(qty), not bool(buyer_maker)))
    return out


def _slow_daily_stats(
    replayed: list[tuple[int, float, float, bool]],
    rts: list[int],
    day_start_s: int,
) -> tuple[dict[int, float], dict[int, float], float, int, float | None]:
    """Compute `(u, v, d_bp, step_e8, box_p10)` straight from the exact rules of the search definitions."""
    start_7_s = day_start_s - 7 * DAY_S
    lo_7 = bisect.bisect_left(rts, start_7_s * 1000)
    hi_7 = bisect.bisect_left(rts, day_start_s * 1000)
    day7 = replayed[lo_7:hi_7]
    if not day7:
        step_e8 = 0
        total_val = 0.0
    else:
        step_e8 = math.gcd(*{_slow_price_e8(tr[1]) for tr in day7})
        total_val = math.fsum(tr[2] for tr in day7)

    u: dict[int, float] = {}
    for w in (120, 300, 600, 900, 3600):
        n_win = (7 * DAY_S) // w
        sq_sum = 0.0
        for k_idx in range(n_win):
            a_s = start_7_s + k_idx * w
            b_s = a_s + w
            ia = bisect.bisect_left(rts, a_s * 1000)
            ib = bisect.bisect_left(rts, b_s * 1000)
            if ib > ia and ia > 0:
                p_a = replayed[ia - 1][1]
                p_b = replayed[ib - 1][1]
                r = 10_000.0 * math.log(p_b / p_a)
                sq_sum += r * r
        u[w] = math.sqrt(sq_sum / n_win)

    v = {w: total_val / ((7 * DAY_S) // w) for w in (60, 120, 600)}
    d_bp = min(60.0, max(20.0, u[600]))

    box_widths: list[float] = []
    for j in range(720):
        h_s = day_start_s - (719 - j) * 3600
        ia = bisect.bisect_left(rts, (h_s - 14_460) * 1000)
        ib = bisect.bisect_left(rts, (h_s - 60) * 1000)
        if ib > ia:
            prices = [replayed[idx][1] for idx in range(ia, ib)]
            hi = max(prices)
            lo = min(prices)
            box_widths.append(10_000.0 * (hi - lo) / lo)
    box_p10 = float(np.percentile(box_widths, 10, method="linear")) if len(box_widths) >= 360 else None
    return u, v, d_bp, step_e8, box_p10


def _slow_flow(replayed: list[tuple[int, float, float, bool]], rts: list[int], s: int, tau: int) -> float | None:
    end_idx = bisect.bisect_left(rts, s * 1000)
    if end_idx == 0:
        return None
    t_s = s * 1000
    tau_ms = 1000.0 * tau
    num = 0.0
    den = 0.0
    for idx in range(end_idx - 1, -1, -1):
        rt, _px, val, bc = replayed[idx]
        dt = t_s - rt
        if dt / tau_ms > 750.0:
            break
        w = val * math.exp(-dt / tau_ms)
        num += w if bc else -w
        den += w
    if den <= 0.0:
        return None
    return num / den


def _slow_last_ba(
    replayed: list[tuple[int, float, float, bool]], rts: list[int], s: int
) -> tuple[float | None, float | None]:
    end_idx = bisect.bisect_left(rts, s * 1000)
    b: float | None = None
    a: float | None = None
    for idx in range(end_idx - 1, -1, -1):
        _rt, px, _val, bc = replayed[idx]
        if bc and a is None:
            a = px
        elif not bc and b is None:
            b = px
        if a is not None and b is not None:
            break
    return b, a


def slow_signals(
    trades: list[tuple[int, int, float, float, bool]],
    idea: int,
    k: float,
    choice: tuple[Any, ...],
    s_from: int,
    s_to: int,
    *,
    funding: list[tuple[int, float]] | None = None,
    symbol: str = "BTCUSDT",
) -> list[tuple[int, str, str, float, int, float, float, float, float]]:
    """Independent reference implementation of the exact rules of the search using plain Python loops and lists.

    Returns tuples `(s, side, kind, price, rest_s, target, stop, strength, x_bp)` for `[s_from, s_to)`.
    """
    replayed = _slow_replay(trades)
    rts = [tr[0] for tr in replayed]
    f_times = [ft[0] for ft in (funding or [])]
    f_rates = [ft[1] for ft in (funding or [])]

    stats_cache: dict[int, tuple[dict[int, float], dict[int, float], float, int, float | None]] = {}

    def get_stats(sec: int) -> tuple[dict[int, float], dict[int, float], float, int, float | None]:
        day_s = (sec // DAY_S) * DAY_S
        if day_s not in stats_cache:
            stats_cache[day_s] = _slow_daily_stats(replayed, rts, day_s)
        return stats_cache[day_s]

    def eval_one(sec: int, is_buy: bool) -> tuple[str, float, int, float, float, float, float] | None:
        u, v, d_bp, step_e8, box_p10 = get_stats(sec)
        if step_e8 <= 0:
            return None
        b, a = _slow_last_ba(replayed, rts, sec)
        if b is None or a is None:
            return None
        end_idx = bisect.bisect_left(rts, sec * 1000)
        if end_idx == 0:
            return None
        p_s = replayed[end_idx - 1][1]
        step_d = Decimal(step_e8) * Decimal("0.00000001")

        def bp_targets(order_d: Decimal, t_bp: Decimal, st_bp: Decimal) -> tuple[Decimal, Decimal]:
            with localcontext() as ctx:
                ctx.prec = DEC_PREC
                if is_buy:
                    return (
                        _slow_round_up(order_d * (Decimal(1) + t_bp / Decimal(10_000)), step_d),
                        _slow_round_down(order_d * (Decimal(1) - st_bp / Decimal(10_000)), step_d),
                    )
                return (
                    _slow_round_down(order_d * (Decimal(1) - t_bp / Decimal(10_000)), step_d),
                    _slow_round_up(order_d * (Decimal(1) + st_bp / Decimal(10_000)), step_d),
                )

        def check_idea4(target_bp: int, stop_choice: int | str, min_w: float | None) -> Any:
            i_prev1 = bisect.bisect_left(rts, (sec - 1) * 1000)
            if end_idx <= i_prev1:
                return None
            if min_w is not None:
                i_w = bisect.bisect_left(rts, (sec - 3600) * 1000)
                if end_idx <= i_w:
                    return None
                ps = [replayed[idx][1] for idx in range(i_w, end_idx)]
                if not _slow_width_ok(ps, min_w):
                    return None
            slow = _slow_flow(replayed, rts, sec, 3600)
            mid = _slow_flow(replayed, rts, sec, 300)
            fast_now = _slow_flow(replayed, rts, sec, 30)
            fast_prev = _slow_flow(replayed, rts, sec - 1, 30)
            if slow is None or mid is None or fast_now is None or fast_prev is None:
                return None
            if is_buy:
                ok_flow = slow > 0.0 and mid < 0.0 and slow * (-mid) >= k * k and fast_prev < 0.0 and fast_now >= 0.0
                if not ok_flow:
                    return None
                strength = math.sqrt(slow * (-mid)) / k
                order_d = Decimal(repr(b))
            else:
                ok_flow = slow < 0.0 and mid > 0.0 and (-slow) * mid >= k * k and fast_prev > 0.0 and fast_now <= 0.0
                if not ok_flow:
                    return None
                strength = math.sqrt((-slow) * mid) / k
                order_d = Decimal(repr(a))
            st_bp = Decimal(repr(d_bp)) if stop_choice == "D" else Decimal(int(stop_choice))
            target_d, stop_d = bp_targets(order_d, Decimal(target_bp), st_bp)
            if not _slow_stop_ok(is_buy, order_d, target_d, stop_d):
                return None
            return ("touch", float(order_d), 60, float(target_d), float(stop_d), strength, 0.0)

        def check_idea5(q: float, e: float, ov_bp: tuple[int, int] | None, min_w: float | None) -> Any:
            if u[3600] <= 0.0:
                return None
            i_w = bisect.bisect_left(rts, (sec - 3600) * 1000)
            if end_idx - i_w < 2:
                return None
            win = replayed[i_w:end_idx]
            all_p = [tr[1] for tr in win]
            if min_w is not None and not _slow_width_ok(all_p, min_w):
                return None
            if is_buy:
                hi_val = max(all_p)
                hi_pos = max(i for i, px in enumerate(all_p) if px == hi_val)
                if hi_pos == 0 or win[hi_pos][0] > (sec - 60) * 1000:
                    return None
                lo_val = min(all_p[:hi_pos])
                if lo_val >= hi_val:
                    return None
            else:
                lo_val = min(all_p)
                lo_pos = max(i for i, px in enumerate(all_p) if px == lo_val)
                if lo_pos == 0 or win[lo_pos][0] > (sec - 60) * 1000:
                    return None
                hi_val = max(all_p[:lo_pos])
                if hi_val <= lo_val:
                    return None
            move = 10_000.0 * math.log(hi_val / lo_val)
            if move < k * u[3600]:
                return None
            hi_d = Decimal(repr(hi_val))
            lo_d = Decimal(repr(lo_val))
            p_d = Decimal(repr(p_s))
            q_d = Decimal(repr(q))
            e_d = Decimal(repr(e))
            with localcontext() as ctx:
                ctx.prec = DEC_PREC
                span = hi_d - lo_d
                if is_buy:
                    order_d = _slow_round_down(hi_d - q_d * span, step_d)
                    if not (p_d > order_d):
                        return None
                    if ov_bp is None:
                        target_d = _slow_round_up(hi_d + e_d * span, step_d)
                        stop_d = _slow_round_down(hi_d - Decimal("0.67") * span, step_d)
                    else:
                        target_d, stop_d = bp_targets(order_d, Decimal(ov_bp[0]), Decimal(ov_bp[1]))
                    x_bp = float((p_d - order_d) * 10_000 / p_d)
                else:
                    order_d = _slow_round_up(lo_d + q_d * span, step_d)
                    if not (p_d < order_d):
                        return None
                    if ov_bp is None:
                        target_d = _slow_round_down(lo_d - e_d * span, step_d)
                        stop_d = _slow_round_up(lo_d + Decimal("0.67") * span, step_d)
                    else:
                        target_d, stop_d = bp_targets(order_d, Decimal(ov_bp[0]), Decimal(ov_bp[1]))
                    x_bp = float((order_d - p_d) * 10_000 / p_d)
            if not _slow_stop_ok(is_buy, order_d, target_d, stop_d):
                return None
            return ("laid", float(order_d), 900, float(target_d), float(stop_d), (move / u[3600]) / k, x_bp)

        if idea == 3:
            w, m = int(choice[0]), float(choice[1])
            if u[w] <= 0.0 or v[w] <= 0.0:
                return None
            i_prev = bisect.bisect_left(rts, (sec - w) * 1000)
            if i_prev == 0:
                return None
            p_prev = replayed[i_prev - 1][1]
            r_w = 10_000.0 * math.log(p_s / p_prev)
            if abs(r_w) > 0.5 * u[w]:
                return None
            buy_v = math.fsum(tr[2] for tr in replayed[i_prev:end_idx] if tr[3])
            sell_v = math.fsum(tr[2] for tr in replayed[i_prev:end_idx] if not tr[3])
            diff = (sell_v - buy_v) if is_buy else (buy_v - sell_v)
            if diff < k * v[w]:
                return None
            order_d = Decimal(repr(b)) if is_buy else Decimal(repr(a))
            d_d = Decimal(repr(d_bp))
            target_d, stop_d = bp_targets(order_d, Decimal(repr(m)) * d_d, d_d)
            if not _slow_stop_ok(is_buy, order_d, target_d, stop_d):
                return None
            return ("touch", float(order_d), 60, float(target_d), float(stop_d), (diff / v[w]) / k, 0.0)

        if idea == 4:
            return check_idea4(int(choice[0]), choice[1], None)

        if idea == 5:
            return check_idea5(float(choice[0]), float(choice[1]), None, None)

        if idea == 6:
            y, stop_ch = float(choice[0]), str(choice[1])
            if v[60] <= 0.0 or box_p10 is None or box_p10 < 40.0 - 1e-9:
                return None
            ia = bisect.bisect_left(rts, (sec - 14_460) * 1000)
            ib = bisect.bisect_left(rts, (sec - 60) * 1000)
            if ib <= ia:
                return None
            b_prices = [replayed[idx][1] for idx in range(ia, ib)]
            hi_val, lo_val = max(b_prices), min(b_prices)
            width = 10_000.0 * (hi_val - lo_val) / lo_val
            if not _slow_width_ok(b_prices, 40.0) or width > box_p10:
                return None
            i60 = bisect.bisect_left(rts, (sec - 60) * 1000)
            val60 = math.fsum(tr[2] for tr in replayed[i60:end_idx])
            if val60 < k * v[60]:
                return None
            hi_d = Decimal(repr(hi_val))
            lo_d = Decimal(repr(lo_val))
            p_d = Decimal(repr(p_s))
            y_d = Decimal(repr(y))
            with localcontext() as ctx:
                ctx.prec = DEC_PREC
                span = hi_d - lo_d
                if is_buy:
                    if not (p_d >= hi_d + Decimal("0.1") * span):
                        return None
                    order_d = _slow_round_down(hi_d, step_d)
                    target_d = _slow_round_up(hi_d + y_d * span, step_d)
                    st_raw = (hi_d + lo_d) / Decimal(2) if stop_ch == "middle" else lo_d
                    stop_d = _slow_round_down(st_raw, step_d)
                    x_bp = float((p_d - order_d) * 10_000 / p_d)
                else:
                    if not (p_d <= lo_d - Decimal("0.1") * span):
                        return None
                    order_d = _slow_round_up(lo_d, step_d)
                    target_d = _slow_round_down(lo_d - y_d * span, step_d)
                    st_raw = (hi_d + lo_d) / Decimal(2) if stop_ch == "middle" else hi_d
                    stop_d = _slow_round_up(st_raw, step_d)
                    x_bp = float((order_d - p_d) * 10_000 / p_d)
            if not _slow_stop_ok(is_buy, order_d, target_d, stop_d):
                return None
            return ("laid", float(order_d), 1800, float(target_d), float(stop_d), (val60 / v[60]) / k, x_bp)

        if idea == 7:
            p_frac, m = float(choice[0]), float(choice[1])
            if u[900] <= 0.0:
                return None
            fi = bisect.bisect_left(f_times, sec * 1000) - 1
            if fi < 90:
                return None
            r_val = f_rates[fi]
            prior = f_rates[fi - 90 : fi]
            need = round(90 * (1.0 - p_frac))
            i_prev = bisect.bisect_left(rts, (sec - 900) * 1000)
            if i_prev == 0:
                return None
            r900 = 10_000.0 * math.log(p_s / replayed[i_prev - 1][1])
            if is_buy:
                if not (r_val < 0.0 and sum(1 for x in prior if x > r_val) >= need and r900 >= k * u[900]):
                    return None
                order_d = Decimal(repr(b))
                strength = (r900 / u[900]) / k
            else:
                if not (r_val > 0.0 and sum(1 for x in prior if x < r_val) >= need and -r900 >= k * u[900]):
                    return None
                order_d = Decimal(repr(a))
                strength = (-r900 / u[900]) / k
            d_d = Decimal(repr(d_bp))
            target_d, stop_d = bp_targets(order_d, Decimal(repr(m)) * d_d, d_d)
            if not _slow_stop_ok(is_buy, order_d, target_d, stop_d):
                return None
            return ("touch", float(order_d), 60, float(target_d), float(stop_d), strength, 0.0)

        source, t_bp, st_bp = int(choice[0]), int(choice[1]), int(choice[2])
        if source == 5:
            return check_idea5(0.25, 0.0, (t_bp, st_bp), 100.0)
        return check_idea4(t_bp, st_bp, 100.0)

    _ = symbol
    out: list[tuple[int, str, str, float, int, float, float, float, float]] = []
    # Track last true second per side over [s_from - 60, s_to).
    last_true_buy = -(10**18)
    last_true_sell = -(10**18)
    for sec in range(s_from - 60, s_to):
        for is_buy in (True, False):
            res = eval_one(sec, is_buy)
            if res is None:
                continue
            last_t = last_true_buy if is_buy else last_true_sell
            if sec >= s_from and sec - last_t > 60:
                kind, price, rest_s, target, stop, strength, x_bp = res
                out.append((sec, "buy" if is_buy else "sell", kind, price, rest_s, target, stop, strength, x_bp))
            if is_buy:
                last_true_buy = sec
            else:
                last_true_sell = sec
    return out


def _trades_to_chunks(trades: list[tuple[int, int, float, float, bool]]) -> list[tuple[np.ndarray, ...]]:
    if not trades:
        return []
    ids = np.array([tr[0] for tr in trades], dtype=np.int64)
    t_ms = np.array([tr[1] for tr in trades], dtype=np.int64)
    price = np.array([tr[2] for tr in trades], dtype=np.float64)
    qty = np.array([tr[3] for tr in trades], dtype=np.float64)
    maker = np.array([tr[4] for tr in trades], dtype=np.bool_)
    return [(ids, t_ms, price, qty, maker)]


def _build_days(
    trades: list[tuple[int, int, float, float, bool]],
    *,
    n_days: int,
    symbol: str = "BTCUSDT",
    warm_start_s: int = BASE_DAY_S,
) -> list[Day]:
    return list(
        days_from_chunks(
            _trades_to_chunks(trades),
            symbol=symbol,
            warm_start_ms=warm_start_s * 1000,
            end_ms=(warm_start_s + n_days * DAY_S) * 1000,
        )
    )


def _background_trades(
    n_days: int, *, start_s: int = BASE_DAY_S
) -> tuple[list[tuple[int, int, float, float, bool]], int]:
    """Build 4 trades per hour with step 0.01, box width 80 bp, U(3600) ~ 19.98 bp, D = 20 bp."""
    trades: list[tuple[int, int, float, float, bool]] = []
    tid = 1
    for h in range(n_days * 24):
        hs = start_s + h * 3600
        if h % 2 == 0:
            rows = [
                (hs * 1000 + 100_000, 100.00, 1.0, True),
                (hs * 1000 + 200_000, 100.80, 1.0, False),
                (hs * 1000 + 300_000, 100.01, 1.0, False),
                (hs * 1000 + 400_000, 100.00, 1.0, True),
            ]
        else:
            rows = [
                (hs * 1000 + 100_000, 100.80, 1.0, False),
                (hs * 1000 + 200_000, 100.00, 1.0, True),
                (hs * 1000 + 300_000, 100.20, 1.0, False),
                (hs * 1000 + 400_000, 100.20, 1.0, True),
            ]
        for t_ms, px, qty, bm in rows:
            trades.append((tid, t_ms, px, qty, bm))
            tid += 1
    return trades, tid


def _make_rich_stream(
    seed: int,
    *,
    n_background: int = 17,
) -> tuple[list[tuple[int, int, float, float, bool]], list[tuple[int, float]], int]:
    """Build a stream of `n_background + 1` days whose last day fires ideas 3 to 8 on both sides."""
    rng = np.random.default_rng(seed)
    trades, tid = _background_trades(n_background)
    s0 = BASE_DAY_S + n_background * DAY_S

    def add(t_ms: int, px: float, qty: float, bm: bool) -> None:
        nonlocal tid
        trades.append((tid, t_ms, round(float(px), 2), round(float(qty), 4), bm))
        tid += 1

    # Idea 6 long and short (box [100.00, 100.80], width 80 bp, p10 = 80 bp).
    i6_hi = 100.90 + 0.01 * int(rng.integers(0, 5))
    add((s0 + 120) * 1000 + 200, i6_hi, 1.0, False)
    if seed % 2 == 0:
        # Backward timestamp and equal price in the same replay millisecond.
        add((s0 + 120) * 1000 + 150, i6_hi, 0.2, False)
    i6_lo = 99.90 - 0.01 * int(rng.integers(0, 5))
    add((s0 + 121) * 1000 + 200, i6_lo, 1.0, True)

    # Stabilize price at 100.00 with same-ms trades.
    add((s0 + 200) * 1000 + 100, 100.00, 0.01, True)
    add((s0 + 200) * 1000 + 100, 100.01, 0.01, False)
    add((s0 + 200) * 1000 + 100, 100.00, 0.01, True)

    # Idea 3 long (at s0 + 1000) and short (at s0 + 2000).
    q3_l = 4.0 + 0.1 * int(rng.integers(0, 10))
    add((s0 + 999) * 1000 + 100, 100.01, 0.01, False)
    add((s0 + 999) * 1000 + 200, 100.00, q3_l, True)
    q3_s = 4.0 + 0.1 * int(rng.integers(0, 10))
    add((s0 + 1999) * 1000 + 100, 100.00, 0.01, True)
    add((s0 + 1999) * 1000 + 200, 100.01, q3_s, False)

    # Idea 4 + Idea 8 (source 4) long (at s0 + 6000) and short (at s0 + 12000).
    add((s0 + 4800) * 1000 + 100, 101.20, 500.0, False)
    add((s0 + 5900) * 1000 + 100, 100.00, 120.0, True)
    add((s0 + 5999) * 1000 + 500, 100.01, 10.0, False)
    if seed % 3 == 0:
        add((s0 + 5999) * 1000 + 400, 100.01, 0.5, False)

    add((s0 + 10_800) * 1000 + 100, 99.00, 1000.0, True)
    add((s0 + 11_900) * 1000 + 100, 100.20, 240.0, False)
    add((s0 + 11_999) * 1000 + 500, 100.19, 20.0, True)

    # Idea 5 + Idea 8 (source 5) long (at s0 + 17560) and short (at s0 + 23560).
    i5_hi = 102.00 + 0.05 * int(rng.integers(0, 5))
    add((s0 + 17_000) * 1000 + 100, 99.00, 0.1, True)
    add((s0 + 17_500) * 1000 + 100, i5_hi, 0.1, False)
    if seed % 2 == 1:
        add((s0 + 17_500) * 1000 + 50, i5_hi, 0.1, False)

    i5_lo = 98.50 - 0.05 * int(rng.integers(0, 5))
    add((s0 + 23_000) * 1000 + 100, 102.50, 0.1, False)
    add((s0 + 23_500) * 1000 + 100, i5_lo, 0.1, True)

    # Idea 7 long (at s0 + 29996) and short (at s0 + 33996).
    add((s0 + 29_000) * 1000 + 100, 100.00, 0.1, True)
    i7_up = 100.60 + 0.05 * int(rng.integers(0, 5))
    add((s0 + 29_995) * 1000 + 100, i7_up, 0.1, False)
    add((s0 + 33_995) * 1000 + 100, 100.00, 0.1, True)

    # Background funding (91 rates ending at s0) plus extreme negative and positive prints.
    funding: list[tuple[int, float]] = [
        ((s0 - (90 - i) * 28_800) * 1000, -0.00010 + i * (0.00020 / 90.0)) for i in range(91)
    ]
    funding.append(((s0 + 29_500) * 1000, -0.00050))
    funding.append(((s0 + 33_500) * 1000, 0.00050))
    return trades, funding, s0


def _funding_history(funding: list[tuple[int, float]]) -> FundingHistory:
    return FundingHistory(
        times_ms=np.array([ft[0] for ft in funding], dtype=np.int64),
        rates=np.array([ft[1] for ft in funding], dtype=np.float64),
    )


def _blank_day(
    *,
    start_s: int = BASE_DAY_S + 20 * DAY_S,
    symbol: str = "BTCUSDT",
    u: dict[int, float] | None = None,
    v: dict[int, float] | None = None,
    d_bp: float = 20.0,
    step_e8: int = 1_000_000,
    box_widths: np.ndarray | None = None,
    prev_daily: DailyFigures | None = None,
) -> Day:
    return Day(
        symbol=symbol,
        start_s=start_s,
        base_s=start_s - PREFIX_S,
        last_price=np.full(TOTAL_S, 100.0, dtype=np.float64),
        high=np.full(TOTAL_S, np.nan, dtype=np.float64),
        low=np.full(TOTAL_S, np.nan, dtype=np.float64),
        buy_val=np.zeros(TOTAL_S, dtype=np.float64),
        sell_val=np.zeros(TOTAL_S, dtype=np.float64),
        trade_count=np.zeros(TOTAL_S, dtype=np.int64),
        last_buy_price=np.full(TOTAL_S, 100.01, dtype=np.float64),
        last_buy_rt=np.full(TOTAL_S, start_s * 1000 - 1000, dtype=np.int64),
        last_sell_price=np.full(TOTAL_S, 100.00, dtype=np.float64),
        last_sell_rt=np.full(TOTAL_S, start_s * 1000 - 1000, dtype=np.int64),
        last_gap_rt=np.full(TOTAL_S, -1, dtype=np.int64),
        trade_rt=np.empty(0, dtype=np.int64),
        trade_price=np.empty(0, dtype=np.float64),
        trade_value=np.empty(0, dtype=np.float64),
        trade_buyer_crossed=np.empty(0, dtype=np.bool_),
        u=u if u is not None else {120: 10.0, 300: 10.0, 600: 10.0, 900: 10.0, 3600: 20.0},
        v=v if v is not None else {60: 10.0, 120: 10.0, 600: 10.0},
        d_bp=d_bp,
        step_e8=step_e8,
        box_widths=box_widths if box_widths is not None else np.full(720, 80.0, dtype=np.float64),
        flow_fast=np.full(TOTAL_S, np.nan, dtype=np.float64),
        flow_mid=np.full(TOTAL_S, np.nan, dtype=np.float64),
        flow_slow=np.full(TOTAL_S, np.nan, dtype=np.float64),
        prev_daily=prev_daily,
    )


def _assert_signals_match(
    fast: list[Signal],
    slow: list[tuple[int, str, str, float, int, float, float, float, float]],
    *,
    tol: float = 1e-9,
) -> None:
    assert len(fast) == len(slow), f"count mismatch: fast={len(fast)} slow={len(slow)}"
    for fs, sl in zip(fast, slow, strict=True):
        s_sec, side, kind, price, rest_s, target, stop, strength, x_bp = sl
        assert fs.s == s_sec
        assert fs.side == side
        assert fs.kind == kind
        assert fs.rest_s == rest_s
        assert math.isclose(fs.price, price, rel_tol=0.0, abs_tol=tol)
        assert math.isclose(fs.target, target, rel_tol=0.0, abs_tol=tol)
        assert math.isclose(fs.stop, stop, rel_tol=0.0, abs_tol=tol)
        assert math.isclose(fs.strength, strength, rel_tol=tol, abs_tol=tol)
        assert math.isclose(fs.x_bp, x_bp, rel_tol=tol, abs_tol=tol)


def test_fast_matches_slow_on_30_streams_and_all_ideas_fire_both_sides() -> None:
    """Fast and slow implementations agree on 30 streams; ideas 3..8 each fire >= 20 times per side."""
    settings: dict[int, list[tuple[float, tuple[Any, ...]]]] = {
        3: [(1.0, (120, 1.0)), (4.0, (600, 1.5)), (2.0, (120, 1.5)), (3.0, (600, 1.0))],
        4: [(0.10, (30, 30)), (0.40, (50, "D")), (0.20, (50, 30)), (0.30, (30, "D"))],
        5: [(1.0, (0.25, 0.0)), (3.0, (0.40, 0.25)), (2.0, (0.25, 0.25)), (1.5, (0.40, 0.0))],
        6: [(1.0, (1.0, "middle")), (8.0, (1.5, "lower")), (3.0, (1.5, "middle")), (5.0, (1.0, "lower"))],
        7: [(1.0, (0.10, 1.0)), (4.0, (0.20, 1.5)), (2.0, (0.10, 1.5)), (3.0, (0.20, 1.0))],
        8: [
            (1.0, (5, 100, 30)),
            (0.20, (4, 200, 50)),
            (2.0, (5, 300, 50)),
            (0.40, (4, 150, 30)),
        ],
    }
    counts: dict[tuple[int, str], int] = {(idea, side): 0 for idea in range(3, 9) for side in ("buy", "sell")}

    for idx in range(30):
        trades, funding, s0 = _make_rich_stream(68100 + idx)
        day = _build_days(trades, n_days=18)[17]
        fh = _funding_history(funding)
        s_to = s0 + 36_000
        for idea in range(3, 9):
            k_val, choice = settings[idea][idx % len(settings[idea])]
            others = fh if idea == 7 else None
            fast = [sig for sig in signals(day, idea, k_val, choice, others=others) if sig.s < s_to]
            slow = slow_signals(trades, idea, k_val, choice, s0, s_to, funding=funding)
            _assert_signals_match(fast, slow)
            for sig in fast:
                counts[(idea, sig.side)] += 1

    for idea in range(3, 9):
        for side in ("buy", "sell"):
            assert counts[(idea, side)] >= 20, f"idea {idea} {side} fired only {counts[(idea, side)]} times"


def test_no_look_ahead_200_seconds() -> None:
    """Across 12 streams and >= 200 cuts, changing or deleting trades with `rt >= 1000 * s` leaves signals <= `s`."""
    rng = np.random.default_rng(68201)
    labels = ("3", "4", "5", "6", "7", "8-5", "8-4")
    buy_totals: dict[str, int] = dict.fromkeys(labels, 0)
    sell_totals: dict[str, int] = dict.fromkeys(labels, 0)
    n_cuts = 0

    for i in range(12):
        trades, funding, s0 = _make_rich_stream(68200 + i)
        base_day = _build_days(trades, n_days=18)[17]
        base_feats = features(base_day)
        fh = _funding_history(funding)
        s_end = s0 + 36_000
        configs: list[tuple[str, int, float, tuple[Any, ...], Any]] = [
            ("3", 3, 1.0, (120, 1.0), None),
            ("4", 4, 0.20, (30, 30), None),
            ("5", 5, 1.5, (0.25, 0.0), None),
            ("6", 6, 2.0, (1.0, "middle"), None),
            ("7", 7, 1.5, (0.10, 1.0), fh),
            ("8-5", 8, 1.5, (5, 100, 30), None),
            ("8-4", 8, 0.20, (4, 100, 30), None),
        ]
        base_sigs = {
            label: signals(base_day, idea, k_val, choice, others=others, feats=base_feats)
            for label, idea, k_val, choice, others in configs
        }
        sig_secs: set[int] = set()
        for label, _idea, _k_val, _choice, _others in configs:
            in_win = [sig for sig in base_sigs[label] if s0 <= sig.s < s_end]
            for sig in in_win:
                sig_secs.add(sig.s)
                if sig.side == "buy":
                    buy_totals[label] += 1
                else:
                    sell_totals[label] += 1

        rand_secs = [int(x) for x in rng.integers(s0, s_end, size=4)]
        sample_secs = list(dict.fromkeys(sorted(sig_secs) + rand_secs))

        prev_rts: list[int] = []
        mx = -1
        for _tid, t_ms, _px, _qty, _bm in trades:
            mx = t_ms if t_ms > mx else mx
            prev_rts.append(mx)

        for cut_s in sample_secs:
            cut_ms = cut_s * 1000
            kept = [tr for tr, rt in zip(trades, prev_rts, strict=True) if rt < cut_ms]
            mode = n_cuts % 3
            if mode == 1:
                next_id = (kept[-1][0] + 1) if kept else 1
                kept.append((next_id, cut_ms, 500.003, 9999.0, False))
                kept.append((next_id + 1, cut_ms + 50, 10.007, 9999.0, True))
            elif mode == 2:
                next_id = (kept[-1][0] + 1) if kept else 1
                kept.append((next_id, cut_ms, 10.007, 9999.0, True))
                kept.append((next_id + 1, cut_ms + 50, 500.003, 9999.0, False))
            mod_day = _build_days(kept, n_days=18)[17]
            mod_feats = features(mod_day)
            for label, idea, k_val, choice, others in configs:
                orig_up_to = [sig for sig in base_sigs[label] if sig.s <= cut_s]
                mod_up_to = [
                    sig
                    for sig in signals(mod_day, idea, k_val, choice, others=others, feats=mod_feats)
                    if sig.s <= cut_s
                ]
                assert mod_up_to == orig_up_to, f"look-ahead at stream={i} s={cut_s} for idea={label}"
                for sig in orig_up_to:
                    assert fill_chance(sig, mod_day) == fill_chance(sig, base_day), (
                        f"fill_chance look-ahead at stream={i} s={cut_s} sig_s={sig.s} for idea={label}"
                    )
                    assert posting_valid(mod_day, sig.s) == posting_valid(base_day, sig.s), (
                        f"posting_valid look-ahead at stream={i} s={cut_s} sig_s={sig.s} for idea={label}"
                    )
            n_cuts += 1

    assert n_cuts >= 200, f"only {n_cuts} cuts run"
    for label in labels:
        assert buy_totals[label] >= 10, f"idea {label} held only {buy_totals[label]} buys"
        assert sell_totals[label] >= 10, f"idea {label} held only {sell_totals[label]} sells"
        print(f"HELD test_no_look_ahead_200_seconds idea {label} buys {buy_totals[label]} sells {sell_totals[label]}")


def test_no_look_ahead_in_the_value_of_the_last_minute() -> None:
    """A value that knows the trades of its own second fires at 121 on the full stream and not on the shortened one."""
    trades, _funding, s0 = _make_rich_stream(68201)
    cut_s = s0 + 121
    cut_ms = cut_s * 1000

    def keep_before(rows: list[tuple[int, int, float, float, bool]]) -> list[tuple[int, int, float, float, bool]]:
        kept: list[tuple[int, int, float, float, bool]] = []
        mx = -1
        for tr in rows:
            t_ms = tr[1]
            mx = t_ms if t_ms > mx else mx
            if mx < cut_ms:
                kept.append(tr)
        return kept

    # Held first: on the unmodified stream, idea 6 fires exactly one buy at s0 + 121 (full and shortened).
    base_day = _build_days(trades, n_days=18)[17]
    base_up_to = [sig for sig in signals(base_day, 6, 2.0, (1.0, "middle")) if sig.s <= cut_s]
    assert len(base_up_to) == 1
    assert base_up_to[0].side == "buy"
    assert base_up_to[0].s == cut_s
    base_short_day = _build_days(keep_before(trades), n_days=18)[17]
    base_short_up_to = [sig for sig in signals(base_short_day, 6, 2.0, (1.0, "middle")) if sig.s <= cut_s]
    assert base_short_up_to == base_up_to
    print("HELD test_no_look_ahead_in_the_value_of_the_last_minute idea 6 buys 1 sells 0")

    # Replace the buyer at (s0 + 120) * 1000 + 200 with qty 0.01 so val_60 is ~1 USDT, far below k * V(60) (~13.37).
    # The seller of 1.0 at 121.200 is ~100 USDT and would lift val_60 over the line, but it comes after the decision.
    target_ms = (s0 + 120) * 1000 + 200
    mod_trades: list[tuple[int, int, float, float, bool]] = []
    replaced = 0
    for tid, t_ms, px, qty, bm in trades:
        if t_ms == target_ms:
            assert qty == 1.0
            mod_trades.append((tid, t_ms, px, 0.01, bm))
            replaced += 1
        else:
            mod_trades.append((tid, t_ms, px, qty, bm))
    assert replaced == 1

    full_day = _build_days(mod_trades, n_days=18)[17]
    full_up_to = [sig for sig in signals(full_day, 6, 2.0, (1.0, "middle")) if sig.s <= cut_s]
    short_day = _build_days(keep_before(mod_trades), n_days=18)[17]
    short_up_to = [sig for sig in signals(short_day, 6, 2.0, (1.0, "middle")) if sig.s <= cut_s]
    assert short_up_to == full_up_to, "look-ahead in the value of the last minute"
    assert full_up_to == []
    assert short_up_to == []


def test_mirror_symmetry_ideas_3_4_7() -> None:
    """Replacing `p` with `c / p` (keeping value `p * qty` fixed) and flipping sides mirrors ideas 3, 4, and 7."""
    trades, funding, s0 = _make_rich_stream(68300)
    c = 10_000.0
    mirrored_trades: list[tuple[int, int, float, float, bool]] = []
    for tid, t_ms, px, qty, bm in trades:
        m_px = round(c / px, 8)
        m_qty = round((px * qty) / m_px, 8)
        mirrored_trades.append((tid, t_ms, m_px, m_qty, not bm))
    mirrored_funding = [(t_ms, -rate) for t_ms, rate in funding]

    day_orig = _build_days(trades, n_days=18)[17]
    day_mir = _build_days(mirrored_trades, n_days=18)[17]
    fh_orig = _funding_history(funding)
    fh_mir = _funding_history(mirrored_funding)

    for idea, k_val, choice, use_f in (
        (3, 1.5, (120, 1.0), False),
        (4, 0.20, (30, 30), False),
        (7, 1.5, (0.10, 1.0), True),
    ):
        s_orig = [
            sig
            for sig in signals(day_orig, idea, k_val, choice, others=fh_orig if use_f else None)
            if sig.s < s0 + 36_000
        ]
        s_mir = [
            sig
            for sig in signals(day_mir, idea, k_val, choice, others=fh_mir if use_f else None)
            if sig.s < s0 + 36_000
        ]
        assert len(s_orig) >= 2
        assert len(s_orig) == len(s_mir)
        for a, b in zip(s_orig, s_mir, strict=True):
            assert a.s == b.s
            assert a.side != b.side
            assert math.isclose(a.strength, b.strength, rel_tol=1e-6, abs_tol=1e-6)


def test_section1_u_v_d_step_and_roundings() -> None:
    """Hand-worked U, V, D, price step across a step change, and exact Decimal roundings."""
    # Exact Decimal rounding including 0.3 with step 0.1.
    assert round_down(Decimal("0.3"), Decimal("0.1")) == Decimal("0.3")
    assert round_up(Decimal("0.3"), Decimal("0.1")) == Decimal("0.3")
    assert round_down(Decimal("0.35"), Decimal("0.1")) == Decimal("0.3")
    assert round_up(Decimal("0.35"), Decimal("0.1")) == Decimal("0.4")
    tiny_above = Decimal("0.30000000000000000000000000000000000000000000000001")
    assert round_down(tiny_above, Decimal("0.1")) == Decimal("0.3")
    assert round_up(tiny_above, Decimal("0.1")) == Decimal("0.4")

    # Hand-worked 16-day stream for U, V, D, and price step change.
    trades: list[tuple[int, int, float, float, bool]] = []
    tid = 1
    for d in range(16):
        ds = BASE_DAY_S + d * DAY_S
        # One trade per day on step 0.1, except day 7 has 100.05 (step 0.05).
        px = 100.05 if d == 7 else (100.0 if d % 2 == 0 else 101.0)
        trades.append((tid, ds * 1000 + 500, px, 2.0, False))
        tid += 1
    built = _build_days(trades, n_days=16)

    # Day 7 uses days 0..6 (all multiples of 1.00).
    assert built[7].step_e8 == 100_000_000
    # Day 8 includes day 7's 100.05 -> step becomes 0.05.
    assert built[8].step_e8 == 5_000_000
    # Days 9..14 still see day 7 in the prior 7 full days.
    for d in range(9, 15):
        assert built[d].step_e8 == 5_000_000
    # Day 15 looks at days 8..14 -> step returns to 1.00.
    assert built[15].step_e8 == 100_000_000

    # Hand-check V(600) and U(3600) on day 7 (days 0..6: prices 100, 101, 100, 101, 100, 101, 100, qty 2).
    expected_val7 = 2.0 * (4 * 100.0 + 3 * 101.0)
    assert math.isclose(built[7].v[600], expected_val7 / (7 * 144), rel_tol=1e-12)
    assert math.isclose(built[7].v[120], expected_val7 / (7 * 720), rel_tol=1e-12)
    assert math.isclose(built[7].v[60], expected_val7 / (7 * 1440), rel_tol=1e-12)
    # Days 1..6 each have one hourly jump between 100 and 101 (day 0's first window has no P(start)).
    jump = 10_000.0 * math.log(101.0 / 100.0)
    expected_u3600 = math.sqrt((6 * jump * jump) / (7 * 24))
    assert math.isclose(built[7].u[3600], expected_u3600, rel_tol=1e-12)
    expected_u600 = math.sqrt((6 * jump * jump) / (7 * 144))
    assert math.isclose(built[7].u[600], expected_u600, rel_tol=1e-12)
    assert math.isclose(built[7].d_bp, min(60.0, max(20.0, expected_u600)), rel_tol=1e-12)

    # Check D clamping above 60 bp.
    big_trades: list[tuple[int, int, float, float, bool]] = []
    tid = 1
    for d in range(8):
        for h in range(24):
            hs = BASE_DAY_S + d * DAY_S + h * 3600
            px = 100.0 if (d * 24 + h) % 2 == 0 else 105.0
            big_trades.append((tid, hs * 1000 + 500, px, 1.0, False))
            tid += 1
    big_day7 = _build_days(big_trades, n_days=8)[7]
    assert big_day7.u[600] > 60.0
    assert big_day7.d_bp == 60.0


def test_stop_20bp_boundary() -> None:
    """Stop of exactly 20.000 bp counts; stop of 19.999 bp does not (idea 6, middle stop)."""
    s0 = BASE_DAY_S + 20 * DAY_S
    for lower_px, expect_fire in ((99_600.00, True), (99_600.02, False)):
        day = _blank_day(start_s=s0, v={60: 1.0, 120: 1.0, 600: 1.0}, step_e8=1_000_000, box_widths=np.full(720, 50.0))
        s = s0 + 500
        i = s - day.base_s
        day.high[i - 10_000] = 100_000.00
        day.low[i - 10_000] = 100_000.00
        day.high[i - 9_000] = lower_px
        day.low[i - 9_000] = lower_px
        day.buy_val[i - 10] = 100.0
        day.last_price[i - 1 :] = 100_050.00
        day.last_buy_price[i - 1 :] = 100_050.00
        day.last_buy_rt[i - 1 :] = (s - 1) * 1000
        day.last_sell_price[i - 1 :] = 100_049.99
        day.last_sell_rt[i - 1 :] = (s - 1) * 1000
        got = [sig for sig in signals(day, 6, 1.0, (1.0, "middle")) if sig.s == s and sig.side == "buy"]
        assert (len(got) == 1) is expect_fire


def test_idea5_edge_cases() -> None:
    """Idea 5: HIGH twice in window, HIGH as first trade, HIGH 59s vs 60s old."""
    s0 = BASE_DAY_S + 20 * DAY_S
    s = s0 + 4000

    def run_case(rows: list[tuple[int, float, bool]]) -> list[Signal]:
        trades = [(idx + 1, t_ms, px, 1.0, bm) for idx, (t_ms, px, bm) in enumerate(rows)]
        day = _blank_day(start_s=s0, u={120: 10.0, 300: 10.0, 600: 10.0, 900: 10.0, 3600: 20.0})
        i = s - day.base_s
        for t_ms, px, _bm in rows:
            sec_i = (t_ms // 1000) - day.base_s
            cur_h = day.high[sec_i]
            cur_l = day.low[sec_i]
            day.high[sec_i] = px if not math.isfinite(cur_h) else max(float(cur_h), px)
            day.low[sec_i] = px if not math.isfinite(cur_l) else min(float(cur_l), px)
        day.last_price[i - 1 :] = rows[-1][1]
        day.last_buy_price[:] = 102.00
        day.last_buy_rt[:] = (s - 10) * 1000
        day.last_sell_price[:] = 99.00
        day.last_sell_rt[:] = (s - 10) * 1000
        rt_arr = np.array([tr[1] for tr in trades], dtype=np.int64)
        px_arr = np.array([tr[2] for tr in trades], dtype=np.float64)
        val_arr = px_arr.copy()
        bc_arr = np.array([not tr[4] for tr in trades], dtype=np.bool_)
        day = Day(
            symbol=day.symbol,
            start_s=day.start_s,
            base_s=day.base_s,
            last_price=day.last_price,
            high=day.high,
            low=day.low,
            buy_val=day.buy_val,
            sell_val=day.sell_val,
            trade_count=day.trade_count,
            last_buy_price=day.last_buy_price,
            last_buy_rt=day.last_buy_rt,
            last_sell_price=day.last_sell_price,
            last_sell_rt=day.last_sell_rt,
            last_gap_rt=day.last_gap_rt,
            trade_rt=rt_arr,
            trade_price=px_arr,
            trade_value=val_arr,
            trade_buyer_crossed=bc_arr,
            u=day.u,
            v=day.v,
            d_bp=day.d_bp,
            step_e8=day.step_e8,
            box_widths=day.box_widths,
            flow_fast=day.flow_fast,
            flow_mid=day.flow_mid,
            flow_slow=day.flow_slow,
        )
        return [sig for sig in signals(day, 5, 1.0, (0.25, 0.0)) if sig.s == s and sig.side == "buy"]

    # HIGH twice: low sits between the two HIGH prints -> last HIGH sees the low before it.
    twice_rows = [
        ((s - 200) * 1000, 102.0, False),
        ((s - 150) * 1000, 99.0, True),
        ((s - 60) * 1000, 102.0, False),
    ]
    assert len(run_case(twice_rows)) == 1
    # HIGH only as the first trade -> no trade before it.
    assert len(run_case([((s - 200) * 1000, 102.0, False), ((s - 100) * 1000, 99.0, True)])) == 0
    # HIGH 59 seconds old -> does not fire.
    assert len(run_case([((s - 200) * 1000, 99.0, True), ((s - 59) * 1000, 102.0, False)])) == 0
    # HIGH 60 seconds old -> fires.
    assert len(run_case([((s - 200) * 1000, 99.0, True), ((s - 60) * 1000, 102.0, False)])) == 1


def test_idea6_box_count_and_40bp_edge() -> None:
    """Idea 6: 359 vs 360 valid boxes, width edge at 40.0 vs 39.9 bp, breakout 0.05 vs 0.10, and p10 vs p20."""
    s0 = BASE_DAY_S + 20 * DAY_S
    s = s0 + 500

    def run_box(
        n_boxes: int,
        lower_px: float,
        upper_px: float,
        step_e8: int = 1_000_000,
        *,
        above_frac: float = 0.2,
        box_widths: np.ndarray | None = None,
    ) -> list[Signal]:
        if box_widths is None:
            bw = np.full(720, np.nan, dtype=np.float64)
            bw[:n_boxes] = 80.0
        else:
            bw = box_widths
        day = _blank_day(start_s=s0, v={60: 1.0, 120: 1.0, 600: 1.0}, step_e8=step_e8, box_widths=bw)
        i = s - day.base_s
        day.high[i - 10_000] = upper_px
        day.low[i - 10_000] = upper_px
        day.high[i - 9_000] = lower_px
        day.low[i - 9_000] = lower_px
        day.buy_val[i - 10] = 50.0
        p_above = upper_px + above_frac * (upper_px - lower_px)
        day.last_price[i - 1 :] = p_above
        day.last_buy_price[i - 1 :] = p_above
        day.last_buy_rt[i - 1 :] = (s - 1) * 1000
        day.last_sell_price[i - 1 :] = lower_px
        day.last_sell_rt[i - 1 :] = (s - 1) * 1000
        return [sig for sig in signals(day, 6, 1.0, (1.0, "lower")) if sig.s == s and sig.side == "buy"]

    assert len(run_box(359, 100.00, 100.80)) == 0
    assert len(run_box(360, 100.00, 100.80)) == 1
    assert len(run_box(360, 1000.00, 1004.00)) == 1
    assert len(run_box(360, 1000.00, 1003.99)) == 0

    # Breakout threshold is exact in int64: 10 * p >= 10 * hi + (hi - lo).
    # Box [100.00, 100.80]: span = 80_000_000, threshold = 100_880_000_000.
    # above_frac=0.05 -> p_above = 100.84 -> 10 * p = 100_840_000_000 < 100_880_000_000 -> no signal.
    # above_frac=0.10 -> p_above rounds in float to ~100.88, and np.rint(p_above * 1e8) gives exact
    # 10_088_000_000 -> 10 * p == 100_880_000_000 -> one signal.
    assert len(run_box(360, 100.00, 100.80, above_frac=0.05)) == 0
    assert len(run_box(360, 100.00, 100.80, above_frac=0.1)) == 1

    # 720 boxes: 108 at 60 bp (indices 0..107) and 612 at 80 bp (indices 108..719).
    # Linear 10th percentile index is 0.10 * 719 = 71.9 -> p10 = 60.0 bp (20th index 143.8 -> p20 = 80.0 bp).
    # Box [100.00, 100.70]: width ~ 70 bp > 60 bp -> no signal (would pass if p20 = 80 bp were used).
    # Box [100.00, 100.60]: fl(100.60) rounds down by 0.4 * 2^-46, so float64 box_width_bp =
    # 10_000.0 * (100.60 - 100.00) / 100.00 is not exact 60.0, it is ~59.99999999999944 (79 ULPs below 60.0),
    # which is on the passing side of width_bp <= p10 (60.0) beyond doubt -> one signal.
    bw_p10 = np.array([60.0] * 108 + [80.0] * 612, dtype=np.float64)
    assert len(run_box(720, 100.00, 100.70, box_widths=bw_p10)) == 0
    assert len(run_box(720, 100.00, 100.60, box_widths=bw_p10)) == 1


def test_idea7_rank_boundaries() -> None:
    """Idea 7: 90 identical rates fail, 80 strictly below fails for p=0.10, 81 strictly below passes."""
    s0 = BASE_DAY_S + 20 * DAY_S
    s = s0 + 1000
    day = _blank_day(start_s=s0, u={120: 10.0, 300: 10.0, 600: 10.0, 900: 10.0, 3600: 20.0})
    i = s - day.base_s
    day.last_price[: i - 1] = 100.00
    day.last_price[i - 1 :] = 99.80
    day.last_buy_price[:] = 99.81
    day.last_sell_price[:] = 99.80
    day.last_buy_rt[:] = (s - 1) * 1000
    day.last_sell_rt[:] = (s - 1) * 1000

    def make_funding(n_below: int) -> FundingHistory:
        rates = [0.00005] * n_below + [0.00010] * (90 - n_below) + [0.00010]
        times = [(s - 10 - (90 - k) * 28_800) * 1000 for k in range(91)]
        return FundingHistory(times_ms=np.array(times, dtype=np.int64), rates=np.array(rates, dtype=np.float64))

    assert len([sig for sig in signals(day, 7, 1.0, (0.10, 1.0), others=make_funding(0)) if sig.s == s]) == 0
    assert len([sig for sig in signals(day, 7, 1.0, (0.10, 1.0), others=make_funding(80)) if sig.s == s]) == 0
    got81 = [sig for sig in signals(day, 7, 1.0, (0.10, 1.0), others=make_funding(81)) if sig.s == s]
    assert len(got81) == 1 and got81[0].side == "sell"


def test_idea6_40bp_exact_edge() -> None:
    """Exact 40 bp box at 5.00/5.02 passes (despite float 39.99999999999915); just below fails."""
    s0 = BASE_DAY_S + 20 * DAY_S
    s = s0 + 500
    assert 10_000.0 * (5.02 - 5.00) / 5.00 < 40.0
    assert _slow_width_ok([5.00, 5.02], 40.0) is True
    assert _slow_width_ok([5.00, 5.01999999], 40.0) is False

    def run_exact(lower_px: float, upper_px: float, p10_val: float) -> list[Signal]:
        bw = np.full(720, p10_val, dtype=np.float64)
        day = _blank_day(start_s=s0, v={60: 1.0, 120: 1.0, 600: 1.0}, step_e8=1, box_widths=bw)
        i = s - day.base_s
        day.high[i - 10_000] = upper_px
        day.low[i - 10_000] = upper_px
        day.high[i - 9_000] = lower_px
        day.low[i - 9_000] = lower_px
        day.buy_val[i - 10] = 50.0
        p_above = 5.03
        day.last_price[: i - 1] = lower_px
        day.last_price[i - 1 :] = p_above
        day.last_buy_price[i - 1 :] = p_above
        day.last_buy_rt[i - 1 :] = (s - 1) * 1000
        day.last_sell_price[i - 1 :] = lower_px
        day.last_sell_rt[i - 1 :] = (s - 1) * 1000
        return [sig for sig in signals(day, 6, 1.0, (1.0, "lower")) if sig.s == s and sig.side == "buy"]

    p10_502 = 10_000.0 * (5.02 - 5.00) / 5.00
    assert len(run_exact(5.00, 5.02, p10_502)) == 1
    assert len(run_exact(5.00, 5.01999999, 80.0)) == 0


def test_idea8_100bp_exact_edge() -> None:
    """Exact 100 bp window at 3.00/3.03 passes (despite float < 100); just below fails."""
    s0 = BASE_DAY_S + 20 * DAY_S
    s = s0 + 4000
    assert 10_000.0 * (3.03 - 3.00) / 3.00 < 100.0
    assert _slow_width_ok([3.00, 3.03], 100.0) is True
    assert _slow_width_ok([3.00, 3.02999999], 100.0) is False

    def run_i8(lo_px: float, hi_px: float) -> list[Signal]:
        day = _blank_day(
            start_s=s0,
            u={120: 10.0, 300: 10.0, 600: 10.0, 900: 10.0, 3600: 20.0},
            step_e8=1,
        )
        i = s - day.base_s
        day.high[i - 200] = lo_px
        day.low[i - 200] = lo_px
        day.high[i - 60] = hi_px
        day.low[i - 60] = hi_px
        day.last_price[: i - 1] = lo_px
        day.last_price[i - 1 :] = hi_px
        day.last_buy_price[:] = hi_px
        day.last_buy_rt[:] = (s - 60) * 1000
        day.last_sell_price[:] = lo_px
        day.last_sell_rt[:] = (s - 200) * 1000
        rt_arr = np.array([(s - 200) * 1000, (s - 60) * 1000], dtype=np.int64)
        px_arr = np.array([lo_px, hi_px], dtype=np.float64)
        val_arr = px_arr.copy()
        bc_arr = np.array([False, True], dtype=np.bool_)
        day = Day(
            symbol=day.symbol,
            start_s=day.start_s,
            base_s=day.base_s,
            last_price=day.last_price,
            high=day.high,
            low=day.low,
            buy_val=day.buy_val,
            sell_val=day.sell_val,
            trade_count=day.trade_count,
            last_buy_price=day.last_buy_price,
            last_buy_rt=day.last_buy_rt,
            last_sell_price=day.last_sell_price,
            last_sell_rt=day.last_sell_rt,
            last_gap_rt=day.last_gap_rt,
            trade_rt=rt_arr,
            trade_price=px_arr,
            trade_value=val_arr,
            trade_buyer_crossed=bc_arr,
            u=day.u,
            v=day.v,
            d_bp=day.d_bp,
            step_e8=day.step_e8,
            box_widths=day.box_widths,
            flow_fast=day.flow_fast,
            flow_mid=day.flow_mid,
            flow_slow=day.flow_slow,
        )
        return [sig for sig in signals(day, 8, 1.0, (5, 100, 30)) if sig.s == s and sig.side == "buy"]

    assert len(run_i8(3.00, 3.03)) == 1
    assert len(run_i8(3.00, 3.02999999)) == 0


def test_idea4_two_day_silence() -> None:
    """Idea 4 handles a full two-day silence without inf/crash and fires cleanly afterward."""
    trades: list[tuple[int, int, float, float, bool]] = []
    tid = 1
    # Days 0..6 establish step 0.01 and valid daily figures from day 7 onward.
    for d in range(7):
        ds = BASE_DAY_S + d * DAY_S
        trades.append((tid, (ds + 100) * 1000, 100.00, 5.0, True))
        tid += 1
        trades.append((tid, (ds + 200) * 1000, 100.01, 5.0, False))
        tid += 1
    # Day 7 has trades; days 8 and 9 are completely silent.
    d7 = BASE_DAY_S + 7 * DAY_S
    trades.append((tid, (d7 + 100) * 1000, 100.00, 5.0, True))
    tid += 1
    trades.append((tid, (d7 + 200) * 1000, 100.01, 5.0, False))
    tid += 1
    # Day 10: slow buy (50,600), middle sell (12,000), fast buy flip (1,000.1) at s0 + 1299.5 -> fires at s0 + 1300.
    # Extra buy (100.01) at s0 + 1400 finds fast_prev still > 0 (~+0.39, both prior trades faded by exp(-100/30)),
    # while slow ~ +0.52 and mid ~ -0.61 still pass; without requiring fast_prev < 0, s0 + 1401 would fire too.
    s0 = BASE_DAY_S + 10 * DAY_S
    trades.append((tid, (s0 + 100) * 1000, 101.20, 500.0, False))
    tid += 1
    trades.append((tid, (s0 + 1200) * 1000, 100.00, 120.0, True))
    tid += 1
    trades.append((tid, (s0 + 1299) * 1000 + 500, 100.01, 10.0, False))
    tid += 1
    trades.append((tid, (s0 + 1400) * 1000, 100.01, 1.0, False))
    tid += 1

    built = _build_days(trades, n_days=11)
    assert built[10].step_e8 == 1_000_000
    # No signals during the two silent days, and no infinities in any fading flow.
    for d in (8, 9):
        assert not np.any(np.isinf(built[d].flow_fast))
        assert not np.any(np.isinf(built[d].flow_mid))
        assert not np.any(np.isinf(built[d].flow_slow))
        assert signals(built[d], 4, 0.10, (30, 30)) == []
    # Fast flow right after the fresh sell on day 10 recovers cleanly to -1.0.
    i_after = (s0 + 1201) - built[10].base_s
    assert math.isclose(float(built[10].flow_fast[i_after]), -1.0, abs_tol=1e-9)
    # Only s0 + 1300 fires a buy on day 10 (at 1401 fast_prev is already > 0, so nothing turns).
    # At 1300: fast_now ~ (983.57 - 428.09) / (983.57 + 428.09) ~ +0.39, mid ~ -0.63, slow ~ +0.52.
    # At 1401: fast_prev ~ +0.39 (not < 0), mid ~ -0.61, slow ~ +0.52, cooldown elapsed (1401 - 1300 = 101 > 60).
    buys = [sig.s for sig in signals(built[10], 4, 0.10, (30, 30)) if sig.side == "buy"]
    assert buys == [s0 + 1300]


def test_missing_trade_id_sets_gap_and_refuses_posting_for_10s() -> None:
    """A missing trade id sets last_gap_rt and refuses posting for 10 seconds after it."""
    s0 = BASE_DAY_S
    trades: list[tuple[int, int, float, float, bool]] = [
        (1, (s0 + 90) * 1000, 100.00, 1.0, True),
        (2, (s0 + 90) * 1000, 100.01, 1.0, False),
        # Trade id 3 is missing -> gap flag at rt = (s0 + 100) * 1000.
        (4, (s0 + 100) * 1000, 100.00, 1.0, True),
        (5, (s0 + 100) * 1000 + 100, 100.01, 1.0, False),
        (6, (s0 + 105) * 1000, 100.00, 1.0, True),
        (7, (s0 + 105) * 1000 + 100, 100.01, 1.0, False),
        (8, (s0 + 109) * 1000, 100.00, 1.0, True),
        (9, (s0 + 109) * 1000 + 100, 100.01, 1.0, False),
        (10, (s0 + 110) * 1000, 100.00, 1.0, True),
        (11, (s0 + 110) * 1000 + 100, 100.01, 1.0, False),
    ]
    day = _build_days(trades, n_days=1)[0]
    j_before = (s0 + 100) - day.base_s - 1
    j_after = (s0 + 101) - day.base_s - 1
    assert int(day.last_gap_rt[j_before]) == -1
    assert posting_valid(day, s0 + 100) is True
    assert int(day.last_gap_rt[j_after]) == (s0 + 100) * 1000
    for sec in range(s0 + 101, s0 + 111):
        assert posting_valid(day, sec) is False
    assert posting_valid(day, s0 + 111) is True


def test_part_files_guards_and_no_check_opens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """LOOK never returns or opens 2024-04 or later; CHECK without allow_check=True is refused."""
    for year in (2023, 2024):
        for month in range(1, 13):
            (tmp_path / f"BTCUSDT-aggTrades-{year:04d}-{month:02d}.parquet").write_bytes(b"")
            (tmp_path / f"BTCUSDT-aggTrades-{year:04d}-{month:02d}.json").write_text("{}", encoding="utf-8")

    opened: list[str] = []
    real_path_open = Path.open
    real_open = builtins.open

    def track_path_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(self))
        return real_path_open(self, *args, **kwargs)

    def track_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track_path_open)
    monkeypatch.setattr(builtins, "open", track_open)

    look_paths = part_files(tmp_path, "BTCUSDT", LOOK)
    assert len(look_paths) == 15
    assert all("2024-04" not in p.name and "2024-12" not in p.name for p in look_paths)
    assert opened == []

    with pytest.raises(PartClosedError):
        part_files(tmp_path, "BTCUSDT", CHECK)

    check_paths = part_files(tmp_path, "BTCUSDT", CHECK, allow_check=True)
    assert len(check_paths) == 10
    assert check_paths[0].name == "BTCUSDT-aggTrades-2024-03.parquet"
    assert check_paths[-1].name == "BTCUSDT-aggTrades-2024-12.parquet"


def test_cooldown_59_and_60_seconds_including_midnight() -> None:
    """Rule true again after 59 false seconds is suppressed; after 60 false seconds fires (including midnight)."""
    s0 = BASE_DAY_S + 20 * DAY_S
    u_map = {120: 10.0, 300: 10.0, 600: 10.0, 900: 10.0, 3600: 20.0}
    v_map = {60: 10.0, 120: 10.0, 600: 10.0}
    prev_daily = DailyFigures(u=u_map, v=v_map, d_bp=20.0, step_e8=1_000_000, box_widths=np.full(720, 80.0))
    rates = np.array([0.00010] * 90 + [-0.00050], dtype=np.float64)
    times = np.array([(s0 - 5000 - (90 - k) * 28_800) * 1000 for k in range(91)], dtype=np.int64)
    fh = FundingHistory(times_ms=times, rates=rates)

    def run_midnight(re_fire_s: int, *, prev: DailyFigures | None = prev_daily) -> list[int]:
        day = _blank_day(start_s=s0, u=u_map, v=v_map, prev_daily=prev)
        day.last_price[:] = 100.00
        # True at s0 - 1 (last trade before s0 - 1 is 100.20, while s0 - 901 is 100.00).
        i_prev = (s0 - 1) - day.base_s - 1
        day.last_price[i_prev] = 100.20
        # False for [s0, re_fire_s), true again at re_fire_s.
        day.last_price[re_fire_s - day.base_s - 1] = 100.20
        day.last_buy_price[:] = 100.21
        day.last_sell_price[:] = 100.20
        day.last_buy_rt[:] = (s0 - 1) * 1000
        day.last_sell_rt[:] = (s0 - 1) * 1000
        return [sig.s for sig in signals(day, 7, 1.0, (0.10, 1.0), others=fh) if sig.side == "buy"]

    # 59 false seconds (s0 .. s0 + 58): suppressed at s0 + 59.
    assert (s0 + 59) not in run_midnight(s0 + 59)
    # 60 false seconds (s0 .. s0 + 59): fires at s0 + 60.
    assert (s0 + 60) in run_midnight(s0 + 60)
    # With prev_daily u[900] = 100.0, the 19.98 bp move at s0 - 1 is below k * 100.0 = 100 bp, so
    # s0 - 1 is not true by the previous day's figures (rule 5 of section 1) and s0 + 59 fires.
    prev_high_u = DailyFigures(
        u={**u_map, 900: 100.0}, v=v_map, d_bp=20.0, step_e8=1_000_000, box_widths=np.full(720, 80.0)
    )
    assert (s0 + 59) in run_midnight(s0 + 59, prev=prev_high_u)

    # Inside the day: true at s0 + 1000, false for 59s -> suppressed at s0 + 1060; false for 60s -> fires at s0 + 1061.
    day_in = _blank_day(start_s=s0, u=u_map, v=v_map, prev_daily=prev_daily)
    day_in.last_price[:] = 100.00
    day_in.last_price[(s0 + 1000) - day_in.base_s - 1] = 100.20
    day_in.last_price[(s0 + 1060) - day_in.base_s - 1] = 100.20
    day_in.last_price[(s0 + 2000) - day_in.base_s - 1] = 100.20
    day_in.last_price[(s0 + 2061) - day_in.base_s - 1] = 100.20
    day_in.last_buy_price[:] = 100.21
    day_in.last_sell_price[:] = 100.20
    day_in.last_buy_rt[:] = s0 * 1000
    day_in.last_sell_rt[:] = s0 * 1000
    got_in = [sig.s for sig in signals(day_in, 7, 1.0, (0.10, 1.0), others=fh) if sig.side == "buy"]
    assert got_in == [s0 + 1000, s0 + 2000, s0 + 2061]


def test_on_hold_posting_valid_and_fill_chance() -> None:
    """Ideas 1 and 2 are active (the exact rules of the search).

    OnHoldError stays; posting_valid and fill_chance follow the rules.
    """
    day = _blank_day()
    assert IDEAS[1].on_hold is False
    assert IDEAS[2].on_hold is False
    assert IDEAS[8].choices[0] == ("source", (5, 1))
    assert IDEA8_STAND_IN == 4
    assert issubclass(OnHoldError, Exception)
    assert {num: IDEAS[num].name for num in range(1, 9)} == {
        1: "flush",
        2: "alone",
        3: "absorbed",
        4: "three_clocks",
        5: "pullback",
        6: "quiet_box",
        7: "crowded_side",
        8: "quick_close",
    }
    # Ideas 1, 2, and 8 source 1 require CrossCoin.
    with pytest.raises(ValueError):
        signals(day, 1, 3.0, (1.0 / 3.0, 0.10))
    with pytest.raises(ValueError):
        signals(day, 2, 3.0, (1.0 / 3.0, 0.10))
    with pytest.raises(ValueError):
        signals(day, 8, 3.0, (1, 100, 30))
    # Source 2 is not allowed for idea 8; stand-in source 4 is allowed.
    with pytest.raises(ValueError):
        signals(day, 8, 3.0, (2, 100, 30))
    assert signals(day, 8, 0.20, (IDEA8_STAND_IN, 100, 30)) == []

    s = day.start_s + 100
    j = s - day.base_s - 1
    day.last_buy_rt[j] = (s - 10) * 1000
    day.last_sell_rt[j] = (s - 10) * 1000
    day.last_buy_price[j] = 100.01
    day.last_sell_price[j] = 100.00
    day.last_gap_rt[j] = (s - 11) * 1000
    assert posting_valid(day, s) is True
    day.last_gap_rt[j] = (s - 10) * 1000
    assert posting_valid(day, s) is False
    day.last_gap_rt[j] = -1
    day.last_sell_price[j] = 100.01
    assert posting_valid(day, s) is False
    day.last_sell_price[j] = 100.00
    day.last_buy_rt[j] = (s - 10) * 1000 - 1
    assert posting_valid(day, s) is False

    touch_sig = Signal("BTCUSDT", "buy", s, "touch", 100.0, 60, 101.0, 99.0, 1.0, 0.0)
    assert fill_chance(touch_sig, day) == 0.73

    z = day.u[3600] * math.sqrt(900.0 / 3600.0)
    laid_sig = Signal("BTCUSDT", "buy", s, "laid", 100.0, 900, 101.0, 99.0, 1.0, z)
    expected = min(0.73, 2.0 * (1.0 - 0.5 * (1.0 + math.erf(1.0 / math.sqrt(2.0)))))
    assert math.isclose(fill_chance(laid_sig, day), expected, rel_tol=1e-12)

    zero_u_day = _blank_day(u={120: 0.0, 300: 0.0, 600: 0.0, 900: 0.0, 3600: 0.0})
    assert fill_chance(laid_sig, zero_u_day) == 0.0


def test_touch_price_not_rounded_when_step_finer_than_daily_step() -> None:
    """When the price step gets finer during the week, a touch order keeps its printed price."""
    trades: list[tuple[int, int, float, float, bool]] = []
    tid = 1
    for d in range(7):
        ds = BASE_DAY_S + d * DAY_S
        px = 100.00 if d % 2 == 0 else 100.20
        trades.append((tid, ds * 1000 + 500, px, 1.0, d % 2 == 0))
        tid += 1
        if d == 0:
            trades.append((tid, ds * 1000 + 600, 100.10, 1.0, False))
            tid += 1
    s0 = BASE_DAY_S + 7 * DAY_S
    # Day 7 introduces finer prices (0.01 step) while daily step from days 0..6 is still 0.10.
    trades.append((tid, (s0 + 999) * 1000 + 100, 100.03, 1.0, True))
    tid += 1
    trades.append((tid, (s0 + 999) * 1000 + 200, 100.23, 1.0, False))
    tid += 1
    trades.append((tid, (s0 + 2999) * 1000 + 100, 100.07, 1.0, False))
    tid += 1
    trades.append((tid, (s0 + 2999) * 1000 + 200, 99.87, 1.0, True))

    day7 = _build_days(trades, n_days=8)[7]
    assert day7.step_e8 == 10_000_000

    funding_buy = [(int((s0 - (90 - idx) * 28_800) * 1000), 0.00010) for idx in range(90)]
    funding_buy.append(((s0 + 500) * 1000, -0.00050))
    got_buy = [
        sig for sig in signals(day7, 7, 1.0, (0.10, 1.0), others=_funding_history(funding_buy)) if sig.s == s0 + 1000
    ]
    assert len(got_buy) == 1
    assert got_buy[0].side == "buy"
    assert got_buy[0].kind == "touch"
    assert got_buy[0].price == 100.03
    assert got_buy[0].target == 100.30
    assert got_buy[0].stop == 99.80

    funding_sell = [(int((s0 - (90 - idx) * 28_800) * 1000), -0.00010) for idx in range(90)]
    funding_sell.append(((s0 + 2500) * 1000, 0.00050))
    got_sell = [
        sig for sig in signals(day7, 7, 1.0, (0.10, 1.0), others=_funding_history(funding_sell)) if sig.s == s0 + 3000
    ]
    assert len(got_sell) == 1
    assert got_sell[0].side == "sell"
    assert got_sell[0].kind == "touch"
    assert got_sell[0].price == 100.07
    assert got_sell[0].target == 99.80
    assert got_sell[0].stop == 100.30


def _make_tricky_idea5_stream(seed: int, shift: float) -> tuple[list[tuple[int, int, float, float, bool]], int]:
    """Build a 9-day stream whose day 8 tests idea 5 with equal prices, repeating highs, and intra-second lows."""
    rng = np.random.default_rng(seed)
    trades, tid = _background_trades(8)
    s0 = BASE_DAY_S + 8 * DAY_S

    def add(sec_off: int, ms: int, px: float, qty: float, bm: bool) -> None:
        nonlocal tid
        trades.append((tid, (s0 + sec_off) * 1000 + ms, round(float(px) + shift, 2), round(float(qty), 4), bm))
        tid += 1

    # Seconds 100..199 stay strictly within [99.80, 100.80] + shift.
    add(100, 100, 100.00, 0.5, True)
    add(100, 200, 100.80, 0.5, False)
    add(100, 150, 100.80, 0.5, False)
    early_grid = np.array([99.80, 100.00, 100.20, 100.40, 100.60, 100.80])
    mid_grid = np.array([99.80, 100.00, 100.20, 100.50, 100.80, 101.00])
    late_grid = np.array([99.50, 99.60, 99.80, 100.00, 100.30, 100.60, 100.80])

    for off in range(101, 550):
        if off == 200:
            # LOW (99.70) before HIGH (101.20) AND even lower (99.40) after HIGH inside the same second.
            add(off, 100, 99.70, 0.5, True)
            add(off, 250, 101.20, 0.5, False)
            add(off, 220, 101.20, 0.5, False)
            add(off, 400, 99.40, 0.5, True)
            continue
        if off == 265:
            # Repeat the exact HIGH (101.20) inside one second with a low between the two prints.
            add(off, 100, 101.20, 0.5, False)
            add(off, 200, 99.60, 0.5, True)
            add(off, 300, 101.20, 0.5, False)
            continue
        if off == 350:
            # Short mirror: HIGH (101.30) before LOW (99.10) AND even higher (101.50) after LOW in the same second.
            add(off, 100, 101.30, 0.5, False)
            add(off, 250, 99.10, 0.5, True)
            add(off, 400, 101.50, 0.5, False)
            continue
        if off == 430:
            # Repeat the exact LOW (99.10) inside one second with a high between the two prints.
            add(off, 100, 99.10, 0.5, True)
            add(off, 200, 100.90, 0.5, False)
            add(off, 300, 99.10, 0.5, True)
            continue
        if rng.random() < 0.10:
            continue
        grid = early_grid if off < 200 else (mid_grid if off < 350 else late_grid)
        n_tr = int(rng.integers(2, 7))
        for _ in range(n_tr):
            ms = int(rng.integers(0, 1000))
            px = float(grid[int(rng.integers(0, len(grid)))])
            bm = bool(rng.integers(0, 2))
            add(off, ms, px, float(rng.uniform(0.1, 1.0)), bm)
    return trades, s0


def test_idea5_matches_slow_on_10_tricky_streams_k1() -> None:
    """Idea 5 matches slow_signals on 10 dense tricky streams with k=1 where most seconds are candidates."""
    choices = [(0.25, 0.0), (0.25, 0.25), (0.40, 0.0), (0.40, 0.25)]
    buy_hits = 0
    sell_hits = 0
    for idx in range(10):
        shift = round(0.05 * (idx - 5), 2)
        trades, s0 = _make_tricky_idea5_stream(68400 + idx, shift)
        day = _build_days(trades, n_days=9)[8]
        feats = features(day)
        s_to = s0 + 550

        # Confirm most seconds in [s0 + 160, s0 + 550) are candidates at k=1.
        f0 = 60 + 160
        f1 = 60 + 550
        w_hi = feats.win3600_hi[f0:f1]
        w_lo = feats.win3600_lo[f0:f1]
        valid = feats.win3600_has[f0:f1] & (w_hi > w_lo)
        cand_frac = float(np.mean(valid & (10_000.0 * np.log(w_hi / w_lo) >= day.u[3600])))
        assert cand_frac > 0.8

        choice = choices[idx % len(choices)]
        fast = [sig for sig in signals(day, 5, 1.0, choice, feats=feats) if sig.s < s_to]
        slow = slow_signals(trades, 5, 1.0, choice, s0, s_to)
        _assert_signals_match(fast, slow)
        for sig in fast:
            if sig.side == "buy":
                buy_hits += 1
            else:
                sell_hits += 1
    assert buy_hits > 0
    assert sell_hits > 0


def test_features_called_once_over_20_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """`features(day)` is invoked once when reused across all 20 settings of idea 5."""
    day = _blank_day()
    real_features = searchsignals_mod.features
    calls = 0

    def counting_features(arg: Day) -> Any:
        nonlocal calls
        calls += 1
        return real_features(arg)

    monkeypatch.setattr(searchsignals_mod, "features", counting_features)
    feats = searchsignals_mod.features(day)
    spec = IDEAS[5]
    for k_val in spec.thresholds:
        for choice in itertools.product(*(opts for _name, opts in spec.choices)):
            signals(day, 5, k_val, choice, feats=feats)
    assert calls == 1

    # Also verify omitting `feats` still calls `features` and matches the reused result.
    s_with = signals(day, 5, 1.0, (0.25, 0.0), feats=feats)
    s_without = signals(day, 5, 1.0, (0.25, 0.0))
    assert s_with == s_without
    assert calls == 2


def _ffill_test_arr(sec_arr: np.ndarray, vals: np.ndarray, length: int, carry: Any) -> np.ndarray:
    out = np.full(length, carry, dtype=vals.dtype)
    has = np.zeros(length, dtype=np.bool_)
    if len(sec_arr) > 0:
        is_last = np.empty(len(sec_arr), dtype=np.bool_)
        is_last[:-1] = sec_arr[:-1] != sec_arr[1:]
        is_last[-1] = True
        u_sec = sec_arr[is_last]
        out[u_sec] = vals[is_last]
        has[u_sec] = True
    idx = np.where(has, np.arange(length, dtype=np.int64), -1)
    np.maximum.accumulate(idx, out=idx)
    res = np.empty_like(out)
    valid = idx >= 0
    res[valid] = out[idx[valid]]
    res[~valid] = carry
    return res


def test_speed_note(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Measure one 1,300,000-trade day across all settings of ideas 3 to 8 (asserts nothing about time)."""
    caplog.set_level(logging.INFO)
    rng = np.random.default_rng(68500)
    s0 = BASE_DAY_S + 20 * DAY_S
    n_trades = 1_300_000

    sec_offsets = np.sort(rng.integers(0, DAY_S, size=n_trades, dtype=np.int64))
    ms_in_sec = rng.integers(0, 1000, size=n_trades, dtype=np.int64)
    raw_t_ms = (s0 + sec_offsets) * 1000 + ms_in_sec
    trade_rt = np.minimum(np.maximum.accumulate(raw_t_ms), (s0 + DAY_S) * 1000 - 1)
    sec = (trade_rt // 1000) - s0

    steps = rng.choice(np.array([-0.02, -0.01, 0.0, 0.01, 0.02]), size=n_trades)
    trade_price = np.round(np.clip(30_000.0 + np.cumsum(steps), 28_000.0, 32_000.0), 2)
    qty = rng.uniform(0.01, 2.0, size=n_trades)
    trade_value = trade_price * qty
    trade_bc = rng.random(size=n_trades) < 0.5
    trade_bm = ~trade_bc

    d_count = np.bincount(sec, minlength=DAY_S).astype(np.int64, copy=False)
    d_buy_val = np.bincount(sec, weights=np.where(trade_bc, trade_value, 0.0), minlength=DAY_S)
    d_sell_val = np.bincount(sec, weights=np.where(trade_bm, trade_value, 0.0), minlength=DAY_S)
    d_high = np.full(DAY_S, -np.inf, dtype=np.float64)
    np.maximum.at(d_high, sec, trade_price)
    d_high[d_high == -np.inf] = np.nan
    d_low = np.full(DAY_S, np.inf, dtype=np.float64)
    np.minimum.at(d_low, sec, trade_price)
    d_low[d_low == np.inf] = np.nan

    d_last_price = _ffill_test_arr(sec, trade_price, DAY_S, 30_000.0)
    d_last_buy_p = _ffill_test_arr(sec[trade_bc], trade_price[trade_bc], DAY_S, 30_000.01)
    d_last_buy_rt = _ffill_test_arr(sec[trade_bc], trade_rt[trade_bc], DAY_S, s0 * 1000 - 1000)
    d_last_sell_p = _ffill_test_arr(sec[trade_bm], trade_price[trade_bm], DAY_S, 30_000.00)
    d_last_sell_rt = _ffill_test_arr(sec[trade_bm], trade_rt[trade_bm], DAY_S, s0 * 1000 - 1000)

    last_price = np.concatenate((np.full(PREFIX_S, 30_000.0), d_last_price))
    high = np.concatenate((np.full(PREFIX_S, 30_050.0), d_high))
    low = np.concatenate((np.full(PREFIX_S, 29_950.0), d_low))
    buy_val = np.concatenate((np.full(PREFIX_S, 200_000.0), d_buy_val))
    sell_val = np.concatenate((np.full(PREFIX_S, 200_000.0), d_sell_val))
    trade_count = np.concatenate((np.full(PREFIX_S, 15, dtype=np.int64), d_count))
    last_buy_price = np.concatenate((np.full(PREFIX_S, 30_000.01), d_last_buy_p))
    last_buy_rt = np.concatenate((np.full(PREFIX_S, s0 * 1000 - 1000, dtype=np.int64), d_last_buy_rt))
    last_sell_price = np.concatenate((np.full(PREFIX_S, 30_000.00), d_last_sell_p))
    last_sell_rt = np.concatenate((np.full(PREFIX_S, s0 * 1000 - 1000, dtype=np.int64), d_last_sell_rt))
    last_gap_rt = np.full(TOTAL_S, -1, dtype=np.int64)

    ts_grid = np.arange(TOTAL_S, dtype=np.float64)
    flow_fast = 0.5 * np.sin(ts_grid / 25.0)
    flow_mid = 0.5 * np.sin(ts_grid / 300.0)
    flow_slow = 0.5 * np.sin(ts_grid / 3600.0)

    u_map = {120: 8.0, 300: 12.0, 600: 16.0, 900: 20.0, 3600: 35.0}
    v_map = {60: 200_000.0, 120: 400_000.0, 600: 2_000_000.0}
    box_widths = np.full(720, 80.0, dtype=np.float64)
    prev_daily = DailyFigures(u=u_map, v=v_map, d_bp=20.0, step_e8=1_000_000, box_widths=box_widths)

    day = Day(
        symbol="BTCUSDT",
        start_s=s0,
        base_s=s0 - PREFIX_S,
        last_price=last_price,
        high=high,
        low=low,
        buy_val=buy_val,
        sell_val=sell_val,
        trade_count=trade_count,
        last_buy_price=last_buy_price,
        last_buy_rt=last_buy_rt,
        last_sell_price=last_sell_price,
        last_sell_rt=last_sell_rt,
        last_gap_rt=last_gap_rt,
        trade_rt=trade_rt,
        trade_price=trade_price,
        trade_value=trade_value,
        trade_buyer_crossed=trade_bc,
        u=u_map,
        v=v_map,
        d_bp=20.0,
        step_e8=1_000_000,
        box_widths=box_widths,
        flow_fast=flow_fast,
        flow_mid=flow_mid,
        flow_slow=flow_slow,
        prev_daily=prev_daily,
    )

    f_times = np.array([(s0 - (97 - idx) * 28_800) * 1000 for idx in range(100)], dtype=np.int64)
    f_rates = rng.normal(0.0, 0.0002, size=100)
    fh = FundingHistory(times_ms=f_times, rates=f_rates)

    lines: list[str] = []
    t_f0 = time.perf_counter()
    feats = features(day)
    t_feat = time.perf_counter() - t_f0
    feat_line = f"features: {t_feat:.4f}s (n_trades={n_trades})"
    lines.append(feat_line)
    LOGGER.info("%s", feat_line)

    for idea in range(3, 9):
        t0 = time.perf_counter()
        sig_total = 0
        if idea < 8:
            spec = IDEAS[idea]
            others = fh if idea == 7 else None
            for k_val in spec.thresholds:
                for choice in itertools.product(*(opts for _name, opts in spec.choices)):
                    sig_total += len(signals(day, idea, k_val, choice, others=others, feats=feats))
        else:
            for src in (5, 4):
                for k_val in IDEAS[src].thresholds:
                    for target_bp in (100, 150, 200, 300):
                        for stop_bp in (30, 50):
                            sig_total += len(signals(day, 8, k_val, (src, target_bp, stop_bp), feats=feats))
        elapsed = time.perf_counter() - t0
        line = f"idea {idea} ({IDEAS[idea].name}): {elapsed:.4f}s (signals={sig_total})"
        lines.append(line)
        LOGGER.info("%s", line)

    out_file = tmp_path / "speed_note.txt"
    out_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


_TEST_TEN_COINS: tuple[str, ...] = (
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


def _slow_round_frac_down(num: Decimal, den: int, step_d: Decimal) -> Decimal:
    _, dn, en = num.as_tuple()
    _, ds, es = step_d.as_tuple()
    assert isinstance(en, int) and isinstance(es, int)
    scale = max(-en, -es, 0)
    in_n = int("".join(map(str, dn)) or "0") * (10 ** (en + scale))
    if num < 0:
        in_n = -in_n
    in_d = den * int("".join(map(str, ds)) or "0") * (10 ** (es + scale))
    with localcontext() as ctx:
        ctx.prec = DEC_PREC
        return Decimal(in_n // in_d) * step_d


def _slow_round_frac_up(num: Decimal, den: int, step_d: Decimal) -> Decimal:
    _, dn, en = num.as_tuple()
    _, ds, es = step_d.as_tuple()
    assert isinstance(en, int) and isinstance(es, int)
    scale = max(-en, -es, 0)
    in_n = int("".join(map(str, dn)) or "0") * (10 ** (en + scale))
    if num < 0:
        in_n = -in_n
    in_d = den * int("".join(map(str, ds)) or "0") * (10 ** (es + scale))
    with localcontext() as ctx:
        ctx.prec = DEC_PREC
        return Decimal(-((-in_n) // in_d)) * step_d


def slow_signals_multi(
    trades_by_coin: dict[str, list[tuple[int, int, float, float, bool]]],
    target_symbol: str,
    idea: int,
    k: float,
    choice: tuple[Any, ...],
    s_from: int,
    s_to: int,
) -> list[tuple[int, str, str, float, int, float, float, float, float]]:
    """Independent reference implementation of the exact rules of the search.

    Covers ideas 1, 2, and 8 (source 1) over ten coins.
    """
    symbols = list(trades_by_coin.keys())
    replayed_map = {sym: _slow_replay(trades_by_coin[sym]) for sym in symbols}
    rts_map = {sym: [tr[0] for tr in replayed_map[sym]] for sym in symbols}
    stats_cache: dict[tuple[str, int], tuple[dict[int, float], dict[int, float], float, int, float | None]] = {}

    def get_stats(sym: str, sec: int) -> tuple[dict[int, float], dict[int, float], float, int, float | None]:
        day_s = (sec // DAY_S) * DAY_S
        key = (sym, day_s)
        if key not in stats_cache:
            stats_cache[key] = _slow_daily_stats(replayed_map[sym], rts_map[sym], day_s)
        return stats_cache[key]

    def coin_r300_u300(sym: str, sec: int) -> tuple[float | None, float]:
        u, _v, _d, _st, _bp10 = get_stats(sym, sec)
        u300 = u[300]
        rts = rts_map[sym]
        rep = replayed_map[sym]
        i_end = bisect.bisect_left(rts, sec * 1000)
        i_prev = bisect.bisect_left(rts, (sec - 300) * 1000)
        if i_end == 0 or i_prev == 0:
            return None, u300
        return 10_000.0 * math.log(rep[i_end - 1][1] / rep[i_prev - 1][1]), u300

    rep_own = replayed_map[target_symbol]
    rts_own = rts_map[target_symbol]

    def eval_one(sec: int, is_buy: bool) -> tuple[str, float, int, float, float, float, float] | None:
        u_own, _v, _d, step_e8, _bp10 = get_stats(target_symbol, sec)
        u300 = u_own[300]
        if u300 <= 0.0 or step_e8 <= 0:
            return None
        b, a_px = _slow_last_ba(rep_own, rts_own, sec)
        if b is None or a_px is None:
            return None
        i_end = bisect.bisect_left(rts_own, sec * 1000)
        i_start = bisect.bisect_left(rts_own, (sec - 300) * 1000)
        if i_end == 0 or i_start == 0 or i_end <= i_start:
            return None

        p_prev = rep_own[i_start - 1][1]
        p_now = rep_own[i_end - 1][1]
        r300 = 10_000.0 * math.log(p_now / p_prev)
        signed_r = -r300 if is_buy else r300
        if signed_r < k * u300:
            return None

        is_i8 = idea == 8
        if is_i8:
            i_w = bisect.bisect_left(rts_own, (sec - 3600) * 1000)
            if i_end <= i_w:
                return None
            ps_w = [rep_own[idx][1] for idx in range(i_w, i_end)]
            if not _slow_width_ok(ps_w, 100.0):
                return None

        win = rep_own[i_start:i_end]
        sell_val = math.fsum(tr[2] for tr in win if not tr[3])
        buy_val = math.fsum(tr[2] for tr in win if tr[3])
        tot_val = sell_val + buy_val
        side_val = sell_val if is_buy else buy_val
        if tot_val <= 0.0 or side_val < 0.60 * tot_val:
            return None

        # 15 pieces of 20 s counted back from `sec`: [sec - 20, sec), [sec - 40, sec - 20), ...
        piece_vals: list[float] = []
        for m in range(15):
            lo_ms = (sec - 20 * (m + 1)) * 1000
            hi_ms = (sec - 20 * m) * 1000
            ip0 = bisect.bisect_left(rts_own, lo_ms)
            ip1 = bisect.bisect_left(rts_own, hi_ms)
            pv = math.fsum(tr[2] for tr in rep_own[ip0:ip1] if (not tr[3] if is_buy else tr[3]))
            piece_vals.append(pv)
        if piece_vals[0] > 0.5 * max(piece_vals):
            return None

        use_idea = 1 if is_i8 else idea
        other_match = 0
        other_moved = 0
        other_rs: list[float] = []
        for sym in symbols:
            if sym == target_symbol:
                continue
            ro, uo = coin_r300_u300(sym, sec)
            if ro is None or uo <= 0.0:
                other_moved += 1
                other_rs.append(0.0)
                continue
            if is_buy:
                if -ro >= uo:
                    other_match += 1
            else:
                if ro >= uo:
                    other_match += 1
            if abs(ro) >= uo:
                other_moved += 1
            other_rs.append(ro)

        if use_idea == 1:
            if other_match < 6:
                return None
        else:
            if other_moved > 2:
                return None

        order_d = Decimal(repr(b)) if is_buy else Decimal(repr(a_px))
        step_d = Decimal(step_e8) * Decimal("0.00000001")
        strength = (signed_r / u300) / k

        if is_i8:
            t_bp, st_bp = int(choice[1]), int(choice[2])
            with localcontext() as ctx:
                ctx.prec = DEC_PREC
                if is_buy:
                    target_d = _slow_round_up(order_d * (Decimal(1) + Decimal(t_bp) / Decimal(10_000)), step_d)
                    stop_d = _slow_round_down(order_d * (Decimal(1) - Decimal(st_bp) / Decimal(10_000)), step_d)
                else:
                    target_d = _slow_round_down(order_d * (Decimal(1) - Decimal(t_bp) / Decimal(10_000)), step_d)
                    stop_d = _slow_round_up(order_d * (Decimal(1) + Decimal(st_bp) / Decimal(10_000)), step_d)
            if not _slow_stop_ok(is_buy, order_d, target_d, stop_d):
                return None
            return ("touch", float(order_d), 60, float(target_d), float(stop_d), strength, 0.0)

        a_param, c_param = float(choice[0]), float(choice[1])
        a_den = 3 if a_param == 1.0 / 3.0 else 2
        c_den = 10 if c_param == 0.10 else 4
        prices = [tr[1] for tr in win]
        ext_d = Decimal(repr(min(prices) if is_buy else max(prices)))
        p_prev_d = Decimal(repr(p_prev))
        if use_idea == 1:
            own_d = Decimal(1)
        else:
            med = float(statistics.median(other_rs))
            raw_own = 1.0 - med / r300
            own_f = 0.0 if raw_own < 0.0 else (1.0 if raw_own > 1.0 else raw_own)
            own_d = Decimal(repr(own_f))
        with localcontext() as ctx:
            ctx.prec = DEC_PREC
            move_d = (p_prev_d - ext_d) if is_buy else (ext_d - p_prev_d)
            if move_d <= 0:
                return None
            scaled = move_d * own_d
            if is_buy:
                target_d = _slow_round_frac_up(Decimal(a_den) * ext_d + scaled, a_den, step_d)
                stop_d = _slow_round_frac_down(Decimal(c_den) * ext_d - scaled, c_den, step_d)
            else:
                target_d = _slow_round_frac_down(Decimal(a_den) * ext_d - scaled, a_den, step_d)
                stop_d = _slow_round_frac_up(Decimal(c_den) * ext_d + scaled, c_den, step_d)
        if not _slow_stop_ok(is_buy, order_d, target_d, stop_d):
            return None
        return ("touch", float(order_d), 60, float(target_d), float(stop_d), strength, 0.0)

    out: list[tuple[int, str, str, float, int, float, float, float, float]] = []
    last_true_buy = -(10**18)
    last_true_sell = -(10**18)
    for sec in range(s_from - 60, s_to):
        for is_buy in (True, False):
            res = eval_one(sec, is_buy)
            if res is None:
                continue
            last_t = last_true_buy if is_buy else last_true_sell
            if sec >= s_from and sec - last_t > 60:
                kind, price, rest_s, target, stop, strength, x_bp = res
                out.append((sec, "buy" if is_buy else "sell", kind, price, rest_s, target, stop, strength, x_bp))
            if is_buy:
                last_true_buy = sec
            else:
                last_true_sell = sec
    return out


def _bg_ten_coin_trades(n_days: int) -> dict[str, list[tuple[int, int, float, float, bool]]]:
    """Build 8 days of hourly background trades (step 0.01, U(300) ~ 2.885 bp) for ten coins."""
    out: dict[str, list[tuple[int, int, float, float, bool]]] = {}
    for sym in _TEST_TEN_COINS:
        trades: list[tuple[int, int, float, float, bool]] = []
        tid = 1
        for h in range(n_days * 24):
            hs = BASE_DAY_S + h * 3600
            if h % 2 == 0:
                rows = [
                    (hs * 1000 + 100_000, 100.00, 1.0, True),
                    (hs * 1000 + 200_000, 100.10, 1.0, False),
                ]
            else:
                rows = [
                    (hs * 1000 + 100_000, 100.01, 1.0, False),
                    (hs * 1000 + 200_000, 100.00, 1.0, True),
                ]
            for t_ms, px, qty, bm in rows:
                trades.append((tid, t_ms, px, qty, bm))
                tid += 1
        out[sym] = trades
    return out


def _make_ten_coin_set(
    seed: int,
    *,
    plain: bool = False,
    n_background: int = 8,
) -> tuple[dict[str, list[tuple[int, int, float, float, bool]]], int]:
    """Build `n_background + 1` days across ten coins whose last day fires ideas 1, 2, and 8-1 on both sides."""
    rng = np.random.default_rng(seed)
    trades_map = _bg_ten_coin_trades(n_background)
    s0 = BASE_DAY_S + n_background * DAY_S
    day8_rows: dict[str, list[tuple[int, float, float, bool]]] = {sym: [] for sym in _TEST_TEN_COINS}

    def add(sym: str, off_s: int, ms: int, px: float, qty: float, bm: bool) -> None:
        day8_rows[sym].append(((s0 + off_s) * 1000 + ms, round(float(px), 2), round(float(qty), 4), bm))

    # Hourly baseline trades on day 8.
    for sym in _TEST_TEN_COINS:
        for h in range(4):
            add(sym, h * 3600 + 100, 100, 100.00, 0.5, True)
            add(sym, h * 3600 + 200, 100, 100.00, 0.5, False)

    if plain:
        j_a = 0.0
        j_b = 0.0
        j_c = 0.0
        j_d = 0.0
    else:
        j_a = 0.05 * int(rng.integers(0, 5))
        j_b = 0.05 * int(rng.integers(0, 5))
        j_c = 0.05 * int(rng.integers(0, 5))
        j_d = 0.05 * int(rng.integers(0, 5))

    # Event A (idea 1 + 8-1 LONG): evaluated over [s0 + 795, s0 + 950).
    for sym in _TEST_TEN_COINS:
        add(sym, 490, 100, 100.00, 0.1, True)
        add(sym, 490, 200, 100.01 if sym == _TEST_TEN_COINS[0] else 100.00, 0.1, False)
    for sym in _TEST_TEN_COINS[1:8]:
        add(sym, 750, 100, 99.50, 1.0, True)
    add(_TEST_TEN_COINS[0], 800, 200, 97.50 - j_a, 10.0, True)
    if not plain and seed % 2 == 0:
        add(_TEST_TEN_COINS[0], 800, 150, 97.50 - j_a, 0.5, True)
    add(_TEST_TEN_COINS[0], 810, 100, 97.55 - j_a, 1.0, False)

    # Event B (idea 1 + 8-1 SHORT): evaluated over [s0 + 4795, s0 + 4950).
    for sym in _TEST_TEN_COINS:
        add(sym, 4490, 100, 100.00, 0.1, True)
        add(sym, 4490, 200, 100.00, 0.1, False)
    for sym in _TEST_TEN_COINS[1:8]:
        add(sym, 4750, 100, 100.50, 1.0, False)
    add(_TEST_TEN_COINS[0], 4800, 200, 102.50 + j_b, 10.0, False)
    add(_TEST_TEN_COINS[0], 4810, 100, 102.45 + j_b, 1.0, True)

    # Event C (idea 2 LONG): evaluated over [s0 + 8795, s0 + 8950).
    for sym in _TEST_TEN_COINS:
        add(sym, 8490, 100, 100.00, 0.1, True)
        add(sym, 8490, 200, 100.00, 0.1, False)
    for idx_c, sym in enumerate(_TEST_TEN_COINS[1:], start=1):
        if not plain and seed % 3 != 0 and idx_c == 9:
            add(sym, 8750, 100, 99.50, 1.0, True)
        elif not plain and seed % 2 == 0 and idx_c == 8:
            add(sym, 8750, 100, 99.50, 1.0, True)
        else:
            add(sym, 8750, 100, 99.99, 1.0, True)
    add(_TEST_TEN_COINS[0], 8800, 200, 97.50 - j_c, 10.0, True)
    add(_TEST_TEN_COINS[0], 8810, 100, 97.55 - j_c, 1.0, False)

    # Event D (idea 2 SHORT): evaluated over [s0 + 12795, s0 + 12950).
    for sym in _TEST_TEN_COINS:
        add(sym, 12490, 100, 100.00, 0.1, True)
        add(sym, 12490, 200, 100.00, 0.1, False)
    for idx_d, sym in enumerate(_TEST_TEN_COINS[1:], start=1):
        if not plain and seed % 3 != 0 and idx_d == 9:
            add(sym, 12750, 100, 100.50, 1.0, False)
        elif not plain and seed % 2 == 0 and idx_d == 8:
            add(sym, 12750, 100, 100.50, 1.0, False)
        else:
            add(sym, 12750, 100, 100.01, 1.0, False)
    add(_TEST_TEN_COINS[0], 12800, 200, 102.50 + j_d, 10.0, False)
    add(_TEST_TEN_COINS[0], 12810, 100, 102.45 + j_d, 1.0, True)

    # Sort day 8 rows stably by whole second so backward 800.150 stays behind 800.200, then assign ids.
    for sym in _TEST_TEN_COINS:
        rows = sorted(day8_rows[sym], key=lambda row: row[0] // 1000)
        next_id = len(trades_map[sym]) + 1
        for tid, (t_ms, px, qty, bm) in enumerate(rows, start=next_id):
            trades_map[sym].append((tid, t_ms, px, qty, bm))

    return trades_map, s0


def _build_cross_for_day(
    trades_map: dict[str, list[tuple[int, int, float, float, bool]]],
    *,
    n_days: int,
    day_idx: int,
) -> tuple[dict[str, Day], dict[str, Any], Any]:
    days_by_sym: dict[str, Day] = {}
    feats_by_sym: dict[str, Any] = {}
    items: list[tuple[Day, Any]] = []
    for sym in _TEST_TEN_COINS:
        d = _build_days(trades_map[sym], n_days=n_days, symbol=sym)[day_idx]
        f = features(d)
        days_by_sym[sym] = d
        feats_by_sym[sym] = f
        items.append((d, f))
    return days_by_sym, feats_by_sym, cross_coin(items)


def _rebuild_one_coin_cross(
    base_days: dict[str, Day],
    base_feats: dict[str, Any],
    changed_sym: str,
    changed_trades: list[tuple[int, int, float, float, bool]],
    *,
    n_days: int,
    day_idx: int,
) -> tuple[dict[str, Day], dict[str, Any], Any]:
    new_day = _build_days(changed_trades, n_days=n_days, symbol=changed_sym)[day_idx]
    new_feats = features(new_day)
    days_map = dict(base_days)
    feats_map = dict(base_feats)
    days_map[changed_sym] = new_day
    feats_map[changed_sym] = new_feats
    items = [(days_map[sym], feats_map[sym]) for sym in _TEST_TEN_COINS]
    return days_map, feats_map, cross_coin(items)


def test_fast_matches_slow_ideas_1_2_8_1_on_20_sets() -> None:
    """Fast and slow implementations match on 20 ten-coin sets; ideas 1, 2, 8-1 fire >= 20 times per side."""
    choices_12 = [(1.0 / 3.0, 0.10), (1.0 / 3.0, 0.25), (0.5, 0.10), (0.5, 0.25)]
    choices_8 = [(1, 100, 30), (1, 150, 50), (1, 200, 30), (1, 300, 50)]
    ks = (3.0, 4.0, 5.0, 6.0, 8.0)
    counts: dict[tuple[int, str], int] = {(idea, side): 0 for idea in (1, 2, 8) for side in ("buy", "sell")}
    own_sym = _TEST_TEN_COINS[0]

    for idx in range(20):
        trades_map, s0 = _make_ten_coin_set(68600 + idx)
        days_map, feats_map, xc = _build_cross_for_day(trades_map, n_days=9, day_idx=8)
        day0 = days_map[own_sym]
        feats0 = feats_map[own_sym]
        k_val = ks[idx % len(ks)]
        windows = (
            (s0 + 795, s0 + 950),
            (s0 + 4795, s0 + 4950),
            (s0 + 8795, s0 + 8950),
            (s0 + 12795, s0 + 12950),
        )
        for idea, ch in ((1, choices_12[idx % 4]), (2, choices_12[(idx + 1) % 4]), (8, choices_8[idx % 4])):
            fast_all = signals(day0, idea, k_val, ch, others=xc, feats=feats0)
            for w_from, w_to in windows:
                fast_w = [sig for sig in fast_all if w_from <= sig.s < w_to]
                slow_w = slow_signals_multi(trades_map, own_sym, idea, k_val, ch, w_from, w_to)
                _assert_signals_match(fast_w, slow_w)
                for sig in fast_w:
                    counts[(idea, sig.side)] += 1
                    if idea in (1, 8):
                        expected_s = s0 + 821 if sig.side == "buy" else s0 + 4821
                    else:
                        expected_s = s0 + 8821 if sig.side == "buy" else s0 + 12821
                    assert sig.s == expected_s, f"idea {idea} {sig.side} at {sig.s}, expected {expected_s}"

    for idea in (1, 2, 8):
        for side in ("buy", "sell"):
            assert counts[(idea, side)] >= 20, f"idea {idea} {side} fired only {counts[(idea, side)]} times"


def _replace_trade_price(
    rows: list[tuple[int, int, float, float, bool]],
    target_t_ms: int,
    new_px: float,
) -> list[tuple[int, int, float, float, bool]]:
    replaced = 0
    out: list[tuple[int, int, float, float, bool]] = []
    for tid, t_ms, px, qty, bm in rows:
        if t_ms == target_t_ms:
            out.append((tid, t_ms, new_px, qty, bm))
            replaced += 1
        else:
            out.append((tid, t_ms, px, qty, bm))
    assert replaced == 1, f"expected 1 trade at {target_t_ms}, replaced {replaced}"
    return out


def test_ideas_1_and_2_full_path_by_hand() -> None:
    """Full path from raw ten-coin trades through `_build_cross_for_day` and `signals`, worked out by hand."""
    trades_map, s0 = _make_ten_coin_set(68600, plain=True)
    own_sym = _TEST_TEN_COINS[0]
    days_map, feats_map, xc = _build_cross_for_day(trades_map, n_days=9, day_idx=8)
    day0 = days_map[own_sym]
    feats0 = feats_map[own_sym]
    choice = (1.0 / 3.0, 0.10)
    s_end = s0 + 14_400

    # Background days 0..7 alternate hourly between 100.00 and 100.10 (step_d = 0.01).
    # One of the 12 five-minute windows per hour moves ~9.995 bp, so U(300) = 9.995 / sqrt(12) ~ 2.885 bp.
    # For k = 3.0, k * U(300) ~ 8.656 bp.
    #
    # Event A (idea 1 buy): big sale of 10 at 97.50 is at s0 + 800.200, buyer trade of 1 at 97.55 is at 810.100.
    # At s0 + 820, last 20 s piece [800, 820) still holds the sale at 800.200 (> half of largest).
    # At s0 + 821, last 20 s piece [801, 821) holds only the buy at 810.100, so seller value is 0 <= 0.5 * max.
    # P(s - 300) at 521 is 100.01 (490.200 trade); touch bid b is 97.50; lowest in [521, 821) is 97.50.
    # Seven other coins (indices 1..7) fell from 100.00 to 99.50 (-50.13 bp <= -U(300)).
    # FALL = 100.01 - 97.50 = 2.51.
    # target = ceil((97.50 + 2.51 / 3) / 0.01) * 0.01 = ceil(98.336666... / 0.01) * 0.01 = 98.34.
    # stop = floor((97.50 - 0.10 * 2.51) / 0.01) * 0.01 = floor(97.249 / 0.01) * 0.01 = 97.24.
    #
    # Event B (idea 1 sell): big buy of 10 at 102.50 is at s0 + 4800.200, seller trade of 1 at 102.45 is at 4810.100.
    # First second clearing the last 20 s piece is s0 + 4821.
    # P(s - 300) at 4521 is 100.00; touch ask a is 102.50; highest is 102.50; seven others rose to 100.50.
    # RISE = 102.50 - 100.00 = 2.50.
    # target = floor((102.50 - 2.50 / 3) / 0.01) * 0.01 = floor(101.666666... / 0.01) * 0.01 = 101.66.
    # stop = ceil((102.50 + 0.10 * 2.50) / 0.01) * 0.01 = ceil(102.75 / 0.01) * 0.01 = 102.75.
    #
    # Hourly trade at s0 + 7300.1 (idea 1 buy): seller crossed, 100.00.
    # Until 7320 the last piece of 20 s holds the sale at 7300.1, which is also the largest piece.
    # At 7321 it is empty. The buyer at 7400.1 comes later, so sellers have 100% of the window.
    # P(s - 300) at 7021 is 102.45 (trade at 4810.1), R(300) = -242.0 bp.
    # Seven others fell from 100.50 to 100.00, -49.9 bp.
    # FALL = 102.45 - 100.00 = 2.45. Price 100.00 (last trade of a seller).
    # target = ceil((100.00 + 2.45 / 3) / 0.01) * 0.01 = ceil(100.816667 / 0.01) * 0.01 = 100.82.
    # stop = floor((100.00 - 0.10 * 2.45) / 0.01) * 0.01 = floor(99.755 / 0.01) * 0.01 = 99.75.
    sigs_1 = [sig for sig in signals(day0, 1, 3.0, choice, others=xc, feats=feats0) if s0 <= sig.s < s_end]
    assert len(sigs_1) == 3
    b1, s1, b1_h2 = sigs_1
    assert b1.s == s0 + 821
    assert b1.side == "buy"
    assert b1.kind == "touch"
    assert b1.rest_s == 60
    assert b1.price == 97.50
    assert b1.target == 98.34
    assert b1.stop == 97.24

    assert s1.s == s0 + 4821
    assert s1.side == "sell"
    assert s1.kind == "touch"
    assert s1.rest_s == 60
    assert s1.price == 102.50
    assert s1.target == 101.66
    assert s1.stop == 102.75

    assert b1_h2.s == s0 + 7321
    assert b1_h2.side == "buy"
    assert b1_h2.kind == "touch"
    assert b1_h2.rest_s == 60
    assert b1_h2.price == 100.00
    assert b1_h2.target == 100.82
    assert b1_h2.stop == 99.75

    # Event A (idea 2 buy): s0 + 1051 (s - 300 = 751).
    # The seven coins that fell at 750.1 to 99.50 have that price at 751 as well, so their R(300) is 0 and none
    # counts as moved. The own fall is still inside: P(751) = 100.01, P(1051) = 97.55, sellers 975.00 of 1,072.55,
    # and the last 20 s piece [1031, 1051) is empty. In the 60 seconds before, seven coins had moved, so the rule
    # was not true. Median 0, OWN = 1, FALL = 100.01 - 97.50 = 2.51.
    # target = ceil((97.50 + 2.51 / 3) / 0.01) * 0.01 = 98.34.
    # stop = floor((97.50 - 0.10 * 2.51) / 0.01) * 0.01 = 97.24.
    #
    # Event B (idea 2 sell): s0 + 5051 (s - 300 = 4751), the mirror of Event A.
    # Others are at 100.50 at 4751 and at 5051 (none moved). Own rises from 100.00 to 102.45, RISE = 2.50, OWN = 1.
    # target = floor((102.50 - 2.50 / 3) / 0.01) * 0.01 = 101.66.
    # stop = ceil((102.50 + 0.10 * 2.50) / 0.01) * 0.01 = 102.75.
    #
    # Event C (idea 2 buy): first second clearing the last 20 s piece is s0 + 8821.
    # All nine other coins moved to 99.99 (|R(300)| ~ 1.00 bp < U(300) ~ 2.885 bp), so 0 moved.
    # P(s - 300) = 100.00, P(s) = 97.55, FALL = 100.00 - 97.50 = 2.50.
    # OWN = 1 - ln(99.99 / 100) / ln(97.55 / 100) = 0.995968...
    # target = ceil((97.50 + 2.50 * OWN / 3) / 0.01) * 0.01 = ceil(98.32997... / 0.01) * 0.01 = 98.33.
    # stop = floor((97.50 - 0.10 * 2.50 * OWN) / 0.01) * 0.01 = floor(97.25101... / 0.01) * 0.01 = 97.25.
    #
    # Event D (idea 2 sell): first second clearing the last 20 s piece is s0 + 12821.
    # All nine other coins moved to 100.01 (0 moved).
    # P(s - 300) = 100.00, P(s) = 102.45, RISE = 102.50 - 100.00 = 2.50.
    # OWN = 1 - ln(100.01 / 100) / ln(102.45 / 100) = 0.995869...
    # target = floor((102.50 - 2.50 * OWN / 3) / 0.01) * 0.01 = floor(101.67011... / 0.01) * 0.01 = 101.67.
    # stop = ceil((102.50 + 0.10 * 2.50 * OWN) / 0.01) * 0.01 = ceil(102.74897... / 0.01) * 0.01 = 102.75.
    sigs_2 = [sig for sig in signals(day0, 2, 3.0, choice, others=xc, feats=feats0) if s0 <= sig.s < s_end]
    assert len(sigs_2) == 4
    b2_a, s2_b, b2, s2 = sigs_2
    assert b2_a.s == s0 + 1051
    assert b2_a.side == "buy"
    assert b2_a.kind == "touch"
    assert b2_a.rest_s == 60
    assert b2_a.price == 97.50
    assert b2_a.target == 98.34
    assert b2_a.stop == 97.24

    assert s2_b.s == s0 + 5051
    assert s2_b.side == "sell"
    assert s2_b.kind == "touch"
    assert s2_b.rest_s == 60
    assert s2_b.price == 102.50
    assert s2_b.target == 101.66
    assert s2_b.stop == 102.75

    assert b2.s == s0 + 8821
    assert b2.side == "buy"
    assert b2.kind == "touch"
    assert b2.rest_s == 60
    assert b2.price == 97.50
    assert b2.target == 98.33
    assert b2.stop == 97.25

    assert s2.s == s0 + 12821
    assert s2.side == "sell"
    assert s2.kind == "touch"
    assert s2.rest_s == 60
    assert s2.price == 102.50
    assert s2.target == 101.67
    assert s2.stop == 102.75

    # One part away from the rule does not fire: idea 1 with two of seven falling coins flat at 99.99 (five left).
    i1_five_map = dict(trades_map)
    t750_ms = (s0 + 750) * 1000 + 100
    i1_five_map[_TEST_TEN_COINS[1]] = _replace_trade_price(trades_map[_TEST_TEN_COINS[1]], t750_ms, 99.99)
    i1_five_map[_TEST_TEN_COINS[2]] = _replace_trade_price(trades_map[_TEST_TEN_COINS[2]], t750_ms, 99.99)
    d_i1, f_i1, xc_i1 = _build_cross_for_day(i1_five_map, n_days=9, day_idx=8)
    sigs_i1_five = [
        sig for sig in signals(d_i1[own_sym], 1, 3.0, choice, others=xc_i1, feats=f_i1[own_sym]) if s0 <= sig.s < s_end
    ]
    # The third buy signal at 7321 stays because only the 750.1 trades were changed.
    assert [sig for sig in sigs_i1_five if sig.side == "buy" and sig.s < s0 + 4000] == []

    # One part away from the rule does not fire: idea 2 with three of the other nine coins at 99.50.
    i2_three_map = dict(trades_map)
    t8750_ms = (s0 + 8750) * 1000 + 100
    for sym in _TEST_TEN_COINS[7:10]:
        i2_three_map[sym] = _replace_trade_price(trades_map[sym], t8750_ms, 99.50)
    d_i2, f_i2, xc_i2 = _build_cross_for_day(i2_three_map, n_days=9, day_idx=8)
    sigs_i2_three = [
        sig for sig in signals(d_i2[own_sym], 2, 3.0, choice, others=xc_i2, feats=f_i2[own_sym]) if s0 <= sig.s < s_end
    ]
    # The buy at 8821 is gone; 1051 is untouched, and from 9051 on the three trades of 8750.1 lie before
    # s - 300 while the own fall is still in the window.
    assert [sig.s for sig in sigs_i2_three if sig.side == "buy"] == [s0 + 1051, s0 + 9051]


def _hand_coin_day(
    symbol: str,
    s0: int,
    *,
    p_prev: float,
    p_now: float,
    u300: float = 10.0,
    is_target: bool = False,
    is_buy: bool = True,
    touch_px: float | None = None,
    sell_big: float = 400.0,
    sell_last: float = 200.0,
    buy_opp: float = 400.0,
    ext_px: float | None = None,
) -> tuple[Day, Any]:
    day = _blank_day(
        start_s=s0,
        symbol=symbol,
        u={120: 10.0, 300: u300, 600: 10.0, 900: 10.0, 3600: 20.0},
        step_e8=1_000_000,
    )
    i = PREFIX_S + 1000
    day.last_price[: i - 1] = p_prev
    day.last_price[i - 1] = p_now
    if is_target:
        if ext_px is None:
            ext_px = p_now
        if is_buy:
            day.low[i - 200] = ext_px
            day.high[i - 200] = ext_px
            day.sell_val[i - 200] = sell_big
            day.sell_val[i - 1] = sell_last
            day.buy_val[i - 200] = buy_opp
            b_px = ext_px if touch_px is None else touch_px
            day.last_sell_price[:] = b_px
            day.last_buy_price[:] = round(b_px + 0.01, 2)
        else:
            day.high[i - 200] = ext_px
            day.low[i - 200] = ext_px
            day.buy_val[i - 200] = sell_big
            day.buy_val[i - 1] = sell_last
            day.sell_val[i - 200] = buy_opp
            a_px = ext_px if touch_px is None else touch_px
            day.last_buy_price[:] = a_px
            day.last_sell_price[:] = round(a_px - 0.01, 2)
    return day, features(day)


def test_ideas_1_2_by_hand() -> None:
    """Hand-worked checks for ideas 1 and 2 covering every required boundary."""
    s0 = BASE_DAY_S + 20 * DAY_S
    s_target = s0 + 1000
    own_sym = _TEST_TEN_COINS[0]

    def run_case(
        idea: int,
        other_specs: list[tuple[float, float]],
        *,
        is_buy: bool = True,
        p_now: float = 98.00,
        touch_px: float | None = None,
        sell_big: float = 400.0,
        sell_last: float = 200.0,
        buy_opp: float = 400.0,
        a: float = 0.5,
        c: float = 0.25,
        ext_px: float | None = None,
    ) -> list[Signal]:
        assert len(other_specs) == 9
        d0, f0 = _hand_coin_day(
            own_sym,
            s0,
            p_prev=100.00,
            p_now=p_now,
            u300=10.0,
            is_target=True,
            is_buy=is_buy,
            touch_px=touch_px,
            sell_big=sell_big,
            sell_last=sell_last,
            buy_opp=buy_opp,
            ext_px=ext_px,
        )
        items = [(d0, f0)]
        for sym, (op_now, op_u) in zip(_TEST_TEN_COINS[1:], other_specs, strict=True):
            items.append(_hand_coin_day(sym, s0, p_prev=100.00, p_now=op_now, u300=op_u))
        xc = cross_coin(items)
        return [sig for sig in signals(d0, idea, 3.0, (a, c), others=xc, feats=f0) if sig.s == s_target]

    # 1. Idea 1: 5 vs 6 other coins moving with it (both long and short).
    assert run_case(1, [(99.50, 10.0)] * 5 + [(100.00, 10.0)] * 4) == []
    got_i1_l = run_case(1, [(99.50, 10.0)] * 6 + [(100.00, 10.0)] * 3)
    assert len(got_i1_l) == 1 and got_i1_l[0].side == "buy"
    assert got_i1_l[0].target == pytest.approx(99.00)
    assert got_i1_l[0].stop == pytest.approx(97.50)

    assert run_case(1, [(100.50, 10.0)] * 5 + [(100.00, 10.0)] * 4, is_buy=False, p_now=102.00) == []
    got_i1_s = run_case(1, [(100.50, 10.0)] * 6 + [(100.00, 10.0)] * 3, is_buy=False, p_now=102.00)
    assert len(got_i1_s) == 1 and got_i1_s[0].side == "sell"
    assert got_i1_s[0].target == pytest.approx(101.00)
    assert got_i1_s[0].stop == pytest.approx(102.50)

    # 2. Idea 2: 2 vs 3 other coins moving either way (both long and short).
    assert len(run_case(2, [(99.50, 10.0), (100.50, 10.0)] + [(100.00, 10.0)] * 7)) == 1
    assert run_case(2, [(99.50, 10.0), (100.50, 10.0), (99.50, 10.0)] + [(100.00, 10.0)] * 6) == []
    assert len(run_case(2, [(99.50, 10.0), (100.50, 10.0)] + [(100.00, 10.0)] * 7, is_buy=False, p_now=102.00)) == 1
    assert (
        run_case(2, [(99.50, 10.0), (100.50, 10.0), (100.50, 10.0)] + [(100.00, 10.0)] * 6, is_buy=False, p_now=102.00)
        == []
    )

    # 3. Coin with U(300) == 0: does NOT count for idea 1, DOES count for idea 2, stands as 0 in median.
    assert run_case(1, [(99.50, 10.0)] * 5 + [(95.00, 0.0)] + [(100.00, 10.0)] * 3) == []
    assert run_case(2, [(99.50, 10.0)] * 2 + [(100.00, 0.0)] + [(100.00, 10.0)] * 6) == []
    got_zero_med = run_case(
        2,
        [(95.00, 0.0)] * 2 + [(99.00, 500.0)] * 3 + [(100.50, 500.0)] * 4,
    )
    # With the two U=0 coins standing as 0.0, sorted other R(300) median is 0.0 -> OWN=1.0 -> (99.00, 97.50).
    assert len(got_zero_med) == 1
    assert got_zero_med[0].target == pytest.approx(99.00)
    assert got_zero_med[0].stop == pytest.approx(97.50)

    # 4. Target below entry after a bounce (long) and above entry after a dip (short): no signal.
    six_down = [(99.50, 10.0)] * 6 + [(100.00, 10.0)] * 3
    assert run_case(1, six_down, p_now=98.68, ext_px=98.00, touch_px=98.68, a=1.0 / 3.0) == []
    got_just_ok = run_case(1, six_down, p_now=98.66, ext_px=98.00, touch_px=98.66, a=1.0 / 3.0)
    assert len(got_just_ok) == 1 and got_just_ok[0].target == pytest.approx(98.67)

    six_up = [(100.50, 10.0)] * 6 + [(100.00, 10.0)] * 3
    assert run_case(1, six_up, is_buy=False, p_now=101.32, ext_px=102.00, touch_px=101.32, a=1.0 / 3.0) == []

    # 5. Last 20 s piece at exactly half of the largest (passes) vs slightly above half (fails).
    assert len(run_case(1, six_down, sell_big=400.0, sell_last=200.0, buy_opp=400.0)) == 1
    assert run_case(1, six_down, sell_big=400.0, sell_last=200.01, buy_opp=400.0) == []

    # 6. Sellers at exactly 60% (passes) vs slightly below 60% (fails only the share check).
    assert len(run_case(1, six_down, sell_big=400.0, sell_last=200.0, buy_opp=400.0)) == 1
    assert run_case(1, six_down, sell_big=400.0, sell_last=200.0, buy_opp=400.01) == []

    # 7. OWN held at 0 (no signal) and held at 1 (matches idea 1 levels).
    assert run_case(2, [(97.00, 500.0)] * 5 + [(100.00, 10.0)] * 4) == []
    got_own1 = run_case(2, [(101.00, 500.0)] * 5 + [(100.00, 10.0)] * 4)
    assert len(got_own1) == 1
    assert got_own1[0].target == got_i1_l[0].target
    assert got_own1[0].stop == got_i1_l[0].stop

    # 8. Idea 2: middle (5th) of the 9 other coins, all distinct prices in mixed order, a=0.5, c=0.25, U=500.
    # (a) Long, own 98.00, others 99.00..100.60 step 0.20 -> middle 99.80 (4th would be 99.60).
    #     OWN = 1 - ln(0.998) / ln(0.98) = 0.900904...; scaled = 2.00 * OWN = 1.801808...
    #     target = ceil((98.00 + 0.5 * 1.801808...) / 0.01) * 0.01 = ceil(98.900904... / 0.01) * 0.01 = 98.91.
    #     stop = floor((98.00 - 0.25 * 1.801808...) / 0.01) * 0.01 = floor(97.549548... / 0.01) * 0.01 = 97.54.
    others_m1 = [(px, 500.0) for px in (100.20, 99.00, 100.60, 99.60, 99.80, 100.40, 99.20, 100.00, 99.40)]
    got_m1 = run_case(2, others_m1, is_buy=True, p_now=98.00, a=0.5, c=0.25)
    assert len(got_m1) == 1 and got_m1[0].side == "buy"
    assert got_m1[0].target == pytest.approx(98.91)
    assert got_m1[0].stop == pytest.approx(97.54)

    # (b) Short, own 102.00, others 99.40..101.00 step 0.20 -> middle 100.20 (4th would be 100.00).
    #     OWN = 1 - ln(1.002) / ln(1.02) = 0.899104...; scaled = 2.00 * OWN = 1.798208...
    #     target = floor((102.00 - 0.5 * 1.798208...) / 0.01) * 0.01 = floor(101.100896... / 0.01) * 0.01 = 101.10.
    #     stop = ceil((102.00 + 0.25 * 1.798208...) / 0.01) * 0.01 = ceil(102.449552... / 0.01) * 0.01 = 102.45.
    others_m2 = [(px, 500.0) for px in (100.60, 99.40, 101.00, 100.00, 100.20, 100.80, 99.60, 100.40, 99.80)]
    got_m2 = run_case(2, others_m2, is_buy=False, p_now=102.00, a=0.5, c=0.25)
    assert len(got_m2) == 1 and got_m2[0].side == "sell"
    assert got_m2[0].target == pytest.approx(101.10)
    assert got_m2[0].stop == pytest.approx(102.45)

    # (c) Long with 4 coins falling more than own (95.00..96.50) and 5 at 99.00..101.00 -> middle 99.00.
    #     Note: 95.00 has |R(300)| = 512.93 bp >= 500 bp (1 moved <= 2); 95.50..101.00 are below 500 bp.
    #     4th would be 96.50 (OWN = 0, no signal). With 5th = 99.00:
    #     OWN = 1 - ln(0.99) / ln(0.98) = 0.502525...; scaled = 2.00 * OWN = 1.005051...
    #     target = ceil((98.00 + 0.5 * 1.005051...) / 0.01) * 0.01 = ceil(98.502525... / 0.01) * 0.01 = 98.51.
    #     stop = floor((98.00 - 0.25 * 1.005051...) / 0.01) * 0.01 = floor(97.748737... / 0.01) * 0.01 = 97.74.
    others_m3 = [(px, 500.0) for px in (100.50, 95.50, 99.00, 96.50, 101.00, 95.00, 100.00, 96.00, 99.50)]
    got_m3 = run_case(2, others_m3, is_buy=True, p_now=98.00, a=0.5, c=0.25)
    assert len(got_m3) == 1 and got_m3[0].side == "buy"
    assert got_m3[0].target == pytest.approx(98.51)
    assert got_m3[0].stop == pytest.approx(97.74)

    # (d) Short with 4 coins rising more than own (103.50..105.00) and 5 at 99.00..101.00 -> middle 101.00.
    #     4th would be 100.50 (OWN = 0.7481... -> 101.25, 102.38). With 5th = 101.00:
    #     OWN = 1 - ln(1.01) / ln(1.02) = 0.497525...; scaled = 2.00 * OWN = 0.995049...
    #     target = floor((102.00 - 0.5 * 0.995049...) / 0.01) * 0.01 = floor(101.502475... / 0.01) * 0.01 = 101.50.
    #     stop = ceil((102.00 + 0.25 * 0.995049...) / 0.01) * 0.01 = ceil(102.248762... / 0.01) * 0.01 = 102.25.
    others_m4 = [(px, 500.0) for px in (99.50, 104.50, 101.00, 103.50, 99.00, 105.00, 100.00, 104.00, 100.50)]
    got_m4 = run_case(2, others_m4, is_buy=False, p_now=102.00, a=0.5, c=0.25)
    assert len(got_m4) == 1 and got_m4[0].side == "sell"
    assert got_m4[0].target == pytest.approx(101.50)
    assert got_m4[0].stop == pytest.approx(102.25)

    # 9. Stop rounded away from the order before checking the 20 bp floor (a=0.5, c=0.10).
    # Long, p_now = 98.05, FALL = 1.95:
    #   target = ceil((98.05 + 0.5 * 1.95) / 0.01) * 0.01 = ceil(99.025 / 0.01) * 0.01 = 99.03.
    #   stop = floor((98.05 - 0.10 * 1.95) / 0.01) * 0.01 = floor(97.855 / 0.01) * 0.01 = 97.85.
    #   (98.05 - 97.85) / 98.05 = 20.40 bp >= 20 bp (rounded up to 97.86 it would be 19.38 bp -> no signal).
    # Short, p_now = 102.05, RISE = 2.05:
    #   target = floor((102.05 - 0.5 * 2.05) / 0.01) * 0.01 = floor(101.025 / 0.01) * 0.01 = 101.02.
    #   stop = ceil((102.05 + 0.10 * 2.05) / 0.01) * 0.01 = ceil(102.255 / 0.01) * 0.01 = 102.26.
    #   (102.26 - 102.05) / 102.05 = 20.58 bp >= 20 bp (rounded down to 102.25 it would be 19.60 bp -> no signal).
    all_flat = [(100.00, 10.0)] * 9
    for idea_no, others_l, others_s in ((1, six_down, six_up), (2, all_flat, all_flat)):
        got_rd_l = run_case(idea_no, others_l, is_buy=True, p_now=98.05, a=0.5, c=0.10)
        assert len(got_rd_l) == 1 and got_rd_l[0].side == "buy"
        assert got_rd_l[0].target == pytest.approx(99.03)
        assert got_rd_l[0].stop == pytest.approx(97.85)

        got_rd_s = run_case(idea_no, others_s, is_buy=False, p_now=102.05, a=0.5, c=0.10)
        assert len(got_rd_s) == 1 and got_rd_s[0].side == "sell"
        assert got_rd_s[0].target == pytest.approx(101.02)
        assert got_rd_s[0].stop == pytest.approx(102.26)


def test_no_look_ahead_across_coins() -> None:
    """Across 12 sets, changing trades of another coin or own coin from second `s` on leaves signals <= `s`."""
    own_sym = _TEST_TEN_COINS[0]
    other_sym = _TEST_TEN_COINS[1]
    coin7 = _TEST_TEN_COINS[7]
    configs = (
        (1, 3.0, (0.5, 0.25)),
        (2, 3.0, (0.5, 0.25)),
        (8, 3.0, (1, 100, 30)),
    )
    buy_totals: dict[int, int] = {1: 0, 2: 0, 8: 0}
    sell_totals: dict[int, int] = {1: 0, 2: 0, 8: 0}

    for i in range(12):
        trades_map, s0 = _make_ten_coin_set(68650 + i)
        s_end = s0 + 14_400
        # Put coin 7 at 100.00 at 750.100 and 4750.100 so exactly six other coins fall in event A and rise in event B.
        t750_ms = (s0 + 750) * 1000 + 100
        t4750_ms = (s0 + 4750) * 1000 + 100
        trades_map[coin7] = _replace_trade_price(trades_map[coin7], t750_ms, 100.00)
        trades_map[coin7] = _replace_trade_price(trades_map[coin7], t4750_ms, 100.00)
        days_base, feats_base, xc_base = _build_cross_for_day(trades_map, n_days=9, day_idx=8)
        base_sigs = {
            cfg: signals(days_base[own_sym], cfg[0], cfg[1], cfg[2], others=xc_base, feats=feats_base[own_sym])
            for cfg in configs
        }
        sig_secs: set[int] = set()
        for cfg in configs:
            in_win = [sig for sig in base_sigs[cfg] if s0 <= sig.s < s_end]
            for sig in in_win:
                sig_secs.add(sig.s)
                if sig.side == "buy":
                    buy_totals[cfg[0]] += 1
                else:
                    sell_totals[cfg[0]] += 1

        if i == 0:
            # With six falling coins (coin 7 flat at 750.100 and 4750.100), changing coin 1 at 750 removes 821.
            days_five, feats_five, xc_five = _rebuild_one_coin_cross(
                days_base,
                feats_base,
                other_sym,
                _replace_trade_price(trades_map[other_sym], t750_ms, 100.00),
                n_days=9,
                day_idx=8,
            )
            for cfg in (configs[0], configs[2]):
                six_at = [sig for sig in base_sigs[cfg] if sig.s == s0 + 821]
                five_at = [
                    sig
                    for sig in signals(
                        days_five[own_sym], cfg[0], cfg[1], cfg[2], others=xc_five, feats=feats_five[own_sym]
                    )
                    if sig.s == s0 + 821
                ]
                assert len(six_at) == 1 and six_at[0].side == "buy"
                assert five_at == []

        prev_rts_map: dict[str, list[int]] = {}
        for sym in (other_sym, own_sym):
            rts: list[int] = []
            mx = -1
            for _tid, t_ms, _px, _qty, _bm in trades_map[sym]:
                mx = t_ms if t_ms > mx else mx
                rts.append(mx)
            prev_rts_map[sym] = rts

        extra_secs = {s0 + 750, s0 + 4750, s0 + 8750, s0 + 12_750}
        cut_secs = sorted(sig_secs | extra_secs)
        for cut_s in cut_secs:
            cut_ms = cut_s * 1000
            # Run twice per cut so each end of the changed coin is tested as the last trade (fall and rise).
            added_variants = (
                ((cut_ms, 500.003, 9999.0, False), (cut_ms + 50, 10.007, 9999.0, True)),
                ((cut_ms, 10.007, 9999.0, True), (cut_ms + 50, 500.003, 9999.0, False)),
            )
            for changed_sym in (other_sym, own_sym):
                for added in added_variants:
                    kept = [
                        tr
                        for tr, rt in zip(trades_map[changed_sym], prev_rts_map[changed_sym], strict=True)
                        if rt < cut_ms
                    ]
                    next_id = (kept[-1][0] + 1) if kept else 1
                    for offset, (t_ms, px, qty, bm) in enumerate(added):
                        kept.append((next_id + offset, t_ms, px, qty, bm))
                    days_mod, feats_mod, xc_mod = _rebuild_one_coin_cross(
                        days_base, feats_base, changed_sym, kept, n_days=9, day_idx=8
                    )
                    for cfg in configs:
                        orig_up_to = [sig for sig in base_sigs[cfg] if sig.s <= cut_s]
                        mod_up_to = [
                            sig
                            for sig in signals(
                                days_mod[own_sym], cfg[0], cfg[1], cfg[2], others=xc_mod, feats=feats_mod[own_sym]
                            )
                            if sig.s <= cut_s
                        ]
                        assert mod_up_to == orig_up_to, (
                            f"cross-coin look-ahead at set={i} s={cut_s} coin={changed_sym} for {cfg}"
                        )
                        for sig in orig_up_to:
                            assert fill_chance(sig, days_mod[own_sym]) == fill_chance(sig, days_base[own_sym]), (
                                f"fill_chance look-ahead at set={i} s={cut_s} coin={changed_sym} "
                                f"sig_s={sig.s} for {cfg}"
                            )
                            assert posting_valid(days_mod[own_sym], sig.s) == posting_valid(
                                days_base[own_sym], sig.s
                            ), (
                                f"posting_valid look-ahead at set={i} s={cut_s} coin={changed_sym} "
                                f"sig_s={sig.s} for {cfg}"
                            )

    for cfg in configs:
        idea = cfg[0]
        assert buy_totals[idea] >= 10, f"idea {idea} held only {buy_totals[idea]} buys"
        assert sell_totals[idea] >= 10, f"idea {idea} held only {sell_totals[idea]} sells"
        print(f"HELD test_no_look_ahead_across_coins idea {idea} buys {buy_totals[idea]} sells {sell_totals[idea]}")


def test_no_look_ahead_ms_boundary_own_and_other() -> None:
    """At exact signal second `s` for ideas 1, 2, and 8 on both sides, 1000*s-1 flips it and 1000*s does not."""
    s0 = BASE_DAY_S + 8 * DAY_S
    own_sym = _TEST_TEN_COINS[0]
    configs = (
        (1, 3.0, (0.5, 0.25)),
        (2, 3.0, (0.5, 0.25)),
        (8, 3.0, (1, 100, 30)),
    )
    held_buys: dict[int, int] = {1: 0, 2: 0, 8: 0}
    held_sells: dict[int, int] = {1: 0, 2: 0, 8: 0}

    def add(
        tmap: dict[str, list[tuple[int, int, float, float, bool]]],
        nid: dict[str, int],
        sym: str,
        t_ms: int,
        px: float,
        qty: float,
        bm: bool,
    ) -> None:
        tid = nid[sym]
        tmap[sym].append((tid, t_ms, round(float(px), 2), round(float(qty), 4), bm))
        nid[sym] = tid + 1

    for j in range(10):
        for is_buy in (True, False):
            want_side = "buy" if is_buy else "sell"
            for idea, k_val, choice in configs:
                trades_map = _bg_ten_coin_trades(8)
                next_id = {sym: len(trades_map[sym]) + 1 for sym in _TEST_TEN_COINS}

                # Baseline at s0 + 490 for all 10 coins.
                # For buy, own baseline keeps 100.01 at 490.200 as before; for sell, both sides are 100.00.
                for sym in _TEST_TEN_COINS:
                    add(trades_map, next_id, sym, (s0 + 490) * 1000 + 100, 100.00, 0.1, True)
                    base_px = 100.01 if (is_buy and sym == own_sym) else 100.00
                    add(trades_map, next_id, sym, (s0 + 490) * 1000 + 200, base_px, 0.1, False)

                # Moving other coins: 1..6 for ideas 1 and 8, only 1..2 for idea 2.
                moving = _TEST_TEN_COINS[1:7] if idea in (1, 8) else _TEST_TEN_COINS[1:3]
                other_px = 99.50 if is_buy else 100.50
                for sym in moving:
                    add(trades_map, next_id, sym, (s0 + 750) * 1000 + 100, other_px, 1.0, is_buy)

                # Own coin big trade at 979.200 and small opposite trade at 980.100.
                if is_buy:
                    big_px = round(97.50 - 0.05 * j, 2)
                    add(trades_map, next_id, own_sym, (s0 + 979) * 1000 + 200, big_px, 10.0, True)
                    add(trades_map, next_id, own_sym, (s0 + 980) * 1000 + 100, round(big_px + 0.05, 2), 1.0, False)
                else:
                    big_px = round(102.50 + 0.05 * j, 2)
                    add(trades_map, next_id, own_sym, (s0 + 979) * 1000 + 200, big_px, 10.0, False)
                    add(trades_map, next_id, own_sym, (s0 + 980) * 1000 + 100, round(big_px - 0.05, 2), 1.0, True)

                days_base, feats_base, xc_base = _build_cross_for_day(trades_map, n_days=9, day_idx=8)
                base_all = signals(days_base[own_sym], idea, k_val, choice, others=xc_base, feats=feats_base[own_sym])
                in_win = [sig for sig in base_all if s0 + 900 <= sig.s < s0 + 1100]
                assert len(in_win) == 1 and in_win[0].side == want_side
                s_sig = in_win[0].s
                s_sig_ms = s_sig * 1000
                base_up_to = [sig for sig in base_all if sig.s <= s_sig]
                if is_buy:
                    held_buys[idea] += 1
                else:
                    held_sells[idea] += 1

                # Own coin trade back at the price of 300 s before: 1000*s-1 removes s, 1000*s leaves <= s intact.
                own_rev_px = 100.01 if is_buy else 100.00
                own_rev_bm = not is_buy
                own_before_tr = list(trades_map[own_sym])
                own_before_tr.append((next_id[own_sym], s_sig_ms - 1, own_rev_px, 1.0, own_rev_bm))
                d_ob, f_ob, xc_ob = _rebuild_one_coin_cross(
                    days_base, feats_base, own_sym, own_before_tr, n_days=9, day_idx=8
                )
                assert [
                    sig
                    for sig in signals(d_ob[own_sym], idea, k_val, choice, others=xc_ob, feats=f_ob[own_sym])
                    if sig.s == s_sig
                ] == []

                own_at_tr = list(trades_map[own_sym])
                own_at_tr.append((next_id[own_sym], s_sig_ms, own_rev_px, 1.0, own_rev_bm))
                d_oa, f_oa, xc_oa = _rebuild_one_coin_cross(
                    days_base, feats_base, own_sym, own_at_tr, n_days=9, day_idx=8
                )
                assert [
                    sig
                    for sig in signals(d_oa[own_sym], idea, k_val, choice, others=xc_oa, feats=f_oa[own_sym])
                    if sig.s <= s_sig
                ] == base_up_to

                # Other coin trade: coin 1 back to 100.00 (ideas 1/8) or coin 5 to 99.50/100.50 (idea 2).
                if idea in (1, 8):
                    other_sym = _TEST_TEN_COINS[1]
                    oth_px = 100.00
                    oth_bm = not is_buy
                else:
                    other_sym = _TEST_TEN_COINS[5]
                    oth_px = 99.50 if is_buy else 100.50
                    oth_bm = is_buy

                oth_before_tr = list(trades_map[other_sym])
                oth_before_tr.append((next_id[other_sym], s_sig_ms - 1, oth_px, 1.0, oth_bm))
                d_xb, f_xb, xc_xb = _rebuild_one_coin_cross(
                    days_base, feats_base, other_sym, oth_before_tr, n_days=9, day_idx=8
                )
                assert [
                    sig
                    for sig in signals(d_xb[own_sym], idea, k_val, choice, others=xc_xb, feats=f_xb[own_sym])
                    if sig.s == s_sig
                ] == []

                oth_at_tr = list(trades_map[other_sym])
                oth_at_tr.append((next_id[other_sym], s_sig_ms, oth_px, 1.0, oth_bm))
                d_xa, f_xa, xc_xa = _rebuild_one_coin_cross(
                    days_base, feats_base, other_sym, oth_at_tr, n_days=9, day_idx=8
                )
                assert [
                    sig
                    for sig in signals(d_xa[own_sym], idea, k_val, choice, others=xc_xa, feats=f_xa[own_sym])
                    if sig.s <= s_sig
                ] == base_up_to

    for idea in (1, 2, 8):
        assert held_buys[idea] == 10
        assert held_sells[idea] == 10
        print(
            f"HELD test_no_look_ahead_ms_boundary_own_and_other "
            f"idea {idea} buys {held_buys[idea]} sells {held_sells[idea]}"
        )


def test_daily_figures_do_not_know_their_own_day() -> None:
    """Day 9's daily figures are identical whether day 9 is quiet or wild; day 10's figures differ."""
    bg, tid = _background_trades(9)
    s9 = BASE_DAY_S + 9 * DAY_S
    s10 = BASE_DAY_S + 10 * DAY_S

    quiet_trades = list(bg) + [
        (tid, (s9 + 100) * 1000, 100.00, 1.0, True),
        (tid + 1, (s9 + 200) * 1000, 100.01, 1.0, False),
        (tid + 2, (s10 + 100) * 1000, 100.00, 1.0, True),
        (tid + 3, (s10 + 200) * 1000, 100.01, 1.0, False),
    ]
    wild_trades = list(bg) + [
        (tid, (s9 + 100) * 1000, 100.003, 10_000.0, True),
        (tid + 1, (s9 + 200) * 1000, 150.007, 10_000.0, False),
        (tid + 2, (s9 + 4000) * 1000, 60.001, 10_000.0, True),
        (tid + 3, (s9 + 8000) * 1000, 180.009, 10_000.0, False),
        (tid + 4, (s10 + 100) * 1000, 100.00, 1.0, True),
        (tid + 5, (s10 + 200) * 1000, 100.01, 1.0, False),
    ]

    days_quiet = _build_days(quiet_trades, n_days=11)
    days_wild = _build_days(wild_trades, n_days=11)

    q9, w9 = days_quiet[9], days_wild[9]
    assert q9.u == w9.u
    assert q9.v == w9.v
    assert q9.d_bp == w9.d_bp
    assert q9.step_e8 == w9.step_e8
    assert np.array_equal(q9.box_widths, w9.box_widths, equal_nan=True)

    q10, w10 = days_quiet[10], days_wild[10]
    assert q10.u != w10.u
    assert q10.v != w10.v
    assert q10.step_e8 != w10.step_e8
    assert not np.array_equal(q10.box_widths, w10.box_widths, equal_nan=True)


def test_cross_coin_uses_the_previous_days_figures_before_midnight() -> None:
    """In the 60 s before midnight cross_coin uses prev_daily u[300]; from midnight on it uses today's u[300]."""
    s0 = BASE_DAY_S + 20 * DAY_S
    u_today = {120: 10.0, 300: 10.0, 600: 10.0, 900: 10.0, 3600: 20.0}
    u_prev = {120: 10.0, 300: 500.0, 600: 10.0, 900: 10.0, 3600: 20.0}
    v_map = {60: 10.0, 120: 10.0, 600: 10.0}
    prev_daily = DailyFigures(u=u_prev, v=v_map, d_bp=20.0, step_e8=1_000_000, box_widths=np.full(720, 80.0))

    # All prices are 100.00 until s0 - 200 (index PREFIX_S - 200) and 99.50 from there on.
    # For every f in [0, 120) (seconds s0 - 60 .. s0 + 59):
    #   P(s) = 99.50 (indices PREFIX_S - 61 .. PREFIX_S + 58)
    #   P(s - 300) = 100.00 (indices PREFIX_S - 361 .. PREFIX_S - 242, all < PREFIX_S - 200)
    #   R(300) = 10_000 * ln(99.50 / 100.00) ~ -50.13 bp.
    # Before midnight (f in [0, 60)): U(300) = 500.0 > 50.13 -> 0 other coins down or moved.
    # After midnight (f in [60, 120)): U(300) = 10.0 <= 50.13 -> all 9 other coins down and moved.
    items: list[tuple[Day, Any]] = []
    for sym in _TEST_TEN_COINS:
        day = _blank_day(start_s=s0, symbol=sym, u=u_today, v=v_map, prev_daily=prev_daily)
        day.last_price[: PREFIX_S - 200] = 100.00
        day.last_price[PREFIX_S - 200 :] = 99.50
        items.append((day, features(day)))

    xc = cross_coin(items)
    for row in range(len(_TEST_TEN_COINS)):
        assert np.all(xc.other_down[row, :60] == 0)
        assert np.all(xc.other_moved[row, :60] == 0)
        assert np.all(xc.other_down[row, 60:120] == 9)
        assert np.all(xc.other_moved[row, 60:120] == 9)
