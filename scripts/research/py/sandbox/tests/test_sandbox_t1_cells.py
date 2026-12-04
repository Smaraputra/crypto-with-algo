"""Tests for sandbox.t1_cells: the cell engine on hand-built bars, the fast version against the bar loop, and the
properties of both on random-walk bars. Synthetic arrays only."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from sandbox import t1_cells as cells
from sandbox import t1_declaration, t1_signals

C = 0.125  # a cost per side that adds exactly in binary
BASE = 100.0
ENTRY_IDS = tuple(t1_signals.entry_ids_by_family())
EXIT_IDS = tuple(t1_declaration.EXITS)
NAN = math.nan


# 1. Helpers for hand-built cases. A case is written in the LONG view as deltas from BASE and mirrored for a short.


def px(sgn: int, delta: float) -> float:
    return BASE + sgn * delta


def view_bars(sgn: int, rows: list[tuple[float, float, float, float]]) -> tuple[np.ndarray, ...]:
    """Open, high, low, close from long-view rows (open, high, low, close) as deltas. A short mirrors the prices."""
    o = [px(sgn, r[0]) for r in rows]
    c = [px(sgn, r[3]) for r in rows]
    if sgn == 1:
        h = [px(1, r[1]) for r in rows]
        lo = [px(1, r[2]) for r in rows]
    else:
        h = [px(-1, r[2]) for r in rows]
        lo = [px(-1, r[1]) for r in rows]
    return tuple(np.array(a, dtype=np.float64) for a in (o, h, lo, c))


def flat_rows(n: int) -> list[tuple[float, float, float, float]]:
    """Bars that touch no level of a 2 u stop (4 below) or a 4 u target (8 above): open 0, high 1, low -1, close 0."""
    return [(0.0, 1.0, -1.0, 0.0)] * n


def drifting_rows(n: int) -> list[tuple[float, float, float, float]]:
    """Bars with a different open on each bar, so that an exit price names its bar: open i / 4, range of 1."""
    return [(i / 4, i / 4 + 1.0, i / 4 - 1.0, i / 4) for i in range(n)]


def make_state(n: int, exit_long: tuple[int, ...] = (), exit_short: tuple[int, ...] = ()) -> t1_signals.EntryState:
    zeros = np.zeros(n, dtype=bool)
    xl, xs = zeros.copy(), zeros.copy()
    xl[list(exit_long)] = True
    xs[list(exit_short)] = True
    return t1_signals.EntryState(np.ones(n, dtype=bool), zeros.copy(), zeros.copy(), xl, xs, 0)


def assert_runs_equal(a: cells.CellRun, b: cells.CellRun, label: str = "") -> None:
    assert a.dropped_entries == b.dropped_entries, label
    for name in ("held", "side", "position_at_open"):
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name), err_msg=f"{name} {label}")
    for name in ("rel", "cost"):
        np.testing.assert_allclose(getattr(a, name), getattr(b, name), rtol=1e-12, atol=0, err_msg=f"{name} {label}")
    pd.testing.assert_frame_equal(a.trades, b.trades, check_exact=False, rtol=1e-12, atol=0, obj=f"trades {label}")


def run(
    sgn: int,
    rows: list[tuple[float, float, float, float]],
    *,
    exit_id: str | None = None,
    rule: cells.ExitRule | None = None,
    triggers: tuple[tuple[int, int], ...] = ((0, 1),),
    exit_view_long: tuple[int, ...] = (),
    exit_view_short: tuple[int, ...] = (),
    delay: int = 0,
    flip: bool = False,
    score_from: int = 0,
    unit: float = 2.0,
) -> cells.CellRun:
    """Run the fast version and the bar loop on a long-view case (mirrored for sgn = -1) and check they agree.

    `triggers` are (bar, side) in the view: side +1 is a trigger of the view's long. `exit_view_long` are the bars at
    which the signal exit of a view-long position holds, `exit_view_short` those of a view-short position.
    """
    n = len(rows)
    o, h, lo, c = view_bars(sgn, rows)
    fl = np.zeros(n, dtype=bool)
    fs = np.zeros(n, dtype=bool)
    for bar, side in triggers:
        (fl if side * sgn == 1 else fs)[bar] = True
    x_long, x_short = (exit_view_long, exit_view_short) if sgn == 1 else (exit_view_short, exit_view_long)
    state = make_state(n, x_long, x_short)
    the_rule = rule if rule is not None else cells.exit_rule(exit_id or "t10")
    u = np.full(n, unit)
    args = (o, h, lo, c, u, state, fl, fs, the_rule, delay, C, score_from)
    fast = cells.run_cell(*args, flip=flip)
    ref = cells.reference_run_cell(*args, flip=flip)
    assert_runs_equal(fast, ref, "hand-built case")
    return fast


def expect_trades(sgn: int, run_: cells.CellRun, expected: list[dict]) -> None:
    """Compare the trades frame with literal rows. Prices and levels are long-view deltas, mirrored through `px`."""
    rows = []
    for t in expected:
        stop = t.get("stop")
        target = t.get("target")
        rows.append(
            (
                sgn * t.get("side", 1),
                t["signal"],
                t["entry"],
                t["exit"],
                px(sgn, t["entry_px"]),
                px(sgn, t["exit_px"]),
                t.get("unit", 2.0),
                t["kind"],
                t.get("intrabar", False),
                NAN if stop is None else px(sgn, stop),
                NAN if target is None else px(sgn, target),
                t.get("exit_signal", -1),
                t.get("marked", False),
                t.get("carried", False),
            )
        )
    expected_frame = pd.DataFrame(rows, columns=list(cells.TRADE_COLUMNS)).astype(run_.trades.dtypes.to_dict())
    pd.testing.assert_frame_equal(run_.trades, expected_frame, check_exact=False, rtol=1e-12, atol=0)


def expect_arrays(
    sgn: int,
    run_: cells.CellRun,
    n: int,
    *,
    held: tuple[int, ...],
    sides: dict[int, int],
    costs: dict[int, int],
    rel: dict[int, float],
    at_open: dict[int, int] | None = None,
    dropped: int = 0,
) -> None:
    """Literal arrays: `held` bars, side per held bar (view side), cost in units of C, price relative per bar."""
    exp_held = np.zeros(n, dtype=bool)
    exp_held[list(held)] = True
    np.testing.assert_array_equal(run_.held, exp_held)
    exp_side = np.zeros(n, dtype=np.int8)
    for bar, side in sides.items():
        exp_side[bar] = side * sgn
    np.testing.assert_array_equal(run_.side, exp_side)
    exp_cost = np.zeros(n)
    for bar, count in costs.items():
        exp_cost[bar] = count * C
    np.testing.assert_allclose(run_.cost, exp_cost, rtol=0, atol=0)
    exp_rel = np.ones(n)
    for bar, value in rel.items():
        exp_rel[bar] = value
    np.testing.assert_allclose(run_.rel, exp_rel, rtol=1e-12, atol=0)
    exp_open = np.zeros(n, dtype=np.int8)
    for bar, side in (at_open if at_open is not None else sides).items():
        exp_open[bar] = side * sgn
    np.testing.assert_array_equal(run_.position_at_open, exp_open)
    assert run_.dropped_entries == dropped


def rel_of(sgn: int, end: float, start: float) -> float:
    return px(sgn, end) / px(sgn, start)


SIDES = pytest.mark.parametrize("sgn", [1, -1], ids=["long", "short"])


# 2. Hand-built cases, each for a long and for its mirror


@SIDES
def test_stop_first_when_stop_and_target_are_both_touched_in_one_bar(sgn: int) -> None:
    rows = [*flat_rows(1), (0.0, 9.0, -5.0, 0.0), *flat_rows(2)]
    r = run(sgn, rows, exit_id="s2tp4")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=1, entry_px=0, exit_px=-4, kind="stop", intrabar=True, stop=-4, target=8)],
    )
    expect_arrays(sgn, r, 4, held=(1,), sides={1: 1}, costs={1: 2}, rel={1: rel_of(sgn, -4, 0)}, at_open={1: 1})


@SIDES
def test_a_gap_through_the_stop_fills_at_the_open(sgn: int) -> None:
    rows = [*flat_rows(2), (-6.0, -5.0, -8.0, -7.0), *flat_rows(1)]
    r = run(sgn, rows, exit_id="s2tp4")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=2, entry_px=0, exit_px=-6, kind="stop", intrabar=True, stop=-4, target=8)],
    )
    expect_arrays(
        sgn,
        r,
        4,
        held=(1, 2),
        sides={1: 1, 2: 1},
        costs={1: 1, 2: 1},
        rel={1: rel_of(sgn, -6, 0), 2: 1.0},
        at_open={1: 1, 2: 1},
    )


@SIDES
def test_the_target_fills_only_when_the_bar_trades_beyond_it_and_at_its_level(sgn: int) -> None:
    rows = [*flat_rows(2), (0.0, 9.0, -1.0, 8.0), *flat_rows(1)]
    r = run(sgn, rows, exit_id="s2tp4")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=2, entry_px=0, exit_px=8, kind="target", intrabar=True, stop=-4, target=8)],
    )
    # A bar that opens beyond the target fills at the target level, not at the open (no gain from the gap).
    rows = [*flat_rows(2), (10.0, 11.0, 9.0, 10.0), *flat_rows(1)]
    r = run(sgn, rows, exit_id="s2tp4")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=2, entry_px=0, exit_px=8, kind="target", intrabar=True, stop=-4, target=8)],
    )
    np.testing.assert_allclose(r.rel[2], rel_of(sgn, 8, 10), rtol=1e-12)


@SIDES
def test_a_target_touched_only_at_equality_does_not_fill(sgn: int) -> None:
    rows = [*flat_rows(2), (0.0, 8.0, -1.0, 4.0), *flat_rows(1)]
    r = run(sgn, rows, exit_id="s2tp4")
    expect_trades(
        sgn,
        r,
        [
            dict(
                signal=0,
                entry=1,
                exit=3,
                entry_px=0,
                exit_px=0,
                kind="end",
                stop=-4,
                target=8,
                marked=True,
            )
        ],
    )


@SIDES
def test_a_stop_touched_at_equality_fills(sgn: int) -> None:
    rows = [*flat_rows(2), (0.0, 1.0, -4.0, -2.0), *flat_rows(1)]
    r = run(sgn, rows, exit_id="s2tp4")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=2, entry_px=0, exit_px=-4, kind="stop", intrabar=True, stop=-4, target=8)],
    )


@SIDES
def test_the_trailing_level_uses_the_previous_bars_high_only(sgn: int) -> None:
    # Bar 1 (the entry bar) has a high of 3, so the level in bar 2 is 3 - 4 = -1. Bar 2's own high of 10 is not used:
    # if it were, the level would be 6, the open of bar 2 (2) would be through it and the fill would be at 2.
    rows = [*flat_rows(1), (0.0, 3.0, -1.0, 2.0), (2.0, 10.0, -1.0, 5.0), *flat_rows(1)]
    r = run(sgn, rows, exit_id="tr2")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=2, entry_px=0, exit_px=-1, kind="trail", intrabar=True, stop=-1)],
    )
    expect_arrays(
        sgn,
        r,
        4,
        held=(1, 2),
        sides={1: 1, 2: 1},
        costs={1: 1, 2: 1},
        rel={1: rel_of(sgn, 2, 0), 2: rel_of(sgn, -1, 2)},
    )


@SIDES
def test_the_trailing_level_ratchets_up_and_never_down(sgn: int) -> None:
    rows = [
        *flat_rows(1),
        (0.0, 6.0, -1.0, 5.0),  # entry bar, level 0 - 4 = -4, not touched
        (5.0, 5.5, 3.0, 4.0),  # level 6 - 4 = 2, low 3 is above it
        (4.0, 5.0, 2.5, 3.0),  # the highs fell: the level stays at 2 (a last-high level would be 1.5)
        (3.0, 4.0, 2.0, 2.5),  # low 2 touches the level 2
        *flat_rows(1),
    ]
    r = run(sgn, rows, exit_id="tr2")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=4, entry_px=0, exit_px=2, kind="trail", intrabar=True, stop=2)],
    )


@SIDES
def test_a_trailing_gap_through_the_level_fills_at_the_open(sgn: int) -> None:
    rows = [*flat_rows(1), (0.0, 6.0, -1.0, 5.0), (1.0, 2.0, 0.5, 1.5), *flat_rows(1)]
    r = run(sgn, rows, exit_id="tr2")
    # The level in bar 2 is 6 - 4 = 2 and the bar opens at 1, through it.
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=2, entry_px=0, exit_px=1, kind="trail", intrabar=True, stop=2)],
    )


@SIDES
def test_a_time_stop_counts_from_the_entry_and_moves_with_the_delay(sgn: int) -> None:
    rows = drifting_rows(14)
    r0 = run(sgn, rows, exit_id="t10", delay=0)
    expect_trades(sgn, r0, [dict(signal=0, entry=1, exit=11, entry_px=0.25, exit_px=2.75, kind="time")])
    expect_arrays(
        sgn,
        r0,
        14,
        held=tuple(range(1, 11)),
        sides=dict.fromkeys(range(1, 11), 1),
        costs={1: 1, 11: 1},
        rel={j: rel_of(sgn, (j + 1) / 4, j / 4) for j in range(1, 11)},
    )
    r1 = run(sgn, rows, exit_id="t10", delay=1)
    expect_trades(sgn, r1, [dict(signal=0, entry=2, exit=12, entry_px=0.5, exit_px=3.0, kind="time")])
    assert r1.held.tolist() == [j in range(2, 12) for j in range(14)]


@SIDES
def test_a_time_stop_whose_bar_does_not_exist_is_marked_open_at_the_end(sgn: int) -> None:
    rows = drifting_rows(11)  # entry at 1, the time exit would be at bar 11
    r = run(sgn, rows, exit_id="t10")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=10, entry_px=0.25, exit_px=2.5, kind="end", marked=True)],
    )


@SIDES
def test_a_signal_exit_without_a_flip_ignores_the_opposite_trigger(sgn: int) -> None:
    rows = drifting_rows(8)
    r = run(
        sgn,
        rows,
        exit_id="sig",
        triggers=((0, 1), (3, -1), (5, 1)),
        exit_view_long=(3,),
        flip=False,
    )
    expect_trades(
        sgn,
        r,
        [
            dict(signal=0, entry=1, exit=4, entry_px=0.25, exit_px=1.0, kind="signal", exit_signal=3),
            dict(signal=5, entry=6, exit=7, entry_px=1.5, exit_px=1.75, kind="end", marked=True),
        ],
    )
    assert r.cost.tolist() == [0.0, C, 0.0, 0.0, C, 0.0, C, 0.0]
    assert r.position_at_open.tolist() == [0, sgn, sgn, sgn, 0, 0, sgn, sgn]


@SIDES
def test_a_signal_exit_with_a_flip_opens_the_opposite_trade_at_the_same_open(sgn: int) -> None:
    rows = drifting_rows(8)
    r = run(
        sgn,
        rows,
        exit_id="sig",
        triggers=((0, 1), (3, -1), (5, 1)),
        exit_view_long=(3,),
        flip=True,
    )
    expect_trades(
        sgn,
        r,
        [
            dict(signal=0, entry=1, exit=4, entry_px=0.25, exit_px=1.0, kind="signal", exit_signal=3),
            dict(side=-1, signal=3, entry=4, exit=7, entry_px=1.0, exit_px=1.75, kind="end", marked=True),
        ],
    )
    # Both costs fall on bar 4, and the trigger of bar 5 is ignored (a position is open).
    assert r.cost.tolist() == [0.0, C, 0.0, 0.0, 2 * C, 0.0, 0.0, 0.0]
    assert r.side.tolist() == [0, sgn, sgn, sgn, -sgn, -sgn, -sgn, -sgn]


@SIDES
def test_the_delay_arm_moves_the_entry_and_the_signal_exit(sgn: int) -> None:
    rows = drifting_rows(9)
    r = run(sgn, rows, exit_id="sig", exit_view_long=(3,), delay=1)
    # Signal at 0 fills at 2. The exit condition of bar 3 fills at 5, and the trade is read back from the exit bar.
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=2, exit=5, entry_px=0.5, exit_px=1.25, kind="signal", exit_signal=3)],
    )
    assert r.held.tolist() == [j in (2, 3, 4) for j in range(9)]


@SIDES
def test_the_delay_arm_does_not_delay_the_stop(sgn: int) -> None:
    rows = [*flat_rows(3), (0.0, 1.0, -5.0, -4.0), *flat_rows(3)]
    r0 = run(sgn, rows, exit_id="s2sig", delay=0)
    r1 = run(sgn, rows, exit_id="s2sig", delay=1)
    expect_trades(
        sgn, r0, [dict(signal=0, entry=1, exit=3, entry_px=0, exit_px=-4, kind="stop", intrabar=True, stop=-4)]
    )
    expect_trades(
        sgn, r1, [dict(signal=0, entry=2, exit=3, entry_px=0, exit_px=-4, kind="stop", intrabar=True, stop=-4)]
    )


@SIDES
def test_an_open_trade_at_the_end_of_the_data_is_marked_at_the_last_close(sgn: int) -> None:
    rows = [*flat_rows(5), (0.0, 1.0, -1.0, 0.5)]
    r = run(sgn, rows, exit_id="t40")
    expect_trades(sgn, r, [dict(signal=0, entry=1, exit=5, entry_px=0, exit_px=0.5, kind="end", marked=True)])
    expect_arrays(
        sgn,
        r,
        6,
        held=(1, 2, 3, 4, 5),
        sides=dict.fromkeys(range(1, 6), 1),
        costs={1: 1},
        rel={5: rel_of(sgn, 0.5, 0)},
    )


@SIDES
def test_an_entry_whose_fill_bar_does_not_exist_is_dropped_and_counted_once(sgn: int) -> None:
    r = run(sgn, flat_rows(4), exit_id="t10", triggers=((3, 1),))
    assert len(r.trades) == 0
    assert r.dropped_entries == 1
    # With the delay the signal of bar 2 has no fill bar either, and the trigger of bar 3 is ignored while it waits.
    r = run(sgn, flat_rows(4), exit_id="t10", triggers=((2, 1), (3, 1)), delay=1)
    assert len(r.trades) == 0
    assert r.dropped_entries == 1


@SIDES
def test_an_intrabar_exit_in_the_next_bar_cancels_a_delayed_signal_exit(sgn: int) -> None:
    # Delay 1: signal 0, entry at 2. The exit condition of bar 3 would fill at O[5], but bar 4 touches the stop.
    rows = [*flat_rows(4), (0.0, 1.0, -5.0, -4.0), *flat_rows(3)]
    r = run(sgn, rows, exit_id="s2sig", delay=1, exit_view_long=(3, 4, 5))
    expect_trades(
        sgn, r, [dict(signal=0, entry=2, exit=4, entry_px=0, exit_px=-4, kind="stop", intrabar=True, stop=-4)]
    )
    assert r.held.tolist() == [False, False, True, True, True, False, False, False]


@SIDES
def test_a_pending_flip_entry_still_opens_after_its_signal_exit_was_cancelled(sgn: int) -> None:
    rows = [*flat_rows(4), (0.0, 1.0, -5.0, -4.0), *flat_rows(3)]
    r = run(
        sgn,
        rows,
        exit_id="s2sig",
        delay=1,
        exit_view_long=(3, 4, 5),
        triggers=((0, 1), (3, -1)),
        flip=True,
    )
    expect_trades(
        sgn,
        r,
        [
            dict(signal=0, entry=2, exit=4, entry_px=0, exit_px=-4, kind="stop", intrabar=True, stop=-4),
            dict(side=-1, signal=3, entry=5, exit=7, entry_px=0, exit_px=0, kind="end", stop=4, marked=True),
        ],
    )
    # Bar 4 is the exit of the first trade, bar 5 the entry of the second, and nothing is held in between.
    assert r.held.tolist() == [False, False, True, True, True, True, True, True]
    assert r.side.tolist()[4:6] == [sgn, -sgn]


@SIDES
def test_a_trigger_between_a_delayed_signal_and_its_fill_is_ignored(sgn: int) -> None:
    r = run(sgn, drifting_rows(14), exit_id="t10", delay=1, triggers=((0, 1), (1, -1)))
    assert len(r.trades) == 1 and int(r.trades["entryIdx"].iloc[0]) == 2
    # The same for an exit: the signal exit of bar 3 fills at O[5], a trigger of bar 4 sees a pending exit, also with
    # a flip family, and nothing opens after the exit.
    r = run(
        sgn,
        drifting_rows(9),
        exit_id="sig",
        delay=1,
        triggers=((0, 1), (4, -1)),
        exit_view_long=(3,),
        flip=True,
    )
    assert len(r.trades) == 1
    assert (int(r.trades["entryIdx"].iloc[0]), int(r.trades["exitIdx"].iloc[0])) == (2, 5)
    assert r.held.tolist() == [j in (2, 3, 4) for j in range(9)]


@SIDES
def test_s2sig_flips_as_sig_does_and_a_stop_never_flips(sgn: int) -> None:
    rows = drifting_rows(10)
    r = run(
        sgn,
        rows,
        exit_id="s2sig",
        triggers=((0, 1), (4, -1)),
        exit_view_long=(4,),
        flip=True,
    )
    assert r.trades["exitKind"].tolist()[0] == "signal"
    assert r.trades["sign"].tolist() == [sgn, -sgn]
    assert r.trades["entryIdx"].tolist() == [1, 5]
    assert int(r.trades["exitIdx"].iloc[0]) == 5
    # The opposite trigger of bar 2 meets an open position and is ignored, and the stop of bar 3 starts nothing.
    rows = [*flat_rows(3), (0.0, 1.0, -5.0, -4.0), *flat_rows(4)]
    r = run(sgn, rows, exit_id="s2sig", triggers=((0, 1), (2, -1)), flip=True)
    assert r.trades["exitKind"].tolist() == ["stop"]


@SIDES
def test_a_trigger_on_the_bar_of_a_stop_is_a_normal_entry_not_a_flip(sgn: int) -> None:
    rows = [*flat_rows(3), (0.0, 1.0, -5.0, -4.0), *flat_rows(4)]
    r = run(sgn, rows, exit_id="s2sig", triggers=((0, 1), (3, -1)), flip=True)
    assert r.trades["exitKind"].tolist()[0] == "stop"
    assert r.trades["entryIdx"].tolist() == [1, 4]
    assert r.trades["sign"].tolist() == [sgn, -sgn]
    assert r.trades["signalIdx"].tolist() == [0, 3]


@SIDES
def test_the_entry_bar_can_be_stopped_by_its_own_range(sgn: int) -> None:
    rows = [*flat_rows(1), (0.0, 1.0, -5.0, -3.0), *flat_rows(2)]
    r = run(sgn, rows, exit_id="s2tp4")
    expect_trades(
        sgn,
        r,
        [dict(signal=0, entry=1, exit=1, entry_px=0, exit_px=-4, kind="stop", intrabar=True, stop=-4, target=8)],
    )


@SIDES
def test_a_trade_carried_across_score_from_keeps_its_state_and_pays_its_entry_there(sgn: int) -> None:
    rows = drifting_rows(14)
    full = run(sgn, rows, exit_id="t10", score_from=0)
    span = run(sgn, rows, exit_id="t10", score_from=4)
    assert full.trades["carried"].tolist() == [False]
    assert span.trades["carried"].tolist() == [True]
    assert span.trades["entryIdx"].tolist() == [1] and span.trades["exitIdx"].tolist() == [11]
    assert span.trades.drop(columns="carried").equals(full.trades.drop(columns="carried"))
    # The span part of the full run equals the run from score_from on every array except the cost of the entry:
    # at bar 1 (before the span, not counted) in the first, at bar 4 in the second.
    np.testing.assert_array_equal(span.held[4:], full.held[4:])
    np.testing.assert_array_equal(span.side[4:], full.side[4:])
    np.testing.assert_array_equal(span.rel[4:], full.rel[4:])
    np.testing.assert_array_equal(span.position_at_open, full.position_at_open)
    np.testing.assert_allclose(span.cost[5:], full.cost[5:], rtol=0, atol=0)
    assert full.cost[4] == 0.0 and span.cost[4] == C
    assert full.cost[1] == C and span.cost[1] == 0.0
    assert not span.held[:4].any() and not span.side[:4].any() and (span.rel[:4] == 1.0).all()
    assert (span.cost[:4] == 0.0).all()


@SIDES
def test_a_trade_that_exits_at_the_open_of_score_from_is_not_counted(sgn: int) -> None:
    rows = drifting_rows(24)
    kwargs = dict(exit_id="sig", triggers=((0, 1), (10, -1)), exit_view_long=(10,), flip=True)
    span = run(sgn, rows, score_from=11, **kwargs)
    # The first trade exits at O[11] (a flip) and holds no bar of the span. The second one enters there.
    assert span.trades["entryIdx"].tolist() == [11]
    assert span.trades["sign"].tolist() == [-sgn]
    assert span.trades["carried"].tolist() == [False]
    assert span.cost[11] == C
    full = run(sgn, rows, score_from=0, **kwargs)
    assert full.trades["entryIdx"].tolist() == [1, 11]
    assert full.cost[11] == 2 * C


@SIDES
def test_an_intrabar_exit_at_score_from_counts_a_carried_trade_with_both_costs(sgn: int) -> None:
    rows = [*flat_rows(4), (0.0, 1.0, -5.0, -4.0), *flat_rows(3)]
    span = run(sgn, rows, exit_id="s2tp4", score_from=4)
    assert span.trades["carried"].tolist() == [True]
    assert span.trades["exitIdx"].tolist() == [4]
    assert span.cost[4] == 2 * C
    assert span.held.tolist() == [False] * 4 + [True] + [False] * 3


# 3. Random-walk bars


def random_bars(seed: int, n: int = 1500) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Open, high, low and close with regimes of drift, fat tails and gaps. Every bar holds its own open and close."""
    rng = np.random.default_rng(seed)
    drift = np.repeat(rng.normal(0.0, 0.002, n // 60 + 1), 60)[:n]
    ret = drift + 0.008 * rng.standard_t(4, n)
    gap = np.where(rng.random(n) < 0.06, rng.normal(0.0, 0.02, n), 0.0)
    log_close = np.log(100.0) + np.cumsum(gap + ret)
    close = np.exp(log_close)
    open_ = np.exp(log_close - ret)
    high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0.0, 0.006, n)))
    low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0.0, 0.006, n)))
    return open_, high, low, close


