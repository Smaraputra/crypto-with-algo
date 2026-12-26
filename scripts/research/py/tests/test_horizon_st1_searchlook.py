"""Tests for horizon.st1.searchlook (step B runner, accounts, ledgers, and step C table)."""

import builtins
import hashlib
import io
import json
import math
import os
import re
import types
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.csv as pacsv
import pytest

import horizon.st1.searchlook as searchlook_mod
from horizon.st1.aggtrades import DESIGN_FIRST_MS
from horizon.st1.fillorders import ChunkArrays, iter_rows
from horizon.st1.searchcount import (
    COINS,
    EXAMPLE_ACTIVE_DAYS,
    EXAMPLE_WARM_DAYS,
    HOLD_S_LONG,
    LAST_LOOK_MONTH,
    N_COINS,
    RefusalError,
    _example_coin_chunks,
    _example_funding,
    run_example_picks,
)
from horizon.st1.searchdata import (
    DAY_MS,
    DAY_S,
    DECIMAL_PREC,
    HOUR_S,
    LOOK,
    WARM_MS,
    Part,
    PartClosedError,
    days,
    days_from_chunks,
    part_files,
    round_down,
    round_up,
)
from horizon.st1.searchfunding import load_funding_hashes, read_funding
from horizon.st1.searchjudge import (
    LOOK_SPEC,
    Grid,
    Ledger,
    step_c,
)
from horizon.st1.searchjudge import chance as sj_chance
from horizon.st1.searchjudge import mean as sj_mean
from horizon.st1.searchlook import (
    COIN_INDEX,
    COUNTS_FILENAME,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_STOPPED,
    KIND_CODE_LAID,
    KIND_CODE_TOUCH,
    SIDE_BUY_SIGN,
    SIDE_SELL_SIGN,
    LookSignals,
    OrderOutcome,
    Picked,
    ReplayShortError,
    Setting,
    Window,
    _first_two_picks,
    _hand_laid_ledger,
    _replay_one_order,
    collect,
    collect_from_iterators,
    empty_look_signals,
    main,
    month_mus,
    read_ledgers,
    read_picks,
    run_accounts,
    run_example,
    run_look,
    settings,
    table_lines,
    to_ledger,
    write_ledgers,
)
from horizon.st1.searchreplay import Exit, FundingHistory, Order, Rest, Tape, hold, month_mu, rest
from horizon.st1.searchsignals import (
    IDEAS,
    KIND_TOUCH,
    SIDE_BUY,
    SIDE_SELL,
    Signal,
    _bp_levels,
    cross_coin,
    features,
    posting_valid,
    signals,
)
from tests.test_horizon_st1_searchcount import (
    _month_dummy_trade,
    _write_funding_csv,
    _write_reduced_month,
    _write_zip_and_sha,
)
from tests.test_horizon_st1_searchsignals import _make_rich_stream, _make_ten_coin_set

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_EMPTY_FUNDING = FundingHistory(
    times_ms=np.empty(0, dtype=np.int64),
    rates=np.empty(0, dtype=np.float64),
)

_B_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^STEP B code (?:example|[0-9a-f]{7,40}) part LOOK 2023-02 to 2024-03 counts [0-9a-f]{64}$"),
    re.compile(
        r"^B [1-8] [0-9]+ k [0-9]+(?:\.[0-9]+)? "
        r"(?:[a-z]+=[A-Za-z0-9.]+ ){2,3}"
        r"trades [0-9]+ fewest [0-9]+ "
        r"mean (?:none|-?[0-9]+\.[0-9]{2}) "
        r"without-rise (?:none|-?[0-9]+\.[0-9]{2}) "
        r"chance [0-9]\.[0-9]{4}$"
    ),
    re.compile(
        r"^B-C [1-8] chosen [0-9]+ "
        r"months [0-9]+ (?:PASS|FAIL) "
        r"chance [0-9]\.[0-9]{4} (?:PASS|FAIL) "
        r"pieces [0-9]+ (?:PASS|FAIL) "
        r"neighbours (?:none|-?[0-9]+\.[0-9]{2}) (?:PASS|FAIL) "
        r"without-rise (?:none|-?[0-9]+\.[0-9]{2}) (?:PASS|FAIL) "
        r"(?:GOES-ON|OUT)$"
    ),
    re.compile(r"^B-DROPPED (?:[1-7]|8-[145])$"),
    re.compile(r"^STEP_B_TABLE_DONE 0$"),
)


def _utc_ms(year: int, month: int, day: int = 1, hour: int = 0) -> int:
    delta = datetime(year, month, day, hour, tzinfo=UTC) - _EPOCH_UTC
    return (delta.days * DAY_S + delta.seconds) * 1000


def _make_signals(rows: list[tuple[int, int, int, float, int, float, float, float, int, bool, float]]) -> LookSignals:
    if not rows:
        return empty_look_signals()
    return LookSignals(
        s=np.array([r[0] for r in rows], dtype=np.int64),
        coin=np.array([r[1] for r in rows], dtype=np.int8),
        side=np.array([r[2] for r in rows], dtype=np.int8),
        price=np.array([r[3] for r in rows], dtype=np.float64),
        rest_s=np.array([r[4] for r in rows], dtype=np.int64),
        target=np.array([r[5] for r in rows], dtype=np.float64),
        stop=np.array([r[6] for r in rows], dtype=np.float64),
        strength=np.array([r[7] for r in rows], dtype=np.float64),
        kind=np.array([r[8] for r in rows], dtype=np.int8),
        valid=np.array([r[9] for r in rows], dtype=np.bool_),
        take_back=np.array([r[10] for r in rows], dtype=np.float64),
    )


def _write_picks_file(path: Path, lines: list[str]) -> str:
    raw = ("\n".join(lines) + "\n").encode("ascii")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _valid_pick_lines(
    *,
    commit: str = "0123456789abcdef",
    prefix: str = "",
    overrides: dict[str, str] | None = None,
    include_8_4: str | None = None,
) -> list[str]:
    base = {
        "1": "A-PICK 1 k 5 next 4",
        "2": "A-PICK 2 k 4 next 3",
        "3": "A-PICK 3 k 1 next 1.5",
        "4": "A-PICK 4 k 0.2 next 0.15",
        "5": "A-PICK 5 k 2 next 1.5",
        "6": "A-PICK 6 DROPPED",
        "7": "A-PICK 7 k 1.5 next 1",
        "8-5": "A-PICK 8-5 k 2",
        "8-1": "A-PICK 8-1 k 5",
    }
    if overrides:
        base.update(overrides)
    lines = [f"{prefix}STEP A code {commit} part LOOK 2023-02 to 2024-03"]
    for key in ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1"):
        lines.append(f"{prefix}{base[key]}")
    if include_8_4 is not None:
        lines.append(f"{prefix}{include_8_4}")
    lines.append(f"{prefix}STEP_A_DONE 0")
    return lines


def _example_part() -> Part:
    warm_start_ms = DESIGN_FIRST_MS
    first_ms = warm_start_ms + EXAMPLE_WARM_DAYS * DAY_MS
    end_ms = first_ms + EXAMPLE_ACTIVE_DAYS * DAY_MS
    return Part(name="EXAMPLE", first_ms=first_ms, end_ms=end_ms, warm_ms=EXAMPLE_WARM_DAYS * DAY_MS)


def _full_tape_from_chunks(chunks: Iterable[ChunkArrays], part_end_ms: int) -> Tape:
    rts: list[np.ndarray] = []
    prices: list[np.ndarray] = []
    bcs: list[np.ndarray] = []
    gaps: list[np.ndarray] = []
    prev_id: int | None = None
    prev_rt: int | None = None
    for ids, t_ms, price, _qty, buyer_maker in chunks:
        if len(ids) == 0:
            continue
        rt = np.maximum.accumulate(t_ms)
        if prev_rt is not None:
            rt = np.maximum(prev_rt, rt)
        gap = np.empty(len(ids), dtype=np.bool_)
        gap[0] = False if prev_id is None else int(ids[0]) != prev_id + 1
        if len(ids) > 1:
            gap[1:] = ids[1:] != (ids[:-1] + 1)
        prev_id = int(ids[-1])
        prev_rt = int(rt[-1])
        cut = int(np.searchsorted(rt, part_end_ms, side="left"))
        if cut > 0:
            rts.append(rt[:cut])
            prices.append(price[:cut])
            bcs.append(~buyer_maker[:cut])
            gaps.append(gap[:cut])
        if cut < len(rt):
            break
    if not rts:
        return Tape(
            rt=np.empty(0, dtype=np.int64),
            price=np.empty(0, dtype=np.float64),
            buyer_crossed=np.empty(0, dtype=np.bool_),
            gap=np.empty(0, dtype=np.bool_),
            loaded_end_ms=part_end_ms,
            part_end_ms=part_end_ms,
        )
    return Tape(
        rt=np.concatenate(rts),
        price=np.concatenate(prices),
        buyer_crossed=np.concatenate(bcs),
        gap=np.concatenate(gaps),
        loaded_end_ms=part_end_ms,
        part_end_ms=part_end_ms,
    )


def _plain_step_text(val_d: Decimal, decimals: int) -> str:
    quantum = Decimal(10) ** (-decimals)
    return format(val_d.quantize(quantum), "f")


def _arrow_csv_floats(texts: list[str]) -> np.ndarray:
    if not texts:
        return np.empty(0, dtype=np.float64)
    payload = ("\n".join(texts) + "\n").encode("ascii")
    tbl = pacsv.read_csv(
        pa.py_buffer(payload),
        read_options=pacsv.ReadOptions(column_names=["p"]),
        convert_options=pacsv.ConvertOptions(column_types={"p": pa.float64()}),
    )
    return tbl.column("p").to_numpy(zero_copy_only=False)


