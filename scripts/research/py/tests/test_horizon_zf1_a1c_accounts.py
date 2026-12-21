"""Tests of horizon.zf1.accumulate, Part A1c, part 5: the per-account unit counts of rule 10 (h), by hand.

The fixture has three accounts (ACCOUNT + 1 to ACCOUNT + 3, the codes 0, 1 and 2 of the account index). Leg M counts a
print by its maker account and maker class, leg T an event by its taker account and taker class, only for the judged
units of the market-weeks of the leg's set. Each print of the fixture is one leg M unit and its own leg T event.

    id  file  market  maker (class)   taker (class)
     1  D1    1       1 (Z)           2 (P)
     2  D1    1       1 (Z)           3 (OTHER)
     3  D1    1       2 (P)           1 (Z)
     4  D1    1       3 (OTHER)       1 (PLUS)
     5  D1    1       3 (Z)           2 (P)
     6  D1    2       2 (Z)           3 (P)
     7  D2    1       1 (Z)           3 (ADV)
   100  D0    1       1 (Z)           2 (P)      (the day before the span: reference only, never judged)

Leg M, market 1, by code (0, 1, 2): Z 3, 0, 1 (ids 1, 2, 7 and 5), P 0, 1, 0 (id 3), OTHER 0, 0, 1 (id 4).
Leg T over markets 1 and 2, by code: Z 1, 0, 0 (id 3), P 0, 2, 1 (ids 1 and 5, and id 6 of market 2), PLUS 1, 0, 0
(id 4), ADV 0, 0, 1 (id 7), OTHER 0, 0, 1 (id 2). No test could be run where this file was written: the lead runs them.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import numpy as np

from horizon.zf1 import accumulate, fields, lock
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, micros
from tests.test_horizon_zf1_a1b_support import (
    D0,
    D1,
    D2,
    FEE_ADV,
    FEE_OTHER,
    FEE_P,
    FEE_PLUS,
    FEE_Z,
    W1,
    B,
    Fill,
    S,
    Scenario,
    fill,
)
from tests.test_horizon_zf1_a1c_support import AmountBook, run_free, run_with

PRICE = 10_000
ACCOUNTS = np.array([ACCOUNT + 1, ACCOUNT + 2, ACCOUNT + 3], dtype=np.int64)
SETS = {"M": frozenset({(1, W1)}), "T": frozenset({(1, W1), (2, W1)})}
ELIGIBLE = {(1, W1): 1.0, (2, W1): 1.0}


def _fills() -> list[Fill]:
    rows = [  # (id, day, clock, market, maker, maker fee, taker, taker fee)
        (1, D1, B + S, 1, 1, FEE_Z, 2, FEE_P),
        (2, D1, B + 2 * S, 1, 1, FEE_Z, 3, FEE_OTHER),
        (3, D1, B + 3 * S, 1, 2, FEE_P, 1, FEE_Z),
        (4, D1, B + 4 * S, 1, 3, FEE_OTHER, 1, FEE_PLUS),
        (5, D1, B + 5 * S, 1, 3, FEE_Z, 2, FEE_P),
        (6, D1, B + 6 * S, 2, 2, FEE_Z, 3, FEE_P),
        (7, D2, micros(D2, 12), 1, 1, FEE_Z, 3, FEE_ADV),
        (100, D0, micros(D0, 12), 1, 1, FEE_Z, 2, FEE_P),
    ]
    return [
        fill(day, id_, x, PRICE, market=market, side=1, maker=maker, maker_fee=mfee, taker=taker, taker_fee=tfee)
        for id_, day, x, market, maker, mfee, taker, tfee in rows
    ]


def _counts(result: accumulate.PassResult, leg: str) -> dict[str, list[int]]:
    accounts = result.accounts
    assert accounts is not None
    for array in accounts.counts[leg].values():
        assert array.dtype == np.int64 and array.shape == (len(ACCOUNTS),)
    return {label: array.tolist() for label, array in accounts.counts[leg].items()}


EXPECTED_M = {"Z": [3, 0, 1], "P": [0, 1, 0], "PLUS": [0, 0, 0], "ADV": [0, 0, 0], "OTHER": [0, 0, 1]}
EXPECTED_T = {"Z": [1, 0, 0], "P": [0, 2, 1], "PLUS": [1, 0, 0], "ADV": [0, 0, 1], "OTHER": [0, 0, 1]}


def test_the_counts_by_account_and_class_of_each_leg_in_the_return_free_pass(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, _fills(), account_index=ACCOUNTS)
    result = run_free(scenario, accounts=SETS)
    assert result.accounts is not None
    assert set(result.accounts.counts) == set(lock.LEGS)
    assert _counts(result, "M") == EXPECTED_M
    assert _counts(result, "T") == EXPECTED_T
    assert set(EXPECTED_M) == set(fields.CLASS_LABELS[: fields.NULL_BEFORE_SPAN])


def test_the_priced_pass_gives_the_same_counts_and_the_counts_are_never_printed(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, _fills(), account_index=ACCOUNTS)
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices), accounts=SETS)
    assert _counts(result, "M") == EXPECTED_M
    assert _counts(result, "T") == EXPECTED_T
    # the arrays are declared with repr=False: a print of the result holds no count and no account
    assert repr(result.accounts) == "AccountCounts()"
    assert str(ACCOUNT + 1) not in repr(result)
    assert dataclasses.fields(type(result.accounts))[0].repr is False


def test_a_leg_with_an_empty_set_counts_nothing_and_the_two_legs_have_their_own_sets(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, _fills(), account_index=ACCOUNTS)
    only_t = run_free(scenario, accounts={"M": frozenset(), "T": SETS["T"]})
    assert _counts(only_t, "T") == EXPECTED_T
    assert all(not any(v) for v in _counts(only_t, "M").values())
    market_two = run_free(scenario, accounts={"M": frozenset({(2, W1)}), "T": frozenset({(2, W1)})})
    assert _counts(market_two, "M") == {"Z": [0, 1, 0], "P": [0] * 3, "PLUS": [0] * 3, "ADV": [0] * 3, "OTHER": [0] * 3}
    assert _counts(market_two, "T") == {"Z": [0] * 3, "P": [0, 0, 1], "PLUS": [0] * 3, "ADV": [0] * 3, "OTHER": [0] * 3}
    nothing = run_free(scenario, accounts={"M": frozenset(), "T": frozenset()})
    assert all(not any(v) for leg in lock.LEGS for v in _counts(nothing, leg).values())