def signals_of(entry_id: str, bars: tuple[np.ndarray, ...]) -> tuple[t1_signals.EntryState, np.ndarray, ...]:
    """The chain the callers use: unit, entry state masked by the unit, fresh triggers."""
    _, h, lo, c = bars
    u = t1_signals.unit(h, lo, c)
    state = t1_signals.with_unit(t1_signals.entry_state(entry_id, h, lo, c), u)
    fl, fs = t1_signals.fresh(state)
    return state, u, fl, fs


def run_pair(
    bars: tuple[np.ndarray, ...], entry_id: str, exit_id: str, delay: int, score_from: int = 0
) -> tuple[cells.CellRun, cells.CellRun]:
    state, u, fl, fs = signals_of(entry_id, bars)
    args = (*bars, u, state, fl, fs, cells.exit_rule(exit_id), delay, 0.0007, score_from)
    flip = cells.flips(entry_id)
    return cells.run_cell(*args, flip=flip), cells.reference_run_cell(*args, flip=flip)


@pytest.fixture(scope="module")
def series() -> dict[int, tuple[np.ndarray, ...]]:
    return {seed: random_bars(seed) for seed in (11, 12)}


@pytest.mark.parametrize("entry_id", ENTRY_IDS)
def test_the_fast_version_equals_the_bar_loop_for_every_exit_delay_and_score_from(
    entry_id: str, series: dict[int, tuple[np.ndarray, ...]]
) -> None:
    # CHOICE: 1,500 bars, two seeds, score_from at 0 and at a seeded random index from 100 to 1,300.
    rng = np.random.default_rng(sum(map(ord, entry_id)))
    total = 0
    for seed, bars in series.items():
        for exit_id in EXIT_IDS:
            for delay in (0, 1):
                for score_from in (0, int(rng.integers(100, 1300))):
                    fast, ref = run_pair(bars, entry_id, exit_id, delay, score_from)
                    assert_runs_equal(fast, ref, f"{entry_id} {exit_id} d{delay} k{score_from} seed{seed}")
                    total += len(fast.trades)
    assert total > 0, "the matrix produced no trade, the comparison would be empty"