def _u2_stream(
    ten_seed: int = 68600,
    rich_seed: int = 68200,
    *,
    plain: bool = True,
) -> tuple[list[list[ChunkArrays]], list[FundingHistory], Part, int]:
    """Stream of `test_print_format_and_tail_invariance`: 31 look-back days and 1 active day across all ideas."""
    warm_start_ms = DESIGN_FIRST_MS
    total_days = 32
    first_ms = warm_start_ms + 31 * DAY_MS
    end_ms = warm_start_ms + total_days * DAY_MS
    part = Part(name="ALL_IDEAS", first_ms=first_ms, end_ms=end_ms, warm_ms=31 * DAY_MS)
    ten_trades_map, s0_ten = _make_ten_coin_set(ten_seed, plain=plain, n_background=31)
    rich_trades, rich_funding, s0_rich = _make_rich_stream(rich_seed, n_background=31)
    assert s0_ten == first_ms // 1000
    assert s0_rich == first_ms // 1000
    const_funding = FundingHistory(
        times_ms=np.arange(warm_start_ms, end_ms, 8 * 3_600_000, dtype=np.int64),
        rates=np.full((end_ms - warm_start_ms) // (8 * 3_600_000), 0.0002, dtype=np.float64),
    )
    rich_fh = FundingHistory(
        times_ms=np.array([ft[0] for ft in rich_funding], dtype=np.int64),
        rates=np.array([ft[1] for ft in rich_funding], dtype=np.float64),
    )
    fundings = [const_funding] * (N_COINS - 1) + [rich_fh]
    all_chunks: list[list[ChunkArrays]] = []
    for c_idx, symbol in enumerate(COINS):
        base_trades = ten_trades_map[symbol] if c_idx < 9 else rich_trades
        chunk: ChunkArrays = (
            np.array([tr[0] for tr in base_trades], dtype=np.int64),
            np.array([tr[1] for tr in base_trades], dtype=np.int64),
            np.array([tr[2] for tr in base_trades], dtype=np.float64),
            np.array([tr[3] for tr in base_trades], dtype=np.float64),
            np.array([tr[4] for tr in base_trades], dtype=np.bool_),
        )
        all_chunks.append([chunk])
    return all_chunks, fundings, part, warm_start_ms


def _fmt_stats(stats: Mapping[str, tuple[int, int, int, int, int]], labels: Sequence[str]) -> str:
    parts: list[str] = []
    for lbl in labels:
        sig_n, ord_n, trd_n, buy_n, sell_n = stats.get(lbl, (0, 0, 0, 0, 0))
        parts.append(f"{lbl}={sig_n}/{ord_n}/{trd_n} b{buy_n} s{sell_n}")
    return " ".join(parts)


def _mirror_stream(
    all_chunks: list[list[ChunkArrays]],
    fundings: list[FundingHistory],
) -> tuple[list[list[ChunkArrays]], list[FundingHistory]]:
    """Mirror prices around 200.00, swap buyer and seller, and negate funding rates."""
    mirrored_chunks: list[list[ChunkArrays]] = []
    for coin_chunks in all_chunks:
        c_out: list[ChunkArrays] = []
        for ids, t_ms, price, qty, buyer_maker in coin_chunks:
            c_out.append(
                (
                    ids.copy(),
                    t_ms.copy(),
                    np.round(200.0 - price, 2),
                    qty.copy(),
                    ~buyer_maker,
                )
            )
        mirrored_chunks.append(c_out)
    mirrored_fundings = [FundingHistory(times_ms=fh.times_ms.copy(), rates=-fh.rates) for fh in fundings]
    return mirrored_chunks, mirrored_fundings


def _quiet_after(all_chunks: list[list[ChunkArrays]], cut_ms: int) -> list[list[ChunkArrays]]:
    """Drop every trade whose replay time is `cut_ms` or later, renumbering ids without gaps."""
    out: list[list[ChunkArrays]] = []
    for coin_chunks in all_chunks:
        kept_t: list[np.ndarray] = []
        kept_p: list[np.ndarray] = []
        kept_q: list[np.ndarray] = []
        kept_bm: list[np.ndarray] = []
        prev_rt: int | None = None
        for ids, t_ms, price, qty, buyer_maker in coin_chunks:
            if len(ids) == 0:
                continue
            rt = np.maximum.accumulate(t_ms)
            if prev_rt is not None:
                rt = np.maximum(prev_rt, rt)
            prev_rt = int(rt[-1])
            cut = int(np.searchsorted(rt, cut_ms, side="left"))
            if cut > 0:
                kept_t.append(t_ms[:cut].copy())
                kept_p.append(price[:cut].copy())
                kept_q.append(qty[:cut].copy())
                kept_bm.append(buyer_maker[:cut].copy())
            if cut < len(rt):
                break
        if not kept_t:
            out.append([])
            continue
        t_all = np.concatenate(kept_t)
        p_all = np.concatenate(kept_p)
        q_all = np.concatenate(kept_q)
        bm_all = np.concatenate(kept_bm)
        ids_all = np.arange(1, len(t_all) + 1, dtype=np.int64)
        out.append([(ids_all, t_all, p_all, q_all, bm_all)])
    return out


def _append_sixty_trades(
    quiet_chunks: list[list[ChunkArrays]],
    coin_idx: int,
    s_val: int,
    side: int,
    order_prices: Sequence[float],
    ending: str,
) -> list[list[ChunkArrays]]:
    """Copy `quiet_chunks` and append the synthetic 60-minute exit trades for `coin_idx`."""
    low_p = min(order_prices)
    high_p = max(order_prices)
    fill_ms = 1000 * (s_val + 2)
    h_ms = fill_ms + 3_600_000
    if side == SIDE_BUY_SIGN:
        p_ref = low_p
        rows: list[tuple[int, float, float, bool]] = [
            (1000 * s_val + 600, round(high_p + 0.01, 2), 0.001, True),
            (fill_ms, round(p_ref - 0.01, 2), 0.001, True),
            (fill_ms + 500, round(p_ref, 2), 0.001, False),
            (h_ms - 2_000, round(p_ref, 2), 0.001, False),
            (h_ms - 1_000, round(p_ref - 0.01, 2), 0.001, True),
        ]
        if ending == "rest_60":
            rows.append((h_ms + 10_000, round(p_ref + 0.01, 2), 0.001, False))
        else:
            rows.append((h_ms + 61_500, round(p_ref - 0.01, 2), 0.001, True))
    else:
        p_ref = high_p
        rows = [
            (1000 * s_val + 600, round(low_p - 0.01, 2), 0.001, False),
            (fill_ms, round(p_ref + 0.01, 2), 0.001, False),
            (fill_ms + 500, round(p_ref, 2), 0.001, True),
            (h_ms - 2_000, round(p_ref, 2), 0.001, True),
            (h_ms - 1_000, round(p_ref + 0.01, 2), 0.001, False),
        ]
        if ending == "rest_60":
            rows.append((h_ms + 10_000, round(p_ref - 0.01, 2), 0.001, True))
        else:
            rows.append((h_ms + 61_500, round(p_ref + 0.01, 2), 0.001, False))

    out: list[list[ChunkArrays]] = []
    for c_idx, coin_chunks in enumerate(quiet_chunks):
        copied = [(ids.copy(), t_ms.copy(), px.copy(), qty.copy(), bm.copy()) for ids, t_ms, px, qty, bm in coin_chunks]
        if c_idx != coin_idx:
            out.append(copied)
            continue
        last_id = int(copied[-1][0][-1]) if copied else 0
        add_chunk: ChunkArrays = (
            np.arange(last_id + 1, last_id + 1 + len(rows), dtype=np.int64),
            np.array([r[0] for r in rows], dtype=np.int64),
            np.array([r[1] for r in rows], dtype=np.float64),
            np.array([r[2] for r in rows], dtype=np.float64),
            np.array([r[3] for r in rows], dtype=np.bool_),
        )
        copied.append(add_chunk)
        out.append(copied)
    return out


def _with_fills(
    all_chunks: list[list[ChunkArrays]],
    fundings: list[FundingHistory],
    settings_list: list[Setting],
    part: Part,
    warm_start_ms: int,
) -> list[list[ChunkArrays]]:
    """Add synthetic trades after signals so orders fill without disturbing prior signals."""
    # Split settings into batches with unique (idea, number) keys so e.g. 8-1 and 8-4 never collide.
    batches: list[list[Setting]] = []
    for st in settings_list:
        key = (st.idea, st.number)
        placed = False
        for batch in batches:
            if all((b.idea, b.number) != key for b in batch):
                batch.append(st)
                placed = True
                break
        if not placed:
            batches.append([st])

    orders_by_coin: list[dict[tuple[int, int], list[tuple[float, float, float]]]] = [{} for _ in range(N_COINS)]
    for batch in batches:
        day_iters = [
            days_from_chunks(
                all_chunks[c],
                symbol=sym,
                warm_start_ms=warm_start_ms,
                end_ms=part.end_ms,
            )
            for c, sym in enumerate(COINS)
        ]
        collected = collect_from_iterators(day_iters, fundings, batch, part)
        for sig_arr in collected.signals.values():
            for i in range(len(sig_arr.s)):
                c_idx = int(sig_arr.coin[i])
                pair = (int(sig_arr.s[i]), int(sig_arr.side[i]))
                orders_by_coin[c_idx].setdefault(pair, []).append(
                    (float(sig_arr.price[i]), float(sig_arr.target[i]), float(sig_arr.stop[i]))
                )

    out_chunks: list[list[ChunkArrays]] = []
    for c_idx in range(N_COINS):
        added: list[tuple[int, float, float, bool]] = []
        last_s: int | None = None
        pair_idx = 0
        for s_val, side in sorted(orders_by_coin[c_idx].keys()):
            if last_s is not None and s_val - last_s < 60:
                continue
            last_s = s_val
            orders = orders_by_coin[c_idx][(s_val, side)]
            max_p = max(p for p, _t, _st in orders)
            min_p = min(p for p, _t, _st in orders)
            max_t = max(t for _p, t, _st in orders)
            min_t = min(t for _p, t, _st in orders)
            max_st = max(st for _p, _t, st in orders)
            min_st = min(st for _p, _t, st in orders)
            if side == SIDE_BUY_SIGN:
                added.append((1000 * s_val + 600, round(max_p + 0.01, 2), 0.001, True))
                added.append((1000 * (s_val + 2), round(min_p - 0.01, 2), 0.001, True))
                added.append((1000 * (s_val + 2) + 500, round(max_p, 2), 0.001, False))
                mod = pair_idx % 3
                if mod == 0:
                    added.append((1000 * (s_val + 30), round(max_t + 0.01, 2), 0.001, False))
                elif mod == 1:
                    added.append((1000 * (s_val + 30), round(min_st - 0.01, 2), 0.001, True))
                added.append((1000 * (s_val + 40), round(max_p, 2), 0.001, True))
                added.append((1000 * (s_val + 40) + 500, round(max_p, 2), 0.001, False))
            else:
                added.append((1000 * s_val + 600, round(min_p - 0.01, 2), 0.001, False))
                added.append((1000 * (s_val + 2), round(max_p + 0.01, 2), 0.001, False))
                added.append((1000 * (s_val + 2) + 500, round(min_p, 2), 0.001, True))
                mod = pair_idx % 3
                if mod == 0:
                    added.append((1000 * (s_val + 30), round(min_t - 0.01, 2), 0.001, True))
                elif mod == 1:
                    added.append((1000 * (s_val + 30), round(max_st + 0.01, 2), 0.001, False))
                added.append((1000 * (s_val + 40), round(min_p, 2), 0.001, False))
                added.append((1000 * (s_val + 40) + 500, round(min_p, 2), 0.001, True))
            pair_idx += 1

        coin_chunks = all_chunks[c_idx]
        if not added:
            out_chunks.append(
                [(ids.copy(), t_ms.copy(), px.copy(), qty.copy(), bm.copy()) for ids, t_ms, px, qty, bm in coin_chunks]
            )
            continue

        orig_t = np.concatenate([ch[1] for ch in coin_chunks]) if coin_chunks else np.empty(0, dtype=np.int64)
        orig_p = np.concatenate([ch[2] for ch in coin_chunks]) if coin_chunks else np.empty(0, dtype=np.float64)
        orig_q = np.concatenate([ch[3] for ch in coin_chunks]) if coin_chunks else np.empty(0, dtype=np.float64)
        orig_bm = np.concatenate([ch[4] for ch in coin_chunks]) if coin_chunks else np.empty(0, dtype=np.bool_)
        orig_rt = np.maximum.accumulate(orig_t) if len(orig_t) > 0 else np.empty(0, dtype=np.int64)
        added.sort(key=lambda row: row[0])
        merged_t: list[int] = []
        merged_p: list[float] = []
        merged_q: list[float] = []
        merged_bm: list[bool] = []
        j = 0
        n_add = len(added)
        for i in range(len(orig_t)):
            rt_i = int(orig_rt[i])
            while j < n_add and added[j][0] < rt_i:
                at_ms, apx, aqty, abm = added[j]
                merged_t.append(at_ms)
                merged_p.append(apx)
                merged_q.append(aqty)
                merged_bm.append(abm)
                j += 1
            merged_t.append(int(orig_t[i]))
            merged_p.append(float(orig_p[i]))
            merged_q.append(float(orig_q[i]))
            merged_bm.append(bool(orig_bm[i]))
        while j < n_add:
            at_ms, apx, aqty, abm = added[j]
            merged_t.append(at_ms)
            merged_p.append(apx)
            merged_q.append(aqty)
            merged_bm.append(abm)
            j += 1
        n_tot = len(merged_t)
        out_chunks.append(
            [
                (
                    np.arange(1, n_tot + 1, dtype=np.int64),
                    np.array(merged_t, dtype=np.int64),
                    np.array(merged_p, dtype=np.float64),
                    np.array(merged_q, dtype=np.float64),
                    np.array(merged_bm, dtype=np.bool_),
                )
            ]
        )
    return out_chunks


def _slow_reference_check(
    full_tapes: Sequence[Tape],
    day_iters: Sequence[Iterator[Any]],
    fundings: Sequence[FundingHistory],
    settings_list: Sequence[Setting],
    part: Part,
    counts_by_key: dict[tuple[int, int], tuple[int, int, int, int, int, int, int, int]],
    tables_by_key: dict[tuple[int, int], pa.Table],
    *,
    fast_mus: np.ndarray | None = None,
    always_valid: bool = False,
) -> tuple[dict[str, tuple[int, int, int, int, int]], int]:
    """Slow straight-from-the-rules reference check against counts and Parquet ledger tables."""
    first_s = part.first_ms // 1000
    sig_end_s = (part.end_ms // 1000) - HOLD_S_LONG
    whole_months = searchlook_mod._part_months(part)
    month_starts_ms = np.array([m[1] for m in whole_months], dtype=np.int64)
    n_mu_cols = len(whole_months) if whole_months else 1

    n_hours = (part.end_ms - part.first_ms) // (HOUR_S * 1000)
    slow_mus = np.empty((N_COINS, n_mu_cols), dtype=np.float64)
    for c in range(N_COINS):
        t = full_tapes[c]
        hrs = []
        for h in range(n_hours + 1):
            h_ms = part.first_ms + h * HOUR_S * 1000
            idx = int(np.searchsorted(t.rt, h_ms, side="left")) - 1
            hrs.append(float(t.price[idx]))
        h_arr = np.array(hrs, dtype=np.float64)
        if whole_months:
            for m_idx, (_label, m_start_ms, m_end_ms) in enumerate(whole_months):
                i0 = (m_start_ms - part.first_ms) // (HOUR_S * 1000)
                i1 = (m_end_ms - part.first_ms) // (HOUR_S * 1000)
                slow_mus[c, m_idx] = month_mu(h_arr[i0 : i1 + 1])
        else:
            slow_mus[c, 0] = float(np.mean(h_arr[1:] / h_arr[:-1] - 1.0) / 3_600_000.0)
    if fast_mus is not None:
        np.testing.assert_allclose(fast_mus, slow_mus, rtol=0.0, atol=0.0)

    slow_sigs: dict[tuple[int, int], list[dict[str, Any]]] = {(st.idea, st.number): [] for st in settings_list}
    for cur_days in zip(*day_iters, strict=True):
        day_start_s = cur_days[0].start_s
        if day_start_s * 1000 < part.first_ms:
            continue
        if day_start_s >= sig_end_s:
            break
        cur_feats = [features(d) for d in cur_days]
        xc = cross_coin(list(zip(cur_days, cur_feats, strict=True)))
        for c in range(N_COINS):
            day = cur_days[c]
            feats = cur_feats[c]
            tape = full_tapes[c]
            for st in settings_list:
                if st.idea == 7:
                    others: Any = fundings[c]
                elif st.idea in (1, 2) or (st.idea == 8 and st.choice[0] == 1):
                    others = xc
                else:
                    others = None
                for sig in signals(day, st.idea, st.k, st.choice, others=others, feats=feats):
                    if not (first_s <= sig.s < sig_end_s):
                        continue
                    tb = None
                    if st.idea == 5 or (st.idea == 8 and st.choice[0] == 5):
                        lo_ms = (sig.s - 3600) * 1000
                        hi_ms = sig.s * 1000
                        mask = (tape.rt >= lo_ms) & (tape.rt < hi_ms)
                        win_px = tape.price[mask]
                        tb = float(np.max(win_px) if sig.side == SIDE_BUY else np.min(win_px))
                    slow_sigs[(st.idea, st.number)].append(
                        {
                            "s": sig.s,
                            "coin": c,
                            "side": SIDE_BUY_SIGN if sig.side == SIDE_BUY else SIDE_SELL_SIGN,
                            "price": sig.price,
                            "rest_s": sig.rest_s,
                            "target": sig.target,
                            "stop": sig.stop,
                            "strength": sig.strength,
                            "kind": sig.kind,
                            "valid": True if always_valid else posting_valid(day, sig.s),
                            "take_back": tb,
                        }
                    )

    total_trades = 0
    stats_by_label: dict[str, tuple[int, int, int, int, int]] = {}
    for st in settings_list:
        key = (st.idea, st.number)
        s_list = slow_sigs[key]
        s_list.sort(key=lambda r: (r["s"], -r["strength"], r["coin"], 0 if r["side"] == 1 else 1))
        busy_ms = -1
        c_no_order = c_skip = c_ref = c_tb = c_gap = c_ran = c_fill = c_bought = c_sold = 0
        filled_rows: list[tuple[Any, ...]] = []
        for r in s_list:
            if not r["valid"]:
                c_no_order += 1
                continue
            if r["s"] * 1000 <= busy_ms:
                c_skip += 1
                continue
            order = Order(
                is_buy=(r["side"] == 1),
                s=r["s"],
                price=r["price"],
                rest_s=r["rest_s"],
                target=r["target"],
                stop=r["stop"],
                take_back=r["take_back"],
            )
            rr = rest(full_tapes[r["coin"]], order)
            if rr.kind == "refused":
                c_ref += 1
                busy_ms = rr.end_ms
            elif rr.kind == "taken_back":
                c_tb += 1
                busy_ms = rr.end_ms
            elif rr.kind == "gap":
                c_gap += 1
                busy_ms = rr.end_ms
            elif rr.kind == "ran_out":
                c_ran += 1
                busy_ms = rr.end_ms
            else:
                c_fill += 1
                if r["side"] == SIDE_BUY_SIGN:
                    c_bought += 1
                else:
                    c_sold += 1
                pe = hold(full_tapes[r["coin"]], order, rr, fundings[r["coin"]])
                if whole_months:
                    m_idx = int(np.searchsorted(month_starts_ms, rr.end_ms, side="right")) - 1
                    mu_val = float(slow_mus[r["coin"], m_idx])
                else:
                    mu_val = float(slow_mus[r["coin"], 0])
                ne = hold(full_tapes[r["coin"]], order, rr, fundings[r["coin"]], mu=mu_val)
                busy_ms = part.end_ms if pe.kind == "part_end" else pe.end_ms
                filled_rows.append(
                    (
                        COINS[r["coin"]],
                        r["side"],
                        r["s"],
                        r["kind"],
                        r["rest_s"],
                        r["price"],
                        r["target"],
                        r["stop"],
                        rr.end_ms,
                        mu_val,
                        pe.kind,
                        pe.price,
                        pe.resting,
                        pe.end_ms,
                        pe.ahead,
                        pe.funding_bp,
                        pe.result_bp,
                        ne.kind,
                        ne.price,
                        ne.resting,
                        ne.end_ms,
                        ne.ahead,
                        ne.funding_bp,
                        ne.result_bp,
                    )
                )
        filled_rows.sort(key=lambda row: (row[8], row[2], row[0], -row[1]))
        assert counts_by_key[key] == (
            len(s_list),
            c_no_order,
            c_skip,
            c_ref,
            c_tb,
            c_gap,
            c_ran,
            c_fill,
        )
        total_trades += c_fill
        lbl = f"8-{st.choice[0]}" if st.idea == 8 else str(st.idea)
        prev_s, prev_o, prev_t, prev_b, prev_so = stats_by_label.get(lbl, (0, 0, 0, 0, 0))
        ord_cnt = c_ref + c_tb + c_gap + c_ran + c_fill
        stats_by_label[lbl] = (
            prev_s + len(s_list),
            prev_o + ord_cnt,
            prev_t + c_fill,
            prev_b + c_bought,
            prev_so + c_sold,
        )
        ft = tables_by_key[key]
        assert ft.num_rows == len(filled_rows)
        for row_idx, exp in enumerate(filled_rows):
            got = tuple(ft.column(col_idx)[row_idx].as_py() for col_idx in range(ft.num_columns))
            assert got == exp

    return stats_by_label, total_trades


def _compare_fast_and_slow(
    all_chunks: list[list[ChunkArrays]],
    fundings: list[FundingHistory],
    settings_list: list[Setting],
    part: Part,
    warm_start_ms: int,
    *,
    always_valid: bool = False,
    out_tables: dict[tuple[int, int], pa.Table] | None = None,
    out_signals: dict[tuple[int, int], LookSignals] | None = None,
) -> tuple[dict[str, tuple[int, int, int, int, int]], int]:
    """Run fast (`collect_from_iterators` + `run_accounts`) and slow reference, assert exact match."""
    day_iters = [
        days_from_chunks(
            all_chunks[c],
            symbol=sym,
            warm_start_ms=warm_start_ms,
            end_ms=part.end_ms,
        )
        for c, sym in enumerate(COINS)
    ]
    collected = collect_from_iterators(day_iters, fundings, settings_list, part)
    if out_signals is not None:
        out_signals.update(collected.signals)
    mus = month_mus(collected.hourly, part)
    windows = [
        Window(
            all_chunks[c],
            symbol=sym,
            first_ms=part.first_ms,
            part_end_ms=part.end_ms,
        )
        for c, sym in enumerate(COINS)
    ]
    fast_counts, fast_tables, stopped = run_accounts(
        settings_list, collected.signals, part, windows=windows, fundings=fundings, mus=mus
    )
    assert not stopped
    if out_tables is not None:
        out_tables.update(fast_tables)

    counts_by_key = {
        key: (fc.signals, fc.no_order, fc.skipped, fc.refused, fc.taken_back, fc.gap, fc.ran_out, fc.filled)
        for key, fc in fast_counts.items()
    }
    full_tapes = [_full_tape_from_chunks(all_chunks[c], part.end_ms) for c in range(N_COINS)]
    slow_day_iters = [
        days_from_chunks(
            all_chunks[c],
            symbol=sym,
            warm_start_ms=warm_start_ms,
            end_ms=part.end_ms,
        )
        for c, sym in enumerate(COINS)
    ]
    return _slow_reference_check(
        full_tapes,
        slow_day_iters,
        fundings,
        settings_list,
        part,
        counts_by_key,
        fast_tables,
        fast_mus=mus,
        always_valid=always_valid,
    )


def _make_look_ledgers(
    out_dir: Path,
) -> tuple[str, list[Setting], dict[tuple[int, int], Ledger], list[int], list[float], list[float]]:
    """Write deterministic LOOK-spanning ledgers for ideas 1 and 5 and return direct `Ledger` objects."""
    picks = {
        "1": Picked(idea="1", k=IDEAS[1].thresholds[0], next_k=IDEAS[1].thresholds[1], dropped=False),
        "2": Picked(idea="2", k=None, next_k=None, dropped=True),
        "3": Picked(idea="3", k=None, next_k=None, dropped=True),
        "4": Picked(idea="4", k=None, next_k=None, dropped=True),
        "5": Picked(idea="5", k=IDEAS[5].thresholds[0], next_k=IDEAS[5].thresholds[1], dropped=False),
        "6": Picked(idea="6", k=None, next_k=None, dropped=True),
        "7": Picked(idea="7", k=None, next_k=None, dropped=True),
        "8-5": Picked(idea="8-5", k=None, next_k=None, dropped=True),
        "8-1": Picked(idea="8-1", k=None, next_k=None, dropped=True),
        "8-4": Picked(idea="8-4", k=None, next_k=None, dropped=True),
    }
    sts = list(settings(picks))
    whole_months = searchlook_mod._part_months(LOOK)
    sig_map: dict[tuple[int, int], LookSignals] = {}
    outcome_map: dict[tuple[int, int], OrderOutcome] = {}
    direct_ledgers: dict[tuple[int, int], Ledger] = {}
    exp_results_1_1: list[float] = []
    exp_no_rise_1_1: list[float] = []
    month_counts: list[int] = []

    for st in sts:
        rows: list[tuple[int, int, int, float, int, float, float, float, int, bool, float]] = []
        d_days: list[int] = []
        d_months: list[int] = []
        d_coins: list[int] = []
        d_sides: list[int] = []
        d_end_ms: list[int] = []
        d_fill_ms: list[int] = []
        d_plain: list[float] = []
        d_no_rise: list[float] = []
        for m_idx, (_label, m_start_ms, _m_end_ms) in enumerate(whole_months):
            n_m = 20 + (m_idx % 3)
            if st.idea == 1 and st.number == 1:
                month_counts.append(n_m)
            base_s = m_start_ms // 1000 + 3600 + st.idea * 100 + st.number
            for j in range(n_m):
                sec = base_s + j * 3600
                coin_idx = (m_idx + j) % N_COINS
                rows.append(
                    (sec, coin_idx, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan)
                )
                if st.idea == 1 and st.number == 1:
                    res_bp = 10.0 if j % 2 == 0 else -4.0
                    nr_bp = 8.0 if j % 3 == 0 else -5.0
                    exp_results_1_1.append(res_bp)
                    exp_no_rise_1_1.append(nr_bp)
                else:
                    res_bp = float(5 + (st.number % 4))
                    nr_bp = res_bp - (3.0 if j % 2 == 0 else 1.0)
                fill_ms = (sec + 1) * 1000
                end_ms = (sec + 30) * 1000
                outcome_map[(coin_idx, sec)] = OrderOutcome(
                    rest=Rest(kind="filled", end_ms=fill_ms, index=0),
                    plain_exit=Exit(
                        kind="target",
                        price=101.0,
                        resting=True,
                        end_ms=end_ms,
                        funding_bp=0.0,
                        result_bp=res_bp,
                        ahead=None,
                    ),
                    no_rise_exit=Exit(
                        kind="target",
                        price=101.0,
                        resting=True,
                        end_ms=end_ms,
                        funding_bp=0.0,
                        result_bp=nr_bp,
                        ahead=None,
                    ),
                    mu=1e-9,
                )
                d_days.append((end_ms - LOOK.first_ms) // DAY_MS)
                d_months.append(m_idx)
                d_coins.append(coin_idx)
                d_sides.append(SIDE_BUY_SIGN)
                d_end_ms.append(end_ms)
                d_fill_ms.append(fill_ms)
                d_plain.append(res_bp)
                d_no_rise.append(nr_bp)
        key = (st.idea, st.number)
        sig_map[key] = _make_signals(rows)
        direct_ledgers[key] = Ledger(
            day=np.array(d_days, dtype=np.int64),
            month=np.array(d_months, dtype=np.int64),
            coin=np.array(d_coins, dtype=np.int64),
            side=np.array(d_sides, dtype=np.int8),
            end_ms=np.array(d_end_ms, dtype=np.int64),
            fill_ms=np.array(d_fill_ms, dtype=np.int64),
            plain=np.array(d_plain, dtype=np.float64),
            no_rise=np.array(d_no_rise, dtype=np.float64),
            excess=np.full(len(d_plain), np.nan, dtype=np.float64),
        )

    counts_map, tables_map, stopped = run_accounts(
        sts,
        sig_map,
        LOOK,
        run_order=lambda coin_idx, order: outcome_map[(coin_idx, order.s)],
    )
    assert not stopped
    counts_sha = write_ledgers(
        out_dir, LOOK, "0123456789abcdef", {"searchlook": "a" * 64}, "b" * 64, sts, counts_map, tables_map
    )
    return counts_sha, sts, direct_ledgers, month_counts, exp_results_1_1, exp_no_rise_1_1


@pytest.fixture(scope="module")
def look_tree(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Path]:
    """Build one 24-month trade tree (example Jan+Feb 2023, ID holes on coins 1 and 4) and funding up to 2024-06."""
    root = tmp_path_factory.mktemp("look_tree")
    funding_dir = root / "funding"
    data_dir = root / "data"
    scratch_dir = root / "scratch"
    funding_dir.mkdir()
    data_dir.mkdir()
    scratch_dir.mkdir()
    end_funding_ms = _utc_ms(2024, 7, 1)
    list_lines: list[str] = []
    for coin_idx, sym in enumerate(COINS):
        fh = _example_funding(coin_idx, DESIGN_FIRST_MS, end_funding_ms)
        by_ym: dict[tuple[int, int], list[tuple[int, int, str]]] = {}
        for t_v, r_v in zip(fh.times_ms, fh.rates, strict=True):
            t_i = int(t_v)
            dt = datetime.fromtimestamp(t_i // 1000, tz=UTC)
            r_f = float(r_v)
            rate_txt = f"{0.0 if r_f == 0.0 else r_f:.6f}"
            by_ym.setdefault((dt.year, dt.month), []).append((t_i, 8, rate_txt))
        year, month = 2023, 1
        while (year, month) <= (2024, 6):
            ym = f"{year:04d}-{month:02d}"
            zip_name = f"{sym}-fundingRate-{ym}.zip"
            zip_path = funding_dir / sym / zip_name
            sha = _write_zip_and_sha(
                zip_path,
                f"{sym}-fundingRate-{ym}.csv",
                _write_funding_csv(by_ym[(year, month)], with_header=True),
            )
            list_lines.append(f"{sha}  archive/{sym}/{zip_name}")
            if month == 12:
                year += 1
                month = 1
            else:
                month += 1
    flist = funding_dir.parent / "funding-hashes.txt"
    flist.write_text("\n".join(list_lines) + "\n", encoding="utf-8")
    feb_start_ms = _utc_ms(2023, 2, 1)
    mar_start_ms = _utc_ms(2023, 3, 1)
    for coin_idx, sym in enumerate(COINS):
        coin_dir = data_dir / sym
        jan_rows: list[tuple[int, str, str, int, bool]] = []
        feb_rows: list[tuple[int, str, str, int, bool]] = []
        next_id = 1
        for ids, t_ms, price, qty, bm in _example_coin_chunks(coin_idx, DESIGN_FIRST_MS, 35):
            for tid_v, t_v, p_v, q_v, bm_v in zip(ids, t_ms, price, qty, bm, strict=True):
                tid_i = int(tid_v)
                t_i = int(t_v)
                row = (tid_i, f"{float(p_v):.2f}", f"{float(q_v):.3f}", t_i, bool(bm_v))
                if t_i < feb_start_ms:
                    jan_rows.append(row)
                elif t_i < mar_start_ms:
                    feb_rows.append(row)
                else:
                    raise AssertionError(f"Unexpected example trade timestamp {t_i} for {sym}")
                if tid_i >= next_id:
                    next_id = tid_i + 1
        jan_rows.sort(key=lambda r: r[0])
        feb_rows.sort(key=lambda r: r[0])
        if coin_idx in (1, 4):
            feb_rows = [row for pos, row in enumerate(feb_rows, start=1) if pos % 4000 != 0]
        _write_reduced_month(coin_dir, scratch_dir, sym, 2023, 1, jan_rows)
        _write_reduced_month(coin_dir, scratch_dir, sym, 2023, 2, feb_rows)
        for year in (2023, 2024):
            for month in range(1, 13):
                if (year, month) <= (2023, 2):
                    continue
                _write_reduced_month(coin_dir, scratch_dir, sym, year, month, _month_dummy_trade(year, month, next_id))
                next_id += 1
    return data_dir, funding_dir, flist


# 1. The account by hand over three coins.
def test_account_by_hand_three_coins(tmp_path: Path) -> None:
    first_ms = DESIGN_FIRST_MS + 31 * DAY_MS
    part = Part(name="HAND", first_ms=first_ms, end_ms=first_ms + 4 * DAY_MS, warm_ms=DAY_MS)
    s0 = first_ms // 1000
    st = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    sig_rows = [
        # s0 + 50: three valid signals of different strength; strongest is coin 2 (not coin 0).
        (s0 + 50, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        (s0 + 50, 2, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 6.0, KIND_CODE_TOUCH, True, math.nan),
        (s0 + 50, 1, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 4.0, KIND_CODE_TOUCH, True, math.nan),
        # s0 + 100: invalid strongest, ties on coin and side.
        (s0 + 100, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 99.0, KIND_CODE_TOUCH, False, math.nan),
        (s0 + 100, 2, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        (s0 + 100, 1, SIDE_SELL_SIGN, 100.0, 60, 99.0, 101.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        (s0 + 100, 1, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        # s0 + 200: previous ended at 1000 * (s0 + 200) exact -> still busy.
        (s0 + 200, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 8.0, KIND_CODE_TOUCH, True, math.nan),
        # s0 + 201: gap ends early at (s0 + 201)*1000 + 500.
        (s0 + 201, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 8.0, KIND_CODE_TOUCH, True, math.nan),
        # s0 + 202: refused ends at (s0 + 203)*1000.
        (s0 + 202, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 8.0, KIND_CODE_TOUCH, True, math.nan),
        # s0 + 203: busy at exact boundary.
        (s0 + 203, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 8.0, KIND_CODE_TOUCH, True, math.nan),
        # s0 + 204: taken_back ends at 1000 * (s0 + 206) - 1.
        (s0 + 204, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 8.0, KIND_CODE_LAID, True, 105.0),
        # s0 + 206: free (prior ended at 1000 * s - 1) -> ran_out at (s0 + 266)*1000.
        (s0 + 206, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 8.0, KIND_CODE_TOUCH, True, math.nan),
        # s0 + 300: filled position lasting over two days.
        (s0 + 300, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 8.0, KIND_CODE_TOUCH, True, math.nan),
        # Day 1: skipped while day 0 position is open.
        (s0 + DAY_S + 100, 1, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 10.0, KIND_CODE_TOUCH, True, math.nan),
        # Day 2 exact end: still skipped.
        (s0 + 2 * DAY_S + 500, 2, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 10.0, KIND_CODE_TOUCH, True, math.nan),
        # Day 2 + 1 s: free -> filled.
        (s0 + 2 * DAY_S + 501, 2, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 10.0, KIND_CODE_TOUCH, True, math.nan),
    ]
    outcomes: dict[tuple[int, int], OrderOutcome] = {
        (2, s0 + 50): OrderOutcome(
            rest=Rest(kind="filled", end_ms=(s0 + 51) * 1000, index=0),
            plain_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 80) * 1000,
                funding_bp=0.0,
                result_bp=50.0,
                ahead=None,
            ),
            no_rise_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 90) * 1000,
                funding_bp=0.0,
                result_bp=40.0,
                ahead=None,
            ),
            mu=0.5e-9,
        ),
        (1, s0 + 100): OrderOutcome(
            rest=Rest(kind="filled", end_ms=(s0 + 101) * 1000, index=0),
            plain_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 200) * 1000,
                funding_bp=0.0,
                result_bp=96.0,
                ahead=None,
            ),
            no_rise_exit=Exit(
                kind="stop",
                price=99.0,
                resting=False,
                end_ms=(s0 + 500) * 1000,
                funding_bp=0.0,
                result_bp=-107.0,
                ahead=True,
            ),
            mu=1e-9,
        ),
        (0, s0 + 201): OrderOutcome(
            rest=Rest(kind="gap", end_ms=(s0 + 201) * 1000 + 500, index=-1),
            plain_exit=None,
            no_rise_exit=None,
            mu=None,
        ),
        (0, s0 + 202): OrderOutcome(
            rest=Rest(kind="refused", end_ms=(s0 + 203) * 1000, index=-1),
            plain_exit=None,
            no_rise_exit=None,
            mu=None,
        ),
        (0, s0 + 204): OrderOutcome(
            rest=Rest(kind="taken_back", end_ms=(s0 + 206) * 1000 - 1, index=-1),
            plain_exit=None,
            no_rise_exit=None,
            mu=None,
        ),
        (0, s0 + 206): OrderOutcome(
            rest=Rest(kind="ran_out", end_ms=(s0 + 266) * 1000, index=-1),
            plain_exit=None,
            no_rise_exit=None,
            mu=None,
        ),
        (0, s0 + 300): OrderOutcome(
            rest=Rest(kind="filled", end_ms=(s0 + 301) * 1000, index=1),
            plain_exit=Exit(
                kind="three_days",
                price=100.5,
                resting=False,
                end_ms=(s0 + 2 * DAY_S + 500) * 1000,
                funding_bp=1.0,
                result_bp=42.0,
                ahead=True,
            ),
            no_rise_exit=Exit(
                kind="stop",
                price=99.0,
                resting=False,
                end_ms=(s0 + 400) * 1000,
                funding_bp=0.0,
                result_bp=-107.0,
                ahead=None,
            ),
            mu=2e-9,
        ),
        (2, s0 + 2 * DAY_S + 501): OrderOutcome(
            rest=Rest(kind="filled", end_ms=(s0 + 2 * DAY_S + 502) * 1000, index=2),
            plain_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 2 * DAY_S + 600) * 1000,
                funding_bp=0.0,
                result_bp=96.0,
                ahead=None,
            ),
            no_rise_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 2 * DAY_S + 600) * 1000,
                funding_bp=0.0,
                result_bp=95.0,
                ahead=None,
            ),
            mu=3e-9,
        ),
    }

    called: list[tuple[int, int, int]] = []

    def fake_run_order(coin_idx: int, order: Order) -> OrderOutcome:
        called.append((coin_idx, order.s, SIDE_BUY_SIGN if order.is_buy else SIDE_SELL_SIGN))
        return outcomes[(coin_idx, order.s)]

    counts_map, tables_map, stopped = run_accounts(
        [st],
        {(1, 1): _make_signals(sig_rows)},
        part,
        run_order=fake_run_order,
    )
    assert not stopped
    assert called == [
        (2, s0 + 50, SIDE_BUY_SIGN),
        (1, s0 + 100, SIDE_BUY_SIGN),
        (0, s0 + 201, SIDE_BUY_SIGN),
        (0, s0 + 202, SIDE_BUY_SIGN),
        (0, s0 + 204, SIDE_BUY_SIGN),
        (0, s0 + 206, SIDE_BUY_SIGN),
        (0, s0 + 300, SIDE_BUY_SIGN),
        (2, s0 + 2 * DAY_S + 501, SIDE_BUY_SIGN),
    ]

    cnt = counts_map[(1, 1)]
    assert cnt.signals == 17
    assert cnt.no_order == 1
    assert cnt.skipped == 8
    assert cnt.refused == 1
    assert cnt.taken_back == 1
    assert cnt.gap == 1
    assert cnt.ran_out == 1
    assert cnt.filled == 4

    out_dir = tmp_path / "ledgers"
    write_ledgers(
        out_dir,
        part,
        "0123456789abcdef",
        {"searchlook": "a" * 64},
        "b" * 64,
        [st],
        counts_map,
        tables_map,
    )
    raw_counts = json.loads((out_dir / COUNTS_FILENAME).read_text(encoding="ascii"))
    entry = raw_counts["settings"][0]
    assert entry["signals"] == 17
    assert entry["no_order"] == 1
    assert entry["skipped"] == 8
    assert entry["refused"] == 1
    assert entry["taken_back"] == 1
    assert entry["gap"] == 1
    assert entry["ran_out"] == 1
    assert entry["filled"] == 4
    assert entry["rows"] == 4

    tbl = tables_map[(1, 1)]
    assert tbl.column("coin").to_pylist() == ["BNBUSDT", "ADAUSDT", "AAVEUSDT", "BNBUSDT"]
    assert tbl.column("side").to_pylist() == [1, 1, 1, 1]
    assert tbl.column("F").to_pylist() == [
        (s0 + 51) * 1000,
        (s0 + 101) * 1000,
        (s0 + 301) * 1000,
        (s0 + 2 * DAY_S + 502) * 1000,
    ]
    assert tbl.column("no_rise_result").to_pylist() == [40.0, -107.0, -107.0, 95.0]


