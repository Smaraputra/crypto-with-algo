"""Tests for horizon.st1.searchfunding and horizon.st1.searchcount (step A, the exact rules of the search)."""

import builtins
import calendar
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import horizon.st1.searchcount as searchcount_mod
from horizon.st1.aggtrades import DESIGN_FIRST_MS, reduce_zip
from horizon.st1.searchcount import (
    COINS,
    HOLD_S_LONG,
    HOLD_S_SHORT,
    LOOK_FIRST_S,
    MONTHS,
    N_COINS,
    N_MONTHS,
    Count,
    Pick,
    RefusalError,
    SignalArrays,
    ThresholdCounts,
    _build_parser,
    _execute_counts_and_log,
    _format_idea_k_block,
    _process_parallel_days,
    _SignalBuffer,
    _unique_groups,
    expected_by_month,
    pick,
    run_account,
    run_count,
    run_example,
    setting_specs,
)
from horizon.st1.searchdata import DAY_MS, DAY_S, LOOK, days_from_chunks
from horizon.st1.searchfunding import FundingError, load_funding_hashes, read_funding
from horizon.st1.searchsignals import (
    IDEAS,
    FundingHistory,
    features,
    fill_chance,
    posting_valid,
    signals,
)
from tests.test_horizon_st1_searchsignals import _blank_day, _make_rich_stream, _make_ten_coin_set

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_PY_ROOT = Path(__file__).resolve().parents[1]

_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^STEP A code (?:example|[0-9a-f]{7,40}) part LOOK 2023-02 to 2024-03$"),
    re.compile(
        r"^A (?:[1-7]|8-[145]) [0-9]+(?:\.[0-9]+)? 202[34]-(?:0[1-9]|1[0-2]) "
        r"signals [0-9]+ orders [0-9]+ expected [0-9]+\.[0-9]$"
    ),
    re.compile(
        r"^A-ALL (?:[1-7]|8-[145]) [0-9]+(?:\.[0-9]+)? "
        r"signals [0-9]+ no-order [0-9]+ skipped [0-9]+ orders [0-9]+ buys [0-9]+ sells [0-9]+$"
    ),
    re.compile(
        r"^A-COINS (?:[1-7]|8-[145]) [0-9]+(?:\.[0-9]+)? "
        r"AAVE [0-9]+ ADA [0-9]+ BNB [0-9]+ BTC [0-9]+ DOGE [0-9]+ "
        r"ETH [0-9]+ NEAR [0-9]+ SOL [0-9]+ XRP [0-9]+ ZEC [0-9]+$"
    ),
    re.compile(
        r"^A-SUM (?:[1-7]|8-[145]) [0-9]+(?:\.[0-9]+)? "
        r"fewest [0-9]+\.[0-9] middle [0-9]+\.[0-9] most [0-9]+\.[0-9] best setting at 10 minutes [0-9]+\.[0-9]$"
    ),
    re.compile(r"^A-OTHER [1-7] [0-9]+(?:\.[0-9]+)? setting [0-9]+ fewest at 10 minutes [0-9]+\.[0-9]$"),
    re.compile(r"^A-PICK [1-7] (?:DROPPED|k [0-9]+(?:\.[0-9]+)? next [0-9]+(?:\.[0-9]+)?)$"),
    re.compile(r"^A-PICK 8-[145] (?:DROPPED|k [0-9]+(?:\.[0-9]+)?)$"),
    re.compile(r"^STEP_A_DONE 0$"),
)


def _utc_ms(year: int, month: int, day: int = 1, hour: int = 0) -> int:
    delta = datetime(year, month, day, hour, tzinfo=UTC) - _EPOCH_UTC
    return (delta.days * DAY_S + delta.seconds) * 1000


def _slow_month_index(s: int) -> int:
    dt = datetime.fromtimestamp(s, tz=UTC)
    ym = f"{dt.year:04d}-{dt.month:02d}"
    return MONTHS.index(ym)


def _slow_run_account(sig: SignalArrays, hold_s: int) -> Count:
    """Straight-from-the-text reference implementation of section 2 rules 3 to 5."""
    rows = [
        (
            int(sig.s[i]),
            int(sig.coin[i]),
            int(sig.side[i]),
            float(sig.strength[i]),
            float(sig.chance[i]),
            bool(sig.valid[i]),
        )
        for i in range(len(sig.s))
    ]
    rows.sort(key=lambda r: (r[0], -r[3], r[1], r[2]))

    no_order = 0
    skipped = 0
    orders = 0
    buys = 0
    sells = 0
    coin_orders = [0] * N_COINS
    month_signals = [0] * N_MONTHS
    month_orders = [0] * N_MONTHS
    month_expected = [0.0] * N_MONTHS
    busy_until_ms = -1

    idx = 0
    while idx < len(rows):
        cur_s = rows[idx][0]
        end_idx = idx
        while end_idx < len(rows) and rows[end_idx][0] == cur_s:
            end_idx += 1
        group = rows[idx:end_idx]
        idx = end_idx

        m = _slow_month_index(cur_s)
        month_signals[m] += len(group)

        # Rule 3: valid posting first.
        valid_group = []
        for row in group:
            if not row[5]:
                no_order += 1
            else:
                valid_group.append(row)

        if not valid_group:
            continue

        # Rule 4: account free check (last end time strictly before 1000 * s).
        if busy_until_ms > 1000 * cur_s:
            skipped += len(valid_group)
            continue

        # Rule 5: largest strength, then coin A to Z, then buy before sell.
        winner = min(valid_group, key=lambda r: (-r[3], r[1], r[2]))
        skipped += len(valid_group) - 1
        orders += 1
        if winner[2] == 0:
            buys += 1
        else:
            sells += 1
        coin_orders[winner[1]] += 1
        month_orders[m] += 1
        month_expected[m] += winner[4]
        busy_until_ms = 1000 * (cur_s + hold_s)

    return Count(
        signals=len(rows),
        no_order=no_order,
        skipped=skipped,
        orders=orders,
        buys=buys,
        sells=sells,
        coin_orders=tuple(coin_orders),
        month_signals=tuple(month_signals),
        month_orders=tuple(month_orders),
        month_expected=tuple(month_expected),
    )


def _make_signal_arrays(rows: list[tuple[int, int, int, float, float, bool]]) -> SignalArrays:
    return SignalArrays(
        s=np.array([r[0] for r in rows], dtype=np.int64),
        coin=np.array([r[1] for r in rows], dtype=np.int8),
        side=np.array([r[2] for r in rows], dtype=np.int8),
        strength=np.array([r[3] for r in rows], dtype=np.float64),
        chance=np.array([r[4] for r in rows], dtype=np.float64),
        valid=np.array([r[5] for r in rows], dtype=np.bool_),
    )


def _write_zip_and_sha(path: Path, entry_name: str, data: bytes) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(entry_name, data)
    raw = buf.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _write_funding_csv(rows: list[tuple[int, int, str]], *, with_header: bool) -> bytes:
    lines: list[str] = []
    if with_header:
        lines.append("calc_time,funding_interval_hours,last_funding_rate")
    for t_ms, interval, rate in rows:
        lines.append(f"{t_ms},{interval},{rate}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _write_funding_tree(
    funding_dir: Path,
    symbols: tuple[str, ...],
    last_month: str,
    *,
    with_header: bool = True,
) -> Path:
    list_lines: list[str] = []
    end_y, end_m = map(int, last_month.split("-"))
    for sym in symbols:
        year, month = 2023, 1
        while (year, month) <= (end_y, end_m):
            ym = f"{year:04d}-{month:02d}"
            start_ms = _utc_ms(year, month, 1)
            csv_rows = [
                (start_ms + 0, 8, "0.0001"),
                (start_ms + 8 * 3_600_000, 8, "-0.0002"),
                (start_ms + 16 * 3_600_000, 8, "0.0003"),
            ]
            zip_name = f"{sym}-fundingRate-{ym}.zip"
            zip_path = funding_dir / sym / zip_name
            sha = _write_zip_and_sha(
                zip_path,
                f"{sym}-fundingRate-{ym}.csv",
                _write_funding_csv(csv_rows, with_header=with_header),
            )
            list_lines.append(f"{sha}  archive/{sym}/{zip_name}")
            if month == 12:
                year += 1
                month = 1
            else:
                month += 1
    list_path = funding_dir.parent / "funding-hashes.txt"
    list_path.write_text("\n".join(list_lines) + "\n", encoding="utf-8")
    return list_path


def _write_reduced_month(
    coin_dir: Path,
    scratch_dir: Path,
    symbol: str,
    year: int,
    month: int,
    trades: list[tuple[int, str, str, int, bool]],
) -> None:
    """Write `<SYMBOL>-aggTrades-<YYYY>-<MM>.parquet` and `.json` using `reduce_zip`."""
    ym = f"{year:04d}-{month:02d}"
    zip_name = f"{symbol}-aggTrades-{ym}.zip"
    csv_name = f"{symbol}-aggTrades-{ym}.csv"
    lines = ["agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker"]
    for tid, price, qty, t_ms, bm in trades:
        lines.append(f"{tid},{price},{qty},{tid},{tid},{t_ms},{'true' if bm else 'false'}")
    raw_csv = ("\n".join(lines) + "\n").encode("utf-8")
    zip_path = scratch_dir / zip_name
    sha = _write_zip_and_sha(zip_path, csv_name, raw_csv)
    csum_path = scratch_dir / f"{zip_name}.CHECKSUM"
    csum_path.write_text(f"{sha}  {zip_name}\n", encoding="utf-8")
    coin_dir.mkdir(parents=True, exist_ok=True)
    reduce_zip(zip_path, coin_dir)