def test_the_matrix_exercises_every_exit_kind_a_flip_and_a_carried_trade(
    series: dict[int, tuple[np.ndarray, ...]],
) -> None:
    kinds: set[str] = set()
    flips_seen = carried_seen = intrabar_entry = 0
    for bars in series.values():
        for entry_id in ("ma10-50", "ma20-100", "tsm30", "don20", "zs20-2", "rsi14-30"):
            for exit_id in EXIT_IDS:
                for delay in (0, 1):
                    fast, _ = run_pair(bars, entry_id, exit_id, delay, 700)
                    t = fast.trades
                    kinds |= set(t["exitKind"])
                    carried_seen += int(t["carried"].sum())
                    same_bar = t["entryIdx"].to_numpy()[1:] == t["exitIdx"].to_numpy()[:-1]
                    flips_seen += int((same_bar & (t["sign"].to_numpy()[1:] != t["sign"].to_numpy()[:-1])).sum())
                    intrabar_entry += int(((t["entryIdx"] == t["exitIdx"]) & t["intrabar"]).sum())
    assert kinds == set(cells.EXIT_KINDS)
    assert flips_seen > 0 and carried_seen > 0 and intrabar_entry > 0


def test_the_engine_chain_with_unit_masks_triggers_before_the_unit_exists() -> None:
    # The RSI is defined from bar 14 and the ATR from bar 19, so a trigger in bars 15 to 18 has no unit. Find a seed
    # whose unmasked state has one, and show that the callers' chain (with_unit) removes it and the engine refuses it.
    for seed in range(400):
        bars = random_bars(seed, 120)
        _, h, lo, c = bars
        u = t1_signals.unit(h, lo, c)
        raw = t1_signals.entry_state("rsi14-30", h, lo, c)
        rl, rs = t1_signals.fresh(raw)
        early = np.flatnonzero((rl | rs) & ~np.isfinite(u))
        if len(early):
            break
    else:  # pragma: no cover
        pytest.fail("no seed gave an early trigger")
    args = (*bars, u)
    with pytest.raises(ValueError, match="no finite unit"):
        cells.run_cell(*args, raw, rl, rs, cells.exit_rule("t10"), 0, 0.0005, flip=False)
    state, u, fl, fs = signals_of("rsi14-30", bars)
    assert not (fl | fs)[: 19 + 1].any() or np.isfinite(u[np.flatnonzero(fl | fs)]).all()
    result = cells.run_cell(*bars, u, state, fl, fs, cells.exit_rule("t10"), 0, 0.0005, flip=False)
    assert np.isfinite(result.trades["unit"]).all()


