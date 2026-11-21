"""Descriptive numbers of one coin and day for rule 8 of the horizon-f1 lock (reported, not judged)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping

import numpy as np

from horizon.f1 import data, features, grid, lock, store

__all__ = [
    "FEE_CLASSES",
    "LATE_SAMPLE_MS",
    "MOVE10_TICKS",
    "MOVE400_TICKS",
    "OLD_FRAME_MS",
    "coin_notes",
    "day_notes",
]

MOVE10_TICKS = 100  # 10 seconds (R8.7)
MOVE400_TICKS = 4  # 400 ms (R8.9)
OLD_FRAME_MS = 1_000  # rule 8: a Binance row whose st - exch is above this
LATE_SAMPLE_MS = 50  # R2.1
FEE_CLASSES = (0, 1, 2)  # data.PrintRows.fee_class: no tfee, tfee zero, tfee positive


def coin_notes(
    day: dt.date,
    lighter: grid.VenueGrid,
    binance: grid.VenueGrid,
    prints: data.PrintRows,
    feats: features.DayFeatures,
) -> tuple[dict, dict[int, np.ndarray]]:
    """Descriptive numbers and fee moves for one coin and day."""
    day_start = data.day_start_ms(day)
    n_seconds = len(feats.usable)
    k_all = np.arange(n_seconds, dtype=np.int64)

    # 1. usable and reasons
    usable_count = int(np.sum(feats.usable))
    reasons_list = [int(x) for x in np.bincount(feats.reason, minlength=len(features.REASONS))]

    # 2. duplicates
    duplicates_dict = {
        "lighter": int(lighter.duplicates),
        "binance": int(binance.duplicates),
    }

    # 3. st_outside (R2.1)
    usable_mask = feats.usable.astype(bool)
    if not np.any(usable_mask):
        st_outside = 0
    else:
        k_usable = k_all[usable_mask]
        diff = feats.st[usable_mask] - (day_start + 1_000 * k_usable)
        st_outside = int(np.count_nonzero((diff > LATE_SAMPLE_MS) | (diff < 0)))

    # 4. range_bps (R8.4)
    lighter_pres = lighter.present.astype(bool)
    if not np.any(lighter_pres):
        range_bps = None
    else:
        mids = (lighter.bid[lighter_pres] + lighter.ask[lighter_pres]) / 2.0
        range_bps = float(10_000.0 * np.log(np.max(mids) / np.min(mids)))

    # 5. move10 (R8.7)
    n_ticks_lighter = len(lighter.present)
    i0_10 = 10 * k_all
    i1_10 = i0_10 + MOVE10_TICKS
    valid_10 = i1_10 < n_ticks_lighter
    if not np.any(valid_10):
        move10_dict = {
            "usable": {"sum": 0.0, "n": 0},
            "other": {"sum": 0.0, "n": 0},
        }
    else:
        k_v10 = k_all[valid_10]
        i0_v10 = i0_10[valid_10]
        i1_v10 = i1_10[valid_10]
        pres_10 = lighter.present[i0_v10] & lighter.present[i1_v10]
        if not np.any(pres_10):
            move10_dict = {
                "usable": {"sum": 0.0, "n": 0},
                "other": {"sum": 0.0, "n": 0},
            }
        else:
            k_p10 = k_v10[pres_10]
            i0_p10 = i0_v10[pres_10]
            i1_p10 = i1_v10[pres_10]
            mid0_10 = (lighter.bid[i0_p10] + lighter.ask[i0_p10]) / 2.0
            mid1_10 = (lighter.bid[i1_p10] + lighter.ask[i1_p10]) / 2.0
            m10 = np.abs(10_000.0 * np.log(mid1_10 / mid0_10))
            is_u10 = feats.usable[k_p10].astype(bool)
            u_sum = float(m10[is_u10].sum()) if np.any(is_u10) else 0.0
            u_n = int(np.count_nonzero(is_u10))
            o_sum = float(m10[~is_u10].sum()) if np.any(~is_u10) else 0.0
            o_n = int(np.count_nonzero(~is_u10))
            move10_dict = {
                "usable": {"sum": u_sum, "n": u_n},
                "other": {"sum": o_sum, "n": o_n},
            }

    # 6. binance_age (rule 8)
    usable_k = np.flatnonzero(feats.usable)
    if len(usable_k) == 0:
        binance_age_dict = {
            "usable": [0] * 24,
            "old": [0] * 24,
            "no_exch": [0] * 24,
        }
    else:
        h_usable = usable_k // 3600
        usable_by_hour = np.bincount(h_usable, minlength=24).astype(int).tolist()
        old_by_hour = [0] * 24
        no_exch_by_hour = [0] * 24
        if len(binance.present) > 0:
            b_all = grid.state_index(binance.present)
            i_k_usable = 10 * usable_k
            valid_b_ticks = i_k_usable < len(b_all)
            if np.any(valid_b_ticks):
                k_b_valid = usable_k[valid_b_ticks]
                b = b_all[i_k_usable[valid_b_ticks]]
                has_state = b >= 0
                if np.any(has_state):
                    b_st = b[has_state]
                    h_st = k_b_valid[has_state] // 3600
                    exch = binance.exch[b_st]
                    st = binance.st[b_st]
                    old_mask = (exch != data.MISSING_TIME) & (st - exch > OLD_FRAME_MS)
                    no_exch_mask = exch == data.MISSING_TIME
                    if np.any(old_mask):
                        old_by_hour = np.bincount(h_st[old_mask], minlength=24).astype(int).tolist()
                    if np.any(no_exch_mask):
                        no_exch_by_hour = np.bincount(h_st[no_exch_mask], minlength=24).astype(int).tolist()
        binance_age_dict = {
            "usable": usable_by_hour,
            "old": old_by_hour,
            "no_exch": no_exch_by_hour,
        }

    # 7. clock (R8.9)
    i0_clock = 10 * k_all
    valid_i0 = i0_clock < n_ticks_lighter
    if not np.any(valid_i0):
        k_pres_clock = np.empty(0, dtype=np.int64)
    else:
        k_cand_c = k_all[valid_i0]
        i0_cand_c = i0_clock[valid_i0]
        pres_c = lighter.present[i0_cand_c]
        k_pres_clock = k_cand_c[pres_c]
        i0_pres_clock = i0_cand_c[pres_c]

    if len(k_pres_clock) == 0:
        group_names = ("all", "mark", "rest", "h21", "not_h21")
        clock_dict = {g: {"spread_sum": 0.0, "spread_n": 0, "move_sum": 0.0, "move_n": 0} for g in group_names}
    else:
        bid0_c = lighter.bid[i0_pres_clock]
        ask0_c = lighter.ask[i0_pres_clock]
        mid0_c = (bid0_c + ask0_c) / 2.0
        spreads_c = 10_000.0 * (ask0_c - bid0_c) / mid0_c

        i1_pres_clock = i0_pres_clock + MOVE400_TICKS
        valid_i1 = i1_pres_clock < n_ticks_lighter
        has_move_c = np.zeros(len(k_pres_clock), dtype=bool)
        has_move_c[valid_i1] = lighter.present[i1_pres_clock[valid_i1]]
        moves_c = np.zeros(len(k_pres_clock), dtype=np.float64)
        if np.any(has_move_c):
            i1_valid_c = i1_pres_clock[has_move_c]
            mid1_c = (lighter.bid[i1_valid_c] + lighter.ask[i1_valid_c]) / 2.0
            moves_c[has_move_c] = np.abs(10_000.0 * np.log(mid1_c / mid0_c[has_move_c]))

        group_masks = {
            "all": np.ones(len(k_pres_clock), dtype=bool),
            "mark": (k_pres_clock % 300) <= 10,
            "rest": ((k_pres_clock % 300) >= 20) & ((k_pres_clock % 300) <= 50),
            "h21": (k_pres_clock // 3600) == 21,
            "not_h21": (k_pres_clock // 3600) != 21,
        }
        clock_dict = {}
        for g_name, g_mask in group_masks.items():
            g_move_mask = g_mask & has_move_c
            s_sum = float(spreads_c[g_mask].sum()) if np.any(g_mask) else 0.0
            s_n = int(np.count_nonzero(g_mask))
            m_sum = float(moves_c[g_move_mask].sum()) if np.any(g_move_mask) else 0.0
            m_n = int(np.count_nonzero(g_move_mask))
            clock_dict[g_name] = {
                "spread_sum": s_sum,
                "spread_n": s_n,
                "move_sum": m_sum,
                "move_n": m_n,
            }

    # 8. fee (R8.10)
    delay_ticks = lock.FILL_DELAY_MS // lock.TICK_MS
    trade_mask = prints.trade.astype(bool)
    if not np.any(trade_mask):
        fee_dict = {"used": [0, 0, 0], "outside": 0, "no_state": 0}
        fee_moves = {fc: np.empty(0, dtype=np.float64) for fc in FEE_CLASSES}
    else:
        p_recv = prints.recv[trade_mask]
        p_buy = prints.buy[trade_mask].astype(bool)
        p_fee = prints.fee_class[trade_mask]
        u = (p_recv - day_start) // lock.TICK_MS
        outside_mask = (u - delay_ticks < 0) | (u >= grid.N_TICKS)
        outside_count = int(np.count_nonzero(outside_mask))

        inside_mask = ~outside_mask
        if not np.any(inside_mask):
            fee_dict = {"used": [0, 0, 0], "outside": outside_count, "no_state": 0}
            fee_moves = {fc: np.empty(0, dtype=np.float64) for fc in FEE_CLASSES}
        elif n_ticks_lighter == 0:
            fee_dict = {"used": [0, 0, 0], "outside": outside_count, "no_state": int(np.count_nonzero(inside_mask))}
            fee_moves = {fc: np.empty(0, dtype=np.float64) for fc in FEE_CLASSES}
        else:
            u_in = u[inside_mask]
            buy_in = p_buy[inside_mask]
            fee_in = p_fee[inside_mask]
            state_idx = grid.state_index(lighter.present)
            a = state_idx[u_in - delay_ticks]
            b = state_idx[u_in]
            no_state_mask = (a == -1) | (b == -1)
            no_state_count = int(np.count_nonzero(no_state_mask))

            used_mask = ~no_state_mask
            if not np.any(used_mask):
                fee_dict = {"used": [0, 0, 0], "outside": outside_count, "no_state": no_state_count}
                fee_moves = {fc: np.empty(0, dtype=np.float64) for fc in FEE_CLASSES}
            else:
                a_used = a[used_mask]
                b_used = b[used_mask]
                buy_used = buy_in[used_mask]
                fee_used = fee_in[used_mask]

                mid_a = (lighter.bid[a_used] + lighter.ask[a_used]) / 2.0
                mid_b = (lighter.bid[b_used] + lighter.ask[b_used]) / 2.0
                sign = np.where(buy_used, 1.0, -1.0)
                used_moves = (sign * 10_000.0 * np.log(mid_b / mid_a)).astype(np.float64)

                fee_moves = {fc: used_moves[fee_used == fc] for fc in FEE_CLASSES}
                fee_dict = {
                    "used": [len(fee_moves[fc]) for fc in FEE_CLASSES],
                    "outside": outside_count,
                    "no_state": no_state_count,
                }

    notes = {
        "usable": usable_count,
        "reasons": reasons_list,
        "duplicates": duplicates_dict,
        "st_outside": st_outside,
        "range_bps": range_bps,
        "move10": move10_dict,
        "binance_age": binance_age_dict,
        "clock": clock_dict,
        "fee": fee_dict,
    }

    return notes, fee_moves


def day_notes(
    grids: store.DayGrids,
    feats: Mapping[str, features.DayFeatures],
) -> tuple[dict[str, dict], dict[str, dict[int, np.ndarray]]]:
    """coin_notes for each coin of lock.COINS: ({coin: notes}, {coin: fee_moves})."""
    notes: dict[str, dict] = {}
    fee_moves: dict[str, dict[int, np.ndarray]] = {}
    for coin in lock.COINS:
        c_notes, c_moves = coin_notes(
            grids.day,
            grids.lighter[coin],
            grids.binance[coin],
            grids.prints[coin],
            feats[coin],
        )
        notes[coin] = c_notes
        fee_moves[coin] = c_moves
    return notes, fee_moves
