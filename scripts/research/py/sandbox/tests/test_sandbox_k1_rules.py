"""Tests for sandbox.k1_rules: the family book with a fixed divisor and the delay arm.

SANDBOX, exploration, no claim. Hand-made arrays and synthetic panels only. Every random generator of this file is
built from the test seed with a small integer of its own (see `_rng`), and no test writes a file.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import math
from pathlib import Path

import numpy as np
import pytest

from sandbox import book, k1_rules, k1_seeds, synth
from sandbox.k1_rules import Component, Line, RuleError
from sandbox.studies import x1_cross_section

COLUMNS = ("gross", "cost", "funding", "net_ex_funding", "net")
TESTED = ("tested_gross", "tested_funding", "tested_net")


def _rng(i: int) -> np.random.Generator:
    return np.random.default_rng([20261201, i])


def _from_columns(
    start: int,
    gross: np.ndarray,
    cost: np.ndarray,
    funding: np.ndarray,
    tested_gross: np.ndarray | None = None,
    tested_funding: np.ndarray | None = None,
) -> Component:
    """A component whose identities hold: net_ex_funding = gross - cost, net = gross - cost - funding."""
    tested_net = None
    if tested_gross is not None:
        assert tested_funding is not None
        tested_net = tested_gross - tested_funding - cost
    return Component(
        start=start,
        gross=gross,
        cost=cost,
        funding=funding,
        net_ex_funding=gross - cost,
        net=gross - cost - funding,
        tested_gross=tested_gross,
        tested_net=tested_net,
    )


def _random_component(rng: np.random.Generator, start: int, t_len: int, *, tested: bool = True) -> Component:
    size = t_len - start
    gross = rng.standard_normal(size) * 0.01
    cost = np.abs(rng.standard_normal(size)) * 0.001 + 0.0005
    funding = rng.standard_normal(size) * 0.0005
    if not tested:
        return _from_columns(start, gross, cost, funding)
    return _from_columns(
        start, gross, cost, funding, rng.standard_normal(size) * 0.01, rng.standard_normal(size) * 0.0005
    )


def _milli(values: list[float]) -> np.ndarray:
    return np.array(values, dtype=np.float64) * 0.001


def _loop_average(components: list[Component], t_len: int, name: str) -> np.ndarray:
    """The fixed arithmetic written out: zeros, add in order on the slice of each component's days, divide once."""
    out = np.zeros(t_len)
    for component in components:
        out[component.start :] += getattr(component, name)
    return out / len(components)


def _loop_tested_funding(components: list[Component], t_len: int) -> np.ndarray:
    out = np.zeros(t_len)
    for component in components:
        assert component.tested_gross is not None and component.tested_net is not None
        out[component.start :] += component.tested_gross - component.cost - component.tested_net
    return out / len(components)


def _assert_lines_equal(first: Line, second: Line) -> None:
    assert first.n == second.n
    assert first.with_figure == second.with_figure
    assert first.start == second.start
    for name in (*COLUMNS, *TESTED):
        a, b = getattr(first, name), getattr(second, name)
        if a is None or b is None:
            assert a is None and b is None
        else:
            assert np.array_equal(a, b)


def _series_of(start: int, size: int) -> book.Series:
    gross = np.full(size, 0.01)
    cost = np.full(size, 0.001)
    funding = np.full(size, 0.0002)
    return book.Series(
        start=start,
        gross=gross,
        cost=cost,
        funding=funding,
        net_ex_funding=gross - cost,
        net=gross - cost - funding,
        tested_gross=None,
        tested_funding=None,
        tested_net=None,
        held_per_day=np.zeros(size, dtype=np.int64),
    )


# 14