# 4. Properties


PROPERTY_ENTRIES = ("ma10-50", "tsm30", "don20", "zs20-2", "rsi14-30")


def test_no_trade_is_stopped_before_its_entry_and_each_exit_price_is_a_possible_fill(
    series: dict[int, tuple[np.ndarray, ...]],
) -> None:
    o, h, lo, c = series[11]
    seen = 0
    for entry_id in PROPERTY_ENTRIES:
        for exit_id in EXIT_IDS:
            for delay in (0, 1):
                fast, _ = run_pair(series[11], entry_id, exit_id, delay)
                for t in fast.trades.itertuples():
                    seen += 1
                    assert t.exitIdx >= t.entryIdx
                    assert t.entryIdx == t.signalIdx + 1 + delay
                    assert t.entryPrice == o[t.entryIdx]
                    if t.entryIdx == t.exitIdx:
                        assert t.intrabar
                    x = t.exitIdx
                    if t.exitKind in ("stop", "trail"):
                        assert lo[x] <= t.exitPrice <= h[x]
                        assert t.intrabar
                    elif t.exitKind == "target":
                        assert t.exitPrice == t.targetLevel
                        assert (h[x] > t.exitPrice) if t.sign == 1 else (lo[x] < t.exitPrice)
                    elif t.exitKind in ("time", "signal"):
                        assert t.exitPrice == o[x] and not t.intrabar
                    else:
                        assert t.exitKind == "end" and x == len(c) - 1 and t.exitPrice == c[-1] and t.markedOpen
                    if t.exitKind == "signal":
                        assert t.exitSignalIdx == x - 1 - delay
                    else:
                        assert t.exitSignalIdx == -1
    assert seen > 200