# 1b. A position closed by the end of the part keeps the account taken (section 2 rule 20).
def test_account_stays_taken_until_the_end_of_the_part() -> None:
    first_ms = DESIGN_FIRST_MS + 31 * DAY_MS
    part = Part(name="HAND-END", first_ms=first_ms, end_ms=first_ms + DAY_MS, warm_ms=DAY_MS)
    s0 = first_ms // 1000
    st = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    sig_rows = [
        (s0 + 79_000, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        (s0 + 80_000, 1, SIDE_BUY_SIGN, 50.0, 60, 50.5, 49.75, 5.0, KIND_CODE_TOUCH, True, math.nan),
        (s0 + 81_500, 2, SIDE_SELL_SIGN, 20.0, 60, 19.8, 20.1, 5.0, KIND_CODE_TOUCH, True, math.nan),
    ]
    coin0_base: list[tuple[int, float, bool]] = [
        (78_990_000, 100.0, True),
        (79_005_000, 99.99, True),
        (79_200_000, 100.05, False),
    ]
    coin1_trades: list[tuple[int, float, bool]] = [
        (79_990_000, 50.0, True),
        (80_005_000, 49.99, True),
        (80_020_000, 50.51, False),
    ]
    coin2_trades: list[tuple[int, float, bool]] = [
        (81_490_000, 20.0, False),
        (81_505_000, 20.01, False),
        (81_530_000, 20.11, False),
        (81_530_500, 20.12, False),
    ]

    def _to_chunk(rows: list[tuple[int, float, bool]]) -> ChunkArrays:
        n = len(rows)
        return (
            np.arange(1, n + 1, dtype=np.int64),
            np.array([first_ms + off for off, _px, _bm in rows], dtype=np.int64),
            np.array([px for _off, px, _bm in rows], dtype=np.float64),
            np.ones(n, dtype=np.float64),
            np.array([bm for _off, _px, bm in rows], dtype=np.bool_),
        )

    def _run_case(coin0_trades: list[tuple[int, float, bool]]) -> tuple[Any, pa.Table]:
        chunks_by_coin: list[list[ChunkArrays]] = [
            [_to_chunk(coin0_trades)],
            [_to_chunk(coin1_trades)],
            [_to_chunk(coin2_trades)],
        ] + [[] for _ in range(3, N_COINS)]
        windows = [
            Window(chunks_by_coin[c], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        counts_map, tables_map, stopped = run_accounts(
            [st],
            {(1, 1): _make_signals(sig_rows)},
            part,
            windows=windows,
            fundings=[_EMPTY_FUNDING] * N_COINS,
            mus=np.zeros((N_COINS, 1), dtype=np.float64),
        )
        assert not stopped
        return counts_map[(1, 1)], tables_map[(1, 1)]

    # Case A: coin 0's last trade is two hours before the end of the part.
    cnt_a, tbl_a = _run_case(coin0_base)
    assert cnt_a.signals == 3
    assert cnt_a.filled == 1
    assert cnt_a.skipped == 2
    assert cnt_a.no_order == 0
    assert cnt_a.refused == 0
    assert cnt_a.taken_back == 0
    assert cnt_a.gap == 0
    assert cnt_a.ran_out == 0
    assert tbl_a.num_rows == 1
    assert tbl_a.column("coin").to_pylist() == ["AAVEUSDT"]
    assert tbl_a.column("F").to_pylist() == [first_ms + 79_005_000]
    assert tbl_a.column("X").to_pylist() == [100.05]
    assert tbl_a.column("end_kind").to_pylist() == ["part_end"]
    assert tbl_a.column("end_ms").to_pylist() == [first_ms + 79_200_000]
    assert math.isclose(tbl_a.column("result")[0].as_py(), -2.0025, rel_tol=0.0, abs_tol=1e-6)

    # Case B: control where coin 0 hits its target so the later two trades run.
    cnt_b, tbl_b = _run_case(coin0_base + [(79_300_000, 101.01, False)])
    assert cnt_b.filled == 3
    assert cnt_b.skipped == 0
    assert tbl_b.column("coin").to_pylist() == ["AAVEUSDT", "ADAUSDT", "BNBUSDT"]
    assert tbl_b.column("side").to_pylist() == [1, 1, -1]
    assert tbl_b.column("end_kind").to_pylist() == ["target", "target", "stop"]
    assert [ms - first_ms for ms in tbl_b.column("end_ms").to_pylist()] == [79_300_000, 80_020_000, 81_531_000]
    assert tbl_b.column("X").to_pylist() == [101.0, 50.5, 20.12]
    for got, exp in zip(tbl_b.column("result").to_pylist(), [95.98, 95.98, -67.03], strict=True):
        assert math.isclose(got, exp, rel_tol=0.0, abs_tol=1e-6)


# 1c. Only the plain exit decides how long the account is taken.
def test_only_the_plain_exit_keeps_the_account_until_the_end() -> None:
    first_ms = DESIGN_FIRST_MS + 31 * DAY_MS
    part = Part(name="HAND-END", first_ms=first_ms, end_ms=first_ms + DAY_MS, warm_ms=DAY_MS)
    s0 = first_ms // 1000
    st_1 = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    st_5 = Setting(idea=5, number=1, k=1.0, choice=(0.25, 0.0), name="q=0.25 e=0")
    sig_1 = _make_signals(
        [
            (s0 + 100, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s0 + 300, 1, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )
    sig_5 = _make_signals(
        [
            (s0 + 100, 2, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s0 + 300, 1, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s0 + 82_799, 1, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )
    outcomes: dict[tuple[int, int], OrderOutcome] = {
        (0, s0 + 100): OrderOutcome(
            rest=Rest(kind="filled", end_ms=(s0 + 101) * 1000, index=0),
            plain_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 200) * 1000,
                funding_bp=0.0,
                result_bp=95.98,
                ahead=None,
            ),
            no_rise_exit=Exit(
                kind="part_end",
                price=100.0,
                resting=False,
                end_ms=(s0 + 70_000) * 1000,
                funding_bp=0.0,
                result_bp=-7.0,
                ahead=None,
            ),
            mu=0.0,
        ),
        (2, s0 + 100): OrderOutcome(
            rest=Rest(kind="filled", end_ms=(s0 + 101) * 1000, index=0),
            plain_exit=Exit(
                kind="part_end",
                price=100.0,
                resting=False,
                end_ms=(s0 + 200) * 1000,
                funding_bp=0.0,
                result_bp=-7.0,
                ahead=None,
            ),
            no_rise_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 150) * 1000,
                funding_bp=0.0,
                result_bp=95.98,
                ahead=None,
            ),
            mu=0.0,
        ),
        (1, s0 + 300): OrderOutcome(
            rest=Rest(kind="filled", end_ms=(s0 + 301) * 1000, index=1),
            plain_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 400) * 1000,
                funding_bp=0.0,
                result_bp=95.98,
                ahead=None,
            ),
            no_rise_exit=Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=(s0 + 400) * 1000,
                funding_bp=0.0,
                result_bp=95.98,
                ahead=None,
            ),
            mu=0.0,
        ),
    }

    called: list[tuple[int, int]] = []

    def fake_run_order(coin_idx: int, order: Order) -> OrderOutcome:
        called.append((coin_idx, order.s))
        return outcomes[(coin_idx, order.s)]

    counts_map, _tables_map, stopped = run_accounts(
        [st_1, st_5],
        {(1, 1): sig_1, (5, 1): sig_5},
        part,
        run_order=fake_run_order,
    )
    assert not stopped
    assert sorted(called) == [(0, s0 + 100), (1, s0 + 300), (2, s0 + 100)]
    assert counts_map[(1, 1)].filled == 2
    assert counts_map[(1, 1)].skipped == 0
    assert counts_map[(5, 1)].filled == 1
    assert counts_map[(5, 1)].skipped == 2