def test_14_three_components_from_day_zero_give_the_hand_written_average() -> None:
    a = _from_columns(
        0,
        _milli([3, 6, -3, 0, 9, -6]),
        _milli([1, 1, 1, 1, 1, 1]),
        _milli([0, 1, 0, 1, 0, 1]),
    )
    b = _from_columns(
        0,
        _milli([0, 3, 3, 3, 0, 3]),
        _milli([2, 2, 2, 2, 2, 2]),
        _milli([1, 0, 1, 0, 1, 0]),
    )
    c = _from_columns(
        0,
        _milli([6, 0, 0, -3, 3, 0]),
        _milli([3, 0, 3, 0, 3, 0]),
        _milli([2, 2, 2, 2, 2, 2]),
    )
    line = k1_rules.family_line([a, b, c], t_len=6)
    assert line is not None
    assert (line.n, line.with_figure, line.start) == (3, 3, 0)
    expected = {
        "gross": _milli([3, 3, 0, 0, 4, -1]),
        "cost": _milli([2, 1, 2, 1, 2, 1]),
        "funding": _milli([1, 1, 1, 1, 1, 1]),
        "net_ex_funding": _milli([1, 2, -2, -1, 2, -2]),
        "net": _milli([0, 1, -3, -2, 1, -3]),
    }
    for name, values in expected.items():
        np.testing.assert_allclose(getattr(line, name), values, rtol=0.0, atol=1e-15, err_msg=name)
    assert line.tested_gross is None and line.tested_funding is None and line.tested_net is None


# 15


def test_15_a_cell_with_no_figure_stays_in_the_divisor() -> None:
    rng = _rng(15)
    a, c = (_random_component(rng, 0, 6, tested=False) for _ in range(2))
    line = k1_rules.family_line([a, None, c], t_len=6)
    assert line is not None
    assert (line.n, line.with_figure, line.start) == (3, 2, 0)
    for name in COLUMNS:
        expected = (getattr(a, name) + getattr(c, name)) / 3
        np.testing.assert_allclose(getattr(line, name), expected, rtol=0.0, atol=1e-17, err_msg=name)
        assert not np.allclose(getattr(line, name), (getattr(a, name) + getattr(c, name)) / 2, rtol=0.0, atol=1e-6)
    # the same family with the None entry dropped has a divisor of 2
    dropped = k1_rules.family_line([a, c], t_len=6)
    assert dropped is not None and dropped.n == 2
    np.testing.assert_allclose(dropped.gross, line.gross * 3 / 2, rtol=0.0, atol=1e-15)


# 16


def test_16_staggered_starts_contribute_zero_before_their_own_first_day() -> None:
    t_len = 8
    a = _from_columns(0, np.arange(1.0, 9.0) * 0.01, np.full(8, 0.001), np.full(8, 0.0002))
    b = _from_columns(2, np.arange(10.0, 16.0) * 0.01, np.full(6, 0.002), np.full(6, 0.0001))
    c = _from_columns(4, np.arange(20.0, 24.0) * 0.01, np.full(4, 0.003), np.full(4, 0.0003))
    line = k1_rules.family_line([a, b, c], t_len=t_len)
    assert line is not None
    assert line.start == 0 and len(line.gross) == 8
    assert line.gross[0] == pytest.approx(a.gross[0] / 3, abs=1e-15)
    assert line.gross[1] == pytest.approx(a.gross[1] / 3, abs=1e-15)
    assert line.gross[2] == pytest.approx((a.gross[2] + b.gross[0]) / 3, abs=1e-15)
    assert line.gross[3] == pytest.approx((a.gross[3] + b.gross[1]) / 3, abs=1e-15)
    assert line.gross[4] == pytest.approx((a.gross[4] + b.gross[2] + c.gross[0]) / 3, abs=1e-15)
    assert line.gross[7] == pytest.approx((a.gross[7] + b.gross[5] + c.gross[3]) / 3, abs=1e-15)
    assert line.cost[1] == pytest.approx(a.cost[1] / 3, abs=1e-18)
    assert line.cost[5] == pytest.approx((a.cost[5] + b.cost[3] + c.cost[1]) / 3, abs=1e-18)
    assert line.funding[3] == pytest.approx((a.funding[3] + b.funding[1]) / 3, abs=1e-18)
    for name in COLUMNS:
        total = np.zeros(t_len)
        for component in (a, b, c):
            padded = np.zeros(t_len)
            padded[component.start :] = getattr(component, name)
            total = total + padded
        np.testing.assert_allclose(getattr(line, name), total / 3, rtol=0.0, atol=1e-15, err_msg=name)
        assert np.array_equal(getattr(line, name)[:2], getattr(a, name)[:2] / 3), name


# 17