def test_levels_stored_in_a_trade_follow_the_rule(series: dict[int, tuple[np.ndarray, ...]]) -> None:
    for exit_id, stop, target in (("s2tp4", 2.0, 4.0), ("s2sig", 2.0, None), ("s2t40", 2.0, None)):
        fast, _ = run_pair(series[12], "ma10-50", exit_id, 0)
        t = fast.trades
        assert len(t) > 3
        expected_stop = t["entryPrice"] - t["sign"] * stop * t["unit"]
        np.testing.assert_allclose(t["stopLevel"], expected_stop, rtol=1e-12)
        if target is None:
            assert t["targetLevel"].isna().all()
        else:
            np.testing.assert_allclose(t["targetLevel"], t["entryPrice"] + t["sign"] * target * t["unit"], rtol=1e-12)
    for exit_id in ("t10", "sig"):
        fast, _ = run_pair(series[12], "ma10-50", exit_id, 0)
        assert fast.trades["stopLevel"].isna().all() and fast.trades["targetLevel"].isna().all()


def test_the_position_at_the_open_of_a_bar_does_not_depend_on_that_bar_or_later_bars(
    series: dict[int, tuple[np.ndarray, ...]],
) -> None:
    """Change every bar from j on, recompute the signals and the cell, and compare `position_at_open[: j + 1]`.

    The position right after the opening fills of bar i is decided by the closes of bars up to i - 1 (signals) and the
    ranges of bars up to i - 1 (intrabar exits). It does not read bar i or any later bar, so the first j + 1 entries
    must not move when the bars j to the end are replaced. Position at the open of bar j itself is included on purpose.
    """
    base = series[11]
    rng = np.random.default_rng(5)
    for entry_id in PROPERTY_ENTRIES:
        for exit_id in ("sig", "s2sig", "tr2", "s2tp4", "t10"):
            for delay in (0, 1):
                for cut in (200, 700, 1100):
                    alt = random_bars(int(rng.integers(1_000, 10_000)), len(base[0]))
                    scale = base[3][cut - 1] / alt[0][cut]
                    changed = tuple(np.concatenate([b[:cut], a[cut:] * scale]) for b, a in zip(base, alt, strict=True))
                    before, _ = run_pair(base, entry_id, exit_id, delay)
                    after, _ = run_pair(changed, entry_id, exit_id, delay)
                    np.testing.assert_array_equal(
                        before.position_at_open[: cut + 1],
                        after.position_at_open[: cut + 1],
                        err_msg=f"{entry_id} {exit_id} d{delay} cut {cut}",
                    )