# 2. Two settings do not touch each other.
def test_two_settings_do_not_touch_each_other() -> None:
    first_ms = DESIGN_FIRST_MS + 31 * DAY_MS
    part = Part(name="ISO", first_ms=first_ms, end_ms=first_ms + 2 * DAY_MS, warm_ms=DAY_MS)
    s0 = first_ms // 1000
    st_a = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    st_b = Setting(idea=5, number=1, k=1.0, choice=(0.25, 0.0), name="q=0.25 e=0")
    st_c = Setting(idea=5, number=2, k=1.0, choice=(0.25, 0.25), name="q=0.25 e=0.25")
    st_d = Setting(idea=5, number=3, k=1.0, choice=(0.40, 0.0), name="q=0.4 e=0")

    sig_a = _make_signals(
        [
            (s0 + 100, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s0 + 150, 1, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )
    sig_b = _make_signals(
        [
            # Same order fields as st_a at s0 + 100 on coin 3 (catches a coin-blind cache), plus another at s0 + 120.
            (s0 + 100, 3, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s0 + 120, 2, SIDE_SELL_SIGN, 100.0, 60, 99.0, 101.0, 6.0, KIND_CODE_TOUCH, True, math.nan),
            (s0 + 150, 1, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )
    sig_c = _make_signals(
        [
            # Same order as st_a at s0 + 100 on coin 0 except stop 98.0 (catches a stop-blind cache).
            (s0 + 100, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 98.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )
    sig_d = _make_signals(
        [
            # Same order as st_a at s0 + 100 on coin 0 except target 102.0 (catches a target-blind cache).
            (s0 + 100, 0, SIDE_BUY_SIGN, 100.0, 60, 102.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )

    def fake_run(coin_idx: int, order: Order) -> OrderOutcome:
        if order.s == s0 + 100:
            end_s = s0 + 130
        elif order.s == s0 + 120:
            end_s = s0 + 200
        else:
            end_s = s0 + 180
        if coin_idx == 3:
            res_bp = 20.0
            nr_bp = 19.0
        elif order.stop == 98.0:
            res_bp = 11.0
            nr_bp = 10.0
        elif order.target == 102.0:
            res_bp = 12.0
            nr_bp = 11.0
        else:
            res_bp = 10.0
            nr_bp = 9.0
        return OrderOutcome(
            rest=Rest(kind="filled", end_ms=(order.s + 1) * 1000, index=coin_idx),
            plain_exit=Exit(
                kind="target",
                price=order.target,
                resting=True,
                end_ms=end_s * 1000,
                funding_bp=0.0,
                result_bp=res_bp,
                ahead=None,
            ),
            no_rise_exit=Exit(
                kind="target",
                price=order.target,
                resting=True,
                end_ms=end_s * 1000,
                funding_bp=0.0,
                result_bp=nr_bp,
                ahead=None,
            ),
            mu=1e-9,
        )

    all_sts = [st_a, st_b, st_c, st_d]
    all_sigs = {(1, 1): sig_a, (5, 1): sig_b, (5, 2): sig_c, (5, 3): sig_d}
    c_both, t_both, _ = run_accounts(all_sts, all_sigs, part, run_order=fake_run)
    c_a, t_a, _ = run_accounts([st_a], {(1, 1): sig_a}, part, run_order=fake_run)
    c_b, t_b, _ = run_accounts([st_b], {(5, 1): sig_b}, part, run_order=fake_run)
    c_c, t_c, _ = run_accounts([st_c], {(5, 2): sig_c}, part, run_order=fake_run)
    c_d, t_d, _ = run_accounts([st_d], {(5, 3): sig_d}, part, run_order=fake_run)

    assert c_both[(1, 1)] == c_a[(1, 1)]
    assert c_both[(5, 1)] == c_b[(5, 1)]
    assert c_both[(5, 2)] == c_c[(5, 2)]
    assert c_both[(5, 3)] == c_d[(5, 3)]
    assert t_both[(1, 1)].equals(t_a[(1, 1)])
    assert t_both[(5, 1)].equals(t_b[(5, 1)])
    assert t_both[(5, 2)].equals(t_c[(5, 2)])
    assert t_both[(5, 3)].equals(t_d[(5, 3)])
    a_by_s = dict(zip(t_both[(1, 1)].column("s").to_pylist(), t_both[(1, 1)].column("result").to_pylist(), strict=True))
    b_by_s = dict(zip(t_both[(5, 1)].column("s").to_pylist(), t_both[(5, 1)].column("result").to_pylist(), strict=True))
    c_by_s = dict(zip(t_both[(5, 2)].column("s").to_pylist(), t_both[(5, 2)].column("result").to_pylist(), strict=True))
    d_by_s = dict(zip(t_both[(5, 3)].column("s").to_pylist(), t_both[(5, 3)].column("result").to_pylist(), strict=True))
    assert a_by_s[s0 + 100] == 10.0
    assert b_by_s[s0 + 100] == 20.0
    assert c_by_s[s0 + 100] == 11.0
    assert d_by_s[s0 + 100] == 12.0


# 3. The slow second way on the made-up example trades.
def test_slow_second_way_matches_example() -> None:
    warm_start_ms = DESIGN_FIRST_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    part = _example_part()
    settings_list = list(settings(_first_two_picks()))
    fundings = [_example_funding(c, warm_start_ms, part.end_ms) for c in range(N_COINS)]
    all_chunks = [list(_example_coin_chunks(c, warm_start_ms, total_days)) for c in range(N_COINS)]

    stats, total_trades = _compare_fast_and_slow(all_chunks, fundings, settings_list, part, warm_start_ms)
    parts_txt = _fmt_stats(stats, ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1"))
    print(f"HELD test_slow_second_way_matches_example {parts_txt}")
    assert total_trades >= 20
    for idea_lbl in ("3", "5", "7"):
        assert stats.get(idea_lbl, (0, 0, 0, 0, 0))[2] >= 1, f"idea {idea_lbl} had no filled trade"


# 3b. The slow second way across all ideas and idea 8 sources (5, 1, 4).
def test_slow_second_way_all_ideas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(searchlook_mod, "posting_valid", lambda _day, _s: True)
    monkeypatch.setattr(searchlook_mod, "LOOK_BACK_MS", 2 * DAY_MS)
    all_labels = ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1", "8-4")
    picks_5_1 = _first_two_picks()
    settings_5_1 = list(settings(picks_5_1))
    picks_5_4 = dict(picks_5_1)
    picks_5_4["8-1"] = Picked(idea="8-1", k=None, next_k=None, dropped=True)
    picks_5_4["8-4"] = Picked(idea="8-4", k=IDEAS[4].thresholds[0], next_k=None, dropped=False)
    settings_8_5_4 = [st for st in settings(picks_5_4) if st.idea == 8]
    fill_settings = settings_5_1 + settings_8_5_4

    base_1 = _u2_stream(68600, 68200, plain=True)
    base_2 = _u2_stream(68601, 68201, plain=False)
    mir_1 = (*_mirror_stream(base_1[0], base_1[1]), base_1[2], base_1[3])
    mir_2 = (*_mirror_stream(base_2[0], base_2[1]), base_2[2], base_2[3])
    streams = (
        ("68600_68200", base_1),
        ("68601_68201", base_2),
        ("68600_68200_mirror", mir_1),
        ("68601_68201_mirror", mir_2),
    )

    held_lines: list[str] = []
    sum_stats: dict[str, tuple[int, int, int, int, int]] = {}
    end_kinds_by_label: dict[str, set[str]] = {}
    kept_streams: dict[
        str,
        tuple[
            int,
            dict[tuple[int, int], pa.Table],
            dict[tuple[int, int], pa.Table],
            dict[tuple[int, int], LookSignals],
            dict[tuple[int, int], LookSignals],
        ],
    ] = {}
    for name, (raw_chunks, fundings, part, warm_start_ms) in streams:
        filled_chunks = _with_fills(raw_chunks, fundings, fill_settings, part, warm_start_ms)
        tables_1: dict[tuple[int, int], pa.Table] = {}
        signals_1: dict[tuple[int, int], LookSignals] = {}
        stats_1, _trades_1 = _compare_fast_and_slow(
            filled_chunks,
            fundings,
            settings_5_1,
            part,
            warm_start_ms,
            always_valid=True,
            out_tables=tables_1,
            out_signals=signals_1,
        )
        tables_2: dict[tuple[int, int], pa.Table] = {}
        signals_2: dict[tuple[int, int], LookSignals] = {}
        stats_2, _trades_2 = _compare_fast_and_slow(
            filled_chunks,
            fundings,
            settings_8_5_4,
            part,
            warm_start_ms,
            always_valid=True,
            out_tables=tables_2,
            out_signals=signals_2,
        )
        if name in ("68600_68200", "68601_68201"):
            kept_streams[name] = (part.first_ms, tables_1, tables_2, signals_1, signals_2)
        stream_stats: dict[str, tuple[int, int, int, int, int]] = {}
        for part_stats in (stats_1, stats_2):
            for lbl, vals in part_stats.items():
                p0, p1, p2, p3, p4 = stream_stats.get(lbl, (0, 0, 0, 0, 0))
                stream_stats[lbl] = (p0 + vals[0], p1 + vals[1], p2 + vals[2], p3 + vals[3], p4 + vals[4])
                s0, s1, s2, s3, s4 = sum_stats.get(lbl, (0, 0, 0, 0, 0))
                sum_stats[lbl] = (s0 + vals[0], s1 + vals[1], s2 + vals[2], s3 + vals[3], s4 + vals[4])
        for st_list, tbl_map in ((settings_5_1, tables_1), (settings_8_5_4, tables_2)):
            for st in st_list:
                lbl = f"8-{st.choice[0]}" if st.idea == 8 else str(st.idea)
                eks = tbl_map[(st.idea, st.number)].column("end_kind").to_pylist()
                end_kinds_by_label.setdefault(lbl, set()).update(str(ek) for ek in eks)
        held_lines.append(f"HELD test_slow_second_way_all_ideas_{name} {_fmt_stats(stream_stats, all_labels)}")

    held_lines.append(f"HELD test_slow_second_way_all_ideas_sum {_fmt_stats(sum_stats, all_labels)}")
    sixty_kinds = {"refused_60", "rest_60", "ran_out_60"}
    target_labels = [lbl for lbl in all_labels if "target" in end_kinds_by_label.get(lbl, set())]
    stop_labels = [lbl for lbl in all_labels if "stop" in end_kinds_by_label.get(lbl, set())]
    sixty_labels = [lbl for lbl in all_labels if end_kinds_by_label.get(lbl, set()) & sixty_kinds]
    held_lines.append(
        f"HELD test_slow_second_way_all_ideas_end_kinds "
        f"target={len(target_labels)}({','.join(target_labels)}) "
        f"stop={len(stop_labels)}({','.join(stop_labels)}) "
        f"sixty={len(sixty_labels)}({','.join(sixty_labels)})"
    )
    for line in held_lines:
        print(line)

    for stream_name in ("68600_68200", "68601_68201"):
        tag = stream_name.split("_", 1)[0]
        s_first_ms, tbls_1, tbls_2, _sigs_1, _sigs_2 = kept_streams[stream_name]
        s_first_s = s_first_ms // 1000
        # Print all settings of the first pass, then only source 4 of the second (source 5 is in both).
        row_groups = (
            (settings_5_1, tbls_1),
            ([st for st in settings_8_5_4 if st.choice[0] == 4], tbls_2),
        )
        for st_list, tbl_map in row_groups:
            for st in st_list:
                lbl = f"8-{st.choice[0]}" if st.idea == 8 else str(st.idea)
                choice_vals = st.choice[1:] if st.idea == 8 else st.choice
                choice_txt = ",".join(v if isinstance(v, str) else f"{float(v):.4g}" for v in choice_vals)
                k_txt = f"{float(st.k):g}"
                tbl = tbl_map[(st.idea, st.number)]
                coins = tbl.column("coin").to_pylist()
                sides = tbl.column("side").to_pylist()
                s_vals = tbl.column("s").to_pylist()
                f_vals = tbl.column("F").to_pylist()
                end_vals = tbl.column("end_ms").to_pylist()
                e_vals = tbl.column("E").to_pylist()
                t_vals = tbl.column("target").to_pylist()
                st_vals = tbl.column("stop").to_pylist()
                x_vals = tbl.column("X").to_pylist()
                end_kinds = tbl.column("end_kind").to_pylist()
                results = tbl.column("result").to_pylist()
                for coin, side, s_v, f_v, end_v, e_v, t_v, st_v, x_v, ek, res in zip(
                    coins,
                    sides,
                    s_vals,
                    f_vals,
                    end_vals,
                    e_vals,
                    t_vals,
                    st_vals,
                    x_vals,
                    end_kinds,
                    results,
                    strict=True,
                ):
                    side_txt = "buy" if int(side) == SIDE_BUY_SIGN else "sell"
                    print(
                        f"ROW {tag} {lbl} k={k_txt} {choice_txt} {coin} {side_txt} "
                        f"s={int(s_v) - s_first_s} F={int(f_v) - s_first_ms} end={int(end_v) - s_first_ms} "
                        f"E={round(float(e_v) * 100)} target={round(float(t_v) * 100)} "
                        f"stop={round(float(st_v) * 100)} X={round(float(x_v) * 100)} "
                        f"{ek} {float(res):.9f}"
                    )

    hand_first_ms, hand_tables_1, _hand_tables_2, hand_signals_1, hand_signals_2 = kept_streams["68600_68200"]
    hand_first_s = hand_first_ms // 1000

    # Idea 7: sale at 5,901 s on ZECUSDT in each of the 8 settings.
    # The added 101.42 trade at 5,931.0 s triggers the stop (rule 12), no later trade within 1 s,
    # so the exit is the worse of 101.42 and the next trade 101.20 at 5,941.0 s (rule 18).
    idea7_settings_n = 0
    for st in settings_5_1:
        if st.idea != 7:
            continue
        idea7_settings_n += 1
        if st.choice[1] == 1.0:
            exp_target = 100.99
        else:
            assert st.choice[1] == 1.5
            exp_target = 100.89
        tbl = hand_tables_1[(st.idea, st.number)]
        s_vals = tbl.column("s").to_pylist()
        rows_5901 = [i for i, s_v in enumerate(s_vals) if int(s_v) == hand_first_s + 5901]
        assert len(rows_5901) == 1
        r = rows_5901[0]
        assert str(tbl.column("coin")[r].as_py()) == "ZECUSDT"
        assert int(tbl.column("side")[r].as_py()) == SIDE_SELL_SIGN
        assert int(tbl.column("F")[r].as_py()) - hand_first_ms == 5_903_000
        assert int(tbl.column("end_ms")[r].as_py()) - hand_first_ms == 5_941_000
        assert float(tbl.column("E")[r].as_py()) == 101.20
        assert float(tbl.column("stop")[r].as_py()) == 101.41
        assert float(tbl.column("X")[r].as_py()) == 101.42
        assert float(tbl.column("target")[r].as_py()) == exp_target
        assert str(tbl.column("end_kind")[r].as_py()) == "stop"
        assert tbl.column("resting")[r].as_py() is False
        # -21.7391 - 2 - 5.0109 = -28.75 bp.
        assert abs(float(tbl.column("result")[r].as_py()) - (-28.75)) <= 1e-6
    assert idea7_settings_n == 8

    # Idea 3: purchases at 8,751 s.
    idea3_w120_n = 0
    idea3_w600_n = 0
    for st in settings_5_1:
        if st.idea != 3:
            continue
        sig_arr = hand_signals_1[(st.idea, st.number)]
        mask_8751 = sig_arr.s == hand_first_s + 8751
        if st.choice[0] == 120:
            idea3_w120_n += 1
            assert len(sig_arr.s) == 73
            assert int(np.count_nonzero(mask_8751)) == 0
        else:
            assert st.choice[0] == 600
            idea3_w600_n += 1
            assert st.k in (1.0, 1.5)
            assert len(sig_arr.s) == (88 if st.k == 1.0 else 81)
            # Eight buy signals (ADAUSDT coin 1 among them), all blocked by the open XRPUSDT short (rule 4).
            assert int(np.count_nonzero(mask_8751)) == 8
            assert np.all(sig_arr.side[mask_8751] == SIDE_BUY_SIGN)
            assert bool(np.any(sig_arr.coin[mask_8751] == COIN_INDEX["ADAUSDT"]))
            tbl = hand_tables_1[(st.idea, st.number)]
            s_vals = tbl.column("s").to_pylist()
            assert all(int(s_v) != hand_first_s + 8751 for s_v in s_vals)
            rows_7901 = [i for i, s_v in enumerate(s_vals) if int(s_v) == hand_first_s + 7901]
            assert len(rows_7901) == 1
            r = rows_7901[0]
            assert str(tbl.column("coin")[r].as_py()) == "XRPUSDT"
            assert int(tbl.column("side")[r].as_py()) == SIDE_SELL_SIGN
            assert float(tbl.column("E")[r].as_py()) == 100.00
            assert int(tbl.column("F")[r].as_py()) - hand_first_ms == 7_903_000
            assert float(tbl.column("X")[r].as_py()) == 100.30
            assert str(tbl.column("end_kind")[r].as_py()) == "stop"
            assert int(tbl.column("end_ms")[r].as_py()) - hand_first_ms == 8_791_000
            # -30 - 2 - 5.015 = -37.015 bp.
            assert abs(float(tbl.column("result")[r].as_py()) - (-37.015)) <= 1e-6
    assert idea3_w120_n == 4
    assert idea3_w600_n == 4

    # Idea 8 with source 5: eight settings, asked on the signals.
    idea8_5_n = 0
    for st in settings_8_5_4:
        if st.choice[0] != 5:
            continue
        idea8_5_n += 1
        sig_arr = hand_signals_2[(st.idea, st.number)]
        # At 11,961 s the high of the hour is the added 100.21 at 11,923.0 s, only 38 s old.
        assert int(np.count_nonzero(sig_arr.s == hand_first_s + 11_961)) == 0
        # The 100.21 high at 11,923.0 s is 60 s old at 11,983 s: one laid ZECUSDT buy at 99.90.
        idxs_11983 = np.flatnonzero(sig_arr.s == hand_first_s + 11_983)
        assert len(idxs_11983) == 1
        idx = int(idxs_11983[0])
        assert int(sig_arr.coin[idx]) == COIN_INDEX["ZECUSDT"]
        assert int(sig_arr.side[idx]) == SIDE_BUY_SIGN
        assert float(sig_arr.price[idx]) == 99.90
        assert int(sig_arr.kind[idx]) == KIND_CODE_LAID
    assert idea8_5_n == 8

    for lbl in all_labels:
        _sig_n, _ord_n, _trd_n, buy_n, sell_n = sum_stats.get(lbl, (0, 0, 0, 0, 0))
        assert buy_n >= 10, f"idea {lbl} had only {buy_n} bought trades"
        assert sell_n >= 10, f"idea {lbl} had only {sell_n} sold trades"
    assert len(target_labels) >= 5, f"target end_kind appeared for only {len(target_labels)} labels"
    assert len(stop_labels) >= 5, f"stop end_kind appeared for only {len(stop_labels)} labels"


# 3c. Trades ending after 60 minutes for every label, long and short, by rest_60 and ran_out_60.
def test_sixty_minutes_of_all_ideas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(searchlook_mod, "posting_valid", lambda _day, _s: True)
    monkeypatch.setattr(searchlook_mod, "LOOK_BACK_MS", 2 * DAY_MS)
    all_labels = ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1", "8-4")
    picks_5_1 = _first_two_picks()
    settings_5_1 = list(settings(picks_5_1))
    picks_5_4 = dict(picks_5_1)
    picks_5_4["8-1"] = Picked(idea="8-1", k=None, next_k=None, dropped=True)
    picks_5_4["8-4"] = Picked(idea="8-4", k=IDEAS[4].thresholds[0], next_k=None, dropped=False)
    settings_8_5_4 = [st for st in settings(picks_5_4) if st.idea == 8]

    def _lbl_of(st: Setting) -> str:
        return f"8-{st.choice[0]}" if st.idea == 8 else str(st.idea)

    def _pick_settings(pool: Sequence[Setting], labels: tuple[str, ...]) -> list[Setting]:
        wanted = set(labels)
        return [st for st in pool if _lbl_of(st) in wanted]

    events: tuple[tuple[tuple[str, ...], list[Setting], int, int, int | None, int, int], ...] = (
        (("1", "8-1"), _pick_settings(settings_5_1, ("1", "8-1")), 1, 801, None, 0, SIDE_BUY_SIGN),
        (("2",), _pick_settings(settings_5_1, ("2",)), 2, 8701, None, 0, SIDE_BUY_SIGN),
        (("6",), _pick_settings(settings_5_1, ("6",)), 6, 0, 121, 9, SIDE_BUY_SIGN),
        (("5", "8-5"), _pick_settings(settings_5_1, ("5", "8-5")), 5, 121, 182, 9, SIDE_SELL_SIGN),
        (("3",), _pick_settings(settings_5_1, ("3",)), 3, 1000, 1000, 9, SIDE_BUY_SIGN),
        (("4", "8-4"), _pick_settings(settings_5_1 + settings_8_5_4, ("4", "8-4")), 4, 0, 6000, 9, SIDE_BUY_SIGN),
        (("7",), _pick_settings(settings_5_1, ("7",)), 7, 5001, 5901, 9, SIDE_SELL_SIGN),
    )

    base_chunks, base_fundings, part, warm_start_ms = _u2_stream(68600, 68200, plain=True)
    mir_chunks, mir_fundings = _mirror_stream(base_chunks, base_fundings)
    first_s = part.first_ms // 1000

    sixty_counts: dict[str, dict[tuple[str, int], int]] = {
        lbl: {
            ("rest_60", SIDE_BUY_SIGN): 0,
            ("rest_60", SIDE_SELL_SIGN): 0,
            ("ran_out_60", SIDE_BUY_SIGN): 0,
            ("ran_out_60", SIDE_SELL_SIGN): 0,
        }
        for lbl in all_labels
    }

    for labels, run_settings, anchor_idea, min_off_s, exact_off_s, exp_coin, base_side in events:
        for is_mirror, cur_chunks, cur_fundings in (
            (False, base_chunks, base_fundings),
            (True, mir_chunks, mir_fundings),
        ):
            exp_side = -base_side if is_mirror else base_side
            day_iters = [
                days_from_chunks(cur_chunks[c], symbol=sym, warm_start_ms=warm_start_ms, end_ms=part.end_ms)
                for c, sym in enumerate(COINS)
            ]
            collected = collect_from_iterators(day_iters, cur_fundings, run_settings, part)
            best_key: tuple[int, int, int] | None = None
            for st in run_settings:
                if st.idea != anchor_idea:
                    continue
                sig_arr = collected.signals[(st.idea, st.number)]
                for idx in range(len(sig_arr.s)):
                    s_val = int(sig_arr.s[idx])
                    if s_val < first_s + min_off_s:
                        continue
                    cand = (s_val, int(sig_arr.coin[idx]), int(sig_arr.side[idx]))
                    if best_key is None or cand < best_key:
                        best_key = cand
            assert best_key is not None, f"no signal found for {labels} mirror={is_mirror}"
            found_s, found_coin, found_side = best_key
            assert found_coin == exp_coin, f"{labels} mirror={is_mirror}: coin {found_coin} != {exp_coin}"
            assert found_side == exp_side, f"{labels} mirror={is_mirror}: side {found_side} != {exp_side}"
            if exact_off_s is not None:
                assert found_s == first_s + exact_off_s, (
                    f"{labels} mirror={is_mirror}: s offset {found_s - first_s} != {exact_off_s}"
                )

            fired_settings: list[Setting] = []
            order_prices: list[float] = []
            for st in run_settings:
                sig_arr = collected.signals[(st.idea, st.number)]
                for idx in range(len(sig_arr.s)):
                    if (
                        int(sig_arr.s[idx]) == found_s
                        and int(sig_arr.coin[idx]) == found_coin
                        and int(sig_arr.side[idx]) == found_side
                    ):
                        fired_settings.append(st)
                        order_prices.append(float(sig_arr.price[idx]))
                        break
            assert fired_settings, f"no setting fired at {best_key} for {labels} mirror={is_mirror}"

            quiet_chunks = _quiet_after(cur_chunks, 1000 * found_s)
            for ending in ("rest_60", "ran_out_60"):
                test_chunks = _append_sixty_trades(quiet_chunks, found_coin, found_s, found_side, order_prices, ending)
                out_tables: dict[tuple[int, int], pa.Table] = {}
                _compare_fast_and_slow(
                    test_chunks,
                    cur_fundings,
                    fired_settings,
                    part,
                    warm_start_ms,
                    always_valid=True,
                    out_tables=out_tables,
                )
                h_ms = 1000 * (found_s + 2) + 3_600_000
                for st in fired_settings:
                    lbl = _lbl_of(st)
                    tbl = out_tables[(st.idea, st.number)]
                    for r_idx in range(tbl.num_rows):
                        ek = str(tbl.column("end_kind")[r_idx].as_py())
                        sd = int(tbl.column("side")[r_idx].as_py())
                        if ek in ("rest_60", "ran_out_60"):
                            sixty_counts[lbl][(ek, sd)] += 1
                    if anchor_idea == 3 and found_s == first_s + 1000:
                        assert tbl.num_rows == 1
                        ek = str(tbl.column("end_kind")[0].as_py())
                        x_val = float(tbl.column("X")[0].as_py())
                        res_val = float(tbl.column("result")[0].as_py())
                        end_val = int(tbl.column("end_ms")[0].as_py())
                        assert ek == ending
                        if ending == "rest_60":
                            assert x_val == 100.0
                            assert math.isclose(res_val, -4.0, rel_tol=0.0, abs_tol=1e-4)
                            assert end_val == h_ms + 10_000
                        elif not is_mirror:
                            assert x_val == 99.99
                            assert math.isclose(res_val, -7.9995, rel_tol=0.0, abs_tol=1e-4)
                            assert end_val == h_ms + 62_000
                        else:
                            assert x_val == 100.01
                            assert math.isclose(res_val, -8.0005, rel_tol=0.0, abs_tol=1e-4)
                            assert end_val == h_ms + 62_000

    for lbl in all_labels:
        r_b = sixty_counts[lbl][("rest_60", SIDE_BUY_SIGN)]
        r_s = sixty_counts[lbl][("rest_60", SIDE_SELL_SIGN)]
        c_b = sixty_counts[lbl][("ran_out_60", SIDE_BUY_SIGN)]
        c_s = sixty_counts[lbl][("ran_out_60", SIDE_SELL_SIGN)]
        print(f"HELD test_sixty_minutes_of_all_ideas {lbl} rest_60=b{r_b},s{r_s} ran_out_60=b{c_b},s{c_s}")

    for lbl in all_labels:
        assert sixty_counts[lbl][("rest_60", SIDE_BUY_SIGN)] >= 4, f"idea {lbl} rest_60 buy < 4"
        assert sixty_counts[lbl][("rest_60", SIDE_SELL_SIGN)] >= 4, f"idea {lbl} rest_60 sell < 4"
        assert sixty_counts[lbl][("ran_out_60", SIDE_BUY_SIGN)] >= 4, f"idea {lbl} ran_out_60 buy < 4"
        assert sixty_counts[lbl][("ran_out_60", SIDE_SELL_SIGN)] >= 4, f"idea {lbl} ran_out_60 sell < 4"


# 4. The level that takes an order back (idea 5 / 8-5 vs idea 1 / 8-1).
def test_take_back_level_idea5_and_idea1() -> None:
    warm_start_ms = DESIGN_FIRST_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    part = _example_part()
    fundings = [_example_funding(c, warm_start_ms, part.end_ms) for c in range(N_COINS)]
    st5 = Setting(idea=5, number=1, k=IDEAS[5].thresholds[0], choice=(0.25, 0.0), name="q=0.25 e=0")
    st8_5 = Setting(idea=8, number=1, k=IDEAS[5].thresholds[0], choice=(5, 100, 30), name="source=5 target=100 stop=30")

    day_iters = [
        days_from_chunks(
            _example_coin_chunks(c, warm_start_ms, total_days),
            symbol=sym,
            warm_start_ms=warm_start_ms,
            end_ms=part.end_ms,
        )
        for c, sym in enumerate(COINS)
    ]
    collected = collect_from_iterators(day_iters, fundings, [st5, st8_5], part)
    tapes = [
        _full_tape_from_chunks(list(_example_coin_chunks(c, warm_start_ms, total_days)), part.end_ms)
        for c in range(N_COINS)
    ]

    s5 = collected.signals[(5, 1)]
    s8_5 = collected.signals[(8, 1)]

    # Idea 1 and idea 8 source 1 on the U2 stream (example has no idea 1 signal).
    u2_chunks, u2_fundings, u2_part, u2_warm_ms = _u2_stream()
    st1 = Setting(idea=1, number=1, k=IDEAS[1].thresholds[0], choice=(1.0 / 3.0, 0.10), name="a=0.333333 c=0.1")
    st8_1 = Setting(idea=8, number=9, k=IDEAS[1].thresholds[0], choice=(1, 100, 30), name="source=1 target=100 stop=30")
    u2_iters = [
        days_from_chunks(u2_chunks[c], symbol=sym, warm_start_ms=u2_warm_ms, end_ms=u2_part.end_ms)
        for c, sym in enumerate(COINS)
    ]
    u2_collected = collect_from_iterators(u2_iters, u2_fundings, [st1, st8_1], u2_part)
    u2_s1 = u2_collected.signals[(1, 1)]
    u2_s8_1 = u2_collected.signals[(8, 9)]

    held_parts: list[str] = []
    for lbl, arr in (("5", s5), ("8-5", s8_5), ("1", u2_s1), ("8-1", u2_s8_1)):
        b_n = int(np.count_nonzero(arr.side == SIDE_BUY_SIGN))
        s_n = int(np.count_nonzero(arr.side == SIDE_SELL_SIGN))
        held_parts.append(f"{lbl}={len(arr.s)} b{b_n} s{s_n}")
    print(f"HELD test_take_back_level_idea5_and_idea1 {' '.join(held_parts)}")

    assert int(np.count_nonzero(s5.side == SIDE_BUY_SIGN)) >= 5
    assert int(np.count_nonzero(s5.side == SIDE_SELL_SIGN)) >= 5
    for sig_arr in (s5, s8_5):
        assert len(sig_arr.s) >= 1
        for i in range(len(sig_arr.s)):
            sec = int(sig_arr.s[i])
            c_idx = int(sig_arr.coin[i])
            side = int(sig_arr.side[i])
            tape = tapes[c_idx]
            lo_ms = (sec - 3600) * 1000
            hi_ms = sec * 1000
            mask = (tape.rt >= lo_ms) & (tape.rt < hi_ms)
            pxs = tape.price[mask]
            expected = float(np.max(pxs) if side == SIDE_BUY_SIGN else np.min(pxs))
            assert float(sig_arr.take_back[i]) == expected

    for arr in (u2_s1, u2_s8_1):
        assert len(arr.s) >= 1
        assert np.all(np.isnan(arr.take_back))


# 4b. Take-back level boundaries [s - 3600, s) by hand on _take_back_for_signal and real features.
def test_take_back_level_at_its_two_ends() -> None:
    warm_start_ms = DESIGN_FIRST_MS
    first_ms = warm_start_ms + 2 * DAY_MS
    end_ms = first_ms + DAY_MS
    active_s = first_ms // 1000
    s = active_s + DAY_S // 2

    trade_rows: list[tuple[int, float, bool]] = []
    for d_idx in range(2):
        d_ms = warm_start_ms + d_idx * DAY_MS
        for h_idx, h_off in enumerate((0, 6, 12, 22)):
            trade_rows.append((d_ms + h_off * HOUR_S * 1000 + 1_000, 100.0, h_idx % 2 == 0))
    for m_idx in range(DAY_S // 60):
        trade_rows.append(((active_s + m_idx * 60) * 1000 + 500, 100.0, m_idx % 2 == 0))
    trade_rows.extend(
        [
            ((s - 3601) * 1000, 120.0, False),
            ((s - 3601) * 1000 + 100, 80.0, True),
            ((s - 3600) * 1000, 110.0, False),
            ((s - 3600) * 1000 + 100, 90.0, True),
            (s * 1000, 130.0, False),
            (s * 1000 + 100, 70.0, True),
        ]
    )
    trade_rows.sort(key=lambda row: row[0])
    n_trades = len(trade_rows)
    chunk: ChunkArrays = (
        np.arange(1, n_trades + 1, dtype=np.int64),
        np.array([row[0] for row in trade_rows], dtype=np.int64),
        np.array([row[1] for row in trade_rows], dtype=np.float64),
        np.ones(n_trades, dtype=np.float64),
        np.array([row[2] for row in trade_rows], dtype=np.bool_),
    )

    active_day = list(days_from_chunks([chunk], symbol="BTCUSDT", warm_start_ms=warm_start_ms, end_ms=end_ms))[-1]
    assert active_day.start_s == active_s
    feats = features(active_day)

    sig_buy = Signal(
        coin="BTCUSDT",
        side=SIDE_BUY,
        s=s,
        kind=KIND_TOUCH,
        price=100.0,
        rest_s=60,
        target=101.0,
        stop=99.0,
        strength=5.0,
        x_bp=100.0,
    )
    sig_sell = Signal(
        coin="BTCUSDT",
        side=SIDE_SELL,
        s=s,
        kind=KIND_TOUCH,
        price=100.0,
        rest_s=60,
        target=99.0,
        stop=101.0,
        strength=5.0,
        x_bp=100.0,
    )
    st5 = Setting(idea=5, number=1, k=IDEAS[5].thresholds[0], choice=(0.25, 0.0), name="q=0.25 e=0")
    st8_5 = Setting(idea=8, number=1, k=IDEAS[5].thresholds[0], choice=(5, 100, 30), name="source=5 target=100 stop=30")
    st8_1 = Setting(idea=8, number=9, k=IDEAS[1].thresholds[0], choice=(1, 100, 30), name="source=1 target=100 stop=30")

    assert searchlook_mod._take_back_for_signal(st5, sig_buy, feats) == 110.0
    assert searchlook_mod._take_back_for_signal(st5, sig_sell, feats) == 90.0
    assert searchlook_mod._take_back_for_signal(st8_5, sig_buy, feats) == 110.0
    assert searchlook_mod._take_back_for_signal(st8_5, sig_sell, feats) == 90.0
    assert math.isnan(searchlook_mod._take_back_for_signal(st8_1, sig_buy, feats))
    assert math.isnan(searchlook_mod._take_back_for_signal(st8_1, sig_sell, feats))


# 5. Nothing beyond LOOK is opened and ledgers match the slow second way.
def test_nothing_beyond_look_opened(
    look_tree: tuple[Path, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir, funding_dir, flist = look_tree

    picks_path = tmp_path / "picks.txt"
    picks_sha = _write_picks_file(picks_path, _valid_pick_lines())
    out_dir = tmp_path / "out"
    log_path = tmp_path / "tries.jsonl"

    opened: list[str] = []
    real_path_open = Path.open
    real_builtin_open = builtins.open
    real_os_open = os.open

    def _rec(target: Any) -> None:
        if isinstance(target, (str, bytes, os.PathLike)):
            opened.append(os.fsdecode(target))

    def _wrapped_path_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        _rec(self)
        return real_path_open(self, *args, **kwargs)

    def _wrapped_builtin_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        _rec(file)
        return real_builtin_open(file, *args, **kwargs)

    def _wrapped_os_open(path: Any, *args: Any, **kwargs: Any) -> Any:
        _rec(path)
        return real_os_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _wrapped_path_open)
    monkeypatch.setattr(builtins, "open", _wrapped_builtin_open)
    monkeypatch.setattr(os, "open", _wrapped_os_open)

    s_out = io.StringIO()
    s_err = io.StringIO()
    rc = main(
        [
            "look",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--picks",
            str(picks_path),
            "--picks-hash",
            picks_sha,
            "--log",
            str(log_path),
            "--out",
            str(out_dir),
            "--code-commit",
            "0123456789abcdef",
        ],
        stdout=s_out,
        stderr=s_err,
    )
    assert rc == EXIT_OK
    assert s_err.getvalue() == ""
    out_lines = s_out.getvalue().splitlines()
    assert len(out_lines) == 2
    assert out_lines[0].startswith("STEP B LEDGERS ")
    assert out_lines[1] == "STEP_B_DONE 0"
    counts_sha = out_lines[0].removeprefix("STEP B LEDGERS ")

    later_re = re.compile(r"2024-(?:0[4-9]|1[0-2])|2025-")
    assert not [p for p in opened if later_re.search(p)]

    counts_obj, written_tables = read_ledgers(out_dir, counts_sha)
    counts_by_key = {
        (int(e["idea"]), int(e["number"])): (
            int(e["signals"]),
            int(e["no_order"]),
            int(e["skipped"]),
            int(e["refused"]),
            int(e["taken_back"]),
            int(e["gap"]),
            int(e["ran_out"]),
            int(e["filled"]),
        )
        for e in counts_obj["settings"]
    }
    funding_hashes = load_funding_hashes(flist)
    fundings = [read_funding(funding_dir, sym, LAST_LOOK_MONTH, funding_hashes) for sym in COINS]
    settings_list = list(settings(read_picks(picks_path, picks_sha)))
    full_tapes = [
        _full_tape_from_chunks(iter_rows(part_files(data_dir / sym, sym, LOOK), symbol=sym), LOOK.end_ms)
        for sym in COINS
    ]
    day_iters = [days(data_dir / sym, sym, LOOK) for sym in COINS]
    stats, total_trades = _slow_reference_check(
        full_tapes,
        day_iters,
        fundings,
        settings_list,
        LOOK,
        counts_by_key,
        written_tables,
    )
    parts_txt = _fmt_stats(stats, ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1"))
    print(f"HELD test_nothing_beyond_look_opened {parts_txt}")
    assert total_trades >= 100
    for idea_lbl in ("3", "5", "7"):
        assert stats.get(idea_lbl, (0, 0, 0, 0, 0))[2] >= 1, f"idea {idea_lbl} had no filled trade"
    assert stats.get("8-5", (0, 0, 0, 0, 0))[2] + stats.get("8-1", (0, 0, 0, 0, 0))[2] >= 1, (
        "idea 8 had no filled trade"
    )
    assert sum(int(e["gap"]) for e in counts_obj["settings"]) >= 1
    halt_cutoff_ms = _utc_ms(2023, 2, 5)
    assert any(int(e) > halt_cutoff_ms for tbl in written_tables.values() for e in tbl.column("end_ms").to_pylist())
    assert not [p for p in opened if later_re.search(p)]


# 5a. Parts beyond LOOK are refused without needing the file tree.
def test_part_after_look_refused(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    late_part = Part(name="LATER", first_ms=LOOK.first_ms, end_ms=LOOK.end_ms + DAY_MS, warm_ms=WARM_MS)
    with pytest.raises(PartClosedError):
        collect(empty_dir, [_EMPTY_FUNDING] * N_COINS, [], late_part)
    with pytest.raises(PartClosedError):
        month_mus(np.ones((N_COINS, 10201), dtype=np.float64), late_part)
    with pytest.raises(PartClosedError):
        run_accounts([], {}, late_part, run_order=lambda _c, _o: pytest.fail("should not run"))
    with pytest.raises(PartClosedError):
        Window.from_files(empty_dir / "BTCUSDT", "BTCUSDT", late_part)


# 5b. time --month 2023-02 through main writes one timing line and leaves no folder or log.
def test_time_through_main(look_tree: tuple[Path, Path, Path], tmp_path: Path) -> None:
    data_dir, funding_dir, flist = look_tree
    before_tmp = set(os.listdir(tmp_path))
    before_root = set(os.listdir(flist.parent))
    s_out = io.StringIO()
    s_err = io.StringIO()
    rc = main(
        [
            "time",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--month",
            "2023-02",
        ],
        stdout=s_out,
        stderr=s_err,
    )
    assert rc == EXIT_OK
    assert s_err.getvalue() == ""
    lines = s_out.getvalue().splitlines()
    assert len(lines) == 1
    assert re.fullmatch(
        r"seconds signals [0-9]+\.[0-9]{3} replay [0-9]+\.[0-9]{3} maxrss [0-9]+ (?:bytes|kib)",
        lines[0],
    )
    assert set(os.listdir(tmp_path)) == before_tmp
    assert set(os.listdir(flist.parent)) == before_root


# 6. No looking ahead.
def test_no_looking_ahead() -> None:
    warm_start_ms = DESIGN_FIRST_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    part = _example_part()
    settings_list = list(settings(_first_two_picks()))
    fundings = [_example_funding(c, warm_start_ms, part.end_ms) for c in range(N_COINS)]

    plain_cols = [
        "coin",
        "side",
        "s",
        "kind",
        "rest_s",
        "E",
        "target",
        "stop",
        "F",
        "end_kind",
        "X",
        "resting",
        "end_ms",
        "ahead",
        "funding",
        "result",
    ]

    def _run_stream(cut_ms: int, perturb: bool) -> tuple[dict[tuple[int, int], Any], dict[tuple[int, int], pa.Table]]:
        def _chunks(coin_idx: int) -> list[ChunkArrays]:
            out: list[ChunkArrays] = []
            for ids, t_ms, price, qty, bm in _example_coin_chunks(coin_idx, warm_start_ms, total_days):
                if perturb:
                    mask = t_ms >= cut_ms
                    if np.any(mask):
                        price = price.copy()
                        qty = qty.copy()
                        price[mask] = np.round(price[mask] * 1.15, 2)
                        qty[mask] = qty[mask] * 3.0
                out.append((ids, t_ms, price, qty, bm))
            return out

        coin_chunks = [_chunks(c) for c in range(N_COINS)]
        day_iters = [
            days_from_chunks(coin_chunks[c], symbol=sym, warm_start_ms=warm_start_ms, end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        collected = collect_from_iterators(day_iters, fundings, settings_list, part)
        # Use zero mu to isolate plain trade outcomes from end-of-month mu.
        zero_mus = np.zeros((N_COINS, 1), dtype=np.float64)
        windows = [
            Window(coin_chunks[c], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        counts, tables, _stopped = run_accounts(
            settings_list, collected.signals, part, windows=windows, fundings=fundings, mus=zero_mus
        )
        return counts, tables

    labels_order = ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1")
    for cut_ms in (
        part.first_ms + 2 * DAY_MS,
        part.first_ms + DAY_MS + 40_000 * 1000 + 500,
    ):
        c_base, t_base = _run_stream(cut_ms, perturb=False)
        c_mod, t_mod = _run_stream(cut_ms, perturb=True)
        before_by_label: dict[str, list[int]] = {}
        before_count = 0
        after_differs = False
        mismatches: list[tuple[int, int]] = []
        for st in settings_list:
            key = (st.idea, st.number)
            lbl = f"8-{st.choice[0]}" if st.idea == 8 else str(st.idea)
            a = t_base[key]
            b = t_mod[key]
            a_end = a.column("end_ms").to_pylist()
            b_end = b.column("end_ms").to_pylist()
            a_sides = a.column("side").to_pylist()
            a_idx = [i for i, e in enumerate(a_end) if e < cut_ms]
            b_idx = [i for i, e in enumerate(b_end) if e < cut_ms]
            a_before = pa.array(a_idx, type=pa.int64())
            b_before = pa.array(b_idx, type=pa.int64())
            if not a.select(plain_cols).take(a_before).equals(b.select(plain_cols).take(b_before)):
                mismatches.append(key)
            before_count += len(a_idx)
            rec = before_by_label.setdefault(lbl, [0, 0, 0])
            rec[0] += len(a_idx)
            for i in a_idx:
                if a_sides[i] == SIDE_BUY_SIGN:
                    rec[1] += 1
                else:
                    rec[2] += 1
            a_after = pa.array([i for i, e in enumerate(a_end) if e >= cut_ms], type=pa.int64())
            b_after = pa.array([i for i, e in enumerate(b_end) if e >= cut_ms], type=pa.int64())
            if not a.select(plain_cols).take(a_after).equals(b.select(plain_cols).take(b_after)):
                after_differs = True
        ord_base = sum(c.refused + c.taken_back + c.gap + c.ran_out + c.filled for c in c_base.values())
        ord_mod = sum(c.refused + c.taken_back + c.gap + c.ran_out + c.filled for c in c_mod.values())
        by_lbl_txt = " ".join(
            f"{lbl}={before_by_label.get(lbl, [0, 0, 0])[0]}"
            f"(b{before_by_label.get(lbl, [0, 0, 0])[1]} s{before_by_label.get(lbl, [0, 0, 0])[2]})"
            for lbl in labels_order
        )
        print(f"HELD test_no_looking_ahead cut={cut_ms} before={before_count} orders={ord_base}+{ord_mod} {by_lbl_txt}")
        assert not mismatches, f"rows before cut {cut_ms} differed for {mismatches}"
        assert before_count >= 10
        ideas_before = {lbl.split("-")[0] for lbl, rec in before_by_label.items() if rec[0] >= 1}
        assert len(ideas_before) >= 3
        assert after_differs


# 6b. Trades after the end of the part do not change ledgers.
def test_after_end_of_part_ignored() -> None:
    warm_start_ms = DESIGN_FIRST_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    full_part = _example_part()
    short_part = Part(
        name="SHORT",
        first_ms=full_part.first_ms,
        end_ms=full_part.end_ms - DAY_MS,
        warm_ms=full_part.warm_ms,
    )
    settings_list = list(settings(_first_two_picks()))
    fundings = [_example_funding(c, warm_start_ms, full_part.end_ms) for c in range(N_COINS)]
    full_chunks = [list(_example_coin_chunks(c, warm_start_ms, total_days)) for c in range(N_COINS)]
    truncated_chunks: list[list[ChunkArrays]] = []
    for c in range(N_COINS):
        c_out: list[ChunkArrays] = []
        for ids, t_ms, price, qty, bm in full_chunks[c]:
            mask = t_ms < short_part.end_ms
            if np.any(mask):
                c_out.append((ids[mask], t_ms[mask], price[mask], qty[mask], bm[mask]))
        truncated_chunks.append(c_out)

    def _run(chunks: list[list[ChunkArrays]]) -> tuple[dict[tuple[int, int], Any], dict[tuple[int, int], pa.Table]]:
        day_iters = [
            days_from_chunks(chunks[c], symbol=sym, warm_start_ms=warm_start_ms, end_ms=short_part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        col = collect_from_iterators(day_iters, fundings, settings_list, short_part)
        mus = month_mus(col.hourly, short_part)
        wins = [
            Window(chunks[c], symbol=sym, first_ms=short_part.first_ms, part_end_ms=short_part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        cnts, tbls, stopped = run_accounts(
            settings_list, col.signals, short_part, windows=wins, fundings=fundings, mus=mus
        )
        assert not stopped
        return cnts, tbls

    cnt_trunc, tbl_trunc = _run(truncated_chunks)
    cnt_full, tbl_full = _run(full_chunks)
    filled_n = sum(c.filled for c in cnt_trunc.values())
    print(f"HELD test_after_end_of_part_ignored trades={filled_n}")
    assert cnt_trunc == cnt_full
    assert filled_n >= 50
    for st in settings_list:
        key = (st.idea, st.number)
        assert tbl_trunc[key].equals(tbl_full[key])


# 6c. Real clock checks for collect_from_iterators and run_accounts (including N4).
def test_clock_real_stop_at() -> None:
    warm_start_ms = DESIGN_FIRST_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    part = _example_part()
    settings_list = list(settings(_first_two_picks()))
    fundings = [_example_funding(c, warm_start_ms, part.end_ms) for c in range(N_COINS)]
    all_chunks = [list(_example_coin_chunks(c, warm_start_ms, total_days)) for c in range(N_COINS)]
    stop_at = datetime(2023, 2, 1, 12, 0, 0, tzinfo=UTC)
    before = datetime(2023, 2, 1, 11, 0, 0, tzinfo=UTC)
    after = datetime(2023, 2, 1, 13, 0, 0, tzinfo=UTC)

    def _make_clock(pass_after: int) -> tuple[Any, list[int]]:
        calls = [0]

        def _now() -> datetime:
            calls[0] += 1
            return after if calls[0] > pass_after else before

        return _now, calls

    # collect_from_iterators stops after day 1.
    col_iters = [
        days_from_chunks(all_chunks[c], symbol=sym, warm_start_ms=warm_start_ms, end_ms=part.end_ms)
        for c, sym in enumerate(COINS)
    ]
    clk1, calls1 = _make_clock(0)
    col_stopped = collect_from_iterators(col_iters, fundings, settings_list, part, stop_at=stop_at, clock=clk1)
    assert col_stopped.stopped is True
    assert col_stopped.signals == {}
    assert calls1[0] == 1

    # collect_from_iterators early through the 31 look-back days and late from call 32 on (first active day).
    col_active_iters = [
        days_from_chunks(all_chunks[c], symbol=sym, warm_start_ms=warm_start_ms, end_ms=part.end_ms)
        for c, sym in enumerate(COINS)
    ]
    clk_active, calls_active = _make_clock(EXAMPLE_WARM_DAYS)
    col_active_stopped = collect_from_iterators(
        col_active_iters, fundings, settings_list, part, stop_at=stop_at, clock=clk_active
    )
    assert col_active_stopped.stopped is True
    assert col_active_stopped.signals == {}
    assert calls_active[0] == EXAMPLE_WARM_DAYS + 1

    # Full collection for run_accounts tests.
    full_iters = [
        days_from_chunks(all_chunks[c], symbol=sym, warm_start_ms=warm_start_ms, end_ms=part.end_ms)
        for c, sym in enumerate(COINS)
    ]
    collected = collect_from_iterators(full_iters, fundings, settings_list, part)
    mus = month_mus(collected.hourly, part)

    def _make_windows() -> list[Window]:
        return [
            Window(all_chunks[c], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]

    base_counts, base_tables, base_stopped = run_accounts(
        settings_list, collected.signals, part, windows=_make_windows(), fundings=fundings, mus=mus
    )
    assert not base_stopped

    # run_accounts stops after day 1.
    clk2, calls2 = _make_clock(0)
    cnt2, tbl2, stopped2 = run_accounts(
        settings_list,
        collected.signals,
        part,
        windows=_make_windows(),
        fundings=fundings,
        mus=mus,
        stop_at=stop_at,
        clock=clk2,
    )
    assert stopped2 is True
    assert cnt2 == {}
    assert tbl2 == {}
    assert calls2[0] == 1

    # run_accounts with clock passing stop_at only after the last day: not stopped, all tables.
    clk3, calls3 = _make_clock(EXAMPLE_ACTIVE_DAYS - 1)
    cnt3, tbl3, stopped3 = run_accounts(
        settings_list,
        collected.signals,
        part,
        windows=_make_windows(),
        fundings=fundings,
        mus=mus,
        stop_at=stop_at,
        clock=clk3,
    )
    assert stopped3 is False
    assert cnt3 == base_counts
    assert set(tbl3.keys()) == set(base_tables.keys())
    for key in base_tables:
        assert tbl3[key].equals(base_tables[key])
    assert calls3[0] == EXAMPLE_ACTIVE_DAYS - 1


# 7. Window grows across a 6-day halt and stops with exit 1 when no prior trade exists.
def test_window_six_day_halt_and_no_prior_trade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first_ms = DESIGN_FIRST_MS + 31 * DAY_MS
    part_end_ms = first_ms + 10 * DAY_MS
    ids = np.array([1, 2, 3, 4, 5], dtype=np.int64)
    t_ms = np.array(
        [
            first_ms - 9_900,
            first_ms - 9_500,
            first_ms + 1_500,
            first_ms + 7 * DAY_MS,
            first_ms + 7 * DAY_MS + 500,
        ],
        dtype=np.int64,
    )
    price = np.array([100.0, 99.9, 99.8, 99.5, 99.4], dtype=np.float64)
    qty = np.ones(5, dtype=np.float64)
    bm = np.array([False, True, True, True, True], dtype=np.bool_)
    chunk: ChunkArrays = (ids, t_ms, price, qty, bm)

    win = Window([chunk], symbol="BTCUSDT", first_ms=first_ms, part_end_ms=part_end_ms)
    win.advance_to(first_ms)
    assert win.loaded_end_ms == first_ms + 5 * DAY_MS

    order = Order(is_buy=True, s=first_ms // 1000, price=99.85, rest_s=60, target=105.0, stop=90.0)
    outcome = _replay_one_order(
        win,
        _EMPTY_FUNDING,
        np.zeros((N_COINS, 1), dtype=np.float64),
        (),
        np.empty(0, dtype=np.int64),
        COIN_INDEX["BTCUSDT"],
        order,
    )
    assert win.loaded_end_ms > first_ms + 5 * DAY_MS
    assert outcome.rest.end_ms == first_ms + 1_500
    assert outcome.plain_exit is not None and outcome.plain_exit.kind == "ran_out_60"
    assert outcome.plain_exit.ahead is False

    full_tape = _full_tape_from_chunks([chunk], part_end_ms)
    exp_rest = rest(full_tape, order)
    exp_plain = hold(full_tape, order, exp_rest, _EMPTY_FUNDING)
    exp_nr = hold(full_tape, order, exp_rest, _EMPTY_FUNDING, mu=0.0)
    assert outcome.rest == exp_rest
    assert outcome.plain_exit == exp_plain
    assert outcome.no_rise_exit == exp_nr

    # No trade before A -> ReplayShortError naming coin and second, exit 1 in main.
    empty_win = Window([], symbol="BTCUSDT", first_ms=first_ms, part_end_ms=part_end_ms)
    empty_win.advance_to(first_ms)
    with pytest.raises(ReplayShortError) as exc_info:
        _replay_one_order(
            empty_win,
            _EMPTY_FUNDING,
            np.zeros((N_COINS, 1), dtype=np.float64),
            (),
            np.empty(0, dtype=np.int64),
            COIN_INDEX["BTCUSDT"],
            order,
        )
    msg = str(exc_info.value)
    assert "BTCUSDT" in msg
    assert str(order.s) in msg

    picks_path = tmp_path / "picks.txt"
    picks_sha = _write_picks_file(picks_path, _valid_pick_lines())
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    data_dir.mkdir()
    funding_dir.mkdir()
    flist = tmp_path / "hashes.txt"
    flist.write_text("", encoding="ascii")

    monkeypatch.setattr(searchlook_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchlook_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)

    def _boom_collect(*_a: Any, **_kw: Any) -> Any:
        raise ReplayShortError("coin BTCUSDT s 123456: No trade before 123457000")

    monkeypatch.setattr(searchlook_mod, "collect", _boom_collect)
    stderr = io.StringIO()
    stdout = io.StringIO()
    rc = main(
        [
            "look",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--picks",
            str(picks_path),
            "--picks-hash",
            picks_sha,
            "--log",
            str(tmp_path / "tries.jsonl"),
            "--out",
            str(tmp_path / "out"),
            "--code-commit",
            "0123456789abcdef",
        ],
        stdout=stdout,
        stderr=stderr,
    )
    assert rc == EXIT_ERROR
    assert stdout.getvalue() == ""
    assert "BTCUSDT" in stderr.getvalue()


# 8. Average move P(h) boundaries and fill month selection.
def test_month_mus_and_fill_month() -> None:
    feb_start_ms = _utc_ms(2023, 2, 1)
    mar_start_ms = _utc_ms(2023, 3, 1)
    apr_start_ms = _utc_ms(2023, 4, 1)
    part = Part(name="TWO_MONTHS", first_ms=feb_start_ms, end_ms=apr_start_ms, warm_ms=DAY_MS)

    n_hours = (apr_start_ms - feb_start_ms) // (HOUR_S * 1000)
    feb_hours = (mar_start_ms - feb_start_ms) // (HOUR_S * 1000)
    hourly = np.empty((N_COINS, n_hours + 1), dtype=np.float64)
    for c in range(N_COINS):
        h_idx = np.arange(n_hours + 1, dtype=np.float64)
        feb_factor = 1.0005 + 0.0002 * c
        mar_factor = 0.9995 - 0.0002 * c
        base_px = 100.0 + 10.0 * c
        hourly[c] = np.where(
            h_idx <= feb_hours,
            base_px * (feb_factor**h_idx),
            base_px * (feb_factor**feb_hours) * (mar_factor ** (h_idx - feb_hours)),
        )

    mus = month_mus(hourly, part)
    assert mus.shape == (N_COINS, 2)
    assert len(set(mus[:, 0].tolist())) == N_COINS
    assert len(set(mus[:, 1].tolist())) == N_COINS
    for c in range(N_COINS):
        assert mus[c, 0] == month_mu(hourly[c, : feb_hours + 1])
        assert mus[c, 1] == month_mu(hourly[c, feb_hours:])
        assert mus[c, 0] > 0.0
        assert mus[c, 1] < 0.0

    # Fill two coins at 2023-02-28 23:59:00, exit at 2023-03-01 00:05:00 -> each uses its own Feb mu.
    fill_ms = mar_start_ms - 60_000
    exit_ms = mar_start_ms + 300_000
    t_ms = np.array([fill_ms - 2_000, fill_ms, exit_ms, exit_ms + 500], dtype=np.int64)
    price = np.array([101.0, 99.0, 110.0, 110.0], dtype=np.float64)
    bc = np.array([False, False, True, True], dtype=np.bool_)
    order = Order(is_buy=True, s=(fill_ms - 1_000) // 1000, price=100.0, rest_s=60, target=105.0, stop=90.0)
    whole_months = searchlook_mod._part_months(part)
    m_starts = np.array([m[1] for m in whole_months], dtype=np.int64)
    seen_mus: list[float] = []
    for sym in ("BTCUSDT", "ETHUSDT"):
        c_idx = COIN_INDEX[sym]
        win = Window(
            [(np.arange(1, 5, dtype=np.int64), t_ms, price, np.ones(4), ~bc)],
            symbol=sym,
            first_ms=feb_start_ms,
            part_end_ms=apr_start_ms,
        )
        win.advance_to(mar_start_ms - DAY_MS)
        outcome = _replay_one_order(win, _EMPTY_FUNDING, mus, whole_months, m_starts, c_idx, order)
        assert outcome.rest.end_ms == fill_ms
        assert outcome.plain_exit is not None and outcome.plain_exit.end_ms == exit_ms
        assert outcome.mu == mus[c_idx, 0]
        assert outcome.mu != mus[c_idx, 1]
        seen_mus.append(outcome.mu)
    assert seen_mus[0] != seen_mus[1]

    # Verify P(h) at first hour, last hour before midnight, and midnight boundary using collect_from_iterators.
    chk_first = feb_start_ms
    chk_end = feb_start_ms + 2 * DAY_MS
    chk_part = Part(name="PH_CHECK", first_ms=chk_first, end_ms=chk_end, warm_ms=DAY_MS)
    c_t = np.array([chk_first - 5_000, chk_first + DAY_MS - 1_000, chk_end - 2_000], dtype=np.int64)
    c_p = np.array([10.0, 20.0, 30.0], dtype=np.float64)
    c_chunk: ChunkArrays = (np.arange(1, 4, dtype=np.int64), c_t, c_p, np.ones(3), np.zeros(3, dtype=np.bool_))
    day_iters = [
        days_from_chunks([c_chunk], symbol=sym, warm_start_ms=chk_first - DAY_MS, end_ms=chk_end) for sym in COINS
    ]
    col = collect_from_iterators(day_iters, [_EMPTY_FUNDING] * N_COINS, [], chk_part)
    assert col.hourly[0, 0] == 10.0
    assert col.hourly[0, 23] == 10.0
    assert col.hourly[0, 24] == 20.0
    assert col.hourly[0, 48] == 30.0


# 8b. Day and month of a ledger row come from the end time of the plain trade.
def test_day_and_month_of_the_end() -> None:
    f_ms = _utc_ms(2023, 2, 28, 23) + 59 * 60_000 + 50_000
    s_val = (f_ms - 1_000) // 1000
    end1_ms = _utc_ms(2023, 3, 1, 0) + 5 * 60_000
    nr_end1_ms = _utc_ms(2023, 3, 2, 12)
    end2_ms = _utc_ms(2023, 3, 1, 0)
    nr_end2_ms = _utc_ms(2023, 3, 1, 0) + 1_000
    tbl = pa.table(
        {
            "coin": ["BTCUSDT", "ETHUSDT"],
            "side": [SIDE_BUY_SIGN, SIDE_SELL_SIGN],
            "s": [s_val, s_val],
            "kind": ["touch", "touch"],
            "rest_s": [60, 60],
            "E": [100.0, 200.0],
            "target": [101.0, 198.0],
            "stop": [99.0, 202.0],
            "F": [f_ms, f_ms],
            "mu": [1e-9, 1e-9],
            "end_kind": ["target", "target"],
            "X": [101.0, 198.0],
            "resting": [True, True],
            "end_ms": [end1_ms, end2_ms],
            "ahead": [None, None],
            "funding": [0.0, 0.0],
            "result": [7.0, 2.5],
            "no_rise_end_kind": ["stop", "stop"],
            "no_rise_X": [99.0, 202.0],
            "no_rise_resting": [False, False],
            "no_rise_end_ms": [nr_end1_ms, nr_end2_ms],
            "no_rise_ahead": [True, None],
            "no_rise_funding": [0.0, 0.0],
            "no_rise_result": [-3.0, -1.5],
        },
        schema=searchlook_mod._LEDGER_SCHEMA,
    )
    led = to_ledger(tbl, LOOK)
    assert led.day.tolist() == [28, 28]
    assert led.month.tolist() == [1, 1]
    assert led.plain.tolist() == [7.0, 2.5]
    assert led.no_rise.tolist() == [-3.0, -1.5]
    assert led.fill_ms.tolist() == [f_ms, f_ms]
    assert led.end_ms.tolist() == [end1_ms, end2_ms]


# 9. Picks parsing, all forms, refusals, and reading searchcount example-picks output.
def test_read_picks_valid_refusals_and_example_picks(tmp_path: Path) -> None:
    ex_out = io.StringIO()
    run_example_picks(log_path=tmp_path / "ex.jsonl", stdout=ex_out)
    ex_path = tmp_path / "example_picks.txt"
    ex_bytes = ex_out.getvalue().encode("ascii")
    ex_path.write_bytes(ex_bytes)
    ex_sha = hashlib.sha256(ex_bytes).hexdigest()
    parsed = read_picks(ex_path, ex_sha, example=True)
    assert set(parsed.keys()) == {"1", "2", "3", "4", "5", "6", "7", "8-5", "8-1", "8-4"}
    assert parsed["1"].dropped is True
    assert parsed["6"].dropped is True
    assert parsed["8-1"].dropped is True
    assert parsed["8-4"].dropped is False and parsed["8-4"].k == 0.2
    assert parsed["5"].k == 2.0 and parsed["5"].next_k == 1.5
    assert parsed["8-5"].dropped is False and parsed["8-5"].k == 2.0

    # Valid with 8-1 dropped and 8-4 present.
    p_sub = tmp_path / "sub.txt"
    sha_sub = _write_picks_file(
        p_sub,
        _valid_pick_lines(
            overrides={"8-1": "A-PICK 8-1 DROPPED", "8-5": "A-PICK 8-5 DROPPED"},
            include_8_4="A-PICK 8-4 k 0.2",
        ),
    )
    res_sub = read_picks(p_sub, sha_sub)
    assert res_sub["8-5"].dropped is True
    assert res_sub["8-1"].dropped is True
    assert res_sub["8-4"].k == 0.2

    # Wrong hash.
    with pytest.raises(RefusalError):
        read_picks(p_sub, "0" * 64)

    bad_cases: list[list[str]] = [
        # Missing idea 1.
        [ln for ln in _valid_pick_lines() if not ln.startswith("A-PICK 1 ")],
        # Duplicate idea 1.
        _valid_pick_lines()[:2] + ["A-PICK 1 k 5 next 4"] + _valid_pick_lines()[2:],
        # Bad k.
        _valid_pick_lines(overrides={"1": "A-PICK 1 k 9 next 8"}),
        # Bad next (middle k).
        _valid_pick_lines(overrides={"1": "A-PICK 1 k 5 next 6"}),
        # Bad next (most frequent k).
        _valid_pick_lines(overrides={"1": "A-PICK 1 k 3 next 5"}),
        # 8-5 mismatched k.
        _valid_pick_lines(overrides={"8-5": "A-PICK 8-5 k 1.5"}),
        # 8-1 mismatched k.
        _valid_pick_lines(overrides={"8-1": "A-PICK 8-1 k 6"}),
        # 8-4 mismatched k.
        _valid_pick_lines(overrides={"8-1": "A-PICK 8-1 DROPPED"}, include_8_4="A-PICK 8-4 k 0.3"),
        # 8-4 while 8-1 not dropped.
        _valid_pick_lines(include_8_4="A-PICK 8-4 k 0.2"),
        # 8-4 missing while 8-1 dropped.
        _valid_pick_lines(overrides={"8-1": "A-PICK 8-1 DROPPED"}),
        # Source picked while source idea dropped.
        _valid_pick_lines(overrides={"5": "A-PICK 5 DROPPED", "8-5": "A-PICK 8-5 k 2"}),
        # Bad header.
        ["BAD HEADER"] + _valid_pick_lines()[1:],
        # Bad footer.
        _valid_pick_lines()[:-1] + ["STEP_A_DONE 1"],
        # Example commit when example=False.
        _valid_pick_lines(commit="example"),
        # Malformed A-PICK line.
        _valid_pick_lines(overrides={"1": "A-PICK 1 k 5"}),
    ]
    for idx, lines in enumerate(bad_cases):
        bp = tmp_path / f"bad_{idx}.txt"
        bsha = _write_picks_file(bp, lines)
        with pytest.raises(RefusalError):
            read_picks(bp, bsha)

    # Missing EXAMPLE prefix.
    bp_ex = tmp_path / "bad_ex.txt"
    bsha_ex = _write_picks_file(bp_ex, _valid_pick_lines(commit="example", prefix=""))
    with pytest.raises(RefusalError):
        read_picks(bp_ex, bsha_ex, example=True)

    # Symlink refused.
    sym = tmp_path / "sym.txt"
    sym.symlink_to(p_sub)
    with pytest.raises(RefusalError):
        read_picks(sym, sha_sub)

    # Non-ASCII refused.
    na = tmp_path / "nonascii.txt"
    na_bytes = b"\xff\n"
    na.write_bytes(na_bytes)
    with pytest.raises(RefusalError):
        read_picks(na, hashlib.sha256(na_bytes).hexdigest())


# 10. Settings ordering, numbers, choices, and idea 8 variants.
def test_settings_order_and_idea8() -> None:
    picks: dict[str, Picked] = {
        "1": Picked(idea="1", k=5.0, next_k=4.0, dropped=False),
        "2": Picked(idea="2", k=None, next_k=None, dropped=True),
        "3": Picked(idea="3", k=None, next_k=None, dropped=True),
        "4": Picked(idea="4", k=0.2, next_k=0.15, dropped=False),
        "5": Picked(idea="5", k=2.0, next_k=1.5, dropped=False),
        "6": Picked(idea="6", k=None, next_k=None, dropped=True),
        "7": Picked(idea="7", k=None, next_k=None, dropped=True),
        "8-5": Picked(idea="8-5", k=2.0, next_k=None, dropped=False),
        "8-1": Picked(idea="8-1", k=5.0, next_k=None, dropped=False),
    }
    sts = settings(picks)
    i1 = [s for s in sts if s.idea == 1]
    assert [(s.number, s.k, s.choice) for s in i1] == [
        (1, 5.0, (1.0 / 3.0, 0.10)),
        (2, 5.0, (1.0 / 3.0, 0.25)),
        (3, 5.0, (0.5, 0.10)),
        (4, 5.0, (0.5, 0.25)),
        (5, 4.0, (1.0 / 3.0, 0.10)),
        (6, 4.0, (1.0 / 3.0, 0.25)),
        (7, 4.0, (0.5, 0.10)),
        (8, 4.0, (0.5, 0.25)),
    ]
    i5 = [s for s in sts if s.idea == 5]
    assert [(s.number, s.k, s.choice) for s in i5] == [
        (1, 2.0, (0.25, 0.0)),
        (2, 2.0, (0.25, 0.25)),
        (3, 2.0, (0.40, 0.0)),
        (4, 2.0, (0.40, 0.25)),
        (5, 1.5, (0.25, 0.0)),
        (6, 1.5, (0.25, 0.25)),
        (7, 1.5, (0.40, 0.0)),
        (8, 1.5, (0.40, 0.25)),
    ]
    i8 = [s for s in sts if s.idea == 8]
    assert [(s.number, s.k, s.choice) for s in i8] == [
        (1, 2.0, (5, 100, 30)),
        (2, 2.0, (5, 100, 50)),
        (3, 2.0, (5, 150, 30)),
        (4, 2.0, (5, 150, 50)),
        (5, 2.0, (5, 200, 30)),
        (6, 2.0, (5, 200, 50)),
        (7, 2.0, (5, 300, 30)),
        (8, 2.0, (5, 300, 50)),
        (9, 5.0, (1, 100, 30)),
        (10, 5.0, (1, 100, 50)),
        (11, 5.0, (1, 150, 30)),
        (12, 5.0, (1, 150, 50)),
        (13, 5.0, (1, 200, 30)),
        (14, 5.0, (1, 200, 50)),
        (15, 5.0, (1, 300, 30)),
        (16, 5.0, (1, 300, 50)),
    ]

    # Idea 8 with one source only.
    picks_one = dict(picks)
    picks_one["8-5"] = Picked(idea="8-5", k=None, next_k=None, dropped=True)
    i8_one = [s for s in settings(picks_one) if s.idea == 8]
    assert len(i8_one) == 8
    assert [s.number for s in i8_one] == list(range(1, 9))
    assert all(s.k == 5.0 and s.choice[0] == 1 for s in i8_one)

    # Idea 8 with source 4 in place of 1.
    picks_four = dict(picks)
    picks_four["8-1"] = Picked(idea="8-1", k=None, next_k=None, dropped=True)
    picks_four["8-4"] = Picked(idea="8-4", k=0.2, next_k=None, dropped=False)
    i8_four = [s for s in settings(picks_four) if s.idea == 8]
    assert len(i8_four) == 16
    assert all(s.choice[0] == 5 and s.k == 2.0 for s in i8_four[:8])
    assert all(s.choice[0] == 4 and s.k == 0.2 for s in i8_four[8:])

    # No idea left -> refused.
    all_dropped = {
        k: Picked(idea=k, k=None, next_k=None, dropped=True) for k in ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1")
    }
    with pytest.raises(RefusalError):
        settings(all_dropped)


# 11. Log written before first trade read, and --stop-at exit 75 with continuation.
def test_log_before_first_read_and_stop_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    picks_path = tmp_path / "picks.txt"
    picks_sha = _write_picks_file(picks_path, _valid_pick_lines())
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    data_dir.mkdir()
    funding_dir.mkdir()
    flist = tmp_path / "hashes.txt"
    flist.write_text("", encoding="ascii")
    log_path = tmp_path / "tries.jsonl"
    out_dir = tmp_path / "out"

    expected_count = len(settings(read_picks(picks_path, picks_sha)))

    monkeypatch.setattr(searchlook_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchlook_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)

    class _StopHere(RuntimeError):
        pass

    def _inspect_log_and_stop(*_a: Any, **_kw: Any) -> Any:
        lines = log_path.read_text(encoding="ascii").splitlines()
        assert len(lines) == expected_count
        for idx, line in enumerate(lines, start=1):
            ev = json.loads(line)
            assert ev["event"] == "look"
            assert ev["number"] == idx
            assert ev["mark"] == "B"
            assert ev["picks_sha256"] == picks_sha
            assert ev["part"] == "LOOK"
            assert "searchreplay" in ev["code_sha256"]
            assert "searchjudge" in ev["code_sha256"]
            assert "searchlook" in ev["code_sha256"]
        raise _StopHere()

    monkeypatch.setattr(searchlook_mod, "collect", _inspect_log_and_stop)
    with pytest.raises(_StopHere):
        run_look(
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=flist,
            picks_path=picks_path,
            picks_hash=picks_sha,
            log_path=log_path,
            out_dir=out_dir,
            code_commit="0123456789abcdef",
            stdout=io.StringIO(),
        )

    # --stop-at in the past -> exit 75, no folder, "stopped" event, second start continues numbering.
    log2 = tmp_path / "tries2.jsonl"
    out2 = tmp_path / "out2"
    dummy_hourly = np.ones((N_COINS, 10201), dtype=np.float64)
    monkeypatch.setattr(
        searchlook_mod,
        "collect",
        lambda *_a, **_kw: searchlook_mod.Collected(signals={}, hourly=dummy_hourly, stopped=True),
    )
    stdout = io.StringIO()
    stderr = io.StringIO()
    rc = main(
        [
            "look",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--picks",
            str(picks_path),
            "--picks-hash",
            picks_sha,
            "--log",
            str(log2),
            "--out",
            str(out2),
            "--code-commit",
            "0123456789abcdef",
            "--stop-at",
            "2020-01-01T00:00:00Z",
        ],
        stdout=stdout,
        stderr=stderr,
    )
    assert rc == EXIT_STOPPED
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == ""
    assert not out2.exists()
    assert not out2.with_name("out2.partial").exists()
    ev_lines = [json.loads(ln) for ln in log2.read_text(encoding="ascii").splitlines()]
    assert len(ev_lines) == expected_count + 1
    assert ev_lines[-1]["event"] == "stopped"
    assert ev_lines[-1]["number"] == expected_count + 1
    assert "mark" not in ev_lines[-1]

    # Second start continues with expected_count + 2.
    monkeypatch.setattr(
        searchlook_mod,
        "collect",
        lambda *_a, **_kw: (_ for _ in ()).throw(_StopHere()),
    )
    with pytest.raises(_StopHere):
        run_look(
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=flist,
            picks_path=picks_path,
            picks_hash=picks_sha,
            log_path=log2,
            out_dir=out2,
            code_commit="0123456789abcdef",
            stdout=io.StringIO(),
        )
    ev_lines2 = [json.loads(ln) for ln in log2.read_text(encoding="ascii").splitlines()]
    assert ev_lines2[expected_count + 1]["number"] == expected_count + 2


# 11b. Stop after the second reading in run_look -> exit 75, "stopped" event, no folder.
def test_run_look_stop_after_second_reading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    picks_path = tmp_path / "picks.txt"
    picks_sha = _write_picks_file(picks_path, _valid_pick_lines())
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    data_dir.mkdir()
    funding_dir.mkdir()
    flist = tmp_path / "hashes.txt"
    flist.write_text("", encoding="ascii")
    log_path = tmp_path / "tries.jsonl"
    out_dir = tmp_path / "out"
    expected_count = len(settings(read_picks(picks_path, picks_sha)))

    monkeypatch.setattr(searchlook_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchlook_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)
    monkeypatch.setattr(
        searchlook_mod,
        "collect",
        lambda *_a, **_kw: searchlook_mod.Collected(
            signals={}, hourly=np.ones((N_COINS, 10201), dtype=np.float64), stopped=False
        ),
    )
    monkeypatch.setattr(searchlook_mod, "month_mus", lambda *_a, **_kw: np.zeros((N_COINS, 14), dtype=np.float64))
    monkeypatch.setattr(Window, "from_files", classmethod(lambda cls, *_a, **_kw: None))
    monkeypatch.setattr(searchlook_mod, "run_accounts", lambda *_a, **_kw: ({}, {}, True))

    s_out = io.StringIO()
    s_err = io.StringIO()
    rc = main(
        [
            "look",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--picks",
            str(picks_path),
            "--picks-hash",
            picks_sha,
            "--log",
            str(log_path),
            "--out",
            str(out_dir),
            "--code-commit",
            "0123456789abcdef",
            "--stop-at",
            "2020-01-01T00:00:00Z",
        ],
        stdout=s_out,
        stderr=s_err,
    )
    assert rc == EXIT_STOPPED
    assert s_out.getvalue() == ""
    assert s_err.getvalue() == ""
    assert not out_dir.exists()
    assert not out_dir.with_name(f"{out_dir.name}.partial").exists()
    ev_lines = [json.loads(ln) for ln in log_path.read_text(encoding="ascii").splitlines()]
    assert len(ev_lines) == expected_count + 1
    assert ev_lines[-1]["event"] == "stopped"
    assert ev_lines[-1]["number"] == expected_count + 1
    assert "mark" not in ev_lines[-1]


# 11c. N8: low disk space refused before writing log. N9: clock past from start stops on first look-back day.
def test_disk_space_refusal_and_warm_day_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # N8: less than MIN_FREE_BYTES in out_dir.parent -> exit 2, empty stdout, no log line.
    picks_path = tmp_path / "picks.txt"
    picks_sha = _write_picks_file(picks_path, _valid_pick_lines())
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    data_dir.mkdir()
    funding_dir.mkdir()
    flist = tmp_path / "hashes.txt"
    flist.write_text("", encoding="ascii")
    log_path = tmp_path / "tries.jsonl"
    out_dir = tmp_path / "out"

    checked_paths: list[Path] = []

    def _low_space(path: Any) -> Any:
        checked_paths.append(Path(path))
        return types.SimpleNamespace(
            total=searchlook_mod.MIN_FREE_BYTES,
            used=1,
            free=searchlook_mod.MIN_FREE_BYTES - 1,
        )

    monkeypatch.setattr(searchlook_mod.shutil, "disk_usage", _low_space)
    s_out = io.StringIO()
    s_err = io.StringIO()
    rc = main(
        [
            "look",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--picks",
            str(picks_path),
            "--picks-hash",
            picks_sha,
            "--log",
            str(log_path),
            "--out",
            str(out_dir),
            "--code-commit",
            "0123456789abcdef",
        ],
        stdout=s_out,
        stderr=s_err,
    )
    assert checked_paths == [out_dir.parent]
    assert rc == EXIT_REFUSED
    assert s_out.getvalue() == ""
    assert len(s_err.getvalue().splitlines()) == 1
    assert not log_path.exists()
    assert not out_dir.exists()
    assert not out_dir.with_name(f"{out_dir.name}.partial").exists()

    # N9: clock past from the start stops on the very first day of the look-back.
    warm_start_ms = DESIGN_FIRST_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    part = _example_part()
    settings_list = list(settings(_first_two_picks()))
    fundings = [_example_funding(c, warm_start_ms, part.end_ms) for c in range(N_COINS)]
    all_chunks = [list(_example_coin_chunks(c, warm_start_ms, total_days)) for c in range(N_COINS)]
    yielded_starts: list[int] = []

    def _counting_days(coin_idx: int) -> Iterator[Any]:
        for d in days_from_chunks(
            all_chunks[coin_idx],
            symbol=COINS[coin_idx],
            warm_start_ms=warm_start_ms,
            end_ms=part.end_ms,
        ):
            if coin_idx == 0:
                yielded_starts.append(d.start_s)
            yield d

    stop_at = datetime(2023, 2, 1, 12, 0, 0, tzinfo=UTC)
    after = datetime(2023, 2, 1, 13, 0, 0, tzinfo=UTC)
    calls = [0]

    def _past_clock() -> datetime:
        calls[0] += 1
        return after

    col_stopped = collect_from_iterators(
        [_counting_days(c) for c in range(N_COINS)],
        fundings,
        settings_list,
        part,
        stop_at=stop_at,
        clock=_past_clock,
    )
    assert col_stopped.stopped is True
    assert col_stopped.signals == {}
    assert calls[0] == 1
    assert len(yielded_starts) == 1
    assert yielded_starts[0] * 1000 == warm_start_ms
    assert yielded_starts[0] * 1000 < part.first_ms
    assert np.all(np.isnan(col_stopped.hourly))


# 12. Prints format, exact two lines for look, nothing on stdout when table refuses.
def test_prints_and_refusals(tmp_path: Path) -> None:
    out_ex = io.StringIO()
    counts_sha, _sts = run_example(log_path=tmp_path / "ex.jsonl", out_dir=tmp_path / "ex_out", stdout=out_ex)
    ex_lines = out_ex.getvalue().splitlines()
    assert ex_lines == [
        f"EXAMPLE STEP B LEDGERS {counts_sha}",
        "EXAMPLE STEP_B_DONE 0",
    ]

    # example-table prints valid patterns prefixed with EXAMPLE.
    out_tbl = io.StringIO()
    rc = main(["example-table"], stdout=out_tbl, stderr=io.StringIO())
    assert rc == EXIT_OK
    tbl_lines = out_tbl.getvalue().splitlines()
    assert tbl_lines
    for line in tbl_lines:
        assert line.startswith("EXAMPLE ")
        body = line[len("EXAMPLE ") :]
        assert any(pat.fullmatch(body) for pat in _B_LINE_PATTERNS), f"unexpected line: {body!r}"

    # LOOK-spanning ledgers for tampering and hash refusals.
    bad_dir = tmp_path / "look_bad"
    look_sha, look_sts, _direct, _mc, _p11, _nr11 = _make_look_ledgers(bad_dir)
    target_file = bad_dir / f"idea-{look_sts[0].idea}-set-{look_sts[0].number:02d}.parquet"
    other_file = bad_dir / f"idea-{look_sts[1].idea}-set-{look_sts[1].number:02d}.parquet"
    orig_bytes = target_file.read_bytes()
    other_bytes = other_file.read_bytes()
    assert orig_bytes != other_bytes

    def _assert_table_refused(c_hash: str, reason: str) -> None:
        s_out = io.StringIO()
        s_err = io.StringIO()
        rc_r = main(["table", "--ledgers", str(bad_dir), "--counts-hash", c_hash], stdout=s_out, stderr=s_err)
        assert rc_r == EXIT_REFUSED
        assert s_out.getvalue() == ""
        err_lines = s_err.getvalue().splitlines()
        assert len(err_lines) == 1
        assert reason in err_lines[0]

    # Case 1: one byte added to a ledger.
    target_file.write_bytes(orig_bytes + b"x")
    _assert_table_refused(look_sha, "ledger sha256 mismatch")

    # Case 2: a ledger replaced by another whole ledger of the same folder.
    target_file.write_bytes(other_bytes)
    _assert_table_refused(look_sha, "ledger sha256 mismatch")

    # Case 3: counts.json with one more row and one more filled trade, given with its new hash.
    target_file.write_bytes(orig_bytes)
    counts_obj = json.loads((bad_dir / COUNTS_FILENAME).read_text(encoding="ascii"))
    counts_obj["settings"][0]["rows"] = counts_obj["settings"][0]["rows"] + 1
    counts_obj["settings"][0]["filled"] = counts_obj["settings"][0]["filled"] + 1
    new_bytes = (json.dumps(counts_obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    (bad_dir / COUNTS_FILENAME).write_bytes(new_bytes)
    new_sha = hashlib.sha256(new_bytes).hexdigest()
    _assert_table_refused(new_sha, "ledger row count mismatch")

    # Case 4: counts.json changed and given with the old hash.
    _assert_table_refused(look_sha, "counts.json sha256 mismatch")


# 12b. N7: table refuses ledgers of a part shorter than 10 days (the example).
def test_table_refuses_example_short_part(tmp_path: Path) -> None:
    counts_sha, _sts = run_example(log_path=tmp_path / "ex.jsonl", out_dir=tmp_path / "ex_out", stdout=io.StringIO())
    s_out = io.StringIO()
    s_err = io.StringIO()
    rc = main(["table", "--ledgers", str(tmp_path / "ex_out"), "--counts-hash", counts_sha], stdout=s_out, stderr=s_err)
    assert rc == EXIT_REFUSED
    assert s_out.getvalue() == ""
    err_lines = s_err.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "fewer than 10" in err_lines[0]


# 12c. U7: table works end to end through main on LOOK-spanning ledgers.
def test_table_through_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out_dir = tmp_path / "look_ledgers"
    counts_sha, sts, direct_ledgers, month_counts, exp_results_1_1, exp_no_rise_1_1 = _make_look_ledgers(out_dir)

    test_seed = 68552
    monkeypatch.setattr(searchlook_mod, "CHANCE_SEED", test_seed)
    s_out = io.StringIO()
    s_err = io.StringIO()
    rc = main(["table", "--ledgers", str(out_dir), "--counts-hash", counts_sha], stdout=s_out, stderr=s_err)
    assert rc == EXIT_OK
    assert s_err.getvalue() == ""
    got_lines = s_out.getvalue().splitlines()

    b_lines = [ln for ln in got_lines if ln.startswith("B ")]
    assert len(b_lines) == len(sts)
    dropped_lines = [ln for ln in got_lines if ln.startswith("B-DROPPED ")]
    assert dropped_lines == [
        "B-DROPPED 2",
        "B-DROPPED 3",
        "B-DROPPED 4",
        "B-DROPPED 6",
        "B-DROPPED 7",
        "B-DROPPED 8-5",
        "B-DROPPED 8-1",
        "B-DROPPED 8-4",
    ]

    read_counts, read_tables = read_ledgers(out_dir, counts_sha)
    expected_lines = table_lines(
        read_counts,
        {k: to_ledger(v, LOOK) for k, v in read_tables.items()},
        counts_sha,
        LOOK,
        chance_seed=test_seed,
    )
    assert got_lines == expected_lines

    exp_trades = sum(month_counts)
    exp_fewest = min(month_counts)
    exp_mean = sum(exp_results_1_1) / len(exp_results_1_1)
    exp_no_rise_mean = sum(exp_no_rise_1_1) / len(exp_no_rise_1_1)
    assert len({p - nr for p, nr in zip(exp_results_1_1, exp_no_rise_1_1, strict=True)}) >= 2
    line_1_1 = next(ln for ln in b_lines if ln.startswith("B 1 1 "))
    m = re.search(
        r"trades ([0-9]+) fewest ([0-9]+) mean (-?[0-9]+\.[0-9]{2}) without-rise (-?[0-9]+\.[0-9]{2})",
        line_1_1,
    )
    assert m is not None
    assert int(m.group(1)) == exp_trades
    assert int(m.group(2)) == exp_fewest
    assert m.group(3) == f"{exp_mean:.2f}"
    assert m.group(4) == f"{exp_no_rise_mean:.2f}"

    b_re = re.compile(
        r"^B ([1-8]) ([0-9]+) .* trades ([0-9]+) fewest ([0-9]+) "
        r"mean (-?[0-9]+\.[0-9]{2}) without-rise (-?[0-9]+\.[0-9]{2}) chance ([0-9]\.[0-9]{4})$"
    )
    seen_keys: set[tuple[int, int]] = set()
    for ln in b_lines:
        mb = b_re.fullmatch(ln)
        assert mb is not None, f"unexpected B line: {ln!r}"
        key = (int(mb.group(1)), int(mb.group(2)))
        seen_keys.add(key)
        d_led = direct_ledgers[key]
        exp_m_p = sj_mean(d_led, "plain")
        exp_m_nr = sj_mean(d_led, "no_rise")
        exp_ch = sj_chance(d_led, LOOK_SPEC.n_days, test_seed)
        assert exp_m_p is not None and exp_m_nr is not None
        assert mb.group(5) == f"{exp_m_p:.2f}"
        assert mb.group(6) == f"{exp_m_nr:.2f}"
        assert mb.group(7) == f"{exp_ch:.4f}"
    assert seen_keys == set(direct_ledgers.keys())


# 12d. U8 / N1: Window advances in steps of at most one day.
def test_window_advance_in_daily_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    warm_start_ms = DESIGN_FIRST_MS
    first_ms = warm_start_ms + 31 * DAY_MS
    n_total_days = 31 + 46
    part_end_ms = warm_start_ms + n_total_days * DAY_MS
    chunks: list[ChunkArrays] = []
    tid = 1
    for d in range(n_total_days):
        base_ms = warm_start_ms + d * DAY_MS
        t_ms = np.array([base_ms + 10_000, base_ms + DAY_MS - 30_000], dtype=np.int64)
        ids = np.array([tid, tid + 1], dtype=np.int64)
        tid += 2
        px = np.array([100.0 + 0.01 * d, 100.0 + 0.01 * d + 0.005], dtype=np.float64)
        chunks.append((ids, t_ms, px, np.ones(2), np.array([True, False], dtype=np.bool_)))

    def _record_reader(win: Window, calls: list[int]) -> None:
        real_read_before = win._reader.read_before

        def _wrapped(end_ms: int) -> Any:
            calls.append(end_ms)
            return real_read_before(end_ms)

        monkeypatch.setattr(win._reader, "read_before", _wrapped)

    def _assert_tapes_equal(a: Tape, b: Tape) -> None:
        assert a.loaded_end_ms == b.loaded_end_ms
        assert a.part_end_ms == b.part_end_ms
        assert np.array_equal(a.rt, b.rt)
        assert np.array_equal(a.price, b.price)
        assert np.array_equal(a.buyer_crossed, b.buyer_crossed)
        assert np.array_equal(a.gap, b.gap)

    def _assert_daily_steps(start_ms: int, discard_calls: list[int], expected_end_ms: int) -> None:
        assert discard_calls
        assert discard_calls[-1] == expected_end_ms
        prev = start_ms
        for call_ms in discard_calls:
            assert 0 < call_ms - prev <= DAY_MS
            prev = call_ms

    # Reference window walking day by day from day 0 to day 40.
    win_walk = Window(chunks, symbol="BTCUSDT", first_ms=first_ms, part_end_ms=part_end_ms)
    for d in range(41):
        tape_walk = win_walk.advance_to(first_ms + d * DAY_MS)

    # Jump from day 0 to day 40.
    calls_jump: list[int] = []
    win_jump = Window(chunks, symbol="BTCUSDT", first_ms=first_ms, part_end_ms=part_end_ms)
    _record_reader(win_jump, calls_jump)
    win_jump.advance_to(first_ms)
    _assert_daily_steps(warm_start_ms, calls_jump[:-1], first_ms - searchlook_mod.LOOK_BACK_MS)
    calls_jump.clear()
    tape_jump = win_jump.advance_to(first_ms + 40 * DAY_MS)
    _assert_daily_steps(first_ms + 5 * DAY_MS, calls_jump[:-1], first_ms + 40 * DAY_MS - searchlook_mod.LOOK_BACK_MS)
    _assert_tapes_equal(tape_jump, tape_walk)

    # Jump directly from fresh window to day 40.
    calls_direct: list[int] = []
    win_direct = Window(chunks, symbol="BTCUSDT", first_ms=first_ms, part_end_ms=part_end_ms)
    _record_reader(win_direct, calls_direct)
    tape_direct = win_direct.advance_to(first_ms + 40 * DAY_MS)
    _assert_daily_steps(warm_start_ms, calls_direct[:-1], first_ms + 40 * DAY_MS - searchlook_mod.LOOK_BACK_MS)
    _assert_tapes_equal(tape_direct, tape_walk)


# 12e. U9 / N2: error from run_accounts hides error text/price; user input errors exit 2.
def test_error_hides_text_and_user_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    picks_path = tmp_path / "picks.txt"
    picks_sha = _write_picks_file(picks_path, _valid_pick_lines())
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    data_dir.mkdir()
    funding_dir.mkdir()
    flist = tmp_path / "hashes.txt"
    flist.write_text("", encoding="ascii")

    base_args = [
        "look",
        "--data",
        str(data_dir),
        "--funding",
        str(funding_dir),
        "--funding-list",
        str(flist),
        "--picks",
        str(picks_path),
        "--picks-hash",
        picks_sha,
        "--log",
        str(tmp_path / "tries.jsonl"),
        "--out",
        str(tmp_path / "out"),
        "--code-commit",
        "0123456789abcdef",
    ]

    # Wrong --stop-at, wrong hash, wrong commit -> exit 2, empty stdout, one stderr line.
    bad_arg_sets = [
        [*base_args, "--stop-at", "2023-13-01T00:00:00Z"],
        [*base_args, "--stop-at", "not-a-timestamp"],
        [
            "look",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--picks",
            str(picks_path),
            "--picks-hash",
            "bad-hash",
            "--log",
            str(tmp_path / "tries.jsonl"),
            "--out",
            str(tmp_path / "out"),
            "--code-commit",
            "0123456789abcdef",
        ],
        [
            "look",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--picks",
            str(picks_path),
            "--picks-hash",
            "0" * 64,
            "--log",
            str(tmp_path / "tries.jsonl"),
            "--out",
            str(tmp_path / "out"),
            "--code-commit",
            "0123456789abcdef",
        ],
        [
            "look",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--picks",
            str(picks_path),
            "--picks-hash",
            picks_sha,
            "--log",
            str(tmp_path / "tries.jsonl"),
            "--out",
            str(tmp_path / "out"),
            "--code-commit",
            "BAD!",
        ],
    ]
    for argv in bad_arg_sets:
        s_out = io.StringIO()
        s_err = io.StringIO()
        rc = main(argv, stdout=s_out, stderr=s_err)
        assert rc == EXIT_REFUSED
        assert s_out.getvalue() == ""
        assert len(s_err.getvalue().splitlines()) == 1

    # ValueError with a price inside run_accounts -> exit 1, one line with type/file/line, no digit of price.
    monkeypatch.setattr(searchlook_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchlook_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)
    monkeypatch.setattr(
        searchlook_mod,
        "collect",
        lambda *_a, **_kw: searchlook_mod.Collected(
            signals={}, hourly=np.ones((N_COINS, 10201), dtype=np.float64), stopped=False
        ),
    )
    monkeypatch.setattr(searchlook_mod, "month_mus", lambda *_a, **_kw: np.zeros((N_COINS, 14), dtype=np.float64))
    monkeypatch.setattr(Window, "from_files", classmethod(lambda cls, *_a, **_kw: None))

    def _boom_accounts(*_a: Any, **_kw: Any) -> Any:
        raise ValueError("Order price 7777.88 invalid")

    monkeypatch.setattr(searchlook_mod, "run_accounts", _boom_accounts)
    s_out = io.StringIO()
    s_err = io.StringIO()
    rc = main(base_args, stdout=s_out, stderr=s_err)
    assert rc == EXIT_ERROR
    assert s_out.getvalue() == ""
    err_lines = s_err.getvalue().splitlines()
    assert len(err_lines) == 1
    assert re.fullmatch(r"look: error: ValueError at test_horizon_st1_searchlook\.py:[0-9]+", err_lines[0])
    assert "7777" not in err_lines[0]
    assert "7777.88" not in err_lines[0]
    assert "Order price" not in err_lines[0]


# 13. B-C line equals step_c with a test seed for GOES-ON, OUT, and plain vs without-rise.
def test_b_c_line_matches_step_c() -> None:
    seed = 68551
    paths = 200
    grids = {idea_no: Grid.from_idea(idea_no) for idea_no in (1, 2, 3)}
    picks = {
        "1": Picked(idea="1", k=5.0, next_k=4.0, dropped=False),
        "2": Picked(idea="2", k=5.0, next_k=4.0, dropped=False),
        "3": Picked(idea="3", k=2.0, next_k=1.5, dropped=False),
        "4": Picked(idea="4", k=None, next_k=None, dropped=True),
        "5": Picked(idea="5", k=None, next_k=None, dropped=True),
        "6": Picked(idea="6", k=None, next_k=None, dropped=True),
        "7": Picked(idea="7", k=None, next_k=None, dropped=True),
        "8-5": Picked(idea="8-5", k=None, next_k=None, dropped=True),
        "8-1": Picked(idea="8-1", k=None, next_k=None, dropped=True),
        "8-4": Picked(idea="8-4", k=None, next_k=None, dropped=True),
    }
    sts = settings(picks)
    ledgers: dict[tuple[int, int], Ledger] = {}
    entries: list[dict[str, Any]] = []
    maps: dict[int, dict[tuple[int, ...], Ledger]] = {1: {}, 2: {}, 3: {}}
    pair_by_idea = {1: (25.0, 20.0), 2: (-5.0, -8.0), 3: (25.0, -5.0)}

    for st in sts:
        plain_bp, no_rise_bp = pair_by_idea[st.idea]
        led = _hand_laid_ledger(plain_bp, no_rise_bp)
        ledgers[(st.idea, st.number)] = led
        coords = grids[st.idea].setting_from_number(st.number)
        maps[st.idea][coords] = led
        entries.append({"choice": list(st.choice), "idea": st.idea, "k": st.k, "name": st.name, "number": st.number})

    counts_obj: dict[str, Any] = {
        "commit": "0123456789abcdef",
        "end_ms": LOOK.end_ms,
        "first_ms": LOOK.first_ms,
        "part": LOOK.name,
        "settings": entries,
    }
    lines = table_lines(counts_obj, ledgers, "c" * 64, LOOK, chance_seed=seed, paths=paths)
    b_lines = [ln for ln in lines if ln.startswith("B ")]
    b_re = re.compile(
        r"^B ([1-8]) ([0-9]+) .* trades ([0-9]+) fewest ([0-9]+) "
        r"mean (-?[0-9]+\.[0-9]{2}) without-rise (-?[0-9]+\.[0-9]{2}) chance ([0-9]\.[0-9]{4})$"
    )
    seen_keys: set[tuple[int, int]] = set()
    for ln in b_lines:
        mb = b_re.fullmatch(ln)
        assert mb is not None, f"unexpected B line: {ln!r}"
        key = (int(mb.group(1)), int(mb.group(2)))
        seen_keys.add(key)
        exp_ch = sj_chance(ledgers[key], LOOK_SPEC.n_days, seed, paths=paths)
        assert mb.group(7) == f"{exp_ch:.4f}"
        if key[0] == 3:
            assert mb.group(7) == "1.0000"
            assert mb.group(6) == "-5.00"
    assert seen_keys == set(ledgers.keys())

    bc_lines = {int(ln.split()[1]): ln for ln in lines if ln.startswith("B-C ")}
    for idea_no, exp_status in ((1, "GOES-ON"), (2, "OUT"), (3, "OUT")):
        v = step_c(maps[idea_no], grids[idea_no], LOOK_SPEC, chance_seed=seed, paths=paths)
        c1, c2, c3, c4, c5 = (v.condition(k) for k in ("1", "2", "3", "4", "5"))
        expected_line = (
            f"B-C {idea_no} chosen {v.chosen_number} "
            f"months {c1.value} {'PASS' if c1.passed else 'FAIL'} "
            f"chance {c2.value:.4f} {'PASS' if c2.passed else 'FAIL'} "
            f"pieces {c3.value} {'PASS' if c3.passed else 'FAIL'} "
            f"neighbours {c4.value:.2f} {'PASS' if c4.passed else 'FAIL'} "
            f"without-rise {c5.value:.2f} {'PASS' if c5.passed else 'FAIL'} {exp_status}"
        )
        assert bc_lines[idea_no] == expected_line
        if idea_no == 3:
            assert bc_lines[idea_no].endswith("without-rise -5.00 FAIL OUT")


# 14. Ledgers round-trip and existing folder / .partial refusal.
def test_ledgers_roundtrip_and_refusals(tmp_path: Path) -> None:
    part = _example_part()
    s0 = part.first_ms // 1000
    st1 = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    st2 = Setting(idea=1, number=2, k=3.0, choice=(0.5, 0.10), name="a=0.5 c=0.1")

    sig1 = _make_signals(
        [
            (s0 + 100, 0, SIDE_BUY_SIGN, 100.0, 60, 101.0, 99.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s0 + 500, 1, SIDE_SELL_SIGN, 200.0, 60, 198.0, 202.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )
    sig2 = empty_look_signals()

    def _run(coin_idx: int, order: Order) -> OrderOutcome:
        ahead_val: bool | None = None if coin_idx == 0 else True
        return OrderOutcome(
            rest=Rest(kind="filled", end_ms=(order.s + 1) * 1000, index=coin_idx),
            plain_exit=Exit(
                kind="target",
                price=order.target,
                resting=True,
                end_ms=(order.s + 10) * 1000,
                funding_bp=0.5,
                result_bp=95.0,
                ahead=ahead_val,
            ),
            no_rise_exit=Exit(
                kind="stop",
                price=order.stop,
                resting=False,
                end_ms=(order.s + 8) * 1000,
                funding_bp=0.2,
                result_bp=-107.0,
                ahead=False,
            ),
            mu=1e-8,
        )

    counts_map, tables_map, _ = run_accounts([st1, st2], {(1, 1): sig1, (1, 2): sig2}, part, run_order=_run)
    out_dir = tmp_path / "out_rt"
    counts_sha = write_ledgers(
        out_dir, part, "0123456789abcdef", {"searchlook": "a" * 64}, "b" * 64, [st1, st2], counts_map, tables_map
    )
    read_counts, read_tables = read_ledgers(out_dir, counts_sha)
    assert read_counts["part"] == "EXAMPLE"
    assert read_tables[(1, 1)].equals(tables_map[(1, 1)])
    assert read_tables[(1, 2)].num_rows == 0
    assert read_tables[(1, 2)].equals(tables_map[(1, 2)])

    led1 = to_ledger(read_tables[(1, 1)], part)
    assert len(led1.plain) == 2
    assert np.all(np.isnan(led1.excess))

    # Existing output folder refused and preserved.
    existing = tmp_path / "existing"
    existing.mkdir()
    sentinel = existing / "keep.txt"
    sentinel.write_text("keep", encoding="ascii")
    with pytest.raises(RefusalError):
        write_ledgers(
            existing, part, "0123456789abcdef", {"searchlook": "a" * 64}, "b" * 64, [st1, st2], counts_map, tables_map
        )
    assert sentinel.read_text(encoding="ascii") == "keep"

    # Existing .partial folder refused and never deleted.
    target = tmp_path / "target"
    partial = tmp_path / "target.partial"
    partial.mkdir()
    p_sentinel = partial / "keep.txt"
    p_sentinel.write_text("stay", encoding="ascii")
    with pytest.raises(RefusalError):
        write_ledgers(
            target, part, "0123456789abcdef", {"searchlook": "a" * 64}, "b" * 64, [st1, st2], counts_map, tables_map
        )
    assert not target.exists()
    assert partial.exists()
    assert p_sentinel.read_text(encoding="ascii") == "stay"


# 15. One printed price is one float across 18 steps, 500 prices each, long and short.
def test_one_printed_price_is_one_float() -> None:
    rng = np.random.default_rng(68565)
    bp_values = (20, 30, 50, 100, 300)
    steps: list[tuple[int, int, Decimal]] = []
    for decimals in (1, 2, 3, 4, 5, 6):
        unit = Decimal(10) ** (-decimals)
        for mul in (1, 2, 5):
            steps.append((decimals, mul, Decimal(mul) * unit))

    for decimals, mul, step_d in steps:
        max_n = min((50_000 * (10**decimals)) // mul, 999_999_999_999_999)
        log_lo = math.log(20.0)
        log_hi = math.log(float(max_n))
        ns = np.unique(np.rint(np.exp(rng.uniform(log_lo, log_hi, size=500))).astype(np.int64))
        while len(ns) < 500:
            extra = int(rng.integers(20, max_n + 1))
            ns = np.append(ns, extra)
        ns = ns[:500]
        step_texts: list[str] = []
        step_dec_floats: list[float] = []

        for n_val in ns:
            n_int = int(n_val)
            with localcontext() as ctx:
                ctx.prec = DECIMAL_PREC
                order_d = Decimal(n_int) * step_d
            move_steps = int(rng.integers(3, max(4, min(n_int // 2, 10_000))))
            with localcontext() as ctx:
                ctx.prec = DECIMAL_PREC
                third_move = (Decimal(move_steps) * step_d) / Decimal(3)
                third_dn = round_down(order_d - third_move, step_d)
                third_up = round_up(order_d + third_move, step_d)
            for lvl_d in (order_d, third_dn, third_up):
                txt = _plain_step_text(lvl_d, decimals)
                f_dec = float(lvl_d)
                assert f_dec == float(txt)
                step_texts.append(txt)
                step_dec_floats.append(f_dec)

            for is_buy in (True, False):
                for bp in bp_values:
                    bp_d = Decimal(bp)
                    target_d, stop_d = _bp_levels(is_buy, order_d, bp_d, bp_d, step_d)
                    for lvl_d in (target_d, stop_d):
                        txt = _plain_step_text(lvl_d, decimals)
                        f_dec = float(lvl_d)
                        assert f_dec == float(txt)
                        step_texts.append(txt)
                        step_dec_floats.append(f_dec)

                # Replay exact boundary checks with bp = 300.
                target_d, stop_d = _bp_levels(is_buy, order_d, Decimal(300), Decimal(300), step_d)
                with localcontext() as ctx:
                    ctx.prec = DECIMAL_PREC
                    order_beyond_d = order_d - step_d if is_buy else order_d + step_d
                    order_prior_d = order_d + step_d if is_buy else order_d - step_d
                    target_beyond_d = target_d + step_d if is_buy else target_d - step_d
                    stop_before_d = stop_d + step_d if is_buy else stop_d - step_d

                order_p = float(order_d)
                target_p = float(target_d)
                stop_p = float(stop_d)
                order_beyond_p = float(order_beyond_d)
                order_prior_p = float(order_prior_d)
                target_beyond_p = float(target_beyond_d)
                stop_before_p = float(stop_before_d)

                order = Order(is_buy=is_buy, s=100, price=order_p, rest_s=60, target=target_p, stop=stop_p)
                part_end_ms = 200_000
                gap_arr = np.zeros(2, dtype=np.bool_)

                # Exact order price does not fill; one step beyond fills.
                t_rest = np.array([100_500, 102_000], dtype=np.int64)
                bc_fill = np.array([not is_buy, not is_buy], dtype=np.bool_)
                tape_exact = Tape(
                    rt=t_rest,
                    price=np.array([order_prior_p, order_p], dtype=np.float64),
                    buyer_crossed=bc_fill,
                    gap=gap_arr,
                    loaded_end_ms=part_end_ms,
                    part_end_ms=part_end_ms,
                )
                assert rest(tape_exact, order).kind == "ran_out"

                tape_fill = Tape(
                    rt=t_rest,
                    price=np.array([order_prior_p, order_beyond_p], dtype=np.float64),
                    buyer_crossed=bc_fill,
                    gap=gap_arr,
                    loaded_end_ms=part_end_ms,
                    part_end_ms=part_end_ms,
                )
                rr = rest(tape_fill, order)
                assert rr.kind == "filled" and rr.end_ms == 102_000

                # Add a trade at order_p between fill (102_000) and G (103_000) so rule 11 never triggers
                # when 20 * step_d with 300 bp puts order_beyond_p equal to stop_p.
                t_hold = np.array([100_500, 102_000, 102_500, 104_000, 104_500], dtype=np.int64)
                gap5 = np.zeros(5, dtype=np.bool_)
                bc_tgt = np.array([not is_buy, not is_buy, not is_buy, is_buy, is_buy], dtype=np.bool_)
                tape_tgt_eq = Tape(
                    rt=t_hold,
                    price=np.array([order_prior_p, order_beyond_p, order_p, target_p, order_p], dtype=np.float64),
                    buyer_crossed=bc_tgt,
                    gap=gap5,
                    loaded_end_ms=106_000,
                    part_end_ms=106_000,
                )
                assert hold(tape_tgt_eq, order, rr, _EMPTY_FUNDING).kind == "part_end"

                tape_tgt_hit = Tape(
                    rt=t_hold,
                    price=np.array(
                        [order_prior_p, order_beyond_p, order_p, target_beyond_p, order_p], dtype=np.float64
                    ),
                    buyer_crossed=bc_tgt,
                    gap=gap5,
                    loaded_end_ms=106_000,
                    part_end_ms=106_000,
                )
                ex_tgt = hold(tape_tgt_hit, order, rr, _EMPTY_FUNDING)
                assert ex_tgt.kind == "target" and ex_tgt.price == target_p and ex_tgt.end_ms == 104_000

                # Stop exact triggers; one step before does not.
                tape_stp_before = Tape(
                    rt=t_hold,
                    price=np.array(
                        [order_prior_p, order_beyond_p, order_p, stop_before_p, stop_before_p], dtype=np.float64
                    ),
                    buyer_crossed=np.array([not is_buy] * 5, dtype=np.bool_),
                    gap=gap5,
                    loaded_end_ms=106_000,
                    part_end_ms=106_000,
                )
                assert hold(tape_stp_before, order, rr, _EMPTY_FUNDING).kind == "part_end"

                tape_stp_hit = Tape(
                    rt=t_hold,
                    price=np.array([order_prior_p, order_beyond_p, order_p, stop_p, stop_p], dtype=np.float64),
                    buyer_crossed=np.array([not is_buy] * 5, dtype=np.bool_),
                    gap=gap5,
                    loaded_end_ms=106_000,
                    part_end_ms=106_000,
                )
                ex_stp = hold(tape_stp_hit, order, rr, _EMPTY_FUNDING)
                assert ex_stp.kind == "stop" and ex_stp.resting is False

        np.testing.assert_array_equal(_arrow_csv_floats(step_texts), np.array(step_dec_floats, dtype=np.float64))