def test_17_the_arithmetic_is_fixed_bit_for_bit() -> None:
    rng = _rng(17)
    t_len = 60
    starts = [0, 3, 5, 9, 12, 20, 25]
    components = [_random_component(rng, start, t_len) for start in starts]
    line = k1_rules.family_line(components, t_len=t_len)
    assert line is not None
    for name in COLUMNS:
        assert np.array_equal(getattr(line, name), _loop_average(components, t_len, name)), name
    assert np.array_equal(line.tested_gross, _loop_average(components, t_len, "tested_gross"))
    assert np.array_equal(line.tested_net, _loop_average(components, t_len, "tested_net"))
    reversed_line = k1_rules.family_line(components[::-1], t_len=t_len)
    assert reversed_line is not None and reversed_line.start == line.start
    for name in COLUMNS:
        difference = np.abs(getattr(reversed_line, name) - getattr(line, name))
        assert difference.max() <= 1e-15, name


# 18


def test_18_the_tested_columns_are_the_same_average() -> None:
    rng = _rng(18)
    t_len = 50
    components = [_random_component(rng, start, t_len) for start in (0, 4, 7, 15)]
    line = k1_rules.family_line(components, t_len=t_len)
    assert line is not None
    assert line.tested_gross is not None and line.tested_funding is not None and line.tested_net is not None
    assert np.array_equal(line.tested_gross, _loop_average(components, t_len, "tested_gross"))
    assert np.array_equal(line.tested_net, _loop_average(components, t_len, "tested_net"))
    assert np.array_equal(line.tested_funding, _loop_tested_funding(components, t_len))
    rebuilt = line.tested_gross - line.cost - line.tested_funding
    assert np.abs(rebuilt - line.tested_net).max() <= 1e-14


# 19


def test_19_a_mirror_flips_gross_funding_and_tested_gross_but_not_the_net() -> None:
    rng = _rng(19)
    t_len = 40
    originals = [_random_component(rng, start, t_len) for start in (0, 2, 6)]
    mirrors = []
    for c in originals:
        assert c.tested_gross is not None and c.tested_net is not None
        tested_funding = c.tested_gross - c.cost - c.tested_net
        mirrors.append(_from_columns(c.start, -c.gross, c.cost, -c.funding, -c.tested_gross, -tested_funding))
    line = k1_rules.family_line(originals, t_len=t_len)
    flipped = k1_rules.family_line(mirrors, t_len=t_len)
    assert line is not None and flipped is not None
    assert line.tested_gross is not None and flipped.tested_gross is not None
    assert line.tested_funding is not None and flipped.tested_funding is not None
    np.testing.assert_allclose(flipped.gross, -line.gross, rtol=0.0, atol=1e-15)
    np.testing.assert_allclose(flipped.funding, -line.funding, rtol=0.0, atol=1e-15)
    np.testing.assert_allclose(flipped.tested_gross, -line.tested_gross, rtol=0.0, atol=1e-15)
    np.testing.assert_allclose(flipped.tested_funding, -line.tested_funding, rtol=0.0, atol=1e-15)
    assert np.array_equal(flipped.cost, line.cost)
    assert not np.allclose(flipped.net, -line.net, rtol=0.0, atol=1e-6)
    # net of a mirror is -gross - cost + funding, so the two nets add up to minus twice the cost
    np.testing.assert_allclose(flipped.net + line.net, -2.0 * line.cost, rtol=0.0, atol=1e-15)


# 20


def test_20_the_book_identities_are_held_to_the_tolerance() -> None:
    base = _random_component(_rng(20), 0, 10)
    broken_net = base.net.copy()
    broken_net[3] += 2e-12
    with pytest.raises(RuleError, match="net breaks"):
        k1_rules.check_component(dataclasses.replace(base, net=broken_net), 10)
    broken_ex = base.net_ex_funding.copy()
    broken_ex[4] -= 2e-12
    with pytest.raises(RuleError, match="net_ex_funding"):
        k1_rules.check_component(dataclasses.replace(base, net_ex_funding=broken_ex), 10)
    near_net = base.net.copy()
    near_net[3] += 5e-13
    near_ex = base.net_ex_funding.copy()
    near_ex[4] += 5e-13
    k1_rules.check_component(dataclasses.replace(base, net=near_net), 10)
    k1_rules.check_component(dataclasses.replace(base, net_ex_funding=near_ex), 10)
    k1_rules.check_component(base, 10)
    below_net = base.net.copy()
    below_net[5] -= 2e-12
    with pytest.raises(RuleError, match="net breaks"):
        k1_rules.check_component(dataclasses.replace(base, net=below_net), 10)
    above_ex = base.net_ex_funding.copy()
    above_ex[6] += 2e-12
    with pytest.raises(RuleError, match="net_ex_funding breaks"):
        k1_rules.check_component(dataclasses.replace(base, net_ex_funding=above_ex), 10)
    # a difference of exactly TOL is accepted: on zero columns the difference is the value itself
    zeros = np.zeros(10)
    at_tol = np.zeros(10)
    at_tol[2] = k1_rules.TOL
    k1_rules.check_component(Component(0, zeros, zeros, zeros, zeros, at_tol, None, None), 10)
    k1_rules.check_component(Component(0, zeros, zeros, zeros, at_tol, at_tol, None, None), 10)