def test_appending_bars_never_changes_a_completed_earlier_trade(series: dict[int, tuple[np.ndarray, ...]]) -> None:
    full = series[12]
    checked = 0
    for entry_id in PROPERTY_ENTRIES:
        for exit_id in EXIT_IDS:
            for delay in (0, 1):
                for m in (400, 900, 1300):
                    short_bars = tuple(a[:m] for a in full)
                    short, _ = run_pair(short_bars, entry_id, exit_id, delay)
                    long_, _ = run_pair(full, entry_id, exit_id, delay)
                    done = short.trades[short.trades["exitKind"] != "end"]
                    pd.testing.assert_frame_equal(
                        done.reset_index(drop=True),
                        long_.trades.iloc[: len(done)].reset_index(drop=True),
                        check_exact=False,
                        rtol=1e-12,
                    )
                    n_done_bars = int(done["exitIdx"].max()) if len(done) else 0
                    np.testing.assert_array_equal(
                        short.position_at_open[: n_done_bars + 1], long_.position_at_open[: n_done_bars + 1]
                    )
                    checked += len(done)
    assert checked > 500


def test_the_costs_are_the_cost_per_side_times_the_fills(series: dict[int, tuple[np.ndarray, ...]]) -> None:
    for entry_id in PROPERTY_ENTRIES:
        for exit_id in EXIT_IDS:
            for delay in (0, 1):
                fast, _ = run_pair(series[11], entry_id, exit_id, delay)
                t = fast.trades
                fills = len(t) + int((t["exitKind"] != "end").sum())
                assert fast.cost.sum() == pytest.approx(0.0007 * fills, rel=1e-12, abs=0)