def _month_dummy_trade(year: int, month: int, tid: int) -> list[tuple[int, str, str, int, bool]]:
    return [(tid, "100.00", "1.0", _utc_ms(year, month, 1) + 1000, False)]


def _make_24m_trade_tree(
    data_dir: Path,
    scratch_dir: Path,
    active_coins: dict[str, int],
) -> None:
    """Create valid 24-month reduced Parquet trees for all 10 `COINS`.

    Coins in `active_coins` receive seeded alternating trades (so `posting_valid` and signals occur).
    The remaining coins receive one buy trade per month (so `has_ba` is False and they emit 0 signals).
    """
    for sym in COINS:
        coin_dir = data_dir / sym
        if sym not in active_coins:
            tid = 1
            for year in (2023, 2024):
                for month in range(1, 13):
                    _write_reduced_month(coin_dir, scratch_dir, sym, year, month, _month_dummy_trade(year, month, tid))
                    tid += 1
            continue

        rng = np.random.default_rng(active_coins[sym])
        tid = 1
        ticks = 10_000
        for year in (2023, 2024):
            for month in range(1, 13):
                n_days = calendar.monthrange(year, month)[1]
                start_ms = _utc_ms(year, month, 1)
                trades: list[tuple[int, str, str, int, bool]] = []
                # Put a few dense clusters in 2023-01..2023-03 to stay compact yet fire signals.
                if (year, month) <= (2023, 3):
                    for day in range(n_days):
                        base = start_ms + day * DAY_MS
                        for sec in range(0, DAY_S, 600):
                            step = int(rng.integers(-5, 6))
                            if rng.random() < 0.05:
                                step += int(rng.integers(-40, 41))
                            ticks = max(500, ticks + step)
                            t_ms = base + sec * 1000
                            qty_sell = f"{max(0.01, math.exp(float(rng.normal(0.0, 1.5)))):.2f}"
                            qty_buy = f"{max(0.01, math.exp(float(rng.normal(0.0, 1.5)))):.2f}"
                            trades.append((tid, f"{(ticks - 1) / 100:.2f}", qty_sell, t_ms, True))
                            tid += 1
                            trades.append((tid, f"{ticks / 100:.2f}", qty_buy, t_ms + 500, False))
                            tid += 1
                else:
                    trades.extend(_month_dummy_trade(year, month, tid))
                    tid += 1
                _write_reduced_month(coin_dir, scratch_dir, sym, year, month, trades)


def _table_all(val_3600: float, val_600: float, ks: tuple[float, ...]) -> dict[float, ThresholdCounts]:
    return {
        k: ThresholdCounts(
            at_3600=((val_3600,) * N_MONTHS,),
            at_600=((val_600,) * N_MONTHS,),
        )
        for k in ks
    }


def test_account_by_hand_ten_signals() -> None:
    """Ten signals across 3 coins covering tie-breaks, invalid posting, s+3599, and s+3600."""
    s0 = LOOK_FIRST_S + 100  # 2023-02 (month 0)
    s_next_m = _utc_ms(2023, 3, 1) // 1000 + 50  # 2023-03 (month 1)
    rows = [
        # Two valid signals at s0: coin 2 (BNB) strength 2.0 beats coin 0 (AAVE) strength 1.5.
        (s0, 0, 0, 1.5, 0.70, True),  # skipped (weaker)
        (s0, 2, 1, 2.0, 0.50, True),  # ORDER #1 (sell BNB, busy until s0+3600)
        # Invalid signal at s0+100 (rule 3 before rule 4 -> no-order, not skipped).
        (s0 + 100, 1, 0, 9.0, 0.73, False),  # no-order
        # Valid signal at s0+3599 (still busy -> skipped).
        (s0 + 3599, 0, 0, 5.0, 0.73, True),  # skipped
        # Valid signal at s0+3600 (exact end -> free -> ORDER #2).
        (s0 + 3600, 1, 0, 1.0, 0.60, True),  # ORDER #2 (buy ADA, busy until s0+7200)
        # Same second s0+3600, same strength, same coin, sell loses to buy.
        (s0 + 3600, 1, 1, 1.0, 0.73, True),  # skipped
        # Two valid signals at s0+7200, equal strength: coin 0 (AAVE) beats coin 1 (ADA).
        (s0 + 7200, 1, 0, 3.0, 0.40, True),  # skipped
        (s0 + 7200, 0, 1, 3.0, 0.40, True),  # ORDER #3 (sell AAVE)
        # One invalid signal in month 1 (2023-03).
        (s_next_m, 0, 0, 2.0, 0.73, False),  # no-order
        # One valid signal in month 1 (2023-03).
        (s_next_m + 10, 2, 0, 1.2, 0.73, True),  # ORDER #4 (buy BNB)
    ]
    assert len(rows) == 10
    sig = _make_signal_arrays(rows)
    cnt = run_account(sig, HOLD_S_LONG)

    assert cnt.signals == 10
    assert cnt.no_order == 2
    assert cnt.skipped == 4
    assert cnt.orders == 4
    assert cnt.buys == 2
    assert cnt.sells == 2
    assert cnt.coin_orders == (1, 1, 2, 0, 0, 0, 0, 0, 0, 0)
    assert cnt.month_signals == (8, 2) + (0,) * 12
    assert cnt.month_orders == (3, 1) + (0,) * 12
    exp = expected_by_month(cnt)
    assert exp[0] == pytest.approx(0.50 + 0.60 + 0.40)
    assert exp[1] == pytest.approx(0.73)
    assert all(v == 0.0 for v in exp[2:])

    slow = _slow_run_account(sig, HOLD_S_LONG)
    assert cnt == slow