# 21


def test_21_a_malformed_component_is_refused_with_the_field_named() -> None:
    t_len = 10
    base = _random_component(_rng(21), 0, t_len)
    assert base.tested_gross is not None and base.tested_net is not None
    with_nan = base.gross.copy()
    with_nan[2] = np.nan
    with_inf = base.cost.copy()
    with_inf[1] = np.inf
    tested_nan = base.tested_net.copy()
    tested_nan[0] = np.nan
    # components whose arrays fit the bad start, so that only the start check can refuse them
    longer = _random_component(_rng(30), 0, t_len + 1)
    shorter = _random_component(_rng(31), 1, t_len)
    bad_start = r"^start must be an int"
    both_tested = r"^tested_gross and tested_net must both be given or both be None$"
    cases = [
        (dataclasses.replace(base, gross=base.gross[:-1]), r"^gross must hold one value per day"),
        (dataclasses.replace(base, cost=base.cost.reshape(-1, 1)), r"^cost must be a 1-D float64 array$"),
        (dataclasses.replace(base, funding=base.funding.astype(np.float32)), r"^funding must be a 1-D float64 array$"),
        (dataclasses.replace(base, gross=with_nan), r"^gross must hold finite values only$"),
        (dataclasses.replace(base, cost=with_inf), r"^cost must hold finite values only$"),
        (dataclasses.replace(base, start=-1), bad_start),
        (dataclasses.replace(longer, start=-1), bad_start),
        (dataclasses.replace(base, start=t_len + 1), bad_start),
        (dataclasses.replace(base, start=True), bad_start),
        (dataclasses.replace(shorter, start=True), bad_start),
        (dataclasses.replace(shorter, start=np.True_), bad_start),
        (dataclasses.replace(base, start=1.0), bad_start),
        (dataclasses.replace(shorter, start=1.0), bad_start),
        (dataclasses.replace(base, tested_net=None), both_tested),
        (dataclasses.replace(base, tested_gross=None), both_tested),
        (dataclasses.replace(base, tested_gross=base.tested_gross[:-1]), r"^tested_gross must hold one value per day"),
        (dataclasses.replace(base, tested_net=tested_nan), r"^tested_net must hold finite values only$"),
    ]
    for component, word in cases:
        with pytest.raises(RuleError, match=word):
            k1_rules.check_component(component, t_len)
    shifted = _random_component(_rng(21), 2, t_len)
    k1_rules.check_component(dataclasses.replace(shifted, start=np.int64(2)), t_len)
    k1_rules.check_component(base, t_len)
    # a component that starts on the last day plus one holds no day and is accepted
    empty = np.zeros(0)
    k1_rules.check_component(Component(t_len, empty, empty, empty, empty, empty, empty, empty), t_len)
    k1_rules.check_component(Component(np.int64(t_len), empty, empty, empty, empty, empty, None, None), t_len)


# 22