def test_the_costs_with_score_from_count_only_the_fills_that_belong_to_the_span(
    series: dict[int, tuple[np.ndarray, ...]],
) -> None:
    for entry_id in ("ma10-50", "zs20-2"):
        for exit_id in EXIT_IDS:
            fast, _ = run_pair(series[11], entry_id, exit_id, 0, 600)
            t = fast.trades
            entries = len(t)  # a carried trade pays its entry at the span start
            exits = int((t["exitKind"] != "end").sum())
            assert fast.cost.sum() == pytest.approx(0.0007 * (entries + exits), rel=1e-12, abs=0)
            assert (fast.cost[:600] == 0.0).all()
            assert not fast.held[:600].any()


def test_held_bars_chain_to_the_trades_log_return_and_the_simple_return_undoes_to_it(
    series: dict[int, tuple[np.ndarray, ...]],
) -> None:
    for entry_id in PROPERTY_ENTRIES:
        for exit_id in EXIT_IDS:
            for delay in (0, 1):
                fast, _ = run_pair(series[12], entry_id, exit_id, delay)
                log_bars = cells.log_returns(fast)
                simple = cells.simple_returns(fast)
                mask = np.zeros(len(fast.held), dtype=bool)
                for t in fast.trades.itertuples():
                    last = t.exitIdx if (t.intrabar or t.markedOpen) else t.exitIdx - 1
                    sl = slice(t.entryIdx, last + 1)
                    mask[sl] = True
                    assert (fast.side[sl] == t.sign).all()
                    expected = t.sign * math.log(t.exitPrice / t.entryPrice)
                    assert log_bars[sl].sum() == pytest.approx(expected, abs=1e-12)
                    # Rule C4a: rel = 1 + side * simple, and the log figure is side * ln(rel) again.
                    undone = fast.side[sl] * np.log(1.0 + fast.side[sl] * simple[sl])
                    np.testing.assert_allclose(undone, log_bars[sl], rtol=1e-12, atol=1e-15)
                np.testing.assert_array_equal(fast.held, mask)
                np.testing.assert_array_equal(fast.position_at_open, fast.side)
                assert (log_bars[~mask] == 0.0).all() and (simple[~mask] == 0.0).all()


