"""Tests for horizon.st1.searchmissed (table of filled and missed orders on LOOK)."""

import argparse
import builtins
import hashlib
import io
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.st1 import searchmissed as searchmissed_mod
from horizon.st1.aggtrades import DESIGN_FIRST_MS
from horizon.st1.searchcount import (
    COINS,
    EXAMPLE_ACTIVE_DAYS,
    EXAMPLE_WARM_DAYS,
    N_COINS,
    RefusalError,
    _example_coin_chunks,
    _example_funding,
)
from horizon.st1.searchdata import DAY_MS, DAY_S, LOOK, WARM_MS, Part, PartClosedError, days_from_chunks
from horizon.st1.searchlook import (
    COUNTS_FILENAME,
    EXAMPLE_PREFIX,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_STOPPED,
    KIND_CODE_TOUCH,
    SIDE_BUY_SIGN,
    SIDE_SELL_SIGN,
    LookSignals,
    OrderOutcome,
    Picked,
    ReplayShortError,
    Setting,
    SettingCounts,
    Window,
    _module_sha256s,
    collect_from_iterators,
    empty_look_signals,
    month_mus,
    read_ledgers,
    read_picks,
    settings,
)
from horizon.st1.searchlook import run_example as look_run_example
from horizon.st1.searchmissed import (
    COUNT_FIELDS,
    COUNTS_DIFFER_FILENAME,
    EXIT_COUNTS_DIFFER,
    FIVE_MIN_MS,
    Measured,
    PlayedOrder,
    _build_parser,
    _lookup,
    _self_sha256,
    _strip_outcome,
    figures,
    main,
    measure,
    play,
    table_lines,
)
from horizon.st1.searchreplay import ONE_HOUR_MS, Exit, FundingHistory, Order, Rest, Tape, rest
from horizon.st1.searchsignals import IDEAS

_BASE_MS = DESIGN_FIRST_MS + 31 * DAY_MS
_BASE_S = _BASE_MS // 1000
_EMPTY_FUNDING = FundingHistory(
    times_ms=np.empty(0, dtype=np.int64),
    rates=np.empty(0, dtype=np.float64),
)
_COMMIT = "0123456789abcdef"

_M_HEADER_RE = re.compile(r"^STEP M code [0-9a-f]{7,40} part LOOK 2023-02 to 2024-03 counts [0-9a-f]{64}$")
_M_SET_RE = re.compile(
    r"^M [1-8] [0-9]+ k [0-9]+(?:\.[0-9]+)? "
    r"(?:[a-z]+=[A-Za-z0-9.]+ ){2,3}"
    r"filled [0-9]+ before (?:few|-?[0-9]+\.[0-9]{2}) "
    r"after-5 (?:few|-?[0-9]+\.[0-9]{2}) after-60 (?:few|-?[0-9]+\.[0-9]{2})$"
)
_M_ALL_RE = re.compile(
    r"^M (?:[1-7]|8-[145]) all "
    r"filled [0-9]+ before (?:few|-?[0-9]+\.[0-9]{2}) "
    r"after-5 (?:few|-?[0-9]+\.[0-9]{2}) after-60 (?:few|-?[0-9]+\.[0-9]{2})$"
)
_M_MISSED_RE = re.compile(
    r"^M-MISSED (?:[1-8]|8-[145]) (?:[0-9]+|all) "
    r"orders [0-9]+ before (?:few|-?[0-9]+\.[0-9]{2}) "
    r"after-5 (?:few|-?[0-9]+\.[0-9]{2}) after-60 (?:few|-?[0-9]+\.[0-9]{2})$"
)
_M_DIFF_RE = re.compile(
    r"^M-DIFF (?:[1-8]|8-[145]) (?:[0-9]+|all) "
    r"after-5 (?:few|-?[0-9]+\.[0-9]{2}) error (?:few|-?[0-9]+\.[0-9]{2}) "
    r"after-60 (?:few|-?[0-9]+\.[0-9]{2}) error (?:few|-?[0-9]+\.[0-9]{2})$"
)
_M_KINDS_RE = re.compile(
    r"^M-KINDS (?:[1-8]|8-[145]) (?:[0-9]+|all) "
    r"ran-out [0-9]+ (?:few|-?[0-9]+\.[0-9]{2}) (?:few|-?[0-9]+\.[0-9]{2}) "
    r"refused [0-9]+ (?:few|-?[0-9]+\.[0-9]{2}) (?:few|-?[0-9]+\.[0-9]{2}) "
    r"taken-back [0-9]+ (?:few|-?[0-9]+\.[0-9]{2}) (?:few|-?[0-9]+\.[0-9]{2}) "
    r"touched [0-9]+ (?:few|-?[0-9]+\.[0-9]{2}) (?:few|-?[0-9]+\.[0-9]{2}) "
    r"gap [0-9]+ late [0-9]+$"
)
_M_DROPPED_RE = re.compile(r"^M-DROPPED (?:[1-7]|8-[145])$")
_M_DONE_RE = re.compile(r"^STEP_M_DONE 0$")


def _make_tape(
    rows: Sequence[tuple[int, float, bool, bool]],
    part_end_ms: int,
    *,
    loaded_end_ms: int | None = None,
) -> Tape:
    """Build a `Tape` from `(rt_ms, price, buyer_crossed, gap)` tuples."""
    end_ms = part_end_ms if loaded_end_ms is None else loaded_end_ms
    if not rows:
        return Tape(
            rt=np.empty(0, dtype=np.int64),
            price=np.empty(0, dtype=np.float64),
            buyer_crossed=np.empty(0, dtype=np.bool_),
            gap=np.empty(0, dtype=np.bool_),
            loaded_end_ms=end_ms,
            part_end_ms=part_end_ms,
        )
    return Tape(
        rt=np.array([r[0] for r in rows], dtype=np.int64),
        price=np.array([r[1] for r in rows], dtype=np.float64),
        buyer_crossed=np.array([r[2] for r in rows], dtype=np.bool_),
        gap=np.array([r[3] for r in rows], dtype=np.bool_),
        loaded_end_ms=end_ms,
        part_end_ms=part_end_ms,
    )


def _mirror_rows(
    rows: Sequence[tuple[int, float, bool, bool]],
    pivot: float = 200.0,
) -> list[tuple[int, float, bool, bool]]:
    return [(rt, pivot - px, not bc, is_gap) for rt, px, bc, is_gap in rows]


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


def _example_part() -> Part:
    first_ms = DESIGN_FIRST_MS + EXAMPLE_WARM_DAYS * DAY_MS
    end_ms = first_ms + EXAMPLE_ACTIVE_DAYS * DAY_MS
    return Part(name="EXAMPLE", first_ms=first_ms, end_ms=end_ms, warm_ms=EXAMPLE_WARM_DAYS * DAY_MS)


def _make_measured(
    kind: str,
    before: float,
    after_5: float,
    after_60: float,
    *,
    touched: bool = False,
    late: bool = False,
) -> Measured:
    return Measured(kind=kind, touched=touched, late=late, before=before, after_5=after_5, after_60=after_60)


def _make_played(
    s: int,
    measured: Measured,
    *,
    coin_idx: int = 0,
    is_buy: bool = True,
    price: float = 100.0,
    rest_s: int = 60,
    take_back: float | None = None,
) -> PlayedOrder:
    return PlayedOrder(
        coin_idx=coin_idx,
        is_buy=is_buy,
        s=s,
        price=price,
        rest_s=rest_s,
        take_back=take_back,
        measured=measured,
    )


def _valid_pick_lines(commit: str = _COMMIT) -> list[str]:
    return [
        f"STEP A code {commit} part LOOK 2023-02 to 2024-03",
        "A-PICK 1 k 5 next 4",
        "A-PICK 2 k 4 next 3",
        "A-PICK 3 k 1 next 1.5",
        "A-PICK 4 k 0.2 next 0.15",
        "A-PICK 5 k 2 next 1.5",
        "A-PICK 6 DROPPED",
        "A-PICK 7 k 1.5 next 1",
        "A-PICK 8-5 k 2",
        "A-PICK 8-1 k 5",
        "STEP_A_DONE 0",
    ]


