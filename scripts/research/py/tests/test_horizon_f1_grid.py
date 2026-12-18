"""Tests for horizon.f1.grid (rule 1)."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest

from horizon.f1 import data, grid, lock

DAY = lock.READ_FIRST_DATE
D0 = data.day_start_ms(DAY)


def rows(spec: list[tuple[int, bool, float]]) -> data.QuoteRows:
    """spec: list of (tick_index, present, bid). Builds data.QuoteRows in that order."""
    t = np.array([D0 + 100 * i for i, _, _ in spec], dtype=np.int64)
    pres = np.array([p for _, p, _ in spec], dtype=bool)
    bid = np.array([b if p else np.nan for _, p, b in spec], dtype=np.float64)
    return data.QuoteRows(
        t=t,
        st=t + 3,
        exch=t - 120,
        recv=t - 5,
        present=pres,
        bid=bid,
        ask=bid + 0.5,
        bid_sz=np.where(pres, 2.0, np.nan),
        ask_sz=np.where(pres, 3.0, np.nan),
        rt100=np.where(pres, 1.5, np.nan),
    )


def test_constants() -> None:
    assert grid.N_TICKS == 864_000
    assert grid.CARRY_TICKS == 2


def test_build_grid_places_rows() -> None:
    g = grid.build_grid(
        rows([(0, True, 100.0), (5, True, 101.0), (863_999, True, 102.0)]),
        DAY,
    )
    assert len(g) == 864_000
    assert g.start_ms == D0
    assert g.claimed.sum() == 3
    assert g.present.sum() == 3
    assert g.bid[0] == 100.0
    assert g.bid[5] == 101.0
    assert g.bid[863_999] == 102.0
    assert g.ask[5] == 101.5
    assert g.st[5] == D0 + 503
    assert g.exch[5] == D0 + 380
    assert g.recv[5] == D0 + 495
    assert np.isnan(g.bid[1])
    assert g.st[1] == data.MISSING_TIME
    assert g.duplicates == 0
    assert g.claimed.dtype == bool
    assert g.present.dtype == bool
    assert g.st.dtype == np.int64
    assert g.exch.dtype == np.int64
    assert g.recv.dtype == np.int64
    assert g.bid.dtype == np.float64
    assert g.ask.dtype == np.float64
    assert g.bid_sz.dtype == np.float64
    assert g.ask_sz.dtype == np.float64
    assert g.rt100.dtype == np.float64


def test_first_row_claims_the_tick() -> None:
    g = grid.build_grid(
        rows([(7, True, 100.0), (7, True, 200.0), (9, False, 0.0), (9, True, 300.0), (7, True, 400.0)]),
        DAY,
    )
    assert g.bid[7] == 100.0
    assert bool(g.claimed[9]) is True
    assert bool(g.present[9]) is False
    assert np.isnan(g.bid[9])
    assert g.duplicates == 3
    assert g.claimed.sum() == 2


def test_build_grid_refuses_rows_outside_the_day() -> None:
    with pytest.raises(ValueError):
        grid.build_grid(rows([(-1, True, 100.0)]), DAY)

    with pytest.raises(ValueError):
        grid.build_grid(rows([(864_000, True, 100.0)]), DAY)

    t_bad = np.array([D0 + 150], dtype=np.int64)
    pres_bad = np.array([True], dtype=bool)
    bid_bad = np.array([100.0], dtype=np.float64)
    bad_rows = data.QuoteRows(
        t=t_bad,
        st=t_bad + 3,
        exch=t_bad - 120,
        recv=t_bad - 5,
        present=pres_bad,
        bid=bid_bad,
        ask=bid_bad + 0.5,
        bid_sz=np.array([2.0], dtype=np.float64),
        ask_sz=np.array([3.0], dtype=np.float64),
        rt100=np.array([1.5], dtype=np.float64),
    )
    with pytest.raises(ValueError):
        grid.build_grid(bad_rows, DAY)


def test_empty_rows_give_an_empty_grid() -> None:
    g = grid.build_grid(rows([]), DAY)
    assert len(g) == 864_000
    assert g.claimed.sum() == 0
    assert g.present.sum() == 0
    assert g.duplicates == 0

    eg = grid.empty_grid(D0, 10)
    assert len(eg) == 10
    assert np.all(eg.st == data.MISSING_TIME)
    assert np.all(np.isnan(eg.bid))
    assert eg.duplicates == 0

    with pytest.raises(ValueError):
        grid.empty_grid(D0 + 50, 10)


def test_last_present_and_state_index() -> None:
    p = np.array([0, 1, 0, 0, 0, 1, 1, 0, 0, 0, 0], dtype=bool)
    assert grid.last_present(p).tolist() == [-1, 1, 1, 1, 1, 5, 6, 6, 6, 6, 6]
    assert grid.state_index(p).tolist() == [-1, 1, 1, 1, -1, 5, 6, 6, 6, -1, -1]
    assert grid.last_present(p).dtype == np.int64
    assert grid.state_index(p).dtype == np.int64

    all_false = np.zeros(10, dtype=bool)
    assert np.all(grid.last_present(all_false) == -1)
    assert np.all(grid.state_index(all_false) == -1)
    assert grid.last_present(all_false).dtype == np.int64
    assert grid.state_index(all_false).dtype == np.int64

    empty = np.zeros(0, dtype=bool)
    lp_empty = grid.last_present(empty)
    si_empty = grid.state_index(empty)
    assert len(lp_empty) == 0
    assert lp_empty.dtype == np.int64
    assert len(si_empty) == 0
    assert si_empty.dtype == np.int64


def test_state_index_brute_force() -> None:
    rng = np.random.default_rng(7)
    p = rng.random(5_000) < 0.3
    actual = grid.state_index(p)
    expected = np.empty(len(p), dtype=np.int64)
    for i in range(len(p)):
        val = -1
        for cand in (i, i - 1, i - 2):
            if cand >= 0 and p[cand]:
                val = cand
                break
        expected[i] = val
    assert np.array_equal(actual, expected)


def test_concat_tail_head() -> None:
    a = grid.build_grid(rows([(863_999, True, 1.0)]), DAY)
    next_day = DAY + dt.timedelta(days=1)
    b_rows = rows([(864_000, True, 2.0)])
    b = grid.build_grid(b_rows, next_day)
    c = grid.concat([grid.tail(a, 3), grid.head(b, 2)])
    assert len(c) == 5
    assert c.start_ms == D0 + 100 * 863_997
    assert c.present.tolist() == [False, False, True, True, False]
    assert c.bid[2] == 1.0
    assert grid.state_index(c.present).tolist() == [-1, -1, 2, 3, 3]

    with pytest.raises(ValueError):
        grid.concat([a, a])

    with pytest.raises(ValueError):
        grid.concat([])

    assert len(grid.tail(a, 0)) == 0


def test_agrees_with_the_measurement_state() -> None:
    from horizon import f1_stream_measure as m

    rng = np.random.default_rng(42)
    p = rng.random(2_000) < 0.3
    assert np.array_equal(grid.state_index(p) >= 0, m.state_of(p))


def test_imports_stay_inside_the_package() -> None:
    allowed = (
        "from __future__",
        "import datetime",
        "from dataclasses",
        "import numpy",
        "from horizon.f1 import",
    )
    with open(grid.__file__, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("import ") or line.startswith("from "):
                assert line.startswith(allowed), f"Unexpected import: {line!r}"


def test_concat_adds_the_duplicates() -> None:
    a = grid.build_grid(rows([(1, True, 1.0), (1, True, 2.0)]), DAY)
    nxt = DAY + dt.timedelta(days=1)
    t = np.array([D0 + lock.DAY_MS, D0 + lock.DAY_MS, D0 + lock.DAY_MS], dtype=np.int64)
    ones = np.ones(3, dtype=np.float64)
    b = grid.build_grid(
        data.QuoteRows(
            t=t,
            st=t + 3,
            exch=t - 120,
            recv=t - 5,
            present=np.ones(3, dtype=bool),
            bid=ones,
            ask=ones + 0.5,
            bid_sz=ones,
            ask_sz=ones,
            rt100=ones,
        ),
        nxt,
    )
    assert (a.duplicates, b.duplicates) == (1, 2)
    c = grid.concat([a, b])
    assert c.duplicates == 3 and len(c) == 2 * grid.N_TICKS
    assert grid.tail(a, 5).duplicates == 0 and grid.head(b, 5).duplicates == 0
