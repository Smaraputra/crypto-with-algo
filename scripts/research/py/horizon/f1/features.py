"""horizon-f1 features, usable decision seconds, reasons, and targets (rule 2, rule 3, rule 4)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np

from horizon.f1 import data, grid, lock, readings

__all__ = [
    "DayFeatures",
    "DayInputs",
    "HORIZONS_S",
    "PRE_TICKS",
    "REASONS",
    "compute_day",
    "make_inputs",
]

PRE_TICKS: int = 3_010
HORIZONS_S: tuple[int, ...] = readings.NULL_HORIZONS_S
REASONS: tuple[str, ...] = (
    "usable",
    "lighter_row",
    "binance_state",
    "lighter_feature",
    "binance_feature",
    "gap_feature",
    "gap_line",
)


@dataclass
class DayInputs:
    day: dt.date
    lighter: grid.VenueGrid
    binance: grid.VenueGrid
    prints: data.PrintRows
    gap_mask: np.ndarray


def make_inputs(
    day: dt.date,
    lighter: grid.VenueGrid,
    binance: grid.VenueGrid,
    prints: data.PrintRows,
    gap_mask: np.ndarray,
    prev_lighter: grid.VenueGrid | None = None,
    prev_binance: grid.VenueGrid | None = None,
    prev_prints: data.PrintRows | None = None,
) -> DayInputs:
    """lighter and binance are the day's own grids (grid.N_TICKS ticks from day_start). prev_* are the previous
    day's own grid and prints, or None when the previous day is before lock.READ_FIRST_DATE or has no data. The
    front PRE_TICKS are grid.tail(prev, PRE_TICKS) or grid.empty_grid(day_start - 100 * PRE_TICKS, PRE_TICKS),
    joined with grid.concat. prints = the previous day's prints with t >= day_start - 30,000 followed by the day's
    prints (each field concatenated in that order). ValueError when a grid has the wrong start_ms or length, when
    gap_mask is not a bool array of lock.DAY_S, or when prev_* is given although day == lock.READ_FIRST_DATE."""
    day_start = data.day_start_ms(day)
    if lighter.start_ms != day_start or len(lighter) != grid.N_TICKS:
        raise ValueError("lighter grid has wrong start_ms or length")
    if binance.start_ms != day_start or len(binance) != grid.N_TICKS:
        raise ValueError("binance grid has wrong start_ms or length")
    if not isinstance(gap_mask, np.ndarray) or gap_mask.dtype != bool or gap_mask.shape != (lock.DAY_S,):
        raise ValueError("gap_mask must be a bool array of shape (DAY_S,)")
    if day == lock.READ_FIRST_DATE:
        if prev_lighter is not None or prev_binance is not None or prev_prints is not None:
            raise ValueError("prev_* given although day == lock.READ_FIRST_DATE")

    pre_start_ms = day_start - lock.TICK_MS * PRE_TICKS
    if prev_lighter is not None:
        front_lighter = grid.tail(prev_lighter, PRE_TICKS)
    else:
        front_lighter = grid.empty_grid(pre_start_ms, PRE_TICKS)
    ext_lighter = grid.concat([front_lighter, lighter])

    if prev_binance is not None:
        front_binance = grid.tail(prev_binance, PRE_TICKS)
    else:
        front_binance = grid.empty_grid(pre_start_ms, PRE_TICKS)
    ext_binance = grid.concat([front_binance, binance])

    if prev_prints is not None:
        mask = prev_prints.t >= day_start - 30_000
        comb_t = np.concatenate([prev_prints.t[mask], prints.t])
        comb_recv = np.concatenate([prev_prints.recv[mask], prints.recv])
        comb_usd = np.concatenate([prev_prints.usd[mask], prints.usd])
        comb_buy = np.concatenate([prev_prints.buy[mask], prints.buy])
        comb_liq = np.concatenate([prev_prints.liq[mask], prints.liq])
        comb_trade = np.concatenate([prev_prints.trade[mask], prints.trade])
        comb_fee = np.concatenate([prev_prints.fee_class[mask], prints.fee_class])
        comb_prints = data.PrintRows(
            t=comb_t,
            recv=comb_recv,
            usd=comb_usd,
            buy=comb_buy,
            liq=comb_liq,
            trade=comb_trade,
            fee_class=comb_fee,
        )
    else:
        comb_prints = prints

    return DayInputs(
        day=day,
        lighter=ext_lighter,
        binance=ext_binance,
        prints=comb_prints,
        gap_mask=gap_mask,
    )


@dataclass
class DayFeatures:
    day: dt.date
    x: np.ndarray
    usable: np.ndarray
    reason: np.ndarray
    lighter_ok: np.ndarray
    binance_ok: np.ndarray
    st: np.ndarray
    spread: np.ndarray
    y: np.ndarray


def _compute_ofi(
    venue_grid: grid.VenueGrid,
    state_idx: np.ndarray,
    i_k: np.ndarray,
    w: int,
    require_row_k: np.ndarray | None = None,
) -> np.ndarray:
    w_ticks = w // lock.TICK_MS
    n_ticks = len(venue_grid)
    lp = grid.last_present(venue_grid.present)
    p = np.full(n_ticks, -1, dtype=np.int64)
    p[1:] = lp[:-1]

    has_p = venue_grid.present & (p >= 0)
    e = np.zeros(n_ticks, dtype=np.float64)
    if np.any(has_p):
        n_idx = np.where(has_p)[0]
        p_idx = p[has_p]
        bid_n = venue_grid.bid[n_idx]
        bid_p = venue_grid.bid[p_idx]
        ask_n = venue_grid.ask[n_idx]
        ask_p = venue_grid.ask[p_idx]
        bid_sz_n = venue_grid.bid_sz[n_idx]
        bid_sz_p = venue_grid.bid_sz[p_idx]
        ask_sz_n = venue_grid.ask_sz[n_idx]
        ask_sz_p = venue_grid.ask_sz[p_idx]

        term1 = (bid_n >= bid_p).astype(np.float64) * bid_sz_n
        term2 = (bid_n <= bid_p).astype(np.float64) * bid_sz_p
        term3 = (ask_n <= ask_p).astype(np.float64) * ask_sz_n
        term4 = (ask_n >= ask_p).astype(np.float64) * ask_sz_p
        e[n_idx] = term1 - term2 - term3 + term4

    sz = np.where(venue_grid.present, venue_grid.bid_sz + venue_grid.ask_sz, 0.0)

    starts = i_k - w_ticks + 1
    view_e = np.lib.stride_tricks.sliding_window_view(e, w_ticks)
    sum_e = view_e[starts].sum(axis=1)

    view_sz = np.lib.stride_tricks.sliding_window_view(sz, w_ticks)
    sum_sz = view_sz[starts].sum(axis=1)

    c_pres = np.empty(n_ticks + 1, dtype=np.int64)
    c_pres[0] = 0
    np.cumsum(venue_grid.present.astype(np.int64), out=c_pres[1:])
    cnt = c_pres[i_k + 1] - c_pres[i_k - w_ticks + 1]

    defined = (state_idx[i_k - w_ticks] >= 0) & (state_idx[i_k] >= 0) & (10 * cnt >= 9 * w_ticks)
    if require_row_k is not None:
        defined = defined & require_row_k

    with np.errstate(divide="ignore", invalid="ignore"):
        d_val = sum_sz / cnt
        ofi_val = np.clip(sum_e / d_val, -lock.OFI_CLIP, lock.OFI_CLIP)

    return np.where(defined, ofi_val, np.nan)


def compute_day(inp: DayInputs) -> DayFeatures:
    """Computes the 25 features, decision second status, reasons, and targets for one day."""
    k = np.arange(lock.DAY_S, dtype=np.int64)
    day_start = data.day_start_ms(inp.day)
    t_k = day_start + lock.SECOND_MS * k
    i_k = PRE_TICKS + 10 * k

    lighter_grid = inp.lighter
    binance_grid = inp.binance
    state_l = grid.state_index(lighter_grid.present)
    state_b = grid.state_index(binance_grid.present)

    row_k = lighter_grid.present[i_k]
    st = np.where(row_k, lighter_grid.st[i_k], data.MISSING_TIME)

    mid_l = (lighter_grid.bid + lighter_grid.ask) / 2.0
    mid_b = (binance_grid.bid + binance_grid.ask) / 2.0

    with np.errstate(divide="ignore", invalid="ignore"):
        spread_unclipped = np.where(
            row_k,
            10_000.0 * (lighter_grid.ask[i_k] - lighter_grid.bid[i_k]) / mid_l[i_k],
            np.nan,
        )
    spread = spread_unclipped

    # 1. l_imb
    with np.errstate(divide="ignore", invalid="ignore"):
        l_imb_val = (lighter_grid.bid_sz[i_k] - lighter_grid.ask_sz[i_k]) / (
            lighter_grid.bid_sz[i_k] + lighter_grid.ask_sz[i_k]
        )
    l_imb = np.where(row_k, l_imb_val, np.nan)

    # 2. l_spread
    l_spread = np.where(row_k, np.clip(spread_unclipped, 0.0, lock.SPREAD_CLIP), np.nan)

    # 3. l_ret_w
    l_ret_list: list[np.ndarray] = []
    for w in lock.RET_WINDOWS_MS:
        w_ticks = w // lock.TICK_MS
        j = state_l[i_k - w_ticks]
        def_ret = row_k & (j >= 0)
        with np.errstate(divide="ignore", invalid="ignore"):
            safe_j = np.where(def_ret, j, 0)
            ret_val = np.clip(
                10_000.0 * np.log(mid_l[i_k] / mid_l[safe_j]),
                -lock.RET_CLIP,
                lock.RET_CLIP,
            )
        l_ret_list.append(np.where(def_ret, ret_val, np.nan))

    # 4. l_ofi_w
    l_ofi_list: list[np.ndarray] = []
    for w in lock.OFI_WINDOWS_MS:
        l_ofi_list.append(_compute_ofi(lighter_grid, state_l, i_k, w, require_row_k=row_k))

    # 5. l_flow_w and 6. l_liq
    pt = inp.prints.t
    precv = inp.prints.recv
    pusd = inp.prints.usd
    pbuy = inp.prints.buy
    pliq = inp.prints.liq
    n_prints = len(pt)

    if n_prints > 0:
        order = np.argsort(pt, kind="stable")
        pt = pt[order]
        precv = precv[order]
        pusd = pusd[order]
        pbuy = pbuy[order]
        pliq = pliq[order]

    flow_sums: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for w in lock.FLOW_WINDOWS_MS:
        if n_prints > 0:
            buy_u = np.where(pbuy, pusd, 0.0)
            sell_u = np.where(~pbuy, pusd, 0.0)
            cb = np.zeros(n_prints + 1, dtype=np.float64)
            cs = np.zeros(n_prints + 1, dtype=np.float64)
            cc = np.zeros(n_prints + 1, dtype=np.int64)
            np.cumsum(buy_u, out=cb[1:])
            np.cumsum(sell_u, out=cs[1:])
            np.cumsum(np.ones(n_prints, dtype=np.int64), out=cc[1:])
            lo = np.searchsorted(pt, t_k - w, side="left")
            hi = np.searchsorted(pt, t_k, side="left")
            b_sum = cb[hi] - cb[lo]
            s_sum = cs[hi] - cs[lo]
            c_cnt = cc[hi] - cc[lo]
        else:
            b_sum = np.zeros(lock.DAY_S, dtype=np.float64)
            s_sum = np.zeros(lock.DAY_S, dtype=np.float64)
            c_cnt = np.zeros(lock.DAY_S, dtype=np.int64)
        flow_sums[w] = (b_sum, s_sum, c_cnt)

    if n_prints > 0:
        l_buy_u = np.where(pliq & pbuy, pusd, 0.0)
        l_sell_u = np.where(pliq & ~pbuy, pusd, 0.0)
        l_cb = np.zeros(n_prints + 1, dtype=np.float64)
        l_cs = np.zeros(n_prints + 1, dtype=np.float64)
        l_cc = np.zeros(n_prints + 1, dtype=np.int64)
        np.cumsum(l_buy_u, out=l_cb[1:])
        np.cumsum(l_sell_u, out=l_cs[1:])
        np.cumsum(pliq.astype(np.int64), out=l_cc[1:])
        lo_l = np.searchsorted(pt, t_k - lock.LIQ_WINDOW_MS, side="left")
        hi_l = np.searchsorted(pt, t_k, side="left")
        liq_b_sum = l_cb[hi_l] - l_cb[lo_l]
        liq_s_sum = l_cs[hi_l] - l_cs[lo_l]
        liq_c_cnt = l_cc[hi_l] - l_cc[lo_l]
    else:
        liq_b_sum = np.zeros(lock.DAY_S, dtype=np.float64)
        liq_s_sum = np.zeros(lock.DAY_S, dtype=np.float64)
        liq_c_cnt = np.zeros(lock.DAY_S, dtype=np.int64)

    # A print surely counts wherever it is in time when it was received at or before the first whole second after
    # its exchange time AND that second's row was not sampled before its own tick. Every other pair of print and
    # second is checked one by one: the seconds of a print received after that first whole second, and every second
    # whose row has st below its tick (not expected from the recorder, handled so that nothing rests on it).
    affected_k: set[int] = {int(v) for v in np.flatnonzero(row_k & (st < t_k))}
    if n_prints > 0:
        k1_arr = (pt - day_start) // lock.SECOND_MS + 1
        k2_arr = (pt - day_start + max(*lock.FLOW_WINDOWS_MS, lock.LIQ_WINDOW_MS)) // lock.SECOND_MS
        maybe_late = precv > day_start + lock.SECOND_MS * k1_arr
        for p_idx in np.flatnonzero(maybe_late):
            recv_p = int(precv[p_idx])
            for sec in range(max(0, int(k1_arr[p_idx])), min(lock.DAY_S - 1, int(k2_arr[p_idx])) + 1):
                if row_k[sec] and recv_p > st[sec]:
                    affected_k.add(sec)

    for sec in affected_k:
        t_sec = t_k[sec]
        st_sec = st[sec]
        p_lo = np.searchsorted(pt, t_sec - 30_000, side="left")
        p_hi = np.searchsorted(pt, t_sec, side="left")
        if p_hi > p_lo:
            sub_pt = pt[p_lo:p_hi]
            sub_recv = precv[p_lo:p_hi]
            sub_usd = pusd[p_lo:p_hi]
            sub_buy = pbuy[p_lo:p_hi]
            sub_liq = pliq[p_lo:p_hi]
            valid_recv = sub_recv <= st_sec
            for w in lock.FLOW_WINDOWS_MS:
                m = valid_recv & (sub_pt >= t_sec - w)
                cnt = int(np.count_nonzero(m))
                b_s = float(np.sum(sub_usd[m & sub_buy])) if cnt > 0 else 0.0
                s_s = float(np.sum(sub_usd[m & ~sub_buy])) if cnt > 0 else 0.0
                flow_sums[w][0][sec] = b_s
                flow_sums[w][1][sec] = s_s
                flow_sums[w][2][sec] = cnt
            m_liq = valid_recv & sub_liq
            cnt_liq = int(np.count_nonzero(m_liq))
            b_liq = float(np.sum(sub_usd[m_liq & sub_buy])) if cnt_liq > 0 else 0.0
            s_liq = float(np.sum(sub_usd[m_liq & ~sub_buy])) if cnt_liq > 0 else 0.0
            liq_b_sum[sec] = b_liq
            liq_s_sum[sec] = s_liq
            liq_c_cnt[sec] = cnt_liq
        else:
            for w in lock.FLOW_WINDOWS_MS:
                flow_sums[w][0][sec] = 0.0
                flow_sums[w][1][sec] = 0.0
                flow_sums[w][2][sec] = 0
            liq_b_sum[sec] = 0.0
            liq_s_sum[sec] = 0.0
            liq_c_cnt[sec] = 0

    l_flow_list: list[np.ndarray] = []
    for w in lock.FLOW_WINDOWS_MS:
        b_s, s_s, c_cnt = flow_sums[w]
        def_flow = row_k & (t_k - w >= lock.READ_START_MS)
        with np.errstate(divide="ignore", invalid="ignore"):
            tot = b_s + s_s
            f_val = np.where(c_cnt > 0, (b_s - s_s) / tot, 0.0)
        l_flow_list.append(np.where(def_flow, f_val, np.nan))

    def_liq = row_k & (t_k - lock.LIQ_WINDOW_MS >= lock.READ_START_MS)
    with np.errstate(divide="ignore", invalid="ignore"):
        tot_liq = liq_b_sum + liq_s_sum
        l_val = np.where(liq_c_cnt > 0, (liq_b_sum - liq_s_sum) / tot_liq, 0.0)
    l_liq = np.where(def_liq, l_val, np.nan)

    # 7. b_imb
    b = state_b[i_k]
    def_b = b >= 0
    safe_b = np.where(def_b, b, 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        b_imb_val = (binance_grid.bid_sz[safe_b] - binance_grid.ask_sz[safe_b]) / (
            binance_grid.bid_sz[safe_b] + binance_grid.ask_sz[safe_b]
        )
    b_imb = np.where(def_b, b_imb_val, np.nan)

    # 8. b_spread
    with np.errstate(divide="ignore", invalid="ignore"):
        b_spread_val = np.clip(
            10_000.0 * (binance_grid.ask[safe_b] - binance_grid.bid[safe_b]) / mid_b[safe_b],
            0.0,
            lock.SPREAD_CLIP,
        )
    b_spread = np.where(def_b, b_spread_val, np.nan)

    # 9. b_ret_w
    b_ret_list: list[np.ndarray] = []
    for w in lock.RET_WINDOWS_MS:
        w_ticks = w // lock.TICK_MS
        j = state_b[i_k - w_ticks]
        def_b_ret = (b >= 0) & (j >= 0)
        with np.errstate(divide="ignore", invalid="ignore"):
            safe_j = np.where(def_b_ret, j, 0)
            safe_b_ret = np.where(def_b_ret, b, 0)
            ret_val = np.clip(
                10_000.0 * np.log(mid_b[safe_b_ret] / mid_b[safe_j]),
                -lock.RET_CLIP,
                lock.RET_CLIP,
            )
        b_ret_list.append(np.where(def_b_ret, ret_val, np.nan))

    # 10. b_ofi_w
    b_ofi_list: list[np.ndarray] = []
    for w in lock.OFI_WINDOWS_MS:
        b_ofi_list.append(_compute_ofi(binance_grid, state_b, i_k, w, require_row_k=None))

    # 11. b_gap
    m = np.arange(-lock.GAP_WINDOW_S, lock.DAY_S, dtype=np.int64)
    idx_m = PRE_TICKS + 10 * m
    st_l_m = state_l[idx_m]
    st_b_m = state_b[idx_m]
    both_m = (st_l_m >= 0) & (st_b_m >= 0)
    safe_l_gap = np.where(both_m, st_l_m, 0)
    safe_b_gap = np.where(both_m, st_b_m, 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        g_all = 10_000.0 * np.log(mid_b[safe_b_gap] / mid_l[safe_l_gap])
    g_m = np.where(both_m, g_all, 0.0)

    c_both = np.zeros(len(m) + 1, dtype=np.int64)
    np.cumsum(both_m.astype(np.int64), out=c_both[1:])
    cnt_gap = c_both[k + lock.GAP_WINDOW_S] - c_both[k]
    # R3.8: the sum over the 300 seconds before t, taken over the window's own values (position k holds second k - 300)
    sum_g = np.lib.stride_tricks.sliding_window_view(g_m, lock.GAP_WINDOW_S)[k].sum(axis=1)

    pos_k = k + lock.GAP_WINDOW_S
    both_k = both_m[pos_k]
    g_k = g_m[pos_k]

    def_gap = both_k & (cnt_gap >= lock.GAP_MIN_POINTS) & (t_k - 300_000 >= lock.READ_START_MS)
    with np.errstate(divide="ignore", invalid="ignore"):
        mean_g = np.where(cnt_gap > 0, sum_g / cnt_gap, 0.0)
        diff_g = np.clip(g_k - mean_g, -lock.GAP_CLIP, lock.GAP_CLIP)
    b_gap = np.where(def_gap, diff_g, np.nan)

    # 25 features in readings.FEATURE_NAMES order
    x = np.column_stack(
        [
            l_imb,
            l_spread,
            *l_ret_list,
            *l_ofi_list,
            *l_flow_list,
            l_liq,
            b_imb,
            b_spread,
            *b_ret_list,
            *b_ofi_list,
            b_gap,
        ]
    )

    lighter_ok = ~np.isnan(x[:, : lock.LIGHTER_FEATURES]).any(axis=1)
    binance_ok = ~np.isnan(x[:, lock.LIGHTER_FEATURES :]).any(axis=1)
    usable = row_k & (state_b[i_k] >= 0) & lighter_ok & binance_ok & ~inp.gap_mask

    reason = np.zeros(lock.DAY_S, dtype=np.int8)
    cond6 = inp.gap_mask
    cond5 = np.isnan(x[:, 24])
    cond4 = np.isnan(x[:, 14:24]).any(axis=1)
    cond3 = ~lighter_ok
    cond2 = state_b[i_k] < 0
    cond1 = ~row_k

    reason = np.where(cond6, np.int8(6), reason)
    reason = np.where(cond5, np.int8(5), reason)
    reason = np.where(cond4, np.int8(4), reason)
    reason = np.where(cond3, np.int8(3), reason)
    reason = np.where(cond2, np.int8(2), reason)
    reason = np.where(cond1, np.int8(1), reason)

    # Targets y
    y = np.full((lock.DAY_S, len(HORIZONS_S)), np.nan, dtype=np.float64)
    fill_delay_ticks = lock.FILL_DELAY_MS // lock.TICK_MS
    grid_total_len = PRE_TICKS + grid.N_TICKS
    for col, h in enumerate(HORIZONS_S):
        a = i_k + fill_delay_ticks
        b_target = a + 10 * h
        in_bounds = b_target < grid_total_len
        safe_a = np.where(in_bounds, a, 0)
        safe_b_tgt = np.where(in_bounds, b_target, 0)
        valid_y = in_bounds & lighter_grid.present[safe_a] & lighter_grid.present[safe_b_tgt]
        with np.errstate(divide="ignore", invalid="ignore"):
            safe_va = np.where(valid_y, a, 0)
            safe_vb = np.where(valid_y, b_target, 0)
            target_val = 10_000.0 * np.log(mid_l[safe_vb] / mid_l[safe_va])
        y[:, col] = np.where(valid_y, target_val, np.nan)

    return DayFeatures(
        day=inp.day,
        x=x,
        usable=usable,
        reason=reason,
        lighter_ok=lighter_ok,
        binance_ok=binance_ok,
        st=st,
        spread=spread,
        y=y,
    )