def _write_sha_json(path: Path, obj: Mapping[str, Any]) -> str:
    raw = (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _make_counts_obj(
    settings_list: Sequence[Setting],
    picks_sha: str,
    *,
    part: Part = LOOK,
    code_sha256: Mapping[str, str] | None = None,
    count_overrides: Mapping[tuple[int, int], Mapping[str, int]] | None = None,
) -> dict[str, Any]:
    hashes = dict(_module_sha256s()) if code_sha256 is None else dict(code_sha256)
    entries: list[dict[str, Any]] = []
    for st in settings_list:
        skey = (st.idea, st.number)
        cnt = {field: 0 for field in COUNT_FIELDS}
        if count_overrides and skey in count_overrides:
            cnt.update(count_overrides[skey])
        entries.append(
            {
                "choice": list(st.choice),
                "idea": st.idea,
                "k": st.k,
                "name": st.name,
                "number": st.number,
                **cnt,
            }
        )
    return {
        "code_sha256": hashes,
        "commit": _COMMIT,
        "end_ms": part.end_ms,
        "first_ms": part.first_ms,
        "part": part.name,
        "picks_sha256": picks_sha,
        "settings": entries,
    }


def _setup_cli_env(tmp_path: Path) -> dict[str, Any]:
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    (data_dir / "BTCUSDT").mkdir(parents=True)
    (funding_dir / "BTCUSDT").mkdir(parents=True)
    (data_dir / "BTCUSDT" / "BTCUSDT-2023-02.parquet").write_bytes(b"sentinel-trade")
    (funding_dir / "BTCUSDT" / "BTCUSDT-fundingRate-2023-02.zip").write_bytes(b"sentinel-funding")
    funding_list = tmp_path / "funding-hashes.txt"
    funding_list.write_text("", encoding="ascii")

    picks_path = tmp_path / "picks.txt"
    picks_raw = ("\n".join(_valid_pick_lines()) + "\n").encode("ascii")
    picks_path.write_bytes(picks_raw)
    picks_sha = hashlib.sha256(picks_raw).hexdigest()
    picks = read_picks(picks_path, picks_sha)
    settings_list = list(settings(picks))

    counts_path = tmp_path / COUNTS_FILENAME
    counts_obj = _make_counts_obj(settings_list, picks_sha)
    counts_sha = _write_sha_json(counts_path, counts_obj)

    return {
        "data_dir": data_dir,
        "funding_dir": funding_dir,
        "funding_list": funding_list,
        "picks_path": picks_path,
        "picks_sha": picks_sha,
        "counts_path": counts_path,
        "counts_sha": counts_sha,
        "counts_obj": counts_obj,
        "starts_path": tmp_path / "starts.jsonl",
        "out_dir": tmp_path / "out",
        "settings_list": settings_list,
    }


def _cli_args(env: Mapping[str, Any], *, stop_at: str | None = None) -> list[str]:
    argv = [
        "missed",
        "--data",
        str(env["data_dir"]),
        "--funding",
        str(env["funding_dir"]),
        "--funding-list",
        str(env["funding_list"]),
        "--picks",
        str(env["picks_path"]),
        "--picks-hash",
        str(env["picks_sha"]),
        "--counts",
        str(env["counts_path"]),
        "--counts-hash",
        str(env["counts_sha"]),
        "--starts",
        str(env["starts_path"]),
        "--out",
        str(env["out_dir"]),
        "--code-commit",
        _COMMIT,
    ]
    if stop_at is not None:
        argv.extend(["--stop-at", stop_at])
    return argv


def _is_strictly_inside(raw_path: Any, root: Path) -> bool:
    if raw_path is None or isinstance(raw_path, int):
        return False
    try:
        p = Path(os.fspath(raw_path))
    except TypeError:
        return False
    return p != root and p.is_relative_to(root)


def _is_same_or_inside(raw_path: Any, root: Path) -> bool:
    if raw_path is None or isinstance(raw_path, int):
        return False
    try:
        p = Path(os.fspath(raw_path))
    except TypeError:
        return False
    return p.is_relative_to(root)


def _zero_counts_map(sts: Sequence[Setting]) -> dict[tuple[int, int], SettingCounts]:
    return {
        (st.idea, st.number): SettingCounts(
            idea=st.idea,
            number=st.number,
            k=st.k,
            choice=st.choice,
            name=st.name,
            signals=0,
            no_order=0,
            skipped=0,
            refused=0,
            taken_back=0,
            gap=0,
            ran_out=0,
            filled=0,
        )
        for st in sts
    }


def _make_chunk(
    rows: Sequence[tuple[int, float, bool]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    return (
        np.arange(1, len(rows) + 1, dtype=np.int64),
        np.array([r[0] for r in rows], dtype=np.int64),
        np.array([r[1] for r in rows], dtype=np.float64),
        np.ones(len(rows), dtype=np.float64),
        np.array([not r[2] for r in rows], dtype=np.bool_),
    )


# 1. One order by hand for buy and mirrored sell across all five kinds and edge rules.
def test_one_order_buy_and_mirrored_sell() -> None:
    s = _BASE_S + 1_000
    a_ms = 1_000 * (s + 1)
    c_ms = 1_000 * (s + 61)
    c5_ms = c_ms + FIVE_MIN_MS
    c60_ms = c_ms + ONE_HOUR_MS
    part_end = _BASE_MS + DAY_MS

    # BUY: E=100, Q(C)=125, Q(C+5m)=150, Q(C+60m)=100
    # before  = 10000 * (125 - 100) / 100 = 2500.0
    # after_5 = 10000 * (150 - 125) / 125 = 2000.0  (using E would give 2500.0)
    # after_60= 10000 * (100 - 125) / 125 = -2000.0 (using E would give -2500.0)
    exp_buy = (2500.0, 2000.0, -2000.0)
    # Mirrored SELL (pivot 200): E=100, Q(C)=75, Q(C+5m)=50, Q(C+60m)=100
    # before  = 10000 * (100 - 75) / 100 = 2500.0
    # after_5 = 10000 * (75 - 50) / 75 = 10000 * 25 / 75
    # after_60= 10000 * (75 - 100) / 75 = -10000 * 25 / 75
    exp_sell = (2500.0, 10_000.0 * 25.0 / 75.0, -10_000.0 * 25.0 / 75.0)

    tail = [
        (c_ms, 125.0, False, False),
        (c_ms + 1, 199.0, False, False),  # 1 ms after C: excluded from Q(C)
        (c5_ms, 150.0, False, False),
        (c5_ms + 1, 199.0, False, False),  # 1 ms after C+5m: excluded from Q(C+5m)
        (c60_ms, 100.0, False, False),
        (c60_ms + 1, 199.0, False, False),  # 1 ms after C+60m: excluded from Q(C+60m)
    ]
    cases: list[tuple[str, float | None, list[tuple[int, float, bool, bool]]]] = [
        ("filled", None, [(a_ms - 1, 101.0, False, False), (a_ms + 10_000, 99.0, False, False)] + tail),
        ("ran_out", None, [(a_ms - 1, 101.0, False, False), (a_ms + 10_000, 102.0, False, False)] + tail),
        ("refused", None, [(a_ms - 1, 99.0, False, False)] + tail),
        (
            "taken_back",
            105.0,
            [(a_ms - 1, 101.0, False, False), (a_ms + 1_000, 106.0, True, False)] + tail,
        ),
        ("gap", None, [(a_ms - 1, 101.0, False, False), (a_ms + 5_000, 101.0, False, True)] + tail),
    ]

    for exp_kind, tb, buy_rows in cases:
        buy_order = Order(is_buy=True, s=s, price=100.0, rest_s=60, target=120.0, stop=80.0, take_back=tb)
        buy_tape = _make_tape(buy_rows, part_end)
        buy_rr = rest(buy_tape, buy_order)
        assert buy_rr.kind == exp_kind
        bm = measure(buy_tape, buy_order, buy_rr, part_end)
        assert bm.kind == exp_kind
        assert not bm.late

        sell_tb = None if tb is None else 200.0 - tb
        sell_order = Order(is_buy=False, s=s, price=100.0, rest_s=60, target=80.0, stop=120.0, take_back=sell_tb)
        sell_tape = _make_tape(_mirror_rows(buy_rows), part_end)
        sell_rr = rest(sell_tape, sell_order)
        assert sell_rr.kind == exp_kind
        sm = measure(sell_tape, sell_order, sell_rr, part_end)
        assert sm.kind == exp_kind
        assert not sm.late

        if exp_kind == "gap":
            assert not bm.touched and not sm.touched
            assert math.isnan(bm.before) and math.isnan(bm.after_5) and math.isnan(bm.after_60)
            assert math.isnan(sm.before) and math.isnan(sm.after_5) and math.isnan(sm.after_60)
        else:
            assert math.isclose(bm.before, exp_buy[0], rel_tol=0.0, abs_tol=1e-12)
            assert math.isclose(bm.after_5, exp_buy[1], rel_tol=0.0, abs_tol=1e-12)
            assert math.isclose(bm.after_60, exp_buy[2], rel_tol=0.0, abs_tol=1e-12)
            assert math.isclose(sm.before, exp_sell[0], rel_tol=0.0, abs_tol=1e-12)
            assert math.isclose(sm.after_5, exp_sell[1], rel_tol=0.0, abs_tol=1e-12)
            assert math.isclose(sm.after_60, exp_sell[2], rel_tol=0.0, abs_tol=1e-12)

    # Filled at exact C: that trade (price 80) is in BEFORE and NOT in AFTER.
    # before   = 10000 * (80 - 100) / 100 = -2000.0
    # after_5  = 10000 * (100 - 80) / 80  = 2500.0
    # after_60 = 10000 * (120 - 80) / 80  = 5000.0
    exact_c_rows = [
        (a_ms - 1, 101.0, False, False),
        (c_ms, 80.0, False, False),
        (c5_ms, 100.0, False, False),
        (c60_ms, 120.0, False, False),
    ]
    exact_order = Order(is_buy=True, s=s, price=100.0, rest_s=60, target=130.0, stop=70.0)
    exact_tape = _make_tape(exact_c_rows, part_end)
    exact_rr = rest(exact_tape, exact_order)
    assert exact_rr.kind == "filled" and exact_rr.end_ms == c_ms
    em = measure(exact_tape, exact_order, exact_rr, part_end)
    assert math.isclose(em.before, -2000.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(em.after_5, 2500.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(em.after_60, 5000.0, rel_tol=0.0, abs_tol=1e-12)

    # No trade for an hour: last price stands (125 -> 125 -> 125).
    quiet_rows = [(a_ms - 1, 101.0, False, False), (c_ms, 125.0, False, False)]
    quiet_tape = _make_tape(quiet_rows, part_end)
    quiet_rr = rest(quiet_tape, exact_order)
    assert quiet_rr.kind == "ran_out"
    qm = measure(quiet_tape, exact_order, quiet_rr, part_end)
    assert math.isclose(qm.before, 2500.0, rel_tol=0.0, abs_tol=1e-12)
    assert qm.after_5 == 0.0
    assert qm.after_60 == 0.0

    # A gap row between C and C+h counts as any other trade.
    gap_after_rows = [
        (a_ms - 1, 101.0, False, False),
        (c_ms, 125.0, False, False),
        (c_ms + 100_000, 150.0, False, True),
        (c_ms + 1_000_000, 100.0, False, True),
    ]
    gap_after_tape = _make_tape(gap_after_rows, part_end)
    gap_after_rr = rest(gap_after_tape, exact_order)
    assert gap_after_rr.kind == "ran_out"
    gm = measure(gap_after_tape, exact_order, gap_after_rr, part_end)
    assert math.isclose(gm.before, 2500.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(gm.after_5, 2000.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(gm.after_60, -2000.0, rel_tol=0.0, abs_tol=1e-12)


# 2. late boundary, gap never late, counts include late while means exclude late.
def test_late_boundary_and_counts() -> None:
    s = _BASE_S + 1_000
    a_ms = 1_000 * (s + 1)
    c_ms = 1_000 * (s + 61)
    c60_ms = c_ms + ONE_HOUR_MS
    order = Order(is_buy=True, s=s, price=100.0, rest_s=60, target=120.0, stop=80.0)
    rows = [
        (a_ms - 1, 101.0, False, False),
        (c_ms, 125.0, False, False),
        (c_ms + FIVE_MIN_MS, 150.0, False, False),
        (c60_ms, 100.0, False, False),
    ]

    # One second before part end: measured (not late).
    tape_ok = _make_tape(rows, c60_ms + 1_000)
    rr_ok = rest(tape_ok, order)
    m_ok = measure(tape_ok, order, rr_ok, c60_ms + 1_000)
    assert not m_ok.late
    assert math.isclose(m_ok.before, 2500.0, rel_tol=0.0, abs_tol=1e-12)

    # Equal to part end: late, no price read.
    tape_late = _make_tape(rows[:-1], c60_ms)
    rr_late = rest(tape_late, order)
    m_late = measure(tape_late, order, rr_late, c60_ms)
    assert m_late.late
    assert math.isnan(m_late.before) and math.isnan(m_late.after_5) and math.isnan(m_late.after_60)

    # Gap order near part end: never late.
    gap_rows = [(a_ms - 1, 101.0, False, False), (a_ms + 1_000, 101.0, False, True)]
    tape_gap = _make_tape(gap_rows, c60_ms)
    rr_gap = rest(tape_gap, order)
    assert rr_gap.kind == "gap"
    m_gap = measure(tape_gap, order, rr_gap, c60_ms)
    assert m_gap.kind == "gap" and not m_gap.late

    # Counts hold late orders; means exclude them.
    part = Part(name="LATE-CNT", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    played = [
        _make_played(_BASE_S + 10, _make_measured("filled", 10.0, 20.0, 30.0)),
        _make_played(_BASE_S + 20, _make_measured("filled", math.nan, math.nan, math.nan, late=True)),
        _make_played(_BASE_S + 30, _make_measured("ran_out", 40.0, 50.0, 60.0, touched=True)),
        _make_played(_BASE_S + 40, _make_measured("ran_out", math.nan, math.nan, math.nan, touched=True, late=True)),
        _make_played(_BASE_S + 50, _make_measured("gap", math.nan, math.nan, math.nan, late=False)),
    ]
    figs = figures(played, part, min_orders=1)
    assert figs.filled == 2
    assert figs.missed == 2
    assert figs.ran_out == 2
    assert figs.touched == 2
    assert figs.gap == 1
    assert figs.late == 2
    assert figs.filled_before == 10.0
    assert figs.filled_after_5 == 20.0
    assert figs.filled_after_60 == 30.0
    assert figs.missed_before == 40.0
    assert figs.missed_after_5 == 50.0
    assert figs.missed_after_60 == 60.0
    assert figs.touched_before == 40.0
    assert figs.touched_after_60 == 60.0
    assert figs.diff_5 == 30.0
    assert figs.diff_60 == 30.0
    assert figs.error_5 == 0.0
    assert figs.error_60 == 0.0


# 3. TOUCHED boundary rules for buy and mirrored sell, and never for filled/refused/gap.
def test_touched_boundaries_buy_and_sell() -> None:
    s = _BASE_S + 2_000
    a_ms = 1_000 * (s + 1)
    c_ms = 1_000 * (s + 61)
    part_end = _BASE_MS + DAY_MS
    tail = [(c_ms + ONE_HOUR_MS, 102.0, True, False)]

    def _check_buy(
        rows: list[tuple[int, float, bool, bool]],
        tb: float | None,
        exp_kind: str,
        exp_touched: bool,
    ) -> None:
        order = Order(is_buy=True, s=s, price=100.0, rest_s=60, target=120.0, stop=80.0, take_back=tb)
        tape = _make_tape(rows + tail, part_end)
        rr = rest(tape, order)
        assert rr.kind == exp_kind
        m = measure(tape, order, rr, part_end)
        assert m.touched is exp_touched

        sell_tb = None if tb is None else 200.0 - tb
        s_order = Order(is_buy=False, s=s, price=100.0, rest_s=60, target=80.0, stop=120.0, take_back=sell_tb)
        s_tape = _make_tape(_mirror_rows(rows + tail), part_end)
        s_rr = rest(s_tape, s_order)
        assert s_rr.kind == exp_kind
        sm = measure(s_tape, s_order, s_rr, part_end)
        assert sm.touched is exp_touched

    # Seller at exact A -> touched.
    _check_buy([(a_ms - 1, 101.0, False, False), (a_ms, 100.0, False, False)], None, "ran_out", True)
    # Seller at exact A + 1000 * T (C) -> touched.
    _check_buy([(a_ms - 1, 101.0, False, False), (c_ms, 100.0, False, False)], None, "ran_out", True)
    # Buyer at price during active window -> NOT touched.
    _check_buy([(a_ms - 1, 101.0, False, False), (a_ms + 5_000, 100.0, True, False)], None, "ran_out", False)
    # Seller at price 1 ms before A -> NOT touched.
    _check_buy([(a_ms - 1, 100.0, False, False), (a_ms + 5_000, 101.0, True, False)], None, "ran_out", False)
    # Seller at price 1 ms after C -> NOT touched.
    _check_buy([(a_ms - 1, 101.0, False, False), (c_ms + 1, 100.0, False, False)], None, "ran_out", False)
    # Price one step above the order (100.01) -> NOT touched.
    _check_buy([(a_ms - 1, 101.0, False, False), (a_ms + 5_000, 100.01, False, False)], None, "ran_out", False)

    # taken_back: trigger at A + 1000 -> u = s + 3 -> end_ms = A + 3000.
    # Seller at exact end_ms (A + 3000) -> NOT touched.
    _check_buy(
        [
            (a_ms - 1, 101.0, False, False),
            (a_ms + 1_000, 106.0, True, False),
            (a_ms + 3_000, 100.0, False, False),
        ],
        105.0,
        "taken_back",
        False,
    )
    # Seller 1 ms before end_ms (A + 2999) -> touched.
    _check_buy(
        [
            (a_ms - 1, 101.0, False, False),
            (a_ms + 1_000, 106.0, True, False),
            (a_ms + 2_999, 100.0, False, False),
        ],
        105.0,
        "taken_back",
        True,
    )

    # Never touched for filled, refused, or gap even with seller at order price.
    _check_buy(
        [(a_ms - 1, 101.0, False, False), (a_ms + 1_000, 100.0, False, False), (a_ms + 2_000, 99.0, False, False)],
        None,
        "filled",
        False,
    )
    _check_buy([(a_ms - 1, 99.0, False, False), (a_ms + 1_000, 100.0, False, False)], None, "refused", False)
    _check_buy(
        [(a_ms - 1, 101.0, False, False), (a_ms + 1_000, 100.0, False, False), (a_ms + 2_000, 101.0, False, True)],
        None,
        "gap",
        False,
    )


def _full_tape_from_chunks(chunks: Sequence[Any], part_end_ms: int) -> Tape:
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
        return _make_tape([], part_end_ms)
    return Tape(
        rt=np.concatenate(rts),
        price=np.concatenate(prices),
        buyer_crossed=np.concatenate(bcs),
        gap=np.concatenate(gaps),
        loaded_end_ms=part_end_ms,
        part_end_ms=part_end_ms,
    )


# 4. Same orders as step B on searchlook.run_example.
def test_same_orders_as_step_b_on_example(tmp_path: Path) -> None:
    log_path = tmp_path / "example.jsonl"
    out_dir = tmp_path / "look-out"
    counts_sha, settings_list = look_run_example(log_path=log_path, out_dir=out_dir, stdout=io.StringIO())
    counts_obj, ledger_tables = read_ledgers(out_dir, counts_sha)
    exp_by_key = {(int(e["idea"]), int(e["number"])): e for e in counts_obj["settings"]}

    warm_start_ms = DESIGN_FIRST_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    part = _example_part()
    fundings = [_example_funding(c, warm_start_ms, part.end_ms) for c in range(N_COINS)]
    day_iters = [
        days_from_chunks(
            _example_coin_chunks(c, warm_start_ms, total_days),
            symbol=sym,
            warm_start_ms=warm_start_ms,
            end_ms=part.end_ms,
        )
        for c, sym in enumerate(COINS)
    ]
    collected = collect_from_iterators(day_iters, fundings, settings_list, part)
    mus = month_mus(collected.hourly, part)
    windows = [
        Window(
            _example_coin_chunks(c, warm_start_ms, total_days),
            symbol=sym,
            first_ms=part.first_ms,
            part_end_ms=part.end_ms,
        )
        for c, sym in enumerate(COINS)
    ]
    counts_map, orders_map, stopped = play(settings_list, collected.signals, part, windows, fundings, mus)
    assert not stopped
    full_tapes = [
        _full_tape_from_chunks(list(_example_coin_chunks(c, warm_start_ms, total_days)), part.end_ms)
        for c in range(N_COINS)
    ]

    for st in settings_list:
        skey = (st.idea, st.number)
        cnt = counts_map[skey]
        exp = exp_by_key[skey]
        for field_name in COUNT_FIELDS:
            assert getattr(cnt, field_name) == exp[field_name]
        tbl = ledger_tables[skey]
        ledger_keys = sorted(
            zip(
                tbl.column("coin").to_pylist(),
                tbl.column("side").to_pylist(),
                tbl.column("s").to_pylist(),
                tbl.column("E").to_pylist(),
                strict=True,
            )
        )
        filled_orders = [o for o in orders_map[skey] if o.measured.kind == "filled"]
        filled_keys = sorted(
            (
                COINS[o.coin_idx],
                SIDE_BUY_SIGN if o.is_buy else SIDE_SELL_SIGN,
                o.s,
                o.price,
            )
            for o in filled_orders
        )
        assert filled_keys == ledger_keys
        for row_idx in range(tbl.num_rows):
            coin = str(tbl.column("coin")[row_idx].as_py())
            side = int(tbl.column("side")[row_idx].as_py())
            s_val = int(tbl.column("s")[row_idx].as_py())
            e_val = float(tbl.column("E")[row_idx].as_py())
            r_s = int(tbl.column("rest_s")[row_idx].as_py())
            tgt = float(tbl.column("target")[row_idx].as_py())
            stp = float(tbl.column("stop")[row_idx].as_py())
            f_ms = int(tbl.column("F")[row_idx].as_py())
            c_idx = COINS.index(coin)
            matches = [
                o
                for o in filled_orders
                if o.coin_idx == c_idx
                and o.is_buy == (side == SIDE_BUY_SIGN)
                and o.s == s_val
                and o.price == e_val
                and o.rest_s == r_s
            ]
            assert len(matches) == 1
            order = Order(
                is_buy=(side == SIDE_BUY_SIGN),
                s=s_val,
                price=e_val,
                rest_s=r_s,
                target=tgt,
                stop=stp,
                take_back=matches[0].take_back,
            )
            rr = rest(full_tapes[c_idx], order)
            assert rr.kind == "filled" and rr.end_ms == f_ms


# 5. Per-setting order assignment and idea-level deduplication (with take_back=None).
def test_setting_assignment_and_idea_dedup() -> None:
    part = Part(name="DEDUP", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    s1 = _BASE_S + 100
    s2 = _BASE_S + 120
    st1 = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    st2 = Setting(idea=1, number=2, k=3.0, choice=(0.5, 0.10), name="a=0.5 c=0.1")
    st3 = Setting(idea=1, number=3, k=3.0, choice=(1.0 / 3.0, 0.25), name="a=0.333333 c=0.25")

    # st1 and st2 share s1 (different stop only -> deduplicated on idea line).
    # st3 has an earlier order at s1-30 that keeps its account busy through s1, so it misses s1.
    sig_1 = _make_signals([(s1, 0, SIDE_BUY_SIGN, 100.0, 60, 105.0, 95.0, 5.0, KIND_CODE_TOUCH, True, math.nan)])
    sig_2 = _make_signals([(s1, 0, SIDE_BUY_SIGN, 100.0, 60, 105.0, 94.0, 5.0, KIND_CODE_TOUCH, True, math.nan)])
    sig_3 = _make_signals(
        [
            (s1 - 30, 0, SIDE_BUY_SIGN, 100.0, 60, 105.0, 95.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s1, 0, SIDE_BUY_SIGN, 100.0, 60, 105.0, 95.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s2, 0, SIDE_BUY_SIGN, 100.0, 60, 105.0, 95.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )
    coin0_rows = [
        ((s1 - 30) * 1_000 + 500, 101.0, False, False),
        ((s1 - 29) * 1_000 + 500, 99.0, False, False),  # fills st3's early order
        ((s1 - 1) * 1_000, 101.0, False, False),
        ((s1 + 2) * 1_000, 102.0, True, False),
        ((s1 + 61) * 1_000, 110.0, True, False),
        ((s1 + 61) * 1_000 + ONE_HOUR_MS, 121.0, True, False),
    ]
    c0_chunk = (
        np.arange(1, len(coin0_rows) + 1, dtype=np.int64),
        np.array([r[0] for r in coin0_rows], dtype=np.int64),
        np.array([r[1] for r in coin0_rows], dtype=np.float64),
        np.ones(len(coin0_rows), dtype=np.float64),
        np.array([not r[2] for r in coin0_rows], dtype=np.bool_),
    )
    windows = [
        Window([c0_chunk] if c == 0 else [], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
        for c, sym in enumerate(COINS)
    ]
    counts_map, orders_map, stopped = play(
        [st1, st2, st3],
        {(1, 1): sig_1, (1, 2): sig_2, (1, 3): sig_3},
        part,
        windows,
        [_EMPTY_FUNDING] * N_COINS,
        np.zeros((N_COINS, 1), dtype=np.float64),
    )
    assert not stopped
    assert [o.s for o in orders_map[(1, 1)]] == [s1]
    assert [o.s for o in orders_map[(1, 2)]] == [s1]
    assert [o.s for o in orders_map[(1, 3)]] == [s1 - 30]
    assert counts_map[(1, 3)].skipped == 2
    assert orders_map[(1, 1)][0].take_back is None
    assert orders_map[(1, 2)][0].take_back is None

    lines = table_lines([st1, st2, st3], orders_map, "a" * 64, _COMMIT, part, min_orders=1)
    m1_all = [ln for ln in lines if ln.startswith("M 1 all ")][0]
    m1_all_missed = [ln for ln in lines if ln.startswith("M-MISSED 1 all ")][0]
    # s1 (shared between st1 and st2) is counted ONCE, plus s1-30 from st3.
    assert " filled 1 " in m1_all
    assert " orders 1 " in m1_all_missed

    # Conflicting Measured for the same idea order key raises RuntimeError.
    dup_a = _make_played(s1, _make_measured("ran_out", 10.0, 20.0, 30.0))
    dup_b = _make_played(s1, _make_measured("ran_out", 10.0, 20.0, 99.0))
    with pytest.raises(RuntimeError):
        table_lines([st1, st2], {(1, 1): (dup_a,), (1, 2): (dup_b,)}, "a" * 64, _COMMIT, part, min_orders=1)


# 6. ERROR by hand with fractions: 3 days (empty day + single-group day) and 4 days (both groups spread).
def test_error_by_hand_with_fractions() -> None:
    part3 = Part(name="ERR3", first_ms=_BASE_MS, end_ms=_BASE_MS + 3 * DAY_MS, warm_ms=DAY_MS)
    # Day 0: filled [2, 4], missed [8, 10]
    # Day 1: none
    # Day 2: missed [12] only
    orders3 = [
        _make_played(_BASE_S + 100, _make_measured("filled", 0.0, 2.0, 2.0)),
        _make_played(_BASE_S + 200, _make_measured("filled", 0.0, 4.0, 4.0)),
        _make_played(_BASE_S + 300, _make_measured("ran_out", 0.0, 8.0, 8.0)),
        _make_played(_BASE_S + 400, _make_measured("refused", 0.0, 10.0, 10.0)),
        _make_played(_BASE_S + 2 * DAY_S + 100, _make_measured("taken_back", 0.0, 12.0, 12.0)),
    ]
    mean_f = Fraction(2 + 4, 2)
    mean_m = Fraction(8 + 10 + 12, 3)
    diff_exp = float(mean_m - mean_f)  # 10 - 3 = 7
    z0 = (Fraction(8 + 10) - mean_m * 2) / 3 - (Fraction(2 + 4) - mean_f * 2) / 2  # -2/3
    z1 = Fraction(0)
    z2 = (Fraction(12) - mean_m * 1) / 3 - Fraction(0)  # +2/3
    var_exp = Fraction(3, 2) * (z0 * z0 + z1 * z1 + z2 * z2)  # (3/2)*(8/9) = 4/3
    err_exp = math.sqrt(float(var_exp))
    figs3 = figures(orders3, part3, min_orders=1)
    assert math.isclose(figs3.diff_5 or 0.0, diff_exp, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(figs3.diff_60 or 0.0, diff_exp, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(figs3.error_5 or 0.0, err_exp, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(figs3.error_60 or 0.0, err_exp, rel_tol=0.0, abs_tol=1e-12)

    # 4 days where both groups span multiple days:
    # Day 0: filled [0], missed [10]; Day 1: none; Day 2: missed [14]; Day 3: filled [6].
    part4 = Part(name="ERR4", first_ms=_BASE_MS, end_ms=_BASE_MS + 4 * DAY_MS, warm_ms=DAY_MS)
    orders4 = [
        _make_played(_BASE_S + 100, _make_measured("filled", 0.0, 0.0, 0.0)),
        _make_played(_BASE_S + 200, _make_measured("ran_out", 0.0, 10.0, 10.0)),
        _make_played(_BASE_S + 2 * DAY_S + 100, _make_measured("ran_out", 0.0, 14.0, 14.0)),
        _make_played(_BASE_S + 3 * DAY_S + 100, _make_measured("filled", 0.0, 6.0, 6.0)),
    ]
    mf4 = Fraction(6, 2)
    mm4 = Fraction(24, 2)
    zz0 = (Fraction(10) - mm4) / 2 - (Fraction(0) - mf4) / 2  # -1 - (-3/2) = 1/2
    zz1 = Fraction(0)
    zz2 = (Fraction(14) - mm4) / 2  # 1
    zz3 = -(Fraction(6) - mf4) / 2  # -3/2
    err4_exp = math.sqrt(float(Fraction(4, 3) * (zz0 * zz0 + zz1 * zz1 + zz2 * zz2 + zz3 * zz3)))  # sqrt(14/3)
    figs4 = figures(orders4, part4, min_orders=1)
    assert math.isclose(figs4.diff_60 or 0.0, 9.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(figs4.error_60 or 0.0, err4_exp, rel_tol=0.0, abs_tol=1e-12)


# 7. 99 and 100 non-late orders: few vs number per group, no diff if one group is under 100.
def test_ninety_nine_and_hundred_threshold() -> None:
    part = Part(name="MIN100", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    filled_100 = [_make_played(_BASE_S + i, _make_measured("filled", 5.0, 10.0, 15.0)) for i in range(100)]
    missed_99 = [_make_played(_BASE_S + 200 + i, _make_measured("ran_out", 25.0, 30.0, 35.0)) for i in range(99)]
    # Add one late missed order so total missed is 100 while non-late missed stays 99.
    missed_99_plus_late = missed_99 + [
        _make_played(_BASE_S + 400, _make_measured("ran_out", math.nan, math.nan, math.nan, late=True))
    ]
    figs_a = figures(filled_100 + missed_99_plus_late, part)
    assert figs_a.filled == 100
    assert figs_a.missed == 100
    assert figs_a.late == 1
    assert figs_a.filled_before == 5.0
    assert figs_a.filled_after_5 == 10.0
    assert figs_a.filled_after_60 == 15.0
    assert figs_a.missed_before is None
    assert figs_a.missed_after_5 is None
    assert figs_a.missed_after_60 is None
    assert figs_a.ran_out_before is None
    assert figs_a.ran_out_after_60 is None
    assert figs_a.diff_5 is None and figs_a.error_5 is None
    assert figs_a.diff_60 is None and figs_a.error_60 is None

    # One more non-late missed order -> 100 non-late in both groups -> means and diff shown.
    missed_100 = missed_99 + [_make_played(_BASE_S + 500, _make_measured("ran_out", 25.0, 30.0, 35.0))]
    figs_b = figures(filled_100 + missed_100, part)
    assert figs_b.missed_before == 25.0
    assert figs_b.missed_after_5 == 30.0
    assert figs_b.missed_after_60 == 35.0
    assert figs_b.ran_out_before == 25.0
    assert figs_b.ran_out_after_60 == 35.0
    assert figs_b.diff_5 == 20.0
    assert figs_b.diff_60 == 20.0
    assert figs_b.error_5 is not None and figs_b.error_60 is not None


# 8. Every refusal of item 11: exit 2, one stderr line, no trade/funding file touched, starts untouched.
def test_every_refusal_order_and_no_data_access(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _run_case(label: str, mutate: Any) -> None:
        case_dir = tmp_path / label
        case_dir.mkdir()
        env = _setup_cli_env(case_dir)
        argv = _cli_args(env)
        starts_existed = False
        starts_before: bytes | None = None
        mutate(env, argv)
        if env["starts_path"].exists():
            starts_existed = True
            starts_before = env["starts_path"].read_bytes()

        touched: list[str] = []
        data_root = env["data_dir"]
        fund_root = env["funding_dir"]
        real_open = builtins.open
        real_io_open = io.open
        real_os_open = os.open
        real_stat = os.stat
        real_lstat = os.lstat
        real_listdir = os.listdir
        real_scandir = os.scandir

        def _check(p: Any) -> None:
            if _is_strictly_inside(p, data_root) or _is_strictly_inside(p, fund_root):
                touched.append(str(p))

        def _check_dir(p: Any) -> None:
            if _is_same_or_inside(p, data_root) or _is_same_or_inside(p, fund_root):
                touched.append(str(p))

        monkeypatch.setattr(
            builtins,
            "open",
            lambda file, *a, **kw: (_check(file), real_open(file, *a, **kw))[1],
        )
        monkeypatch.setattr(
            io,
            "open",
            lambda file, *a, **kw: (_check(file), real_io_open(file, *a, **kw))[1],
        )
        monkeypatch.setattr(
            os,
            "open",
            lambda path, *a, **kw: (_check(path), real_os_open(path, *a, **kw))[1],
        )
        monkeypatch.setattr(
            os,
            "stat",
            lambda path, *a, **kw: (_check(path), real_stat(path, *a, **kw))[1],
        )
        monkeypatch.setattr(
            os,
            "lstat",
            lambda path, *a, **kw: (_check(path), real_lstat(path, *a, **kw))[1],
        )
        monkeypatch.setattr(
            os,
            "listdir",
            lambda path=".": (_check_dir(path), real_listdir(path))[1],
        )
        monkeypatch.setattr(
            os,
            "scandir",
            lambda path=".": (_check_dir(path), real_scandir(path))[1],
        )

        out = io.StringIO()
        err = io.StringIO()
        rc = main(argv, stdout=out, stderr=err)
        monkeypatch.undo()
        assert rc == EXIT_REFUSED, f"{label}: got rc={rc}, err={err.getvalue()!r}"
        assert out.getvalue() == "", f"{label}: unexpected stdout"
        assert len(err.getvalue().splitlines()) == 1, f"{label}: expected 1 stderr line, got {err.getvalue()!r}"
        assert touched == [], f"{label}: touched trade/funding files: {touched}"
        if starts_existed:
            assert env["starts_path"].read_bytes() == starts_before
        else:
            assert not env["starts_path"].exists(), f"{label}: starts file was written"

    def _set_arg(argv: list[str], flag: str, val: str) -> None:
        argv[argv.index(flag) + 1] = val

    def _rewrite_counts(env: dict[str, Any], argv: list[str], fn: Any) -> None:
        obj = json.loads(json.dumps(env["counts_obj"]))
        fn(obj)
        sha = _write_sha_json(env["counts_path"], obj)
        _set_arg(argv, "--counts-hash", sha)

    _run_case("bad_commit", lambda _e, a: _set_arg(a, "--code-commit", "BAD"))
    _run_case("bad_picks_hash", lambda _e, a: _set_arg(a, "--picks-hash", "bad"))
    _run_case("bad_counts_hash", lambda _e, a: _set_arg(a, "--counts-hash", "bad"))
    _run_case("bad_stop_at", lambda _e, a: a.extend(["--stop-at", "not-a-time"]))
    _run_case("out_exists", lambda e, _a: e["out_dir"].mkdir())
    _run_case("partial_exists", lambda e, _a: e["out_dir"].with_name("out.partial").mkdir())
    _run_case("starts_exists", lambda e, _a: e["starts_path"].write_text("existing\n", encoding="ascii"))
    _run_case("picks_missing", lambda e, _a: e["picks_path"].unlink())
    _run_case("picks_hash_mismatch", lambda _e, a: _set_arg(a, "--picks-hash", "0" * 64))
    _run_case("counts_missing", lambda e, _a: e["counts_path"].unlink())
    _run_case("counts_hash_mismatch", lambda _e, a: _set_arg(a, "--counts-hash", "f" * 64))
    _run_case("counts_bad_part", lambda e, a: _rewrite_counts(e, a, lambda o: o.__setitem__("part", "OTHER")))
    _run_case(
        "counts_bad_first_ms",
        lambda e, a: _rewrite_counts(e, a, lambda o: o.__setitem__("first_ms", LOOK.first_ms + DAY_MS)),
    )
    _run_case(
        "counts_bad_end_ms",
        lambda e, a: _rewrite_counts(e, a, lambda o: o.__setitem__("end_ms", LOOK.end_ms - DAY_MS)),
    )
    _run_case(
        "counts_bad_picks_sha",
        lambda e, a: _rewrite_counts(e, a, lambda o: o.__setitem__("picks_sha256", "1" * 64)),
    )
    _run_case(
        "counts_bad_code_sha_val",
        lambda e, a: _rewrite_counts(e, a, lambda o: o["code_sha256"].__setitem__("searchlook", "2" * 64)),
    )
    _run_case(
        "counts_bad_code_sha_key",
        lambda e, a: _rewrite_counts(e, a, lambda o: o["code_sha256"].pop("searchlook")),
    )
    _run_case(
        "counts_bad_setting_k",
        lambda e, a: _rewrite_counts(e, a, lambda o: o["settings"][0].__setitem__("k", 99.0)),
    )
    _run_case(
        "counts_bad_setting_choice",
        lambda e, a: _rewrite_counts(e, a, lambda o: o["settings"][0].__setitem__("choice", [99.0, 99.0])),
    )
    _run_case(
        "counts_bad_setting_len",
        lambda e, a: _rewrite_counts(e, a, lambda o: o["settings"].pop()),
    )
    _run_case(
        "counts_bad_setting_idea",
        lambda e, a: _rewrite_counts(e, a, lambda o: o["settings"][0].__setitem__("idea", 9)),
    )
    _run_case(
        "counts_bad_setting_number",
        lambda e, a: _rewrite_counts(e, a, lambda o: o["settings"][0].__setitem__("number", 99)),
    )
    _run_case(
        "counts_bad_setting_filled",
        lambda e, a: _rewrite_counts(e, a, lambda o: o["settings"][0].__setitem__("filled", -1)),
    )
    _run_case("funding_list_missing", lambda e, _a: e["funding_list"].unlink())
    _run_case(
        "funding_list_bad_line",
        lambda e, _a: e["funding_list"].write_text("not-a-hash\n", encoding="ascii"),
    )
    _run_case(
        "data_dir_missing",
        lambda e, a: _set_arg(a, "--data", str(e["data_dir"].with_name("no-data"))),
    )
    _run_case(
        "funding_dir_missing",
        lambda e, a: _set_arg(a, "--funding", str(e["funding_dir"].with_name("no-funding"))),
    )


# 9. Control: each of the eight counts changed by 1 in the last setting -> exit 3 and counts-differ.json.
@pytest.mark.parametrize("field_name", COUNT_FIELDS)
def test_control_detects_each_count_in_last_setting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field_name: str,
) -> None:
    env = _setup_cli_env(tmp_path)
    sts: list[Setting] = env["settings_list"]
    last_st = sts[-1]
    obj = json.loads(json.dumps(env["counts_obj"]))
    obj["settings"][-1][field_name] = 1
    new_sha = _write_sha_json(env["counts_path"], obj)
    env["counts_sha"] = new_sha

    zero_counts = {
        (st.idea, st.number): SettingCounts(
            idea=st.idea,
            number=st.number,
            k=st.k,
            choice=st.choice,
            name=st.name,
            signals=0,
            no_order=0,
            skipped=0,
            refused=0,
            taken_back=0,
            gap=0,
            ran_out=0,
            filled=0,
        )
        for st in sts
    }
    monkeypatch.setattr(searchmissed_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchmissed_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)
    monkeypatch.setattr(
        searchmissed_mod,
        "collect",
        lambda *_a, **_kw: type("C", (), {"signals": {}, "hourly": np.ones((N_COINS, 2)), "stopped": False})(),
    )
    monkeypatch.setattr(searchmissed_mod, "month_mus", lambda *_a: np.zeros((N_COINS, 14)))
    monkeypatch.setattr(searchmissed_mod.Window, "from_files", classmethod(lambda cls, *_a: None))
    monkeypatch.setattr(searchmissed_mod, "play", lambda *_a, **_kw: (zero_counts, {}, False))

    out = io.StringIO()
    err = io.StringIO()
    rc = main(_cli_args(env), stdout=out, stderr=err)
    assert rc == EXIT_COUNTS_DIFFER
    assert out.getvalue() == ""
    assert err.getvalue() == f"missed: counts differ in 1 of {len(sts)} settings\n"

    differ_path = env["out_dir"] / COUNTS_DIFFER_FILENAME
    assert differ_path.is_file()
    differ = json.loads(differ_path.read_text(encoding="ascii"))
    assert differ["differ_count"] == 1
    assert differ["total_settings"] == len(sts)
    assert len(differ["settings"]) == len(sts)
    for row in differ["settings"][:-1]:
        assert not row["differs"]
    last_row = differ["settings"][-1]
    assert last_row["differs"]
    assert last_row["idea"] == last_st.idea
    assert last_row["number"] == last_st.number
    assert last_row["look"][field_name] == 1
    assert last_row["missed"][field_name] == 0


# 10. --starts written before the first trade is read, and --log is not an option of missed.
def test_starts_written_before_first_read_and_no_log_arg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup_cli_env(tmp_path)
    parser = _build_parser()
    # Passing --log to missed must be refused with exit 2.
    out_log = io.StringIO()
    err_log = io.StringIO()
    rc_log = main(_cli_args(env) + ["--log", str(tmp_path / "tries.jsonl")], stdout=out_log, stderr=err_log)
    assert rc_log == EXIT_REFUSED
    assert len(err_log.getvalue().splitlines()) == 1
    assert not (tmp_path / "tries.jsonl").exists()
    sub_action = next(act for act in parser._actions if isinstance(act, argparse._SubParsersAction))
    missed_parser = sub_action.choices["missed"]
    missed_flags = {opt for act in missed_parser._actions for opt in act.option_strings}
    assert "--log" not in missed_flags

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("stopped-at-first-read")

    monkeypatch.setattr(searchmissed_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchmissed_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)
    monkeypatch.setattr(searchmissed_mod, "collect", _boom)

    out = io.StringIO()
    err = io.StringIO()
    rc = main(_cli_args(env), stdout=out, stderr=err)
    assert rc == EXIT_ERROR
    assert out.getvalue() == ""
    assert env["starts_path"].is_file()
    raw_lines = env["starts_path"].read_text(encoding="ascii").splitlines()
    assert len(raw_lines) == 1
    ev = json.loads(raw_lines[0])
    assert ev["event"] == "missed"
    assert isinstance(ev["time"], str) and len(ev["time"]) > 0
    assert ev["commit"] == _COMMIT
    assert ev["picks_sha256"] == env["picks_sha"]
    assert ev["counts_sha256"] == env["counts_sha"]
    assert ev["part"] == "LOOK"
    exp_hashes = dict(_module_sha256s())
    exp_hashes["searchmissed"] = _self_sha256()
    assert ev["code_sha256"] == exp_hashes
    assert len(ev["settings"]) == len(env["settings_list"])
    for got_s, exp_s in zip(ev["settings"], env["settings_list"], strict=True):
        assert got_s == {
            "idea": exp_s.idea,
            "number": exp_s.number,
            "k": exp_s.k,
            "choice": list(exp_s.choice),
        }


# 11. Every line against its exact form on a hand-laid set with dropped idea and source 4.
def test_line_forms_dropped_idea_and_source_4() -> None:
    picks = {
        "1": Picked(idea="1", k=IDEAS[1].thresholds[0], next_k=IDEAS[1].thresholds[1], dropped=False),
        "2": Picked(idea="2", k=None, next_k=None, dropped=True),
        "3": Picked(idea="3", k=None, next_k=None, dropped=True),
        "4": Picked(idea="4", k=IDEAS[4].thresholds[0], next_k=IDEAS[4].thresholds[1], dropped=False),
        "5": Picked(idea="5", k=IDEAS[5].thresholds[0], next_k=IDEAS[5].thresholds[1], dropped=False),
        "6": Picked(idea="6", k=None, next_k=None, dropped=True),
        "7": Picked(idea="7", k=None, next_k=None, dropped=True),
        "8-5": Picked(idea="8-5", k=IDEAS[5].thresholds[0], next_k=None, dropped=False),
        "8-1": Picked(idea="8-1", k=None, next_k=None, dropped=True),
        "8-4": Picked(idea="8-4", k=IDEAS[4].thresholds[0], next_k=None, dropped=False),
    }
    sts = list(settings(picks))
    # Tiny negative value (-0.001) checks that rounding to zero yields 0.00, never -0.00.
    tiny_neg = _make_played(_BASE_S + 10, _make_measured("filled", -0.001, -0.001, -0.001))
    orders_map = {(st.idea, st.number): (tiny_neg,) for st in sts}
    lines = table_lines(sts, orders_map, "c" * 64, _COMMIT, LOOK, min_orders=1)

    # 40 settings + 5 idea groups (1, 4, 5, 8-5, 8-4) = 45 groups; 5 dropped (2, 3, 6, 7, 8-1); header + done = 2.
    assert len(lines) == 4 * (40 + 5) + 5 + 2
    assert _M_HEADER_RE.fullmatch(lines[0]) is not None
    assert _M_DONE_RE.fullmatch(lines[-1]) is not None
    assert all("-0.00" not in ln for ln in lines)

    for ln in lines[1:-1]:
        assert any(
            pat.fullmatch(ln) is not None
            for pat in (_M_SET_RE, _M_ALL_RE, _M_MISSED_RE, _M_DIFF_RE, _M_KINDS_RE, _M_DROPPED_RE)
        ), f"Line failed regex: {ln!r}"

    dropped = [ln for ln in lines if ln.startswith("M-DROPPED ")]
    assert dropped == ["M-DROPPED 2", "M-DROPPED 3", "M-DROPPED 6", "M-DROPPED 7", "M-DROPPED 8-1"]
    all_lines = [ln for ln in lines if ln.startswith("M ") and " all " in ln]
    assert [ln.split()[1] for ln in all_lines] == ["1", "4", "5", "8-5", "8-4"]


# 12. No result gets out: NaN in result_bp and Exit.price leaves output byte-identical.
def test_no_result_gets_out() -> None:
    part = Part(name="NORES", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    s0 = _BASE_S + 100
    st = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    sig_map = {
        (1, 1): _make_signals([(s0, 0, SIDE_BUY_SIGN, 100.0, 60, 120.0, 80.0, 5.0, KIND_CODE_TOUCH, True, math.nan)])
    }
    rows = [
        ((s0 + 1) * 1_000 - 1, 101.0, False, False),
        ((s0 + 5) * 1_000, 99.0, False, False),
        ((s0 + 10) * 1_000, 125.0, True, False),
        ((s0 + 61) * 1_000, 110.0, True, False),
        ((s0 + 61) * 1_000 + ONE_HOUR_MS, 115.0, True, False),
    ]
    chunk = (
        np.arange(1, len(rows) + 1, dtype=np.int64),
        np.array([r[0] for r in rows], dtype=np.int64),
        np.array([r[1] for r in rows], dtype=np.float64),
        np.ones(len(rows), dtype=np.float64),
        np.array([not r[2] for r in rows], dtype=np.bool_),
    )

    def _run_with_replay(replay_fn: Any, monkeypatch: pytest.MonkeyPatch) -> str:
        monkeypatch.setattr(searchmissed_mod, "_replay_one_order", replay_fn)
        windows = [
            Window([chunk] if c == 0 else [], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        _cnt, orders_map, stopped = play(
            [st],
            sig_map,
            part,
            windows,
            [_EMPTY_FUNDING] * N_COINS,
            np.zeros((N_COINS, 1), dtype=np.float64),
        )
        assert not stopped
        return "\n".join(table_lines([st], orders_map, "d" * 64, _COMMIT, part, min_orders=1)) + "\n"

    real_replay = searchmissed_mod._replay_one_order

    def _nan_replay(*args: Any, **kwargs: Any) -> OrderOutcome:
        oc = real_replay(*args, **kwargs)
        assert oc.plain_exit is not None and oc.no_rise_exit is not None
        pe = Exit(
            kind=oc.plain_exit.kind,
            price=math.nan,
            resting=oc.plain_exit.resting,
            end_ms=oc.plain_exit.end_ms,
            funding_bp=math.nan,
            result_bp=math.nan,
            ahead=oc.plain_exit.ahead,
        )
        ne = Exit(
            kind=oc.no_rise_exit.kind,
            price=math.nan,
            resting=oc.no_rise_exit.resting,
            end_ms=oc.no_rise_exit.end_ms,
            funding_bp=math.nan,
            result_bp=math.nan,
            ahead=oc.no_rise_exit.ahead,
        )
        return OrderOutcome(rest=oc.rest, plain_exit=pe, no_rise_exit=ne, mu=oc.mu)

    mp1 = pytest.MonkeyPatch()
    mp2 = pytest.MonkeyPatch()
    try:
        out_real = _run_with_replay(real_replay, mp1)
        out_nan = _run_with_replay(_nan_replay, mp2)
    finally:
        mp1.undo()
        mp2.undo()
    assert out_real.encode("ascii") == out_nan.encode("ascii")


# 13. Looking ahead: streams differing only after C + 3,600,000 yield the exact same Measured.
def test_no_lookahead_after_c_plus_one_hour() -> None:
    s = _BASE_S + 1_000
    a_ms = 1_000 * (s + 1)
    c_ms = 1_000 * (s + 61)
    c60_ms = c_ms + ONE_HOUR_MS
    part_end = _BASE_MS + DAY_MS
    base_rows = [
        (a_ms - 1, 101.0, False, False),
        (a_ms + 2_000, 102.0, True, False),
        (c_ms, 125.0, False, False),
        (c_ms + FIVE_MIN_MS, 150.0, False, False),
        (c60_ms, 100.0, False, False),
    ]
    order = Order(is_buy=True, s=s, price=100.0, rest_s=60, target=120.0, stop=80.0)
    tape_a = _make_tape(base_rows + [(c60_ms + 1, 50.0, False, False)], part_end)
    tape_b = _make_tape(base_rows + [(c60_ms + 1, 250.0, True, False)], part_end)
    rr_a = rest(tape_a, order)
    rr_b = rest(tape_b, order)
    assert rr_a == rr_b
    assert measure(tape_a, order, rr_a, part_end) == measure(tape_b, order, rr_b, part_end)


# 14. A part ending after LOOK is refused everywhere.
def test_part_after_look_is_refused(tmp_path: Path) -> None:
    after_part = Part(name="AFTER", first_ms=LOOK.first_ms, end_ms=LOOK.end_ms + DAY_MS, warm_ms=WARM_MS)
    with pytest.raises(PartClosedError):
        figures([], after_part)
    with pytest.raises(PartClosedError):
        table_lines([], {}, "e" * 64, _COMMIT, after_part)
    with pytest.raises(PartClosedError):
        play([], {}, after_part, [], [], np.empty((N_COINS, 1)))

    env = _setup_cli_env(tmp_path)
    bad_obj = json.loads(json.dumps(env["counts_obj"]))
    bad_obj["end_ms"] = LOOK.end_ms + DAY_MS
    env["counts_sha"] = _write_sha_json(env["counts_path"], bad_obj)
    out = io.StringIO()
    err = io.StringIO()
    rc = main(_cli_args(env), stdout=out, stderr=err)
    assert rc == EXIT_REFUSED
    assert out.getvalue() == ""
    assert len(err.getvalue().splitlines()) == 1
    assert not env["starts_path"].exists()


def _t5_setup() -> tuple[Part, list[Setting], dict[tuple[int, int], LookSignals], list[Window]]:
    part = Part(name="T5", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    s1 = _BASE_S + 100
    s2 = _BASE_S + 10_000
    a1_ms = (s1 + 1) * 1_000
    c1_ms = (s1 + 61) * 1_000
    a2_ms = (s2 + 1) * 1_000
    c2_ms = (s2 + 61) * 1_000

    st1 = Setting(idea=5, number=1, k=2.0, choice=(1.0, 103.0), name="a=1.0 c=103")
    st2 = Setting(idea=5, number=2, k=2.0, choice=(1.0, 105.0), name="a=1.0 c=105")
    st3 = Setting(idea=5, number=3, k=2.0, choice=(1.5, 103.0), name="a=1.5 c=103")

    def _sigs(target_buy: float, tb_buy: float) -> LookSignals:
        return _make_signals(
            [
                (s1, 0, SIDE_BUY_SIGN, 100.0, 60, target_buy, 80.0, 5.0, KIND_CODE_TOUCH, True, tb_buy),
                (s2, 1, SIDE_SELL_SIGN, 100.0, 60, 70.0, 120.0, 5.0, KIND_CODE_TOUCH, True, 50.0),
            ]
        )

    signal_map = {
        (5, 1): _sigs(120.0, 103.0),
        (5, 2): _sigs(120.0, 105.0),
        (5, 3): _sigs(121.0, 103.0),
    }
    c0_rows = [
        (a1_ms - 1, 101.0, False),
        (a1_ms + 1_000, 104.0, True),
        (c1_ms, 125.0, True),
        (c1_ms + FIVE_MIN_MS, 150.0, True),
        (c1_ms + ONE_HOUR_MS, 100.0, True),
    ]
    c1_rows = [
        (a2_ms - 1, 99.0, True),
        (c2_ms, 90.0, False),
        (c2_ms + FIVE_MIN_MS, 72.0, False),
        (c2_ms + ONE_HOUR_MS, 99.0, False),
    ]
    chunks_by_coin = {0: [_make_chunk(c0_rows)], 1: [_make_chunk(c1_rows)]}
    windows = [
        Window(chunks_by_coin.get(c, []), symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
        for c, sym in enumerate(COINS)
    ]
    return part, [st1, st2, st3], signal_map, windows


# T1. Every printed value as exact text for a buy and its mirrored sell.
def test_full_printed_table_buy_and_mirrored_sell() -> None:
    part = Part(name="TEXT", first_ms=_BASE_MS, end_ms=_BASE_MS + 3 * DAY_MS, warm_ms=DAY_MS)
    st = Setting(idea=2, number=3, k=1.5, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    counts_sha = "a" * 64

    spec_rows: list[tuple[int, str, bool, float, float, float]] = [
        (0, "filled", False, 99.50, 99.60, 99.90),
        (0, "filled", False, 99.30, 99.00, 98.70),
        (0, "filled", False, 99.70, 99.85, 100.10),
        (1, "filled", False, 99.40, 99.25, 99.00),
        (1, "filled", False, 99.90, 100.20, 100.80),
        (2, "filled", False, 99.20, 99.30, 99.05),
        (2, "filled", False, 99.80, 99.50, 98.90),
        (0, "ran_out", True, 100.30, 100.60, 101.10),
        (0, "ran_out", False, 100.50, 100.70, 101.90),
        (1, "ran_out", True, 100.20, 100.10, 99.90),
        (2, "ran_out", True, 100.40, 100.90, 101.70),
        (0, "refused", False, 98.90, 98.80, 98.50),
        (1, "refused", False, 99.10, 99.40, 99.30),
        (2, "refused", False, 98.60, 98.50, 97.90),
        (0, "taken_back", True, 101.10, 101.50, 102.20),
        (1, "taken_back", False, 101.40, 101.30, 102.60),
        (1, "taken_back", True, 101.70, 102.40, 103.30),
        (2, "taken_back", False, 101.30, 101.60, 101.30),
    ]

    all_rows: list[tuple[int, float, bool, bool]] = []
    order_specs: list[tuple[int, str]] = []
    day_n: dict[int, int] = {}

    for day, kind, touched, q_c, q_5, q_60 in spec_rows:
        n = day_n.get(day, 0) + 1
        day_n[day] = n
        s = _BASE_S + day * 86_400 + 7_200 * n
        a_ms = 1_000 * (s + 1)
        c_ms = 1_000 * (s + 61)
        if kind == "filled":
            all_rows.extend([(a_ms - 1, 101.0, False, False), (a_ms + 10_000, 99.0, False, False)])
        elif kind == "ran_out":
            all_rows.append((a_ms - 1, 101.0, False, False))
            if touched:
                all_rows.append((a_ms + 10_000, 100.0, False, False))
        elif kind == "refused":
            all_rows.append((a_ms - 1, 99.0, False, False))
        elif kind == "taken_back":
            all_rows.extend([(a_ms - 1, 101.0, False, False), (a_ms + 1_000, 106.0, True, False)])
            if touched:
                all_rows.append((a_ms + 2_000, 100.0, False, False))
        all_rows.extend(
            [
                (c_ms, q_c, True, False),
                (c_ms + FIVE_MIN_MS, q_5, True, False),
                (c_ms + ONE_HOUR_MS, q_60, True, False),
            ]
        )
        order_specs.append((s, kind))

    s_gap = _BASE_S + 2 * 86_400 + 7_200 * 9
    a_gap = 1_000 * (s_gap + 1)
    all_rows.extend([(a_gap - 1, 101.0, False, False), (a_gap + 5_000, 101.0, False, True)])
    order_specs.append((s_gap, "gap"))

    s_late_fill = _BASE_S + 3 * 86_400 - 3_000
    a_lf = 1_000 * (s_late_fill + 1)
    all_rows.extend([(a_lf - 1, 101.0, False, False), (a_lf + 10_000, 99.0, False, False)])
    order_specs.append((s_late_fill, "filled"))

    s_late_ro = _BASE_S + 3 * 86_400 - 1_500
    a_lro = 1_000 * (s_late_ro + 1)
    all_rows.extend([(a_lro - 1, 101.0, False, False), (a_lro + 10_000, 100.0, False, False)])
    order_specs.append((s_late_ro, "ran_out"))

    all_rows.sort(key=lambda r: r[0])

    def _run_side(rows: list[tuple[int, float, bool, bool]], *, is_buy: bool) -> list[str]:
        tape = _make_tape(rows, part.end_ms)
        played: list[PlayedOrder] = []
        for s, exp_kind in order_specs:
            if is_buy:
                tb = 105.0 if exp_kind == "taken_back" else None
                order = Order(is_buy=True, s=s, price=100.0, rest_s=60, target=120.0, stop=80.0, take_back=tb)
            else:
                tb = 95.0 if exp_kind == "taken_back" else None
                order = Order(is_buy=False, s=s, price=100.0, rest_s=60, target=80.0, stop=120.0, take_back=tb)
            rr = rest(tape, order)
            assert rr.kind == exp_kind
            m = measure(tape, order, rr, part.end_ms)
            played.append(
                PlayedOrder(
                    coin_idx=0,
                    is_buy=is_buy,
                    s=s,
                    price=100.0,
                    rest_s=60,
                    take_back=tb,
                    measured=m,
                )
            )
        return table_lines([st], {(2, 3): tuple(played)}, counts_sha, _COMMIT, part, min_orders=1)

    expected_buy = [
        f"STEP M code {_COMMIT} part TEXT counts {counts_sha}",
        "M-DROPPED 1",
        "M 2 3 k 1.5 a=0.5 c=0.25 filled 8 before -45.71 after-5 -1.45 after-60 -5.08",
        "M-MISSED 2 3 orders 12 before 31.82 after-5 20.71 after-60 55.62",
        "M-DIFF 2 3 after-5 22.16 error 5.17 after-60 60.70 error 7.36",
        (
            "M-KINDS 2 3 ran-out 5 35.00 79.65 refused 3 -113.33 -30.42 "
            "taken-back 4 137.50 96.12 touched 6 74.00 89.09 gap 1 late 2"
        ),
        "M 2 all filled 8 before -45.71 after-5 -1.45 after-60 -5.08",
        "M-MISSED 2 all orders 12 before 31.82 after-5 20.71 after-60 55.62",
        "M-DIFF 2 all after-5 22.16 error 5.17 after-60 60.70 error 7.36",
        (
            "M-KINDS 2 all ran-out 5 35.00 79.65 refused 3 -113.33 -30.42 "
            "taken-back 4 137.50 96.12 touched 6 74.00 89.09 gap 1 late 2"
        ),
        "M-DROPPED 3",
        "M-DROPPED 4",
        "M-DROPPED 5",
        "M-DROPPED 6",
        "M-DROPPED 7",
        "M-DROPPED 8-5",
        "M-DROPPED 8-1",
        "M-DROPPED 8-4",
        "STEP_M_DONE 0",
    ]
    expected_sell = [
        f"STEP M code {_COMMIT} part TEXT counts {counts_sha}",
        "M-DROPPED 1",
        "M 2 3 k 1.5 a=0.5 c=0.25 filled 8 before -45.71 after-5 -1.41 after-60 -4.92",
        "M-MISSED 2 3 orders 12 before 31.82 after-5 21.11 after-60 57.12",
        "M-DIFF 2 3 after-5 22.52 error 5.22 after-60 62.04 error 7.02",
        (
            "M-KINDS 2 3 ran-out 5 35.00 80.35 refused 3 -113.33 -29.59 "
            "taken-back 4 137.50 98.92 touched 6 74.00 90.94 gap 1 late 2"
        ),
        "M 2 all filled 8 before -45.71 after-5 -1.41 after-60 -4.92",
        "M-MISSED 2 all orders 12 before 31.82 after-5 21.11 after-60 57.12",
        "M-DIFF 2 all after-5 22.52 error 5.22 after-60 62.04 error 7.02",
        (
            "M-KINDS 2 all ran-out 5 35.00 80.35 refused 3 -113.33 -29.59 "
            "taken-back 4 137.50 98.92 touched 6 74.00 90.94 gap 1 late 2"
        ),
        "M-DROPPED 3",
        "M-DROPPED 4",
        "M-DROPPED 5",
        "M-DROPPED 6",
        "M-DROPPED 7",
        "M-DROPPED 8-5",
        "M-DROPPED 8-1",
        "M-DROPPED 8-4",
        "STEP_M_DONE 0",
    ]
    assert _run_side(all_rows, is_buy=True) == expected_buy
    assert _run_side(_mirror_rows(all_rows), is_buy=False) == expected_sell


# T2. few for each group by itself at the command threshold of 100.
def test_few_per_group_at_command_threshold() -> None:
    part = Part(name="FEW", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)

    # (a) 100 filled, 99 ran_out (all touched), 1 refused, none late.
    orders_a = (
        [_make_played(_BASE_S + i, _make_measured("filled", 1.0, 2.0, 3.0)) for i in range(100)]
        + [_make_played(_BASE_S + 200 + i, _make_measured("ran_out", 4.0, 5.0, 6.0, touched=True)) for i in range(99)]
        + [_make_played(_BASE_S + 400, _make_measured("refused", 7.0, 8.0, 9.0))]
    )
    figs_a = figures(orders_a, part)
    assert figs_a.filled_before is not None
    assert figs_a.filled_after_5 is not None
    assert figs_a.filled_after_60 is not None
    assert figs_a.missed_before is not None
    assert figs_a.missed_after_5 is not None
    assert figs_a.missed_after_60 is not None
    assert figs_a.diff_5 is not None
    assert figs_a.error_5 is not None
    assert figs_a.diff_60 is not None
    assert figs_a.error_60 is not None
    assert figs_a.ran_out_before is None
    assert figs_a.ran_out_after_60 is None
    assert figs_a.refused_before is None
    assert figs_a.refused_after_60 is None
    assert figs_a.taken_back_before is None
    assert figs_a.taken_back_after_60 is None
    assert figs_a.touched_before is None
    assert figs_a.touched_after_60 is None

    # (b) 100 refused (1, 2, 3), 100 taken_back (4, 5, 6), 100 ran_out touched (7, 8, 9), no filled.
    orders_b = (
        [_make_played(_BASE_S + i, _make_measured("refused", 1.0, 2.0, 3.0)) for i in range(100)]
        + [_make_played(_BASE_S + 200 + i, _make_measured("taken_back", 4.0, 5.0, 6.0)) for i in range(100)]
        + [_make_played(_BASE_S + 400 + i, _make_measured("ran_out", 7.0, 8.0, 9.0, touched=True)) for i in range(100)]
    )
    figs_b = figures(orders_b, part)
    assert figs_b.refused_before == 1.0
    assert figs_b.refused_after_60 == 3.0
    assert figs_b.taken_back_before == 4.0
    assert figs_b.taken_back_after_60 == 6.0
    assert figs_b.ran_out_before == 7.0
    assert figs_b.ran_out_after_60 == 9.0
    assert figs_b.touched_before == 7.0
    assert figs_b.touched_after_60 == 9.0
    assert figs_b.missed_before == 4.0
    assert figs_b.missed_after_5 == 5.0
    assert figs_b.missed_after_60 == 6.0
    assert figs_b.filled_before is None
    assert figs_b.filled_after_5 is None
    assert figs_b.filled_after_60 is None
    assert figs_b.diff_5 is None
    assert figs_b.error_5 is None
    assert figs_b.diff_60 is None
    assert figs_b.error_60 is None


# T4. The day of an order is the UTC day of s, including its last second (86_399).
def test_day_of_order_is_day_of_s() -> None:
    part = Part(name="DAY-S", first_ms=_BASE_MS, end_ms=_BASE_MS + 3 * DAY_MS, warm_ms=DAY_MS)
    orders = [
        _make_played(_BASE_S + 100, _make_measured("filled", 0.0, 0.0, 0.0)),
        _make_played(_BASE_S + DAY_S + 100, _make_measured("filled", 0.0, 2.0, 2.0)),
        _make_played(_BASE_S + 86_399, _make_measured("ran_out", 0.0, 10.0, 10.0)),
        _make_played(_BASE_S + DAY_S + 200, _make_measured("ran_out", 0.0, 16.0, 16.0)),
    ]
    figs = figures(orders, part, min_orders=1)
    assert figs.filled_after_5 == 1.0
    assert figs.filled_after_60 == 1.0
    assert figs.missed_after_5 == 13.0
    assert figs.missed_after_60 == 13.0
    assert figs.diff_5 is not None and math.isclose(figs.diff_5, 12.0, rel_tol=0.0, abs_tol=1e-12)
    assert figs.diff_60 is not None and math.isclose(figs.diff_60, 12.0, rel_tol=0.0, abs_tol=1e-12)
    exp_err = math.sqrt(3.0)
    assert figs.error_5 is not None and math.isclose(figs.error_5, exp_err, rel_tol=0.0, abs_tol=1e-12)
    assert figs.error_60 is not None and math.isclose(figs.error_60, exp_err, rel_tol=0.0, abs_tol=1e-12)


# T5. Orders differing only in take_back price, plus a sell, through play.
def test_take_back_difference_and_sell_through_play() -> None:
    part, sts, signal_map, windows = _t5_setup()
    _counts, orders_map, stopped = play(
        sts,
        signal_map,
        part,
        windows,
        [_EMPTY_FUNDING] * N_COINS,
        np.zeros((N_COINS, 1), dtype=np.float64),
    )
    assert not stopped
    lines = table_lines(sts, orders_map, "a" * 64, _COMMIT, part, min_orders=1)
    expected_subset = [
        "M-MISSED 5 1 orders 2 before 1750.00 after-5 2000.00 after-60 -1500.00",
        (
            "M-KINDS 5 1 ran-out 1 1000.00 -1000.00 refused 0 few few "
            "taken-back 1 2500.00 -2000.00 touched 0 few few gap 0 late 0"
        ),
        (
            "M-KINDS 5 2 ran-out 2 1750.00 -1500.00 refused 0 few few "
            "taken-back 0 few few touched 0 few few gap 0 late 0"
        ),
        "M-MISSED 5 all orders 3 before 2000.00 after-5 2000.00 after-60 -1666.67",
        (
            "M-KINDS 5 all ran-out 2 1750.00 -1500.00 refused 0 few few "
            "taken-back 1 2500.00 -2000.00 touched 0 few few gap 0 late 0"
        ),
    ]
    indices = [lines.index(ln) for ln in expected_subset]
    assert indices == sorted(indices)


# T6. Idea 8, each source by itself.
def test_idea_8_each_source_alone() -> None:
    part = Part(name="IDEA8", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    sts = [
        Setting(idea=8, number=1, k=2.0, choice=(5, 100, 30), name="s=5 n=100 t=30"),
        Setting(idea=8, number=2, k=2.0, choice=(5, 100, 60), name="s=5 n=100 t=60"),
        Setting(idea=8, number=3, k=5.0, choice=(1, 100, 30), name="s=1 n=100 t=30"),
        Setting(idea=8, number=4, k=5.0, choice=(1, 100, 60), name="s=1 n=100 t=60"),
    ]
    ord_a = _make_played(_BASE_S + 100, _make_measured("filled", 1.0, 2.0, 3.0))
    ord_b = _make_played(_BASE_S + 200, _make_measured("filled", 3.0, 6.0, 9.0))
    ord_c = _make_played(_BASE_S + 300, _make_measured("filled", 10.0, 20.0, 30.0))
    orders_map = {
        (8, 1): (ord_a,),
        (8, 2): (ord_a, ord_b),
        (8, 3): (ord_c,),
        (8, 4): (),
    }
    lines = table_lines(sts, orders_map, "a" * 64, _COMMIT, part, min_orders=1)
    idx_set4_last = max(
        i for i, ln in enumerate(lines) if ln.startswith(("M 8 4 ", "M-MISSED 8 4 ", "M-DIFF 8 4 ", "M-KINDS 8 4 "))
    )
    idx_8_5 = lines.index("M 8-5 all filled 2 before 2.00 after-5 4.00 after-60 6.00")
    idx_8_1 = lines.index("M 8-1 all filled 1 before 10.00 after-5 20.00 after-60 30.00")
    assert idx_set4_last < idx_8_5 < idx_8_1


# T7. Command missed ending with exit 0 on unchanged zero counts.
def test_missed_command_ok_empty_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup_cli_env(tmp_path)
    sts: list[Setting] = env["settings_list"]
    zero_counts = _zero_counts_map(sts)
    empty_orders = {(st.idea, st.number): () for st in sts}
    monkeypatch.setattr(searchmissed_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchmissed_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)
    monkeypatch.setattr(
        searchmissed_mod,
        "collect",
        lambda *_a, **_kw: type("C", (), {"signals": {}, "hourly": np.ones((N_COINS, 2)), "stopped": False})(),
    )
    monkeypatch.setattr(searchmissed_mod, "month_mus", lambda *_a: np.zeros((N_COINS, 14)))
    monkeypatch.setattr(searchmissed_mod.Window, "from_files", classmethod(lambda cls, *_a: None))
    monkeypatch.setattr(searchmissed_mod, "play", lambda *_a, **_kw: (zero_counts, empty_orders, False))

    out = io.StringIO()
    err = io.StringIO()
    rc = main(_cli_args(env), stdout=out, stderr=err)
    assert rc == EXIT_OK
    assert err.getvalue() == ""
    lines = out.getvalue().splitlines()
    assert len(lines) == 291
    assert lines[0] == f"STEP M code {_COMMIT} part LOOK 2023-02 to 2024-03 counts {env['counts_sha']}"
    assert lines[-1] == "STEP_M_DONE 0"
    assert "M-DROPPED 6" in lines
    for ln in lines[1:-1]:
        if ln.startswith("M-DROPPED "):
            continue
        if ln.startswith(("M ", "M-MISSED ")):
            assert ln.endswith("before few after-5 few after-60 few")
        elif ln.startswith("M-DIFF "):
            assert ln.endswith("after-5 few error few after-60 few error few")
        elif ln.startswith("M-KINDS "):
            assert ln.endswith(
                "ran-out 0 few few refused 0 few few taken-back 0 few few touched 0 few few gap 0 late 0"
            )
    assert not env["out_dir"].exists()
    assert env["starts_path"].is_file()
    assert len(env["starts_path"].read_text(encoding="ascii").splitlines()) == 1


# T8. --stop-at clock handling in collect, play stub, and real play.
def test_stop_at_clock_in_collect_and_play(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stop_str = "2027-01-01T00:00:00Z"
    stop_dt = datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC)

    # (a) collect returns stopped=True.
    dir_a = tmp_path / "collect_stop"
    dir_a.mkdir()
    env_a = _setup_cli_env(dir_a)
    seen_a: list[datetime | None] = []
    monkeypatch.setattr(searchmissed_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchmissed_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)

    def _stop_collect(*_a: Any, **kw: Any) -> Any:
        seen_a.append(kw.get("stop_at"))
        return type("C", (), {"signals": {}, "hourly": np.ones((N_COINS, 2)), "stopped": True})()

    monkeypatch.setattr(searchmissed_mod, "collect", _stop_collect)
    out_a = io.StringIO()
    err_a = io.StringIO()
    rc_a = main(_cli_args(env_a, stop_at=stop_str), stdout=out_a, stderr=err_a)
    assert rc_a == EXIT_STOPPED
    assert out_a.getvalue() == ""
    assert err_a.getvalue() == ""
    assert not env_a["out_dir"].exists()
    assert len(env_a["starts_path"].read_text(encoding="ascii").splitlines()) == 1
    assert seen_a == [stop_dt]

    # (b) play returns ({}, {}, True).
    dir_b = tmp_path / "play_stop"
    dir_b.mkdir()
    env_b = _setup_cli_env(dir_b)
    seen_b: list[datetime | None] = []
    monkeypatch.setattr(
        searchmissed_mod,
        "collect",
        lambda *_a, **_kw: type("C", (), {"signals": {}, "hourly": np.ones((N_COINS, 2)), "stopped": False})(),
    )
    monkeypatch.setattr(searchmissed_mod, "month_mus", lambda *_a: np.zeros((N_COINS, 14)))
    monkeypatch.setattr(searchmissed_mod.Window, "from_files", classmethod(lambda cls, *_a: None))

    def _stop_play(*_a: Any, **kw: Any) -> Any:
        seen_b.append(kw.get("stop_at"))
        return {}, {}, True

    monkeypatch.setattr(searchmissed_mod, "play", _stop_play)
    out_b = io.StringIO()
    err_b = io.StringIO()
    rc_b = main(_cli_args(env_b, stop_at=stop_str), stdout=out_b, stderr=err_b)
    assert rc_b == EXIT_STOPPED
    assert out_b.getvalue() == ""
    assert err_b.getvalue() == ""
    assert not env_b["out_dir"].exists()
    assert len(env_b["starts_path"].read_text(encoding="ascii").splitlines()) == 1
    assert seen_b == [stop_dt]

    # (c) Real play on T5 setup with clock at stop_at.
    monkeypatch.undo()
    part, sts, signal_map, windows = _t5_setup()
    res = play(
        sts,
        signal_map,
        part,
        windows,
        [_EMPTY_FUNDING] * N_COINS,
        np.zeros((N_COINS, 1), dtype=np.float64),
        stop_at=stop_dt,
        clock=lambda: stop_dt,
    )
    assert res == ({}, {}, True)


# T9. Control compares all settings, not only up to the first difference.
def test_control_compares_all_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup_cli_env(tmp_path)
    sts: list[Setting] = env["settings_list"]
    assert len(sts) == 64
    obj = json.loads(json.dumps(env["counts_obj"]))
    obj["settings"][0]["signals"] = 1
    obj["settings"][-1]["filled"] = 1
    env["counts_sha"] = _write_sha_json(env["counts_path"], obj)

    zero_counts = _zero_counts_map(sts)
    monkeypatch.setattr(searchmissed_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchmissed_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)
    monkeypatch.setattr(
        searchmissed_mod,
        "collect",
        lambda *_a, **_kw: type("C", (), {"signals": {}, "hourly": np.ones((N_COINS, 2)), "stopped": False})(),
    )
    monkeypatch.setattr(searchmissed_mod, "month_mus", lambda *_a: np.zeros((N_COINS, 14)))
    monkeypatch.setattr(searchmissed_mod.Window, "from_files", classmethod(lambda cls, *_a: None))
    monkeypatch.setattr(searchmissed_mod, "play", lambda *_a, **_kw: (zero_counts, {}, False))

    out = io.StringIO()
    err = io.StringIO()
    rc = main(_cli_args(env), stdout=out, stderr=err)
    assert rc == EXIT_COUNTS_DIFFER
    assert out.getvalue() == ""
    assert err.getvalue() == "missed: counts differ in 2 of 64 settings\n"

    differ = json.loads((env["out_dir"] / COUNTS_DIFFER_FILENAME).read_text(encoding="ascii"))
    assert differ["differ_count"] == 2
    assert differ["total_settings"] == 64
    diff_rows = [row for row in differ["settings"] if row["differs"]]
    assert len(diff_rows) == 2
    assert (diff_rows[0]["idea"], diff_rows[0]["number"]) == (sts[0].idea, sts[0].number)
    assert (diff_rows[1]["idea"], diff_rows[1]["number"]) == (sts[-1].idea, sts[-1].number)


# T10. Window advance_to once per day, grow on TapeShortError, ReplayShortError if grow returns False.
def test_window_advance_grow_and_short_error(monkeypatch: pytest.MonkeyPatch) -> None:
    part = Part(name="WIN", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    st = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    empty_tape = _make_tape([], part.end_ms)

    class _FakeWindow:
        def __init__(self, tape: Tape, *, on_grow: Tape | None = None, symbol: str = "BTCUSDT") -> None:
            self.symbol = symbol
            self.tape = tape
            self._on_grow = on_grow
            self.advance_calls: list[int] = []
            self.grow_calls = 0

        def advance_to(self, day_start_ms: int) -> Tape:
            self.advance_calls.append(day_start_ms)
            return self.tape

        def grow(self) -> bool:
            self.grow_calls += 1
            if self._on_grow is None:
                return False
            self.tape = self._on_grow
            self._on_grow = None
            return True

    def _order_rows(s: int) -> list[tuple[int, float, bool, bool]]:
        a_ms = (s + 1) * 1_000
        c_ms = (s + 61) * 1_000
        return [
            (a_ms - 1, 101.0, False, False),
            (c_ms, 125.0, True, False),
            (c_ms + FIVE_MIN_MS, 150.0, True, False),
            (c_ms + ONE_HOUR_MS, 100.0, True, False),
        ]

    # (a) Coin 0: two orders on day 0 and one on day 1 -> advance_to called for day 0 then day 1.
    s_d0_a = _BASE_S + 100
    s_d0_b = _BASE_S + 5_000
    s_d1_a = _BASE_S + DAY_S + 100
    rows_a = sorted(_order_rows(s_d0_a) + _order_rows(s_d0_b) + _order_rows(s_d1_a), key=lambda r: r[0])
    full_tape_a = _make_tape(rows_a, part.end_ms)
    monkeypatch.setattr(
        searchmissed_mod,
        "_replay_one_order",
        lambda *_a: OrderOutcome(rest=rest(full_tape_a, _a[-1]), plain_exit=None, no_rise_exit=None, mu=None),
    )
    sig_a = _make_signals(
        [
            (s_d0_a, 0, SIDE_BUY_SIGN, 100.0, 60, 120.0, 80.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s_d0_b, 0, SIDE_BUY_SIGN, 100.0, 60, 120.0, 80.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            (s_d1_a, 0, SIDE_BUY_SIGN, 100.0, 60, 120.0, 80.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
        ]
    )
    win0_a = _FakeWindow(full_tape_a)
    windows_a: list[Any] = [win0_a] + [_FakeWindow(empty_tape, symbol=sym) for sym in COINS[1:]]
    _cnt_a, orders_a, stopped_a = play(
        [st],
        {(1, 1): sig_a},
        part,
        windows_a,
        [_EMPTY_FUNDING] * N_COINS,
        np.zeros((N_COINS, 1), dtype=np.float64),
    )
    assert not stopped_a
    assert win0_a.advance_calls == [_BASE_MS, _BASE_MS + DAY_MS]
    assert win0_a.grow_calls == 0
    assert [o.measured.kind for o in orders_a[(1, 1)]] == ["ran_out", "ran_out", "ran_out"]

    # (b) Loaded only up to C + 10 min -> grow called once, after_60 matches full tape.
    rows_b = _order_rows(s_d0_a)
    c_ms = (s_d0_a + 61) * 1_000
    full_tape_b = _make_tape(rows_b, part.end_ms)
    short_end = c_ms + 10 * 60_000
    short_tape_b = _make_tape([r for r in rows_b if r[0] < short_end], part.end_ms, loaded_end_ms=short_end)
    monkeypatch.setattr(
        searchmissed_mod,
        "_replay_one_order",
        lambda *_a: OrderOutcome(rest=rest(full_tape_b, _a[-1]), plain_exit=None, no_rise_exit=None, mu=None),
    )
    sig_b = _make_signals([(s_d0_a, 0, SIDE_BUY_SIGN, 100.0, 60, 120.0, 80.0, 5.0, KIND_CODE_TOUCH, True, math.nan)])
    win0_b = _FakeWindow(short_tape_b, on_grow=full_tape_b)
    windows_b: list[Any] = [win0_b] + [_FakeWindow(empty_tape, symbol=sym) for sym in COINS[1:]]
    _cnt_b, orders_b, stopped_b = play(
        [st],
        {(1, 1): sig_b},
        part,
        windows_b,
        [_EMPTY_FUNDING] * N_COINS,
        np.zeros((N_COINS, 1), dtype=np.float64),
    )
    assert not stopped_b
    assert win0_b.grow_calls == 1
    assert math.isclose(orders_b[(1, 1)][0].measured.after_60, -2000.0, rel_tol=0.0, abs_tol=1e-12)

    # (c) grow returns False -> ReplayShortError.
    win0_c = _FakeWindow(short_tape_b, on_grow=None)
    windows_c: list[Any] = [win0_c] + [_FakeWindow(empty_tape, symbol=sym) for sym in COINS[1:]]
    with pytest.raises(ReplayShortError):
        play(
            [st],
            {(1, 1): sig_b},
            part,
            windows_c,
            [_EMPTY_FUNDING] * N_COINS,
            np.zeros((N_COINS, 1), dtype=np.float64),
        )
    assert win0_c.grow_calls == 1


# T11. Lookup callable with empty kept raises RuntimeError.
def test_lookup_missing_order_raises() -> None:
    fn = _lookup({}, [])
    order = Order(is_buy=True, s=_BASE_S + 100, price=100.0, rest_s=60, target=120.0, stop=80.0)
    with pytest.raises(RuntimeError):
        fn(0, order)


# T12. Command example writes 326 EXAMPLE-prefixed lines and one start line with part EXAMPLE.
def test_example_command(tmp_path: Path) -> None:
    out_dir = tmp_path / "example-out"
    starts_path = tmp_path / "example-starts.jsonl"
    out = io.StringIO()
    err = io.StringIO()
    rc = main(["example", "--out", str(out_dir), "--starts", str(starts_path)], stdout=out, stderr=err)
    assert rc == EXIT_OK
    assert err.getvalue() == ""
    lines = out.getvalue().splitlines()
    assert len(lines) == 326
    assert all(ln.startswith(EXAMPLE_PREFIX) for ln in lines)
    assert lines[-1] == f"{EXAMPLE_PREFIX}STEP_M_DONE 0"
    # The example shows a mean from one order on: 1 to 99 filled orders and none of the group late give three numbers.
    small = [
        filled_line.split(" before ")[1]
        for filled_line, kinds_line in zip(lines[1:-1:4], lines[4:-1:4], strict=True)
        if 0 < int(filled_line.split(" filled ")[1].split(" ")[0]) < 100 and kinds_line.endswith(" late 0")
    ]
    assert small
    assert not any("few" in means for means in small)
    start_lines = starts_path.read_text(encoding="ascii").splitlines()
    assert len(start_lines) == 1
    assert json.loads(start_lines[0])["part"] == "EXAMPLE"


# T13. Counts differ and _write_counts_differ raises OSError or RefusalError -> exit 3 and two stderr lines.
@pytest.mark.parametrize("exc_cls,msg", [(OSError, "disk"), (RefusalError, "there")])
def test_counts_differ_write_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc_cls: type[Exception],
    msg: str,
) -> None:
    env = _setup_cli_env(tmp_path)
    sts: list[Setting] = env["settings_list"]
    assert len(sts) == 64
    obj = json.loads(json.dumps(env["counts_obj"]))
    obj["settings"][0]["signals"] = 1
    obj["settings"][-1]["filled"] = 1
    env["counts_sha"] = _write_sha_json(env["counts_path"], obj)

    zero_counts = _zero_counts_map(sts)
    monkeypatch.setattr(searchmissed_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchmissed_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)
    monkeypatch.setattr(
        searchmissed_mod,
        "collect",
        lambda *_a, **_kw: type("C", (), {"signals": {}, "hourly": np.ones((N_COINS, 2)), "stopped": False})(),
    )
    monkeypatch.setattr(searchmissed_mod, "month_mus", lambda *_a: np.zeros((N_COINS, 14)))
    monkeypatch.setattr(searchmissed_mod.Window, "from_files", classmethod(lambda cls, *_a: None))
    monkeypatch.setattr(searchmissed_mod, "play", lambda *_a, **_kw: (zero_counts, {}, False))

    def _fail_write(*_a: Any, **_kw: Any) -> None:
        raise exc_cls(msg)

    monkeypatch.setattr(searchmissed_mod, "_write_counts_differ", _fail_write)

    out = io.StringIO()
    err = io.StringIO()
    rc = main(_cli_args(env), stdout=out, stderr=err)
    assert rc == EXIT_COUNTS_DIFFER
    assert out.getvalue() == ""
    assert err.getvalue() == (
        f"missed: counts differ in 2 of 64 settings\nmissed: counts-differ.json not written: {exc_cls.__name__}\n"
    )


# T15. _strip_outcome drops price, funding_bp, result_bp, and ahead; leaves unfilled unchanged.
def test_strip_outcome_fields() -> None:
    plain = Exit(kind="target", price=101.0, resting=True, end_ms=9_000, funding_bp=-1.5, result_bp=97.0, ahead=True)
    no_rise = Exit(kind="stop", price=99.0, resting=False, end_ms=8_000, funding_bp=-0.5, result_bp=-103.0, ahead=False)
    filled = OrderOutcome(rest=Rest("filled", 5_000, 3), plain_exit=plain, no_rise_exit=no_rise, mu=0.25)

    stripped = _strip_outcome(filled)
    assert stripped.rest == filled.rest
    assert stripped.mu == 0.25
    assert stripped.plain_exit is not None
    assert stripped.no_rise_exit is not None

    assert stripped.plain_exit.kind == "target"
    assert stripped.plain_exit.resting is True
    assert stripped.plain_exit.end_ms == 9_000
    assert math.isnan(stripped.plain_exit.price)
    assert math.isnan(stripped.plain_exit.funding_bp)
    assert math.isnan(stripped.plain_exit.result_bp)
    assert stripped.plain_exit.ahead is None

    assert stripped.no_rise_exit.kind == "stop"
    assert stripped.no_rise_exit.resting is False
    assert stripped.no_rise_exit.end_ms == 8_000
    assert math.isnan(stripped.no_rise_exit.price)
    assert math.isnan(stripped.no_rise_exit.funding_bp)
    assert math.isnan(stripped.no_rise_exit.result_bp)
    assert stripped.no_rise_exit.ahead is None

    unfilled = OrderOutcome(rest=Rest("ran_out", 61_000, 2), plain_exit=None, no_rise_exit=None, mu=None)
    assert _strip_outcome(unfilled) is unfilled


# U1. Late refused and late taken_back orders are excluded from all means.
def test_late_refused_and_taken_back_excluded_from_means() -> None:
    part = Part(name="LATE-MISSED", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    played = [
        _make_played(_BASE_S + 10, _make_measured("refused", 1.0, 2.0, 3.0)),
        _make_played(_BASE_S + 20, _make_measured("refused", math.nan, math.nan, math.nan, late=True)),
        _make_played(_BASE_S + 30, _make_measured("taken_back", 4.0, 5.0, 6.0)),
        _make_played(_BASE_S + 40, _make_measured("taken_back", math.nan, math.nan, math.nan, touched=True, late=True)),
    ]
    figs = figures(played, part, min_orders=1)
    assert figs.missed == 4
    assert figs.refused == 2
    assert figs.taken_back == 2
    assert figs.touched == 1
    assert figs.late == 2
    assert figs.refused_before == 1.0
    assert figs.refused_after_60 == 3.0
    assert figs.taken_back_before == 4.0
    assert figs.taken_back_after_60 == 6.0
    assert figs.missed_before == 2.5
    assert figs.missed_after_5 == 3.5
    assert figs.missed_after_60 == 4.5
    assert figs.touched_before is None
    assert figs.touched_after_60 is None


# U2. Every field of the idea-level deduplication key keeps distinct orders apart.
@pytest.mark.parametrize(
    "diff_kwargs",
    [
        {"coin_idx": 1},
        {"is_buy": False},
        {"s": _BASE_S + 11},
        {"price": 100.5},
        {"rest_s": 120},
        {"take_back": 105.0},
    ],
)
def test_idea_order_key_all_fields(diff_kwargs: dict[str, Any]) -> None:
    part = Part(name="KEY", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    st1 = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    st2 = Setting(idea=1, number=2, k=3.0, choice=(0.5, 0.10), name="a=0.5 c=0.1")
    ord1 = _make_played(
        _BASE_S + 10,
        _make_measured("filled", 1.0, 1.0, 1.0),
        coin_idx=0,
        is_buy=True,
        price=100.0,
        rest_s=60,
        take_back=None,
    )
    kw2: dict[str, Any] = {
        "s": _BASE_S + 10,
        "measured": _make_measured("filled", 3.0, 3.0, 3.0),
        "coin_idx": 0,
        "is_buy": True,
        "price": 100.0,
        "rest_s": 60,
        "take_back": None,
    }
    kw2.update(diff_kwargs)
    ord2 = _make_played(**kw2)
    lines = table_lines([st1, st2], {(1, 1): (ord1,), (1, 2): (ord2,)}, "a" * 64, _COMMIT, part, min_orders=1)
    assert "M 1 all filled 2 before 2.00 after-5 2.00 after-60 2.00" in lines


# U3. The day of a filled order is the UTC day of s, including its last second (86_399).
def test_day_of_filled_order_is_day_of_s() -> None:
    part = Part(name="DAY-S-FILLED", first_ms=_BASE_MS, end_ms=_BASE_MS + 3 * DAY_MS, warm_ms=DAY_MS)
    orders = [
        _make_played(_BASE_S + 100, _make_measured("ran_out", 0.0, 0.0, 0.0)),
        _make_played(_BASE_S + DAY_S + 100, _make_measured("ran_out", 0.0, 2.0, 2.0)),
        _make_played(_BASE_S + 86_399, _make_measured("filled", 0.0, 10.0, 10.0)),
        _make_played(_BASE_S + DAY_S + 200, _make_measured("filled", 0.0, 16.0, 16.0)),
    ]
    figs = figures(orders, part, min_orders=1)
    assert figs.missed_after_5 == 1.0
    assert figs.missed_after_60 == 1.0
    assert figs.filled_after_5 == 13.0
    assert figs.filled_after_60 == 13.0
    assert figs.diff_5 is not None and math.isclose(figs.diff_5, -12.0, rel_tol=0.0, abs_tol=1e-12)
    assert figs.diff_60 is not None and math.isclose(figs.diff_60, -12.0, rel_tol=0.0, abs_tol=1e-12)
    exp_err = math.sqrt(3.0)
    assert figs.error_5 is not None and math.isclose(figs.error_5, exp_err, rel_tol=0.0, abs_tol=1e-12)
    assert figs.error_60 is not None and math.isclose(figs.error_60, exp_err, rel_tol=0.0, abs_tol=1e-12)


# U4. Command missed enforces the 100-order threshold for setting and idea lines.
def test_missed_command_threshold_100(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup_cli_env(tmp_path)
    sts: list[Setting] = env["settings_list"]
    assert (sts[0].idea, sts[0].number) == (1, 1)
    assert (sts[1].idea, sts[1].number) == (1, 2)
    zero_counts = _zero_counts_map(sts)
    base_s = LOOK.first_ms // 1_000
    m = _make_measured("filled", 1.0, 2.0, 3.0)
    orders_map: dict[tuple[int, int], tuple[PlayedOrder, ...]] = {(st.idea, st.number): () for st in sts}
    orders_map[(1, 1)] = tuple(
        _make_played(base_s + i, m, coin_idx=0, is_buy=True, price=100.0, rest_s=60, take_back=None) for i in range(99)
    )
    orders_map[(1, 2)] = tuple(
        _make_played(base_s + i, m, coin_idx=0, is_buy=True, price=100.0, rest_s=60, take_back=None) for i in range(100)
    )
    monkeypatch.setattr(searchmissed_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchmissed_mod, "read_funding", lambda *_a: _EMPTY_FUNDING)
    monkeypatch.setattr(
        searchmissed_mod,
        "collect",
        lambda *_a, **_kw: type("C", (), {"signals": {}, "hourly": np.ones((N_COINS, 2)), "stopped": False})(),
    )
    monkeypatch.setattr(searchmissed_mod, "month_mus", lambda *_a: np.zeros((N_COINS, 14)))
    monkeypatch.setattr(searchmissed_mod.Window, "from_files", classmethod(lambda cls, *_a: None))
    monkeypatch.setattr(searchmissed_mod, "play", lambda *_a, **_kw: (zero_counts, orders_map, False))

    out = io.StringIO()
    err = io.StringIO()
    rc = main(_cli_args(env), stdout=out, stderr=err)
    assert rc == EXIT_OK
    assert err.getvalue() == ""
    lines = out.getvalue().splitlines()
    m1_1 = next(ln for ln in lines if ln.startswith("M 1 1 "))
    m1_2 = next(ln for ln in lines if ln.startswith("M 1 2 "))
    assert m1_1.endswith(" filled 99 before few after-5 few after-60 few")
    assert m1_2.endswith(" filled 100 before 1.00 after-5 2.00 after-60 3.00")
    assert "M 1 all filled 100 before 1.00 after-5 2.00 after-60 3.00" in lines


# U6. run_accounts sees stripped outcomes (price, funding_bp, result_bp NaN; ahead None) in both passes.
def test_run_accounts_receives_stripped_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    part = Part(name="NORES", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    s0 = _BASE_S + 100
    st = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    sig_map = {
        (1, 1): _make_signals([(s0, 0, SIDE_BUY_SIGN, 100.0, 60, 120.0, 80.0, 5.0, KIND_CODE_TOUCH, True, math.nan)])
    }
    rows = [
        ((s0 + 1) * 1_000 - 1, 101.0, False),
        ((s0 + 5) * 1_000, 99.0, False),
        ((s0 + 10) * 1_000, 125.0, True),
        ((s0 + 61) * 1_000, 110.0, True),
        ((s0 + 61) * 1_000 + ONE_HOUR_MS, 115.0, True),
    ]
    windows = [
        Window([_make_chunk(rows)] if c == 0 else [], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
        for c, sym in enumerate(COINS)
    ]

    real_run_accounts = searchmissed_mod.run_accounts
    seen: list[OrderOutcome] = []

    def _spy_run_accounts(*args: Any, **kwargs: Any) -> Any:
        inner_run_order = kwargs["run_order"]

        def _spy_order(coin_idx: int, order: Order) -> OrderOutcome:
            outcome = inner_run_order(coin_idx, order)
            seen.append(outcome)
            return outcome

        kwargs["run_order"] = _spy_order
        return real_run_accounts(*args, **kwargs)

    monkeypatch.setattr(searchmissed_mod, "run_accounts", _spy_run_accounts)
    _cnt, _orders_map, stopped = play(
        [st],
        sig_map,
        part,
        windows,
        [_EMPTY_FUNDING] * N_COINS,
        np.zeros((N_COINS, 1), dtype=np.float64),
    )
    assert not stopped
    assert len(seen) == 2
    for outcome in seen:
        assert outcome.rest.kind == "filled"
        assert outcome.plain_exit is not None
        assert outcome.no_rise_exit is not None
        for ex in (outcome.plain_exit, outcome.no_rise_exit):
            assert math.isnan(ex.price)
            assert math.isnan(ex.funding_bp)
            assert math.isnan(ex.result_bp)
            assert ex.ahead is None


# U7. Orders differing only in stop or only in target are played independently.
def test_target_and_stop_difference_through_play() -> None:
    part = Part(name="U7", first_ms=_BASE_MS, end_ms=_BASE_MS + 2 * DAY_MS, warm_ms=DAY_MS)
    s1 = _BASE_S + 100
    s2 = s1 + 60
    s3 = s1 + 200
    a_ms = 1_000 * (s1 + 1)

    st1 = Setting(idea=1, number=1, k=3.0, choice=(0.5, 0.25), name="a=0.5 c=0.25")
    st2 = Setting(idea=1, number=2, k=3.0, choice=(0.5, 0.10), name="a=0.5 c=0.1")
    st3 = Setting(idea=1, number=3, k=3.0, choice=(0.25, 0.25), name="a=0.25 c=0.25")

    def _sigs(target_s1: float, stop_s1: float) -> LookSignals:
        return _make_signals(
            [
                (s1, 0, SIDE_BUY_SIGN, 100.0, 60, target_s1, stop_s1, 5.0, KIND_CODE_TOUCH, True, math.nan),
                (s2, 0, SIDE_BUY_SIGN, 50.0, 60, 60.0, 40.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
                (s3, 0, SIDE_BUY_SIGN, 50.0, 60, 60.0, 40.0, 5.0, KIND_CODE_TOUCH, True, math.nan),
            ]
        )

    signal_map = {
        (1, 1): _sigs(120.0, 95.0),
        (1, 2): _sigs(120.0, 80.0),
        (1, 3): _sigs(102.0, 80.0),
    }
    c0_rows = [
        (a_ms - 1, 101.0, False),
        (a_ms + 10_000, 99.0, False),
        (a_ms + 20_000, 94.0, False),
        (a_ms + 20_500, 94.0, False),
        (a_ms + 130_000, 103.0, True),
    ]
    windows = [
        Window([_make_chunk(c0_rows)] if c == 0 else [], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
        for c, sym in enumerate(COINS)
    ]
    counts_map, orders_map, stopped = play(
        [st1, st2, st3],
        signal_map,
        part,
        windows,
        [_EMPTY_FUNDING] * N_COINS,
        np.zeros((N_COINS, 1), dtype=np.float64),
    )
    assert not stopped
    assert [o.s for o in orders_map[(1, 1)]] == [s1, s2, s3]
    assert [o.s for o in orders_map[(1, 2)]] == [s1]
    assert [o.s for o in orders_map[(1, 3)]] == [s1, s3]
    assert counts_map[(1, 1)].skipped == 0
    assert counts_map[(1, 2)].skipped == 2
    assert counts_map[(1, 3)].skipped == 1