def test_account_matches_slow_reference_50_random_lists() -> None:
    """Fast `run_account` equals the slow text-based implementation on 50 random lists."""
    base_s = LOOK_FIRST_S
    span_s = 120 * DAY_S  # spans 2023-02..2023-05
    for trial in range(50):
        rng = np.random.default_rng(68200 + trial)
        n = int(rng.integers(0, 80))
        # Deliberately create collisions in `s`.
        pool_s = rng.integers(base_s, base_s + span_s, size=max(1, n // 2 + 1))
        s_vals = rng.choice(pool_s, size=n, replace=True)
        rows = [
            (
                int(s_vals[i]),
                int(rng.integers(0, 4)),
                int(rng.integers(0, 2)),
                float(rng.choice([1.0, 1.5, 2.0, 3.0])),
                float(rng.uniform(0.0, 0.73)),
                bool(rng.integers(0, 5) != 0),
            )
            for i in range(n)
        ]
        sig = _make_signal_arrays(rows)
        for hold_s in (HOLD_S_LONG, HOLD_S_SHORT):
            assert run_account(sig, hold_s) == _slow_run_account(sig, hold_s)


def test_pick_all_rules() -> None:
    """Check rarest passing, none passing, 10m rule, weak month, idea 8 source drop, and next k."""
    ks3 = IDEAS[3].thresholds  # (1.0, 1.5, 2.0, 3.0, 4.0)

    # 1. Rarest that passes (k=4.0 passes -> next_k is next more frequent: 3.0).
    t_rarest = _table_all(120.0, 150.0, ks3)
    p = pick(3, t_rarest)
    assert p == Pick(idea="3", k=4.0, next_k=3.0, dropped=False, best_at_10m=150.0)

    # 2. Middle k passes (k=2.0 passes, 3.0 and 4.0 fail -> next_k is 1.5; best_at_10m is max of k=2.0 and k=1.5).
    t_mid = _table_all(119.9, 150.0, ks3)
    t_mid[1.0] = ThresholdCounts(((200.0,) * N_MONTHS,), ((200.0,) * N_MONTHS,))
    t_mid[1.5] = ThresholdCounts(((160.0,) * N_MONTHS,), ((180.0,) * N_MONTHS,))
    t_mid[2.0] = ThresholdCounts(((120.0,) * N_MONTHS,), ((150.0,) * N_MONTHS,))
    p = pick(3, t_mid)
    assert p == Pick(idea="3", k=2.0, next_k=1.5, dropped=False, best_at_10m=180.0)

    # 3. None passes at 3600s, both asked k >= 100 at 600s -> pick k=1.0, next_k=1.5 (rarer end).
    t_none = _table_all(105.0, 100.0, ks3)
    p = pick(3, t_none)
    assert p == Pick(idea="3", k=1.0, next_k=1.5, dropped=False, best_at_10m=100.0)

    # 4. One month < 100 at k=1.0 does not drop because the second k (1.5) has 120 in every month.
    t_drop = _table_all(110.0, 120.0, ks3)
    bad_600 = list((120.0,) * N_MONTHS)
    bad_600[7] = 99.9
    t_drop[1.0] = ThresholdCounts(((110.0,) * N_MONTHS,), (tuple(bad_600),))
    p = pick(3, t_drop)
    assert p == Pick(idea="3", k=1.0, next_k=1.5, dropped=False, best_at_10m=120.0)

    # 5. Per-month minimum across settings decides (two complementary settings both fail k=3.0).
    s1 = [200.0] * N_MONTHS
    s2 = [200.0] * N_MONTHS
    s1[4] = 110.0
    s2[9] = 115.0
    t_weak = _table_all(105.0, 140.0, ks3)
    t_weak[3.0] = ThresholdCounts((tuple(s1), tuple(s2)), ((150.0,) * N_MONTHS, (150.0,) * N_MONTHS))
    t_weak[2.0] = ThresholdCounts(((125.0,) * N_MONTHS,), ((150.0,) * N_MONTHS,))
    p = pick(3, t_weak)
    assert p.k == 2.0 and p.next_k == 1.5 and not p.dropped

    # 6. Idea 8 source dropped out overrides its own >= 100 counts.
    ks5 = IDEAS[5].thresholds
    t8 = _table_all(200.0, 200.0, ks5)
    p8 = pick("8-5", t8, source_dropped=True)
    assert p8.dropped is True and p8.k is None and p8.next_k is None

    # 7. Idea 8 source asked with picked_k only: enough at most frequent k=1.0, too few at picked k=3.0.
    t8_k = _table_all(200.0, 200.0, ks5)
    bad_600_k3 = [150.0] * N_MONTHS
    bad_600_k3[2] = 99.9
    t8_k[3.0] = ThresholdCounts(((110.0,) * N_MONTHS,), (tuple(bad_600_k3),))
    p8_drop = pick("8-5", t8_k, picked_k=3.0)
    assert p8_drop == Pick(idea="8-5", k=None, next_k=None, dropped=True, best_at_10m=99.9)
    # When picked_k passes at 10m (even if < 120 at 60m), it keeps picked_k with next_k=None.
    t8_k[3.0] = ThresholdCounts(((105.0,) * N_MONTHS,), ((100.0,) * N_MONTHS,))
    p8_ok = pick("8-5", t8_k, picked_k=3.0)
    assert p8_ok == Pick(idea="8-5", k=3.0, next_k=None, dropped=False, best_at_10m=100.0)


def test_drop_out_asks_each_setting_and_two_thresholds() -> None:
    """Rule 5 asks each setting by itself over the two thresholds step B would run (one for idea 8)."""
    ks3 = IDEAS[3].thresholds  # (1.0, 1.5, 2.0, 3.0, 4.0)
    ks5 = IDEAS[5].thresholds  # (1.0, 1.5, 2.0, 2.5, 3.0)
    base_3600 = (110.0,) * N_MONTHS
    good = (120.0,) * N_MONTHS
    weak_list = list(good)
    weak_list[7] = 99.9
    weak = tuple(weak_list)
    weak_2_list = list(good)
    weak_2_list[2] = 99.9
    weak_2 = tuple(weak_2_list)

    def _tbl(
        ks: tuple[float, ...],
        rows_600: dict[float, tuple[tuple[float, ...], ...]],
        rows_3600: dict[float, tuple[tuple[float, ...], ...]] | None = None,
    ) -> dict[float, ThresholdCounts]:
        return {
            k: ThresholdCounts(
                at_3600=rows_3600[k] if rows_3600 and k in rows_3600 else (base_3600, base_3600),
                at_600=rows_600[k],
            )
            for k in ks
        }

    # 1. One weak setting does not drop the idea when another setting passes at the first k.
    t1 = _tbl(ks3, {1.0: (weak, good), 1.5: (weak, weak), 2.0: (weak, weak), 3.0: (weak, weak), 4.0: (weak, weak)})
    assert pick(3, t1) == Pick(idea="3", k=1.0, next_k=1.5, dropped=False, best_at_10m=120.0)

    # 2. The second k alone keeps the idea when the first k has only weak settings.
    t2 = _tbl(ks3, {1.0: (weak, weak), 1.5: (weak, good), 2.0: (weak, weak), 3.0: (weak, weak), 4.0: (weak, weak)})
    assert pick(3, t2) == Pick(idea="3", k=1.0, next_k=1.5, dropped=False, best_at_10m=120.0)

    # 3. A k outside the two asked by rule 4 does not save the idea.
    t3 = _tbl(ks3, {1.0: (weak, weak), 1.5: (weak, weak), 2.0: (good, good), 3.0: (good, good), 4.0: (good, good)})
    assert pick(3, t3) == Pick(idea="3", k=None, next_k=None, dropped=True, best_at_10m=99.9)

    # 4. Two halves are not one setting: each month has a good setting, no setting passes every month.
    t4 = _tbl(
        ks3,
        {1.0: (weak, weak_2), 1.5: (weak, weak_2), 2.0: (weak, weak), 3.0: (weak, weak), 4.0: (weak, weak)},
    )
    assert pick(3, t4) == Pick(idea="3", k=None, next_k=None, dropped=True, best_at_10m=99.9)

    # 5. The two asked k move with rule 4: k=3.0 reaches 130 so rule 4 asks 3.0 and 2.0 only.
    t5 = _tbl(
        ks3,
        {1.0: (good, good), 1.5: (good, good), 2.0: (weak, weak), 3.0: (weak, weak), 4.0: (good, good)},
        rows_3600={3.0: ((130.0,) * N_MONTHS, (130.0,) * N_MONTHS)},
    )
    assert pick(3, t5) == Pick(idea="3", k=None, next_k=None, dropped=True, best_at_10m=99.9)

    # 6. Idea 8 asks its one k alone: one good setting keeps it, weak at that k drops despite other k.
    t6_keep = _tbl(ks5, {k: (weak, good) if k == 2.0 else (weak, weak) for k in ks5})
    assert pick("8-5", t6_keep, picked_k=2.0) == Pick(idea="8-5", k=2.0, next_k=None, dropped=False, best_at_10m=120.0)
    t6_drop = _tbl(ks5, {k: (weak, weak) if k == 2.0 else (good, good) for k in ks5})
    assert pick("8-5", t6_drop, picked_k=2.0) == Pick(idea="8-5", k=None, next_k=None, dropped=True, best_at_10m=99.9)


def test_format_idea_k_block_uses_per_month_min() -> None:
    """`A <idea> <k> <month>` picks each month's minimum setting; `A-ALL` and `A-COINS` stay overall worst."""
    s1_exp = (50.0,) + (10.0,) * 13
    s2_exp = (5.0,) + (20.0,) * 13
    s1_sig = (100,) + (20,) * 13
    s2_sig = (10,) + (40,) * 13
    s1_ord = (70,) + (15,) * 13
    s2_ord = (8,) + (30,) * 13
    c1 = Count(
        signals=sum(s1_sig),
        no_order=0,
        skipped=0,
        orders=sum(s1_ord),
        buys=sum(s1_ord),
        sells=0,
        coin_orders=(sum(s1_ord),) + (0,) * 9,
        month_signals=s1_sig,
        month_orders=s1_ord,
        month_expected=s1_exp,
    )
    c2 = Count(
        signals=sum(s2_sig),
        no_order=0,
        skipped=0,
        orders=sum(s2_ord),
        buys=0,
        sells=sum(s2_ord),
        coin_orders=(0, sum(s2_ord)) + (0,) * 8,
        month_signals=s2_sig,
        month_orders=s2_ord,
        month_expected=s2_exp,
    )
    block = _format_idea_k_block("3", 1.0, [(1, c1), (2, c2)], [(1, c1), (2, c2)])
    assert block[0] == "A 3 1 2023-02 signals 10 orders 8 expected 5.0"
    assert block[1] == "A 3 1 2023-03 signals 20 orders 15 expected 10.0"
    assert f"signals {c1.signals}" in block[14] and f"buys {c1.buys} sells 0" in block[14]
    assert block[15].startswith(f"A-COINS 3 1 AAVE {c1.orders} ADA 0 ")
    assert block[16] == "A-SUM 3 1 fewest 5.0 middle 10.0 most 10.0 best setting at 10 minutes 10.0"


def test_log_before_run_continues_and_refuses_broken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Log writes all ideas 1..7 lines before reading/account runs, one line per setting with [3600, 600]."""
    log_path = tmp_path / "tries.jsonl"
    specs = setting_specs()
    main_specs = [sp for sp in specs if sp.idea_num != 8]
    signal_groups = {gkey: searchcount_mod.empty_signal_arrays() for gkey, _n, _k, _r in _unique_groups(specs)}

    real_run_account = searchcount_mod.run_account
    calls = 0

    def _boom_on_fifth(sig: SignalArrays, hold_s: int) -> Count:
        nonlocal calls
        calls += 1
        if calls == 5:
            raise RuntimeError("stop mid-run")
        return real_run_account(sig, hold_s)

    monkeypatch.setattr(searchcount_mod, "run_account", _boom_on_fifth)
    with pytest.raises(RuntimeError, match="stop mid-run"):
        _execute_counts_and_log(specs, signal_groups, log_path, 1, "example", "EXAMPLE")

    prefix_bytes = log_path.read_bytes()
    first_lines = prefix_bytes.decode("ascii").splitlines()
    assert len(first_lines) == len(main_specs)
    for expected_no, line in enumerate(first_lines, start=1):
        rec = json.loads(line)
        assert rec["event"] == "count"
        assert rec["number"] == expected_no
        assert rec["mark"] == "A"
        assert rec["part"] == "EXAMPLE"
        assert rec["commit"] == "example"
        assert rec["hold_s"] == [HOLD_S_LONG, HOLD_S_SHORT]
        assert set(rec["code_sha256"].keys()) == {"searchdata", "searchsignals", "searchfunding", "searchcount"}

    # Resume cleanly: prior bytes stay intact, running numbers continue from len(main_specs) + 1.
    monkeypatch.setattr(searchcount_mod, "run_account", real_run_account)
    next_seq = searchcount_mod._prepare_log(log_path)
    assert next_seq == len(main_specs) + 1
    _execute_counts_and_log(specs, signal_groups, log_path, next_seq, "example", "EXAMPLE")

    after_bytes = log_path.read_bytes()
    assert after_bytes.startswith(prefix_bytes)
    all_lines = after_bytes.decode("ascii").splitlines()
    expected_total = len(main_specs) * 2
    assert len(all_lines) == expected_total
    numbers = [json.loads(ln)["number"] for ln in all_lines]
    assert numbers == list(range(1, expected_total + 1))

    # Stop in the middle of reading: all lines of ideas 1 to 7 are already written to the log.
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    data_dir.mkdir()
    funding_dir.mkdir()
    flist = tmp_path / "empty.txt"
    flist.write_text("", encoding="utf-8")
    mid_log = tmp_path / "mid_read.jsonl"

    def _boom_mid_read(*_args: Any, **_kwargs: Any) -> dict[tuple[Any, ...], SignalArrays]:
        raise RuntimeError("stop mid-read")

    with monkeypatch.context() as mp:
        mp.setattr(searchcount_mod, "_collect_from_files", _boom_mid_read)
        with pytest.raises(RuntimeError, match="stop mid-read"):
            run_count(
                data_dir=data_dir,
                funding_dir=funding_dir,
                funding_list=flist,
                log_path=mid_log,
                code_commit="0123456789abcdef",
                stdout=io.StringIO(),
            )
    mid_lines = mid_log.read_text(encoding="ascii").splitlines()
    assert len(mid_lines) == len(main_specs)
    mid_recs = [json.loads(ln) for ln in mid_lines]
    assert {r["idea"] for r in mid_recs} == {"1", "2", "3", "4", "5", "6", "7"}
    assert [r["number"] for r in mid_recs] == list(range(1, len(main_specs) + 1))
    assert all(r["hold_s"] == [HOLD_S_LONG, HOLD_S_SHORT] for r in mid_recs)
    assert all(
        set(r["code_sha256"].keys()) == {"searchdata", "searchsignals", "searchfunding", "searchcount"}
        for r in mid_recs
    )

    # Broken last line is refused.
    broken = tmp_path / "broken.jsonl"
    broken.write_bytes(prefix_bytes + b'{"event": "count", "num')
    with pytest.raises(RefusalError):
        run_example(log_path=broken, stdout=io.StringIO())

    # Log inside --data or --funding is refused.
    for bad_log in (data_dir / "log.jsonl", funding_dir / "log.jsonl"):
        with pytest.raises(RefusalError):
            run_count(
                data_dir=data_dir,
                funding_dir=funding_dir,
                funding_list=flist,
                log_path=bad_log,
                code_commit="0123456789abcdef",
                stdout=io.StringIO(),
            )


def test_print_format_and_tail_invariance(tmp_path: Path) -> None:
    """Every output line matches the plan's exact form, and trades after cutoff change nothing."""
    log_a = tmp_path / "example.jsonl"
    buf_a = io.StringIO()
    run_example(log_path=log_a, stdout=buf_a)
    raw_lines = buf_a.getvalue().splitlines()
    assert len(raw_lines) > 10
    for raw in raw_lines:
        assert raw.startswith("EXAMPLE ")
        body = raw[len("EXAMPLE ") :]
        assert any(pat.fullmatch(body) for pat in _LINE_PATTERNS), f"Unexpected line format: {raw!r}"
    assert raw_lines[0].startswith("EXAMPLE STEP A code example part LOOK 2023-02 to 2024-03")
    assert raw_lines[-1] == "EXAMPLE STEP_A_DONE 0"

    # Two runs on made-up trades differing only in the final hour [end_ms - 3600s, end_ms).
    warm_start_ms = DESIGN_FIRST_MS
    total_days = 32  # 31 look-back + 1 active day (2023-02-01)
    first_ms = warm_start_ms + 31 * DAY_MS
    end_ms = warm_start_ms + total_days * DAY_MS
    cutoff_ms = end_ms - HOLD_S_LONG * 1000
    specs = setting_specs()
    groups = _unique_groups(specs)
    group_labels = {sp.group_key: sp.idea_label for sp in specs}

    ten_trades_map, s0_ten = _make_ten_coin_set(68600, plain=True, n_background=31)
    rich_trades, rich_funding, s0_rich = _make_rich_stream(68200, n_background=31)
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

    def _run_with_tail(
        tail_price: float, tail_bm: bool, log_file: Path
    ) -> tuple[str, dict[tuple[Any, ...], SignalArrays]]:
        buffers = {gkey: _SignalBuffer() for gkey, _n, _k, _r in groups}
        day_iters = []
        n_tail = HOLD_S_LONG // 60
        tail_t_ms = cutoff_ms + np.arange(n_tail, dtype=np.int64) * 60_000
        for c_idx, symbol in enumerate(COINS):
            base_trades = ten_trades_map[symbol] if c_idx < 9 else rich_trades
            next_id = base_trades[-1][0] + 1
            ids = np.concatenate(
                [
                    np.array([tr[0] for tr in base_trades], dtype=np.int64),
                    np.arange(next_id, next_id + n_tail, dtype=np.int64),
                ]
            )
            t_ms = np.concatenate([np.array([tr[1] for tr in base_trades], dtype=np.int64), tail_t_ms])
            price = np.concatenate(
                [
                    np.array([tr[2] for tr in base_trades], dtype=np.float64),
                    np.full(n_tail, tail_price, dtype=np.float64),
                ]
            )
            qty = np.concatenate(
                [
                    np.array([tr[3] for tr in base_trades], dtype=np.float64),
                    np.full(n_tail, 999.0, dtype=np.float64),
                ]
            )
            bm = np.concatenate(
                [
                    np.array([tr[4] for tr in base_trades], dtype=np.bool_),
                    np.full(n_tail, tail_bm, dtype=np.bool_),
                ]
            )
            day_iters.append(
                days_from_chunks(
                    [(ids, t_ms, price, qty, bm)], symbol=symbol, warm_start_ms=warm_start_ms, end_ms=end_ms
                )
            )

        _process_parallel_days(
            day_iters,
            fundings,
            groups,
            buffers,
            first_ms // 1000,
            cutoff_ms // 1000,
        )
        sig_groups = {gkey: b.freeze() for gkey, b in buffers.items()}
        lines, _picks = _execute_counts_and_log(specs, sig_groups, log_file, 1, "abcdef0", "LOOK")
        return "\n".join(lines) + "\n", sig_groups

    out_1, groups_1 = _run_with_tail(123.45, False, tmp_path / "run1.jsonl")
    out_2, groups_2 = _run_with_tail(543.21, True, tmp_path / "run2.jsonl")
    assert out_1 == out_2
    assert set(groups_1.keys()) == set(groups_2.keys())
    buys_by_idea: dict[str, int] = {}
    sells_by_idea: dict[str, int] = {}
    for gkey in groups_1:
        a1 = groups_1[gkey]
        a2 = groups_2[gkey]
        assert np.array_equal(a1.s, a2.s)
        assert np.array_equal(a1.coin, a2.coin)
        assert np.array_equal(a1.side, a2.side)
        assert np.array_equal(a1.strength, a2.strength)
        assert np.array_equal(a1.chance, a2.chance)
        assert np.array_equal(a1.valid, a2.valid)
        label = group_labels[gkey]
        buys_by_idea[label] = buys_by_idea.get(label, 0) + int(np.count_nonzero(a1.side == 0))
        sells_by_idea[label] = sells_by_idea.get(label, 0) + int(np.count_nonzero(a1.side == 1))

    for label in ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1", "8-4"):
        buys = buys_by_idea.get(label, 0)
        sells = sells_by_idea.get(label, 0)
        assert buys >= 1, f"idea {label} held no buy signals"
        assert sells >= 1, f"idea {label} held no sell signals"
        print(f"HELD test_print_format_and_tail_invariance idea {label} buys {buys} sells {sells}")


def test_no_file_from_2024_04_or_later_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither `read_funding` nor `run_count` opens any file from 2024-04 or later."""
    funding_dir = tmp_path / "funding"
    data_dir = tmp_path / "data"
    scratch_dir = tmp_path / "scratch"
    funding_dir.mkdir()
    data_dir.mkdir()
    scratch_dir.mkdir()

    # Create funding through 2024-06 (well past LOOK's end 2024-03).
    flist = _write_funding_tree(funding_dir, COINS, "2024-06")
    # Create all 24 months of minimal trade files.
    _make_24m_trade_tree(data_dir, scratch_dir, {})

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

    hashes = load_funding_hashes(flist)
    _fh = read_funding(funding_dir, "BTCUSDT", "2024-03", hashes)
    run_count(
        data_dir=data_dir,
        funding_dir=funding_dir,
        funding_list=flist,
        log_path=tmp_path / "tries.jsonl",
        code_commit="0123456789abcdef",
        stdout=io.StringIO(),
    )

    later_re = re.compile(r"2024-(?:0[4-9]|1[0-2])|2025-")
    bad = [p for p in opened if later_re.search(Path(p).name)]
    assert bad == []


def test_funding_header_no_header_and_refusals(tmp_path: Path) -> None:
    """Funding reader handles header/no-header and refuses every invalid case."""
    sym = "BTCUSDT"
    t0 = _utc_ms(2023, 1, 1)
    t1 = t0 + 8 * 3_600_000
    t2 = t1 + 8 * 3_600_000

    # Valid with header.
    f_hdr = tmp_path / "hdr"
    z_name = f"{sym}-fundingRate-2023-01.zip"
    sha_hdr = _write_zip_and_sha(
        f_hdr / sym / z_name,
        f"{sym}-fundingRate-2023-01.csv",
        _write_funding_csv([(t0, 8, "0.0001"), (t1, 8, "-0.00025")], with_header=True),
    )
    fh = read_funding(f_hdr, sym, "2023-01", {z_name: sha_hdr})
    assert fh.times_ms.tolist() == [t0, t1]
    assert fh.rates.tolist() == pytest.approx([0.0001, -0.00025])

    # Valid without header (plus timestamp exactly at month_end + 1000 ms).
    t_end = _utc_ms(2023, 2, 1) + 1000
    f_nohdr = tmp_path / "nohdr"
    sha_nohdr = _write_zip_and_sha(
        f_nohdr / sym / z_name,
        f"{sym}-fundingRate-2023-01.csv",
        _write_funding_csv([(t0, 8, "0.0001"), (t_end, 8, "0.0")], with_header=False),
    )
    fh2 = read_funding(f_nohdr, sym, "2023-01", {z_name: sha_nohdr})
    assert fh2.times_ms.tolist() == [t0, t_end]

    # Refusal: missing from hash list.
    with pytest.raises(FundingError, match=z_name):
        read_funding(f_hdr, sym, "2023-01", {})

    # Refusal: wrong hash.
    with pytest.raises(FundingError, match="sha256 mismatch"):
        read_funding(f_hdr, sym, "2023-01", {z_name: "0" * 64})

    # Refusal: missing month.
    with pytest.raises(FundingError, match="2023-02"):
        read_funding(f_hdr, sym, "2023-02", {z_name: sha_hdr, f"{sym}-fundingRate-2023-02.zip": "a" * 64})

    # Refusal: more than one zip entry.
    f_multi = tmp_path / "multi"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.csv", _write_funding_csv([(t0, 8, "0.0001")], with_header=True))
        zf.writestr("b.csv", _write_funding_csv([(t1, 8, "0.0001")], with_header=True))
    raw_multi = buf.getvalue()
    (f_multi / sym).mkdir(parents=True)
    (f_multi / sym / z_name).write_bytes(raw_multi)
    with pytest.raises(FundingError, match="1 zip entry"):
        read_funding(f_multi, sym, "2023-01", {z_name: hashlib.sha256(raw_multi).hexdigest()})

    # Refusal: time before month.
    f_before = tmp_path / "before"
    sha_b = _write_zip_and_sha(
        f_before / sym / z_name,
        "c.csv",
        _write_funding_csv([(t0 - 1, 8, "0.0001")], with_header=True),
    )
    with pytest.raises(FundingError, match="outside month"):
        read_funding(f_before, sym, "2023-01", {z_name: sha_b})

    # Refusal: time more than 1,000 ms after month end.
    f_after = tmp_path / "after"
    sha_a = _write_zip_and_sha(
        f_after / sym / z_name,
        "c.csv",
        _write_funding_csv([(_utc_ms(2023, 2, 1) + 1001, 8, "0.0001")], with_header=True),
    )
    with pytest.raises(FundingError, match="outside month"):
        read_funding(f_after, sym, "2023-01", {z_name: sha_a})

    # Refusal: non-rising times within a month.
    f_nonrise = tmp_path / "nonrise"
    sha_nr = _write_zip_and_sha(
        f_nonrise / sym / z_name,
        "c.csv",
        _write_funding_csv([(t2, 8, "0.0001"), (t1, 8, "0.0001")], with_header=True),
    )
    with pytest.raises(FundingError, match="does not rise"):
        read_funding(f_nonrise, sym, "2023-01", {z_name: sha_nr})

    # Refusal: non-rising times across month boundary (month 1 ends +500 ms, month 2 starts +200 ms).
    f_xmon = tmp_path / "xmon"
    z2_name = f"{sym}-fundingRate-2023-02.zip"
    m_border = _utc_ms(2023, 2, 1)
    sha_x1 = _write_zip_and_sha(
        f_xmon / sym / z_name,
        "c1.csv",
        _write_funding_csv([(t0, 8, "0.0001"), (m_border + 500, 8, "0.0001")], with_header=True),
    )
    sha_x2 = _write_zip_and_sha(
        f_xmon / sym / z2_name,
        "c2.csv",
        _write_funding_csv([(m_border + 200, 8, "0.0001")], with_header=True),
    )
    with pytest.raises(FundingError, match="does not rise"):
        read_funding(f_xmon, sym, "2023-02", {z_name: sha_x1, z2_name: sha_x2})

    # Refusal: malformed hash list line.
    bad_list = tmp_path / "bad-hashes.txt"
    bad_list.write_text("not-a-sha  archive/file.zip\n", encoding="utf-8")
    with pytest.raises(FundingError, match="malformed"):
        load_funding_hashes(bad_list)


def test_funding_short_rates_equal_their_plain_forms(tmp_path: Path) -> None:
    """Short funding rate forms match their plain decimal forms and exact values."""
    sym = "BTCUSDT"
    z_name = f"{sym}-fundingRate-2023-01.zip"
    t0 = _utc_ms(2023, 1, 1)
    pairs = [
        ("1e-05", "0.00001", 1 / 100_000),
        ("1E-5", "0.00001", 1 / 100_000),
        ("-2.5e-06", "-0.0000025", -25 / 10_000_000),
        ("0E-8", "0.00000000", 0.0),
        ("9.75e-05", "0.0000975", 975 / 10_000_000),
        ("-7e-5", "-0.00007", -7 / 100_000),
        ("1.2e+1", "12", 12.0),
        ("5e0", "5", 5.0),
    ]
    short_rows = [(t0 + i * 8 * 3_600_000, 8, short) for i, (short, _plain, _val) in enumerate(pairs)]
    plain_rows = [(t0 + i * 8 * 3_600_000, 8, plain) for i, (_short, plain, _val) in enumerate(pairs)]
    expected = [val for _short, _plain, val in pairs]

    f_short = tmp_path / "short"
    sha_short = _write_zip_and_sha(
        f_short / sym / z_name,
        f"{sym}-fundingRate-2023-01.csv",
        _write_funding_csv(short_rows, with_header=True),
    )
    f_plain = tmp_path / "plain"
    sha_plain = _write_zip_and_sha(
        f_plain / sym / z_name,
        f"{sym}-fundingRate-2023-01.csv",
        _write_funding_csv(plain_rows, with_header=True),
    )

    fh_short = read_funding(f_short, sym, "2023-01", {z_name: sha_short})
    fh_plain = read_funding(f_plain, sym, "2023-01", {z_name: sha_plain})
    assert fh_short.rates.tolist() == expected
    assert fh_plain.rates.tolist() == expected


def test_funding_other_rate_forms_are_refused(tmp_path: Path) -> None:
    """Every funding rate outside plain decimal and the short exponent form is refused."""
    sym = "BTCUSDT"
    z_name = f"{sym}-fundingRate-2023-01.zip"
    t0 = _utc_ms(2023, 1, 1)
    bad_forms = [
        "1e-005x",
        "1e-005",
        "1e-5x",
        "12e-5",
        "e-5",
        "-e-5",
        "1.e-5",
        ".5e-5",
        "1e",
        "1e-",
        "+1e-5",
        "1e-5.0",
        "1 e-5",
        "1e--5",
        "0x1",
        "nan",
        "inf",
        "-inf",
        "1.",
        ".5",
        "",
    ]
    for i, raw_rate in enumerate(bad_forms):
        folder = tmp_path / f"form-{i}"
        sha = _write_zip_and_sha(
            folder / sym / z_name,
            f"{sym}-fundingRate-2023-01.csv",
            _write_funding_csv([(t0, 8, raw_rate)], with_header=True),
        )
        with pytest.raises(FundingError, match="neither a plain decimal"):
            read_funding(folder, sym, "2023-01", {z_name: sha})


def test_funding_short_rate_decides_idea7_rank(tmp_path: Path) -> None:
    """Short funding rates feed into idea 7's 91-rate rank with exact float equality to plain forms."""
    sym = "BTCUSDT"
    s0 = DESIGN_FIRST_MS // 1000 + 40 * DAY_S
    s = s0 + 1000
    day = _blank_day(start_s=s0, u={120: 10.0, 300: 10.0, 600: 10.0, 900: 10.0, 3600: 20.0})
    i = s - day.base_s
    day.last_price[: i - 1] = 100.00
    day.last_price[i - 1 :] = 99.80
    day.last_buy_price[:] = 99.81
    day.last_sell_price[:] = 99.80
    day.last_buy_rt[:] = (s - 1) * 1000
    day.last_sell_rt[:] = (s - 1) * 1000

    feb_start_ms = _utc_ms(2023, 2, 1)
    z1_name = f"{sym}-fundingRate-2023-01.zip"
    z2_name = f"{sym}-fundingRate-2023-02.zip"

    def load_case(one: str) -> FundingHistory:
        rates = [one if k == 40 else "0.00005" for k in range(80)] + ["0.00005"] + ["0.0001"] * 9 + ["1e-04"]
        assert len(rates) == 91
        rows = [((s - 10 - (90 - k) * 28_800) * 1000, 8, rates[k]) for k in range(91)]
        jan_rows = [row for row in rows if row[0] < feb_start_ms]
        feb_rows = [row for row in rows if row[0] >= feb_start_ms]
        assert len(jan_rows) == 63
        assert len(feb_rows) == 28

        folder = tmp_path / one
        sha1 = _write_zip_and_sha(
            folder / sym / z1_name,
            f"{sym}-fundingRate-2023-01.csv",
            _write_funding_csv(jan_rows, with_header=True),
        )
        sha2 = _write_zip_and_sha(
            folder / sym / z2_name,
            f"{sym}-fundingRate-2023-02.csv",
            _write_funding_csv(feb_rows, with_header=True),
        )
        return read_funding(folder, sym, "2023-02", {z1_name: sha1, z2_name: sha2})

    hist_short = load_case("9e-05")
    hist_plain = load_case("0.00009")
    hist_equal = load_case("1e-04")

    got_short = [sig for sig in signals(day, 7, 1.0, (0.10, 1.0), others=hist_short) if sig.s == s]
    got_plain = [sig for sig in signals(day, 7, 1.0, (0.10, 1.0), others=hist_plain) if sig.s == s]
    got_equal = [sig for sig in signals(day, 7, 1.0, (0.10, 1.0), others=hist_equal) if sig.s == s]

    assert len(got_short) == 1 and got_short[0].side == "sell"
    assert len(got_plain) == 1 and got_plain[0].side == "sell"
    assert hist_short.rates.tolist() == hist_plain.rates.tolist()
    assert len(got_equal) == 0


def test_full_cli_run_matches_slow_account(tmp_path: Path) -> None:
    """End-to-end CLI `count` over 24 months of reduced files matches the slow account."""
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    scratch_dir = tmp_path / "scratch"
    data_dir.mkdir()
    funding_dir.mkdir()
    scratch_dir.mkdir()

    active_seeds = {"AAVEUSDT": 68400, "BTCUSDT": 68401}
    _make_24m_trade_tree(data_dir, scratch_dir, active_seeds)
    flist = _write_funding_tree(funding_dir, COINS, "2024-03")
    log_path = tmp_path / "tries.jsonl"

    env = {**os.environ, "PYTHONPATH": str(_PY_ROOT)}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "horizon.st1.searchcount",
            "count",
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(flist),
            "--log",
            str(log_path),
            "--code-commit",
            "0123456789abcdef",
        ],
        cwd=str(_PY_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""

    lines = proc.stdout.splitlines()
    for line in lines:
        assert any(pat.fullmatch(line) for pat in _LINE_PATTERNS), f"Unexpected CLI line: {line!r}"
    assert lines[0] == "STEP A code 0123456789abcdef part LOOK 2023-02 to 2024-03"
    assert lines[-1] == "STEP_A_DONE 0"

    # Verify log has one line per setting with [3600, 600]; 8 settings per active idea 8 source; 8-4 iff 8-1 dropped.
    specs = setting_specs()
    main_specs = [sp for sp in specs if sp.idea_num != 8]
    log_lines = log_path.read_text(encoding="ascii").splitlines()
    logged_recs = [json.loads(ln) for ln in log_lines]
    logged_ideas = {r["idea"] for r in logged_recs}
    assert all(r["hold_s"] == [HOLD_S_LONG, HOLD_S_SHORT] for r in logged_recs)
    line_8_1 = [ln for ln in lines if ln.startswith("A-PICK 8-1 ")]
    assert len(line_8_1) == 1
    expected_log_lines = len(main_specs)
    for src_lbl in ("5", "1"):
        if [ln for ln in lines if ln.startswith(f"A-PICK {src_lbl} ")][0] != f"A-PICK {src_lbl} DROPPED":
            expected_log_lines += 8
    if line_8_1[0] == "A-PICK 8-1 DROPPED":
        if [ln for ln in lines if ln.startswith("A-PICK 4 ")][0] != "A-PICK 4 DROPPED":
            expected_log_lines += 8
            assert "8-4" in logged_ideas
        else:
            assert "8-4" not in logged_ideas
    else:
        assert "8-4" not in logged_ideas
    assert len(log_lines) == expected_log_lines

    # Independently check printed A-ALL, A-COINS, and A-SUM for idea 3 k=1.0 using the slow account.
    hashes = load_funding_hashes(flist)
    k_check = 1.0
    slow_by_w_3600: dict[int, Count] = {}
    slow_by_w_600: dict[int, Count] = {}
    for w_val in (120, 600):
        slow_rows: list[tuple[int, int, int, float, float, bool]] = []
        for sym in active_seeds:
            c_idx = COINS.index(sym)
            for day in searchcount_mod.days(data_dir / sym, sym, LOOK):
                if day.start_s < LOOK_FIRST_S:
                    continue
                feats = features(day)
                for sig in signals(day, 3, k_check, (w_val, 1.0), others=None, feats=feats):
                    if LOOK_FIRST_S <= sig.s < searchcount_mod.LOOK_LAST_S:
                        slow_rows.append(
                            (
                                sig.s,
                                c_idx,
                                0 if sig.side == "buy" else 1,
                                sig.strength,
                                fill_chance(sig, day),
                                posting_valid(day, sig.s),
                            )
                        )
        arr_w = _make_signal_arrays(slow_rows)
        slow_by_w_3600[w_val] = _slow_run_account(arr_w, HOLD_S_LONG)
        slow_by_w_600[w_val] = _slow_run_account(arr_w, HOLD_S_SHORT)
        assert slow_by_w_3600[w_val].signals >= 10, f"window {w_val} had only {slow_by_w_3600[w_val].signals} signals"
        assert slow_by_w_3600[w_val].orders >= 1, f"window {w_val} had no orders at 3600 s"
        print(
            f"HELD test_full_cli_run_matches_slow_account window {w_val} "
            f"signals {slow_by_w_3600[w_val].signals} orders {slow_by_w_3600[w_val].orders}"
        )

    entries_3600 = [
        (1, slow_by_w_3600[120]),
        (2, slow_by_w_3600[120]),
        (3, slow_by_w_3600[600]),
        (4, slow_by_w_3600[600]),
    ]
    entries_600 = [
        (1, slow_by_w_600[120]),
        (2, slow_by_w_600[120]),
        (3, slow_by_w_600[600]),
        (4, slow_by_w_600[600]),
    ]
    _w_no, worst = min(entries_3600, key=lambda item: (sum(item[1].month_expected), item[0]))
    assert worst.orders >= 1, "printed worst setting had no orders at 3600 s"
    exp_a_all = (
        f"A-ALL 3 1 signals {worst.signals} no-order {worst.no_order} skipped {worst.skipped} "
        f"orders {worst.orders} buys {worst.buys} sells {worst.sells}"
    )
    exp_a_coins = "A-COINS 3 1 " + " ".join(f"{sym[:-4]} {c}" for sym, c in zip(COINS, worst.coin_orders, strict=True))
    min_3600 = sorted(min(cnt.month_expected[m] for _s, cnt in entries_3600) for m in range(N_MONTHS))
    best_10m = max(min(cnt.month_expected) for _s, cnt in entries_600)
    exp_a_sum = (
        f"A-SUM 3 1 fewest {min_3600[0]:.1f} middle {0.5 * (min_3600[6] + min_3600[7]):.1f} "
        f"most {min_3600[-1]:.1f} best setting at 10 minutes {best_10m:.1f}"
    )
    assert [ln for ln in lines if ln.startswith("A-ALL 3 1 ")] == [exp_a_all]
    assert [ln for ln in lines if ln.startswith("A-COINS 3 1 ")] == [exp_a_coins]
    assert [ln for ln in lines if ln.startswith("A-SUM 3 1 ")] == [exp_a_sum]
    for m_idx, month in enumerate(MONTHS):
        _msno, m_worst = min(entries_3600, key=lambda item: (item[1].month_expected[m_idx], item[0]))
        exp_m = (
            f"A 3 1 {month} signals {m_worst.month_signals[m_idx]} "
            f"orders {m_worst.month_orders[m_idx]} expected {m_worst.month_expected[m_idx]:.1f}"
        )
        assert [ln for ln in lines if ln.startswith(f"A 3 1 {month} ")] == [exp_m]

    # Strict equality check on all unique signal groups via direct helper.
    groups = _unique_groups(specs)
    buffers = {gkey: _SignalBuffer() for gkey, _n, _k, _r in groups}
    all_fundings = [read_funding(funding_dir, sym, "2024-03", hashes) for sym in COINS]
    all_day_iters = [searchcount_mod.days(data_dir / sym, sym, LOOK) for sym in COINS]
    _process_parallel_days(
        all_day_iters,
        all_fundings,
        groups,
        buffers,
        LOOK_FIRST_S,
        searchcount_mod.LOOK_LAST_S,
    )
    for buf in buffers.values():
        arr = buf.freeze()
        assert run_account(arr, HOLD_S_LONG) == _slow_run_account(arr, HOLD_S_LONG)
        assert run_account(arr, HOLD_S_SHORT) == _slow_run_account(arr, HOLD_S_SHORT)


def _single_coin_days(
    day_iter: Any,
    coin_idx: int,
    funding: FundingHistory,
    groups: Sequence[tuple[tuple[Any, ...], int, float, tuple[Any, ...]]],
    buffers: dict[tuple[Any, ...], _SignalBuffer],
    active_first_s: int,
    active_end_s: int,
) -> None:
    """Test helper running single-coin ideas 3..7 (no cross-coin data) against `_process_parallel_days`."""
    for day in day_iter:
        if day.start_s < active_first_s:
            continue
        if day.start_s >= active_end_s:
            break
        feats = features(day)
        valid_cache: dict[int, bool] = {}
        for gkey, idea_num, k_val, rep_choice in groups:
            others = funding if idea_num == 7 else None
            sigs = signals(day, idea_num, k_val, rep_choice, others=others, feats=feats)
            if not sigs:
                continue
            buf = buffers[gkey]
            for sig in sigs:
                sec = sig.s
                if sec < active_first_s or sec >= active_end_s:
                    continue
                is_valid = valid_cache.get(sec)
                if is_valid is None:
                    is_valid = posting_valid(day, sec)
                    valid_cache[sec] = is_valid
                side_code = 0 if sig.side == "buy" else 1
                chance = fill_chance(sig, day)
                buf.append(sec, coin_idx, side_code, sig.strength, chance, is_valid)


def test_parallel_reading_matches_single_coin_for_ideas_3_to_7() -> None:
    """Side-by-side ten-coin reading gives the exact same signals for ideas 3..7 as one coin alone."""
    warm_start_ms = DESIGN_FIRST_MS
    total_days = 33  # 31 look-back + 2 active days
    first_ms = warm_start_ms + 31 * DAY_MS
    end_ms = warm_start_ms + total_days * DAY_MS
    active_first_s = first_ms // 1000
    active_end_s = (end_ms // 1000) - HOLD_S_LONG

    specs = setting_specs()
    groups = _unique_groups(specs)
    single_groups = [g for g in groups if g[1] in (3, 4, 5, 6, 7)]

    fundings = [searchcount_mod._example_funding(c_idx, warm_start_ms, end_ms) for c_idx in range(N_COINS)]

    buf_parallel = {gkey: _SignalBuffer() for gkey, _n, _k, _r in groups}
    day_iters = [
        days_from_chunks(
            searchcount_mod._example_coin_chunks(c_idx, warm_start_ms, total_days),
            symbol=symbol,
            warm_start_ms=warm_start_ms,
            end_ms=end_ms,
        )
        for c_idx, symbol in enumerate(COINS)
    ]
    _process_parallel_days(day_iters, fundings, groups, buf_parallel, active_first_s, active_end_s)

    buf_single = {gkey: _SignalBuffer() for gkey, _n, _k, _r in single_groups}
    for c_idx, symbol in enumerate(COINS):
        _single_coin_days(
            days_from_chunks(
                searchcount_mod._example_coin_chunks(c_idx, warm_start_ms, total_days),
                symbol=symbol,
                warm_start_ms=warm_start_ms,
                end_ms=end_ms,
            ),
            c_idx,
            fundings[c_idx],
            single_groups,
            buf_single,
            active_first_s,
            active_end_s,
        )

    total_signals = 0
    for gkey, _n, _k, _r in single_groups:
        pa = buf_parallel[gkey].freeze()
        sa = buf_single[gkey].freeze()
        p_ord = np.lexsort((pa.side, pa.coin, -pa.strength, pa.s))
        s_ord = np.lexsort((sa.side, sa.coin, -sa.strength, sa.s))
        assert np.array_equal(pa.s[p_ord], sa.s[s_ord])
        assert np.array_equal(pa.coin[p_ord], sa.coin[s_ord])
        assert np.array_equal(pa.side[p_ord], sa.side[s_ord])
        assert np.array_equal(pa.strength[p_ord], sa.strength[s_ord])
        assert np.array_equal(pa.chance[p_ord], sa.chance[s_ord])
        assert np.array_equal(pa.valid[p_ord], sa.valid[s_ord])
        total_signals += len(pa.s)
    assert total_signals >= 1_000


def _uniform_month_signals(per_month: int) -> SignalArrays:
    """Build `per_month` non-overlapping valid touch signals (chance 0.73) in each of the 14 LOOK months."""
    if per_month <= 0:
        return searchcount_mod.empty_signal_arrays()
    rows: list[tuple[int, int, int, float, float, bool]] = []
    for m_start, _m_end in searchcount_mod._MONTH_BOUNDS_S:
        for i in range(per_month):
            rows.append((m_start + 100 + i * HOLD_S_LONG, 0, 0, 2.0, 0.73, True))
    return _make_signal_arrays(rows)


def _month_signals(per_month: Sequence[int], *, pairs: bool = False) -> SignalArrays:
    """Build valid touch signals (chance 0.73), `per_month[m]` of them in LOOK month `m`, one hour apart.

    With `pairs` each of them becomes two signals 1800 s apart and the pairs begin 7200 s apart. An account taken
    for 3600 s then orders once a pair, one taken for 600 s twice.
    """
    rows: list[tuple[int, int, int, float, float, bool]] = []
    for (m_start, _m_end), number in zip(searchcount_mod._MONTH_BOUNDS_S, per_month, strict=True):
        for i in range(number):
            if pairs:
                first = m_start + 100 + i * 2 * HOLD_S_LONG
                rows.append((first, 0, 0, 2.0, 0.73, True))
                rows.append((first + HOLD_S_LONG // 2, 0, 0, 2.0, 0.73, True))
            else:
                rows.append((m_start + 100 + i * HOLD_S_LONG, 0, 0, 2.0, 0.73, True))
    return _make_signal_arrays(rows)


def _groups_with_counts(
    specs: tuple[Any, ...],
    counts_by_label: dict[str, int],
) -> dict[tuple[Any, ...], SignalArrays]:
    by_label = {lbl: _uniform_month_signals(cnt) for lbl, cnt in counts_by_label.items()}
    out: dict[tuple[Any, ...], SignalArrays] = {}
    for sp in specs:
        if sp.group_key not in out:
            out[sp.group_key] = by_label.get(sp.idea_label, searchcount_mod.empty_signal_arrays())
    return out


def test_idea8_stand_in_cases(tmp_path: Path) -> None:
    """Stand-in 8-4 runs/logs/prints iff source 1 drops out, and drops out cleanly when weak."""
    specs = setting_specs()
    # 170 signals/month * 0.73 = 124.1 >= 120 (stays); 130 * 0.73 = 94.9 < 100 (drops).
    strong = 170
    weak = 130

    # Case 1: source 1 stays -> no line of 8-4 in print, no log line of 8-4.
    log_stay = tmp_path / "stay.jsonl"
    sig_stay = _groups_with_counts(specs, {"1": strong, "8-1": strong, "4": strong, "8-4": strong})
    lines_stay, picks_stay = _execute_counts_and_log(specs, sig_stay, log_stay, 1, "abcdef0", "LOOK")
    logged_stay = {json.loads(ln)["idea"] for ln in log_stay.read_text(encoding="ascii").splitlines()}
    assert picks_stay["8-1"].dropped is False
    assert "8-4" not in picks_stay
    assert "8-4" not in logged_stay
    assert not any(" 8-4 " in ln for ln in lines_stay)

    # Case 2: idea 1 stays, 8-1 drops by count -> 8-4 runs, logs, and prints.
    log_cnt = tmp_path / "drop_count.jsonl"
    sig_cnt = _groups_with_counts(specs, {"1": strong, "8-1": weak, "4": strong, "8-4": strong})
    lines_cnt, picks_cnt = _execute_counts_and_log(specs, sig_cnt, log_cnt, 1, "abcdef0", "LOOK")
    logged_cnt = {json.loads(ln)["idea"] for ln in log_cnt.read_text(encoding="ascii").splitlines()}
    assert picks_cnt["1"].dropped is False
    assert picks_cnt["8-1"].dropped is True
    assert picks_cnt["8-4"].dropped is False
    assert "8-4" in logged_cnt
    assert "A-PICK 8-1 DROPPED" in lines_cnt
    assert any(ln.startswith("A-PICK 8-4 k ") and " next " not in ln for ln in lines_cnt)

    # Case 3: idea 1 drops -> 8-1 drops with it -> 8-4 runs, logs, and prints.
    log_i1 = tmp_path / "drop_i1.jsonl"
    sig_i1 = _groups_with_counts(specs, {"1": weak, "8-1": strong, "4": strong, "8-4": strong})
    lines_i1, picks_i1 = _execute_counts_and_log(specs, sig_i1, log_i1, 1, "abcdef0", "LOOK")
    logged_i1 = {json.loads(ln)["idea"] for ln in log_i1.read_text(encoding="ascii").splitlines()}
    assert picks_i1["1"].dropped is True
    assert picks_i1["8-1"].dropped is True
    assert picks_i1["8-4"].dropped is False
    assert "8-4" in logged_i1
    assert "A-PICK 8-1 DROPPED" in lines_i1
    assert any(ln.startswith("A-PICK 8-4 k ") and " next " not in ln for ln in lines_i1)

    # Case 4: source 4 drops out too (by count and with idea 4).
    log_both = tmp_path / "drop_both.jsonl"
    sig_both = _groups_with_counts(specs, {"1": weak, "8-1": strong, "4": strong, "8-4": weak})
    lines_both, picks_both = _execute_counts_and_log(specs, sig_both, log_both, 1, "abcdef0", "LOOK")
    logged_both = {json.loads(ln)["idea"] for ln in log_both.read_text(encoding="ascii").splitlines()}
    assert picks_both["8-1"].dropped is True
    assert picks_both["8-4"].dropped is True
    assert "8-4" in logged_both
    assert "A-PICK 8-4 DROPPED" in lines_both

    # Case 4b: source 4 drops out with idea 4.
    log_i4 = tmp_path / "drop_i4.jsonl"
    sig_i4 = _groups_with_counts(specs, {"1": weak, "8-1": strong, "4": weak, "8-4": strong})
    lines_i4, picks_i4 = _execute_counts_and_log(specs, sig_i4, log_i4, 1, "abcdef0", "LOOK")
    assert picks_i4["4"].dropped is True
    assert picks_i4["8-4"].dropped is True
    assert "A-PICK 8-4 DROPPED" in lines_i4

    # Case 5: idea 1 stays by its second k alone (k=4 has 102.2), while 8-1 drops at its first k (k=3 has 94.9).
    log_second = tmp_path / "keep_second_k.jsonl"
    mid = 140
    sig_weak = _uniform_month_signals(weak)
    sig_mid = _uniform_month_signals(mid)
    sig_strong = _uniform_month_signals(strong)
    sig_empty = searchcount_mod.empty_signal_arrays()
    sig_second: dict[tuple[Any, ...], SignalArrays] = {}
    for sp in specs:
        if sp.group_key in sig_second:
            continue
        if sp.idea_label == "1":
            sig_second[sp.group_key] = sig_mid if sp.k == 4.0 else sig_weak
        elif sp.idea_label == "8-1":
            sig_second[sp.group_key] = sig_weak
        elif sp.idea_label in ("4", "8-4"):
            sig_second[sp.group_key] = sig_strong
        else:
            sig_second[sp.group_key] = sig_empty
    lines_second, picks_second = _execute_counts_and_log(specs, sig_second, log_second, 1, "abcdef0", "LOOK")
    logged_second = {json.loads(ln)["idea"] for ln in log_second.read_text(encoding="ascii").splitlines()}
    assert picks_second["1"].idea == "1"
    assert picks_second["1"].k == 3.0
    assert picks_second["1"].next_k == 4.0
    assert picks_second["1"].dropped is False
    assert picks_second["1"].best_at_10m == pytest.approx(102.2)
    assert picks_second["8-1"].dropped is True
    assert picks_second["8-4"].dropped is False
    assert "8-4" in logged_second
    assert "A-PICK 1 k 3 next 4" in lines_second
    assert "A-PICK 8-1 DROPPED" in lines_second
    assert any(ln.startswith("A-PICK 8-4 k ") and " next " not in ln for ln in lines_second)
    assert not any(ln.startswith("A-OTHER 1 ") for ln in lines_second)
    assert not any(ln.startswith("A-OTHER 8") for ln in lines_second)

    # Verify --coin option is gone from the `time` subcommand.
    parser = _build_parser()
    with pytest.raises(RefusalError):
        parser.parse_args(
            ["time", "--data", "d", "--funding", "f", "--funding-list", "l", "--coin", "BTCUSDT", "--month", "2023-02"]
        )


def test_other_thresholds_are_named_when_an_idea_drops(tmp_path: Path) -> None:
    """A dropped idea names each setting at an unasked k that has 100 at 10 minutes, just before its A-PICK line.

    Idea 4 stays by its counts at 10 minutes alone, at 60 minutes it has half of them.
    """
    specs = setting_specs()
    c_130 = (130,) * N_MONTHS
    c_140_m7 = tuple(130 if m == 7 else 140 for m in range(N_MONTHS))
    c_140_m2 = tuple(130 if m == 2 else 140 for m in range(N_MONTHS))
    sig_130 = _month_signals(c_130)
    by_group: dict[tuple[Any, ...], SignalArrays] = {
        (3, 1.0, 120): sig_130,
        (3, 1.0, 600): sig_130,
        (3, 1.5, 120): sig_130,
        (3, 1.5, 600): sig_130,
        (3, 2.0, 120): _month_signals((70,) * N_MONTHS, pairs=True),
        (3, 2.0, 600): _month_signals((75,) * N_MONTHS, pairs=True),
        (3, 3.0, 120): _month_signals(c_140_m7),
        (3, 3.0, 600): _month_signals(c_140_m2),
        (3, 4.0, 120): sig_130,
        (3, 4.0, 600): _month_signals((80,) * N_MONTHS, pairs=True),
    }
    assert set(by_group) == {sp.group_key for sp in specs if sp.idea_label == "3"}

    sig_90_pairs = _month_signals((90,) * N_MONTHS, pairs=True)
    sig_170 = _uniform_month_signals(170)
    signal_groups: dict[tuple[Any, ...], SignalArrays] = {}
    for sp in specs:
        if sp.group_key in signal_groups:
            continue
        if sp.idea_label == "3":
            signal_groups[sp.group_key] = by_group[sp.group_key]
        elif sp.idea_label == "4":
            signal_groups[sp.group_key] = sig_90_pairs
        else:
            signal_groups[sp.group_key] = sig_170

    lines, picks = _execute_counts_and_log(specs, signal_groups, tmp_path / "other.jsonl", 1, "abcdef0", "LOOK")
    for ln in lines:
        assert any(pat.fullmatch(ln) for pat in _LINE_PATTERNS), f"Unexpected line format: {ln!r}"
    assert picks["3"].dropped is True
    assert picks["3"].best_at_10m == pytest.approx(94.9)

    expected_other_3 = [
        "A-OTHER 3 2 setting 1 fewest at 10 minutes 102.2",
        "A-OTHER 3 2 setting 2 fewest at 10 minutes 102.2",
        "A-OTHER 3 2 setting 3 fewest at 10 minutes 109.5",
        "A-OTHER 3 2 setting 4 fewest at 10 minutes 109.5",
        "A-OTHER 3 4 setting 3 fewest at 10 minutes 116.8",
        "A-OTHER 3 4 setting 4 fewest at 10 minutes 116.8",
    ]
    assert [ln for ln in lines if ln.startswith("A-OTHER 3 ")] == expected_other_3
    assert [ln for ln in lines if ln.startswith("A-OTHER ")] == expected_other_3
    pick3_idx = lines.index("A-PICK 3 DROPPED")
    assert lines[pick3_idx - len(expected_other_3) : pick3_idx] == expected_other_3

    ks4 = IDEAS[4].thresholds
    assert picks["4"].k == ks4[0] and picks["4"].next_k == ks4[1]
    assert picks["4"].dropped is False
    assert picks["4"].best_at_10m == pytest.approx(131.4)
    assert "A-PICK 4 k 0.1 next 0.15" in lines
    for k_s in ("0.1", "0.15", "0.2", "0.3", "0.4"):
        assert f"A-SUM 4 {k_s} fewest 65.7 middle 65.7 most 65.7 best setting at 10 minutes 131.4" in lines


def test_example_picks_shows_every_kind(tmp_path: Path) -> None:
    """`example-picks` exercises every kind of pick and prints/logs the hand-worked lines."""
    log_path = tmp_path / "example_picks.jsonl"
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    rc = searchcount_mod.main(["example-picks", "--log", str(log_path)], stdout=out_buf, stderr=err_buf)
    assert rc == 0
    assert err_buf.getvalue() == ""

    raw_lines = out_buf.getvalue().splitlines()
    assert len(raw_lines) > 10
    bodies: list[str] = []
    for raw in raw_lines:
        assert raw.startswith("EXAMPLE ")
        body = raw[len("EXAMPLE ") :]
        assert any(pat.fullmatch(body) for pat in _LINE_PATTERNS), f"Unexpected line format: {raw!r}"
        bodies.append(body)

    assert bodies[0] == "STEP A code example part LOOK 2023-02 to 2024-03"
    assert bodies[-1] == "STEP_A_DONE 0"

    pick_lines = [b for b in bodies if b.startswith("A-PICK ")]
    assert pick_lines == [
        "A-PICK 1 DROPPED",
        "A-PICK 2 k 3 next 4",
        "A-PICK 3 k 4 next 3",
        "A-PICK 4 k 0.2 next 0.15",
        "A-PICK 5 k 2 next 1.5",
        "A-PICK 6 DROPPED",
        "A-PICK 7 k 1.5 next 1",
        "A-PICK 8-5 k 2",
        "A-PICK 8-1 DROPPED",
        "A-PICK 8-4 k 0.2",
    ]

    for month in MONTHS:
        exp_line = (
            f"A 2 3 {month} signals 140 orders 140 expected 102.2"
            if month == "2023-09"
            else f"A 2 3 {month} signals 150 orders 150 expected 109.5"
        )
        assert [b for b in bodies if b.startswith(f"A 2 3 {month} ")] == [exp_line]

    specs = setting_specs()
    expected_other_6 = [
        f"A-OTHER 6 8 setting {sp.setting_no} fewest at 10 minutes 102.2"
        for sp in specs
        if sp.idea_label == "6" and sp.k == 8.0
    ]
    other_lines = [b for b in bodies if b.startswith("A-OTHER ")]
    assert other_lines == expected_other_6
    assert not any(b.startswith("A-OTHER 1 ") for b in bodies)

    main_specs = [sp for sp in specs if sp.idea_num != 8]
    recs = [json.loads(ln) for ln in log_path.read_text(encoding="ascii").splitlines()]
    assert [r["number"] for r in recs] == list(range(1, len(recs) + 1))
    assert all(r["mark"] == "A" and r["part"] == "EXAMPLE" for r in recs)
    counts_by_idea: dict[str, int] = {}
    for r in recs:
        counts_by_idea[r["idea"]] = counts_by_idea.get(r["idea"], 0) + 1
    for lbl in ("1", "2", "3", "4", "5", "6", "7"):
        expected_n = sum(1 for sp in main_specs if sp.idea_label == lbl)
        assert counts_by_idea.get(lbl, 0) == expected_n
    assert counts_by_idea.get("8-5", 0) == 8
    assert counts_by_idea.get("8-1", 0) == 0
    assert counts_by_idea.get("8-4", 0) == 8
    assert len(recs) == len(main_specs) + 16