def test_22_family_line_refuses_a_bad_family() -> None:
    rng = _rng(22)
    good = _random_component(rng, 0, 8)
    with pytest.raises(RuleError, match="at least one"):
        k1_rules.family_line([], t_len=8)
    with pytest.raises(RuleError, match="t_len"):
        k1_rules.family_line([good], t_len=0)
    with pytest.raises(RuleError, match="t_len"):
        k1_rules.family_line([good], t_len=True)
    with pytest.raises(RuleError, match="Component"):
        k1_rules.family_line([good, _series_of(0, 8)], t_len=8)
    broken = good.net.copy()
    broken[1] += 2e-12
    with pytest.raises(RuleError, match="net"):
        k1_rules.family_line([dataclasses.replace(good, net=broken)], t_len=8)
    plain = _random_component(rng, 0, 8, tested=False)
    with pytest.raises(RuleError, match="tested"):
        k1_rules.family_line([good, plain], t_len=8)
    with pytest.raises(RuleError, match="tested"):
        k1_rules.family_line([plain, good], t_len=8)
    with pytest.raises(RuleError, match="sequence"):
        k1_rules.family_line(iter([good, good]), t_len=8)
    with pytest.raises(RuleError, match="sequence"):
        k1_rules.family_line(good, t_len=8)
    second = _random_component(rng, 0, 8, tested=False)
    line = k1_rules.family_line([plain, second], t_len=8)
    assert line is not None
    assert line.tested_gross is None and line.tested_funding is None and line.tested_net is None
    for name in COLUMNS:
        np.testing.assert_allclose(
            getattr(line, name), (getattr(plain, name) + getattr(second, name)) / 2, rtol=0.0, atol=1e-17
        )


# 23


def test_23_a_family_with_no_figure_has_no_line() -> None:
    assert k1_rules.family_line([None, None], t_len=5) is None
    assert k1_rules.family_line([None], t_len=5) is None
    assert k1_rules.family_line([None, None, None], t_len=5, start=2) is None


# 24


def test_24_a_given_start_drops_earlier_rows_and_a_numpy_start_is_stored_as_int() -> None:
    rng = _rng(24)
    t_len = 9
    a, b, c = (_random_component(rng, start, t_len) for start in (1, 3, 5))
    line = k1_rules.family_line([a, b, c], t_len=t_len, start=3)
    assert line is not None
    assert line.start == 3 and len(line.gross) == 6 and len(line.tested_net) == 6
    assert line.gross[0] == pytest.approx((a.gross[2] + b.gross[0]) / 3, abs=1e-15)
    assert line.gross[1] == pytest.approx((a.gross[3] + b.gross[1]) / 3, abs=1e-15)
    assert line.gross[2] == pytest.approx((a.gross[4] + b.gross[2] + c.gross[0]) / 3, abs=1e-15)
    assert line.gross[5] == pytest.approx((a.gross[7] + b.gross[5] + c.gross[3]) / 3, abs=1e-15)
    for bad in (-1, t_len + 1, True):
        with pytest.raises(RuleError, match="start"):
            k1_rules.family_line([a, b, c], t_len=t_len, start=bad)
    at_end = k1_rules.family_line([a, b, c], t_len=t_len, start=t_len)
    assert at_end is not None and at_end.start == t_len
    assert at_end.n == 3 and at_end.with_figure == 3
    for name in (*COLUMNS, *TESTED):
        assert getattr(at_end, name).shape == (0,)
    numpy_components = [dataclasses.replace(x, start=np.int64(x.start)) for x in (a, b, c)]
    numpy_line = k1_rules.family_line(numpy_components, t_len=t_len)
    assert numpy_line is not None and type(numpy_line.start) is int and numpy_line.start == 1
    given = k1_rules.family_line(numpy_components, t_len=t_len, start=np.int64(3))
    assert given is not None and type(given.start) is int and given.start == 3
    arm = k1_rules.arm_line(numpy_components, t_len=t_len, line=numpy_line)
    assert isinstance(arm, Line)
    # a component that starts on t_len contributes nothing and still counts as a cell with a figure
    empty = np.zeros(0)
    hollow = Component(t_len, empty, empty, empty, empty, empty, empty, empty)
    alone = k1_rules.family_line([hollow, None], t_len=t_len)
    assert alone is not None and alone.start == t_len and alone.n == 2 and alone.with_figure == 1
    for name in (*COLUMNS, *TESTED):
        assert getattr(alone, name).shape == (0,), name
    mixed = k1_rules.family_line([a, hollow, c], t_len=t_len)
    plain = k1_rules.family_line([a, None, c], t_len=t_len)
    assert mixed is not None and plain is not None and mixed.with_figure == 3 and mixed.start == plain.start
    for name in (*COLUMNS, *TESTED):
        assert np.array_equal(getattr(mixed, name), getattr(plain, name)), name


# 25