def test_a_position_is_never_open_at_the_fill_bar_of_an_entry(series: dict[int, tuple[np.ndarray, ...]]) -> None:
    """The invariant behind the bar loop's RuntimeError: a flip entry opens only after its exit step closed the trade.

    The bar loop raises if it ever meets an open position at an entry's fill bar, and it ran over the whole matrix
    above. Here the trades of the flipping families are checked from the outside: consecutive trades never overlap.
    """
    for seed, bars in series.items():
        for entry_id in ("ma10-50", "ma20-100", "tsm30", "don20"):
            for exit_id in ("sig", "s2sig", "tr2", "s2tp4"):
                for delay in (0, 1):
                    fast, ref = run_pair(bars, entry_id, exit_id, delay)
                    assert_runs_equal(fast, ref, f"{entry_id} {exit_id} d{delay} seed{seed}")
                    t = fast.trades
                    nxt_entry = t["entryIdx"].to_numpy()[1:]
                    prev_exit = t["exitIdx"].to_numpy()[:-1]
                    prev_intrabar = t["intrabar"].to_numpy()[:-1]
                    assert (nxt_entry >= prev_exit).all()
                    assert (nxt_entry[prev_intrabar] > prev_exit[prev_intrabar]).all()
                    assert not t["markedOpen"].to_numpy()[:-1].any()


# 5. Exit rules, families and refusals


def test_the_exit_rules_come_from_the_declaration_table() -> None:
    assert cells.exit_rule("t10") == cells.ExitRule(None, None, None, 10, False)
    assert cells.exit_rule("t40") == cells.ExitRule(None, None, None, 40, False)
    assert cells.exit_rule("sig") == cells.ExitRule(None, None, None, None, True)
    assert cells.exit_rule("tr2") == cells.ExitRule(None, None, 2.0, None, False)
    assert cells.exit_rule("tr4") == cells.ExitRule(None, None, 4.0, None, False)
    assert cells.exit_rule("s2sig") == cells.ExitRule(2.0, None, None, None, True)
    assert cells.exit_rule("s2tp4") == cells.ExitRule(2.0, 4.0, None, None, False)
    assert cells.exit_rule("s2t40") == cells.ExitRule(2.0, None, None, 40, False)
    for bad in ("t20", "", "S2SIG", None, 3):
        with pytest.raises(ValueError, match="unknown exit id"):
            cells.exit_rule(bad)  # type: ignore[arg-type]


def test_an_exit_rule_has_one_or_two_components_and_never_a_stop_with_a_trail_or_a_signal_with_time() -> None:
    for bad in (
        dict(stop=None, target=None, trail=None, time=None, signal=False),
        dict(stop=2.0, target=4.0, trail=None, time=40, signal=False),
        dict(stop=2.0, target=None, trail=2.0, time=None, signal=False),
        dict(stop=None, target=None, trail=None, time=10, signal=True),
        dict(stop=-1.0, target=None, trail=None, time=10, signal=False),
        dict(stop=None, target=None, trail=None, time=0, signal=False),
        dict(stop=math.nan, target=None, trail=None, time=10, signal=False),
    ):
        with pytest.raises(ValueError):
            cells.ExitRule(**bad)  # type: ignore[arg-type]


def test_flips_follow_the_entry_family() -> None:
    flipping = {e for e in ENTRY_IDS if cells.flips(e)}
    assert flipping == {"ma10-50", "ma20-100", "ma50-200", "don20", "don55", "don100", "tsm30", "tsm90"}
    with pytest.raises(ValueError):
        cells.flips("nope")


def good_args(n: int = 8) -> dict:
    rows = drifting_rows(n)
    o, h, lo, c = view_bars(1, rows)
    fl = np.zeros(n, dtype=bool)
    fl[0] = True
    return dict(
        open_=o,
        high=h,
        low=lo,
        close=c,
        unit=np.full(n, 2.0),
        state=make_state(n),
        fresh_long=fl,
        fresh_short=np.zeros(n, dtype=bool),
        rule=cells.exit_rule("t10"),
        delay=0,
        cost_per_side=0.001,
        score_from=0,
        flip=False,
    )


@pytest.mark.parametrize("engine", [cells.run_cell, cells.reference_run_cell])
def test_the_engine_refuses_bad_inputs(engine) -> None:  # noqa: ANN001
    engine(**good_args())  # the baseline is accepted

    def refuse(match: str, **change: object) -> None:
        args = good_args() | change
        with pytest.raises(ValueError, match=match):
            engine(**args)

    for name in ("open_", "high", "low", "close"):
        bad = good_args()[name].copy()
        bad[3] = math.nan
        refuse("finite", **{name: bad})
        bad = good_args()[name].copy()
        bad[3] = 0.0
        refuse("greater than 0", **{name: bad})
        bad = good_args()[name].copy()
        bad[3] = -1.0
        refuse("greater than 0", **{name: bad})
        refuse("same length", **{name: good_args()[name][:-1]})
    high = good_args()["high"].copy()
    high[2] = good_args()["low"][2] - 1.0
    refuse("high below", high=high)
    refuse("unit", unit=np.full(7, 2.0))
    refuse("negative", unit=np.full(8, -2.0))
    bad_unit = np.full(8, 2.0)
    bad_unit[0] = math.nan
    refuse("no finite unit", unit=bad_unit)
    both = np.zeros(8, dtype=bool)
    both[0] = True
    refuse("both true", fresh_short=both)
    refuse("bool array", fresh_long=np.zeros(8))
    refuse("bool array", fresh_short=np.zeros(7, dtype=bool))
    refuse("EntryState", state=None)
    refuse("delay", delay=2)
    refuse("delay", delay=-1)
    refuse("delay", delay=True)
    refuse("delay", delay=0.5)
    refuse("cost_per_side", cost_per_side=-0.001)
    refuse("cost_per_side", cost_per_side=math.nan)
    refuse("cost_per_side", cost_per_side=True)
    refuse("score_from", score_from=8)
    refuse("score_from", score_from=-1)
    refuse("score_from", score_from=True)
    refuse("flip", flip=1)
    refuse("ExitRule", rule="t10")


def test_flip_has_no_default() -> None:
    args = good_args()
    del args["flip"]
    with pytest.raises(TypeError):
        cells.run_cell(**args)
    with pytest.raises(TypeError):
        cells.reference_run_cell(**args)
