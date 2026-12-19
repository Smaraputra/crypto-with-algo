"""Tests of horizon.zf1.accumulate, Part A1c, part 2: what the new arguments must not change, and what a spec is.

The fixture is the pin test's (eight day files, two markets, every class, clip blocks, a jump, a week outside the list).
The checks, all on that fixture:
- BYTE EQUALITY of everything the A1b pass returns (`assert_same_pass`: the tally, the judged sums of both legs,
  `clipped`, `outside_eligible`, the jump record, `skeleton_counts`, `complete`) with and without specs, with and
  without account sets, with and without an account index, and (the tally, the judged sums, `clipped`,
  `outside_eligible` and the jump record) with and without extra query offsets on the config;
- the judged legs are specs: a fill-weighted difference of class Z against class P at the judged offsets with no mask
  has the bytes of the judged `Sums` of its leg;
- a spec's sums are a function of its own inputs alone: one spec alone, among the others, and in two passes of half
  the list give the same bytes;
- the empty cases: `specs=[]` gives `views == {}`, no `specs` gives None, no `accounts` gives None.
No test could be run where this file was written: the lead runs them.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from horizon.zf1 import accumulate, estimate, fields, lock
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, micros
from tests.test_horizon_zf1_a1b_rows import _three_day_scenario
from tests.test_horizon_zf1_a1b_support import (
    D1,
    D3,
    W1,
    Book,
    S,
    Scenario,
    assert_same_arrays,
    sums_arrays,
    tally_arrays,
)
from tests.test_horizon_zf1_a1c_pin import ELIGIBLE, _fixture_fills
from tests.test_horizon_zf1_a1c_support import (
    AmountBook,
    assert_same_pass,
    assert_same_spec_sums,
    kept_units,
    run_free,
    run_with,
    spec,
)

ACCOUNTS = np.array([ACCOUNT + 1, ACCOUNT + 2], dtype=np.int64)
SETS = {"M": frozenset({(1, W1), (2, W1)}), "T": frozenset({(1, W1)})}
EXTRA_M = (100_000, 5 * S, 30 * S)
EXTRA_T = (-1, -280_000, -600_000, 100_000, 5 * S)
Z, P, PLUS, OTHER = fields.Z, fields.P, fields.PLUS, fields.OTHER
TWO_REF = accumulate.VALUE_TWO_REF
USD = accumulate.WEIGHT_USD
LEVEL = estimate.KIND_LEVEL


def amount_of(market: int, id_: int) -> float | None:
    """A reproducible amount of a print: null for every seventeenth id, else 100 to 2,300 dollars."""
    return None if id_ % 17 == 0 else float(100 * (1 + (id_ * 7 + market) % 23))


def make(tmp_path: Path, name: str, **override: object) -> Scenario:
    folder = tmp_path / name
    folder.mkdir()
    return Scenario(folder, _fixture_fills(), **override)


def spec_list() -> list[accumulate.ViewSpec]:
    """Eleven specs, every value form, weight, kind and mask field of the module among them. The extra offsets of the
    config below are those of rule 10 that Part D2 uses: leg M 100 ms, 5 s and 30 s, leg T -1, -2 x d_p (-280 ms),
    -600 ms, 100 ms and 5 s, beside the judged offsets of each leg."""
    far = ((-1, -300_000), (-1, -300_000))
    before_hold = ((-300_000, -600_000), (-140_000, -280_000))  # (-D, -2D) at the hold of each class, Z then P
    mask_t = accumulate.UnitMask(
        markets=frozenset({1}),
        x_ranges=((micros(D1, 0), micros(D3, 0)),),
        x_excluded=((micros(D1, 12, 10), micros(D1, 12, 11)),),
        excluded_codes={PLUS: frozenset({0})},
    )
    mask_m = accumulate.UnitMask(counter_classes=frozenset({P, OTHER}), usd_band=(150.0, 2_000.0))
    return [
        spec("m_own", "M", classes=(Z, P), hist=True),
        spec("m_far", "M", classes=(Z, P), offsets=(5 * S, 30 * S)),
        spec("m_plus", "M", classes=(PLUS, Z), mask=accumulate.UnitMask(counter_classes=frozenset({P, OTHER}))),
        spec("m_usd", "M", classes=(Z, P), weight=USD, mask=mask_m),
        spec("m_level", "M", kind=LEVEL, classes=(OTHER,), hist=True),
        spec("t_own", "T", classes=(Z, P)),
        spec("t_drift", "T", classes=(Z, P), value=TWO_REF, offsets=far, hist=True),
        spec("t_before_hold", "T", classes=(Z, P), value=TWO_REF, offsets=before_hold),
        spec("t_masked", "T", classes=(Z, P), mask=mask_t),
        spec("t_usd", "T", classes=(P, Z), weight=USD, mask=accumulate.UnitMask(usd_band=(200.0, math.inf))),
        spec("t_level", "T", kind=LEVEL, classes=(PLUS,), offsets=(-600_000,), hist=True),
    ]


def judged_equal(left: accumulate.PassResult, right: accumulate.PassResult) -> None:
    """The judged parts of a pass, without the skeleton counts (extra query offsets add to those)."""
    assert_same_arrays(tally_arrays(left.tally), tally_arrays(right.tally))
    assert left.sums is not None and right.sums is not None
    for leg in lock.LEGS:
        assert_same_arrays(sums_arrays(left.sums[leg]), sums_arrays(right.sums[leg]))
    assert left.clipped == right.clipped
    assert left.outside_eligible == right.outside_eligible
    assert left.jumps == right.jumps


def test_a_pass_with_specs_and_accounts_returns_the_bytes_of_the_pass_without(tmp_path: Path) -> None:
    plain = make(tmp_path, "plain")
    indexed = make(tmp_path, "indexed", account_index=ACCOUNTS)
    extended = make(
        tmp_path, "extended", account_index=ACCOUNTS, extra_m_offsets_us=EXTRA_M, extra_t_offsets_us=EXTRA_T
    )
    base = plain.priced(ELIGIBLE)
    base_free = plain.free()
    # an account index on the config, and account sets, change no byte of either pass
    assert_same_pass(base, indexed.priced(ELIGIBLE))
    assert_same_pass(base, run_with(indexed, ELIGIBLE, Book(indexed.prices), accounts=SETS))
    assert_same_pass(base_free, indexed.free())
    assert_same_pass(base_free, run_free(indexed, accounts=SETS))
    assert base_free.views is None and base_free.accounts is None
    # extra query offsets on the config change no judged byte (the skeleton counts may differ, so they are left out)
    extended_base = extended.priced(ELIGIBLE)
    judged_equal(base, extended_base)
    extended_free = extended.free()
    assert_same_arrays(tally_arrays(base_free.tally), tally_arrays(extended_free.tally))
    # on the extended config, every one of the specs and the account sets change no byte of the pass without them
    book = AmountBook(extended.prices, amount_fn=amount_of)
    specs = spec_list()
    with_specs = run_with(extended, ELIGIBLE, book, specs=specs)
    with_both = run_with(extended, ELIGIBLE, book, specs=specs, accounts=SETS)
    assert_same_pass(extended_base, with_specs)
    assert_same_pass(extended_base, with_both)
    free_accounts_result = run_free(extended, accounts=SETS)
    assert_same_pass(extended_free, free_accounts_result)
    # non-vacuity: every spec holds units, and the account counts of both passes are the same and not zero
    assert with_both.views is not None
    assert list(with_both.views) == [s.name for s in specs]
    for s in specs:
        assert kept_units(with_both, s.name) > 0, s.name
    assert with_both.accounts is not None and extended_free.accounts is None
    free_accounts = free_accounts_result.accounts
    assert free_accounts is not None
    total = 0
    for leg in lock.LEGS:
        for label in with_both.accounts.counts[leg]:
            left, right = with_both.accounts.counts[leg][label], free_accounts.counts[leg][label]
            assert left.dtype == np.int64 and left.shape == (len(ACCOUNTS),)
            assert left.tobytes() == right.tobytes()
            total += int(left.sum())
    assert total > 0


def test_the_return_free_tally_is_byte_equal_to_the_tally_of_the_priced_pass_with_specs(tmp_path: Path) -> None:
    # A1b's test of the same name, called the same way, with specs given to the priced pass (brief, Tests)
    scenario = _three_day_scenario(tmp_path)
    free = scenario.free()
    specs = [
        spec("m", "M", classes=(Z, P)),
        spec("t_usd", "T", classes=(Z, P), weight=USD),
        spec("lvl", "T", kind=LEVEL, classes=(PLUS,)),
    ]
    priced = run_with(scenario, {(1, W1): 1.0, (2, W1): 1.0}, AmountBook(scenario.prices), specs=specs)
    assert_same_arrays(tally_arrays(free.tally), tally_arrays(priced.tally))
    assert free.tally.market_scope == priced.tally.market_scope
    assert priced.views is not None and list(priced.views) == ["m", "t_usd", "lvl"]
    assert kept_units(priced, "m") > 0  # non-vacuity: the specs were fed


def test_a_judged_leg_is_a_spec_with_no_mask_and_the_judged_offsets(tmp_path: Path) -> None:
    scenario = make(tmp_path, "judged")
    specs = [spec("m_judged", "M", classes=(Z, P)), spec("t_judged", "T", classes=(Z, P))]
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices), specs=specs)  # every amount 1,000
    assert result.views is not None and result.sums is not None
    for name, leg in (("m_judged", "M"), ("t_judged", "T")):
        assert result.views[name].sums.cells.sum() > 0
        assert_same_arrays(sums_arrays(result.views[name].sums), sums_arrays(result.sums[leg]))
        assert result.views[name].hist == (None, None)
        assert (result.views[name].no_usd, result.views[name].usd_not_finite) == (0, 0)


def test_a_spec_gives_the_same_bytes_alone_among_the_others_and_in_two_passes(tmp_path: Path) -> None:
    scenario = make(
        tmp_path, "independent", account_index=ACCOUNTS, extra_m_offsets_us=EXTRA_M, extra_t_offsets_us=EXTRA_T
    )
    book = AmountBook(scenario.prices, amount_fn=amount_of)
    specs = spec_list()

    def run(chosen: list[accumulate.ViewSpec]) -> accumulate.PassResult:
        return run_with(scenario, ELIGIBLE, book, specs=chosen)

    together = run(specs)
    assert together.views is not None
    for s in specs:
        alone = run([s])
        assert alone.views is not None and list(alone.views) == [s.name]
        assert_same_spec_sums(alone.views[s.name], together.views[s.name])
    first, second = run(specs[:5]), run(specs[5:])
    assert first.views is not None and second.views is not None
    split = {**first.views, **second.views}
    assert list(split) == list(together.views)
    for name in together.views:
        assert_same_spec_sums(split[name], together.views[name])
    # the order of the list changes no spec
    backwards = run(specs[::-1])
    assert backwards.views is not None
    for name in together.views:
        assert_same_spec_sums(backwards.views[name], together.views[name])


def test_no_specs_and_no_accounts_give_none_and_an_empty_list_gives_an_empty_mapping(tmp_path: Path) -> None:
    scenario = make(tmp_path, "empty", account_index=ACCOUNTS)
    book = Book(scenario.prices)
    none = run_with(scenario, ELIGIBLE, book)
    assert none.views is None and none.accounts is None
    empty = run_with(scenario, ELIGIBLE, book, specs=[])
    assert empty.views is not None and dict(empty.views) == {}
    assert empty.accounts is None
    assert_same_pass(none, empty)
    # an account set that names no market-week gives zero counts, not None
    nothing = run_with(scenario, ELIGIBLE, book, accounts={"M": frozenset(), "T": frozenset()})
    assert nothing.accounts is not None
    for leg in lock.LEGS:
        assert set(nothing.accounts.counts[leg]) == set(fields.CLASS_LABELS[: fields.NULL_BEFORE_SPAN])
        for array in nothing.accounts.counts[leg].values():
            assert array.dtype == np.int64 and array.shape == (len(ACCOUNTS),) and not array.any()