def test_25_nothing_is_shared_or_changed() -> None:
    rng = _rng(25)
    t_len = 30
    components = [_random_component(rng, start, t_len) for start in (0, 5, 11)]
    copies = [{name: getattr(c, name).copy() for name in (*COLUMNS, "tested_gross", "tested_net")} for c in components]
    line = k1_rules.family_line(components, t_len=t_len)
    assert line is not None
    for c, saved in zip(components, copies, strict=True):
        for name, values in saved.items():
            assert np.array_equal(getattr(c, name), values), name
    for name in (*COLUMNS, *TESTED):
        array = getattr(line, name)
        assert array.dtype == np.float64
        array[:] = 99.0
    for c, saved in zip(components, copies, strict=True):
        for name, values in saved.items():
            assert np.array_equal(getattr(c, name), values), name
    single = _random_component(rng, 3, t_len)
    one = k1_rules.family_line([single], t_len=t_len)
    assert one is not None and one.start == 3 and one.n == 1 and one.with_figure == 1
    for name in COLUMNS:
        assert np.array_equal(getattr(one, name), getattr(single, name))
        assert getattr(one, name) is not getattr(single, name)
        assert not np.shares_memory(getattr(one, name), getattr(single, name))
    assert np.array_equal(one.tested_gross, single.tested_gross)
    assert one.tested_gross is not single.tested_gross
    assert np.array_equal(one.tested_net, single.tested_net)
    assert one.tested_net is not single.tested_net


# 26


def test_26_figure_rule_is_x1s_rule() -> None:
    rng = _rng(26)

    def rule(x: np.ndarray) -> bool:
        return len(x) >= book.MIN_STAT_DAYS and not math.isnan(book.t_stat(x))

    assert k1_rules.figure_rule(None) is False
    short = rng.standard_normal(29)
    enough = rng.standard_normal(30)
    constant = np.full(30, 0.01)
    holed = rng.standard_normal(40)
    holed[7] = np.nan
    assert k1_rules.figure_rule(short) is False
    assert k1_rules.figure_rule(enough) is True
    assert k1_rules.figure_rule(constant) is False
    assert k1_rules.figure_rule(holed) is False
    for x in (short, enough, constant, holed):
        assert k1_rules.figure_rule(x) == rule(x)


# 27 and 28 build real series of the book engine on one synthetic panel


@pytest.fixture(scope="module")
def real_series() -> dict[str, object]:
    rng = _rng(1)
    sp = synth.make_panel(rng, "independent", "sealed")
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in (1, 180)}
    panel = sp.panel
    returns, last_bar = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    cost = np.full(panel.open.shape, 0.0007)
    funding_rng = _rng(2)
    rate_open = funding_rng.standard_normal(panel.open.shape) * 1e-4
    rate_intraday = funding_rng.standard_normal(panel.open.shape) * 1e-4
    built = {}
    for L in (1, 180):
        for H in (1, 28):
            cell = book.Cell("placebo", L, 0, "mom", H, 100, "q5", 0)
            cell_book, twins = book.twin_books(
                panel, returns, last_bar, placebo[L], rank, cost, rate_open, rate_intraday, cell=cell
            )
            built[(L, H)] = (cell_book, twins, book.build_series(cell_book, twins))
    return {"panel": panel, "built": built}


def test_27_component_of_series_on_real_code(real_series: dict[str, object]) -> None:
    panel = real_series["panel"]
    built = real_series["built"]
    t_len = len(panel.days)
    cell_book, twins, series = built[(1, 1)]
    component = k1_rules.component_of_series(series)
    for name in (*COLUMNS, "tested_gross", "tested_net", "start"):
        assert getattr(component, name) is getattr(series, name), name
    k1_rules.check_component(component, t_len)
    assert series.tested_gross is not None and series.tested_net is not None and series.tested_funding is not None
    rebuilt = series.tested_gross - series.cost - series.tested_net
    assert np.abs(rebuilt - series.tested_funding).max() <= 1e-15
    assert np.abs(series.tested_funding).max() > 0.0
    assert np.abs(series.funding).max() > 0.0 and series.cost.max() > 0.0
    bare = book.build_series(cell_book, ())
    bare_component = k1_rules.component_of_series(bare)
    assert bare_component.tested_gross is None and bare_component.tested_net is None
    k1_rules.check_component(bare_component, t_len)


def test_28_a_family_line_of_real_series_feeds_the_nulls(real_series: dict[str, object]) -> None:
    panel = real_series["panel"]
    built = real_series["built"]
    t_len = len(panel.days)
    all_series = [built[key][2] for key in ((1, 1), (1, 28), (180, 1), (180, 28))]
    assert len({s.start for s in all_series}) >= 2
    line = k1_rules.family_line([k1_rules.component_of_series(s) for s in all_series], t_len=t_len)
    assert line is not None
    assert line.n == 4 and line.with_figure == 4 and line.start == min(s.start for s in all_series)
    padded = np.zeros(t_len)
    for s in all_series:
        full = np.zeros(t_len)
        full[s.start :] = s.tested_net
        padded += full
    padded /= 4
    assert np.abs(line.tested_net - padded[line.start :]).max() <= 1e-15
    assert k1_rules.figure_rule(line.tested_net) is True
    rng = _rng(28)
    indices = book.bootstrap_indices_fast(len(line.tested_net), 50, rng)
    p_boot, _ = book.bootstrap_p(line.tested_net, indices)
    assert math.isfinite(p_boot)
    blocks = book.sign_blocks(panel.days)[line.start :]
    blocks = blocks - blocks[0]
    signs = np.where(rng.random((50, int(blocks.max()) + 1)) < 0.5, -1.0, 1.0)
    p_sign, _ = book.sign_flip_p(line.tested_gross, line.cost, line.tested_funding, blocks, signs)
    assert math.isfinite(p_sign)


# 29


def test_29_the_arm_runs_on_the_days_of_its_delay_zero_line() -> None:
    rng = _rng(29)
    t_len = 12
    zero = [_random_component(rng, start, t_len, tested=False) for start in (2, 4, 6)]
    line = k1_rules.family_line(zero, t_len=t_len)
    assert line is not None and line.start == 2
    assert k1_rules.arm_line(zero, t_len=t_len, line=None) is None
    with pytest.raises(RuleError, match="one entry per cell"):
        k1_rules.arm_line(zero[:2], t_len=t_len, line=line)
    with pytest.raises(RuleError, match="one entry per cell"):
        k1_rules.arm_line([*zero, None], t_len=t_len, line=line)
    one = [_random_component(rng, start, t_len, tested=False) for start in (3, 5, 7)]
    arm = k1_rules.arm_line(one, t_len=t_len, line=line)
    expected = k1_rules.family_line(one, t_len=t_len, start=line.start)
    assert arm is not None and expected is not None
    _assert_lines_equal(arm, expected)
    assert arm.start == 2 and arm.tested_gross is None and arm.tested_funding is None and arm.tested_net is None
    assert arm.gross[0] == 0.0 and arm.gross[1] == pytest.approx(one[0].gross[0] / 3, abs=1e-15)
    # a delay-1 component that starts before the arm's first day loses those rows
    early = [_random_component(rng, start, t_len, tested=True) for start in (0, 1, 3)]
    arm_early = k1_rules.arm_line(early, t_len=t_len, line=line)
    assert arm_early is not None and arm_early.start == 2
    assert arm_early.gross[0] == pytest.approx((early[0].gross[2] + early[1].gross[1]) / 3, abs=1e-15)
    assert arm_early.tested_gross is not None
    _assert_lines_equal(arm_early, k1_rules.family_line(early, t_len=t_len, start=2))
    # the arm's grid is the delay-0 line's: a t_len that fits the delay-1 components and not the line is refused
    longer = [_random_component(_rng(32), start, t_len + 1, tested=False) for start in (3, 5, 7)]
    with pytest.raises(RuleError, match="day grid"):
        k1_rules.arm_line(longer, t_len=t_len + 1, line=line)
    with pytest.raises(RuleError, match="day grid"):
        k1_rules.arm_line(zero, t_len=np.int64(t_len), line=line)


# 30


def test_30_tol_is_x1s_consistency_tolerance() -> None:
    assert k1_rules.TOL == x1_cross_section.CONSISTENCY_TOL


# 31


def _top_level_names(module: object) -> set[str]:
    tree = ast.parse(Path(inspect.getfile(module)).read_text())
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return {name for name in names if not name.startswith("_")}


def test_31_docstrings_are_marked_and_all_lists_every_public_name() -> None:
    for module in (k1_seeds, k1_rules):
        doc = inspect.getdoc(module)
        assert doc is not None
        first = " ".join(doc.split("\n\n")[0].split())
        assert first.endswith("SANDBOX, exploration, no claim."), module.__name__
        assert _top_level_names(module) == set(module.__all__), module.__name__
        assert len(module.__all__) == len(set(module.__all__))
