"""Tests of the constants, the re-exports and the brackets that Part A1a added to horizon.zf1.lock."""

from __future__ import annotations

import datetime as dt
from fractions import Fraction
from typing import Any

import pytest

from horizon.zf1 import data, fields, lock, spread

BRACKET_NAMES = (
    "SPAN_FIRST",
    "EXCLUDED_MONTHS",
    "CLOCK_COLUMN",
    "CLOCK_UNIT",
    "MAKER_FEE_COLUMN",
    "TAKER_FEE_COLUMN",
    "FEE_SETS",
    "TAKER_EVENT_RULE",
    "D_Z",
    "D_P",
    "REGISTERED_LEGS",
    "NON_CRYPTO",
    "S_REF",
    "SHARE",
    "RECOVERY_M",
    "RECOVERY_T",
    "RECOVERY_M_BES",
    "RECOVERY_T_BES",
    "IMAGE_TAG",
    "IMAGE_ID",
    "MEMORY_CAP",
    "ARCHIVE_PATH",
    "OUTPUT_PATH",
)

GOOD_SETS: dict[str, Any] = {
    "maker": {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]},
    "taker": {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]},
}


def clear_brackets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the module read as unfilled, whatever the lead has filled in it since."""
    for name in BRACKET_NAMES:
        monkeypatch.setattr(lock, name, None)


def test_every_constant_of_part_a1a_has_the_value_of_the_brief() -> None:
    expected: dict[str, Any] = {
        "COVER_MIN": Fraction(4, 5),
        "STALE_US": 5_000_000,
        "H_US": 1_000_000,
        "MINUTE_US": 60_000_000,
        "JUMP_FACTOR": 5,
        "CLOCK_SLACK_US": 21_600_000_000,
        "EVENT_RULES": ("order", "side"),
        "VIEW_T_HOLDS_US": (300_000, 140_000),
        "Z_LONG_HOLD_US": 600_000,
        "OTHER_CLASS_HOLD_US": 300_000,
        "DRIFT_EDGE_US": 1,
        "M_VIEW_HORIZONS_US": (100_000, 5_000_000, 30_000_000),
        "SIZE_BANDS_USD": (1_000, 10_000, 100_000),
        "VIEW_DROPPED_DAY": dt.date(2025, 10, 10),
        "TOP_MARKETS": 10,
        "LINE_MARKETS": 20,
        "TOP_ACCOUNTS": 10,
        "DRY_SETTINGS": {"N": (1.0, 0.3), "W": (3.0, 2.5)},
        "DRY_MARKET_MOD": 4,
        "DRY_PRICE_SCALE": 1_000_000_000,
        "NULL_MAX_EXCLUDING": {"N": 2, "W": 1},
        "PLANT_M_SEEDS": (21, 22, 23),
        "PLANT_T_SEEDS": (24, 25, 26),
        "PLANT_SIZE": 0.20,
        "PLANT_M_DELAY_US": 100_000,
        "PLANT_T_LEAD_US": 150_000,
    }
    for name, value in expected.items():
        assert getattr(lock, name) == value, name
    # the exact fraction: five times it is four, with no float in between
    assert lock.COVER_MIN * 5 == 4 and isinstance(lock.COVER_MIN, Fraction)
    # six hours in microseconds, by hand
    assert lock.CLOCK_SLACK_US == 6 * 60 * 60 * 1_000_000
    assert lock.MINUTE_US == 60 * 1_000_000


def test_the_seeds_of_rule_11_are_the_thirty_six_seeds_once_each() -> None:
    assert lock.NULL_SEEDS == {"N": tuple(range(1, 21)), "W": tuple(range(27, 37))}
    assert len(lock.NULL_SEEDS["N"]) == 20 and len(lock.NULL_SEEDS["W"]) == 10
    every = [*lock.NULL_SEEDS["N"], *lock.PLANT_M_SEEDS, *lock.PLANT_T_SEEDS, *lock.NULL_SEEDS["W"]]
    assert every == list(range(1, 37))


def test_the_five_re_exports_are_the_other_modules_own_objects() -> None:
    assert lock.HARD_LAST is data.HARD_LAST
    assert lock.NOTHING_FROM_MS is data.NOTHING_FROM_MS
    assert lock.SPREAD_MIN_MINUTES is spread.SPREAD_MIN_MINUTES
    assert lock.MAX_TS_GAP_MS is spread.MAX_TS_GAP_MS
    assert lock.REFERENCE_SYMBOLS is spread.REFERENCE_SYMBOLS
    assert lock.HARD_LAST == dt.date(2026, 6, 30) and lock.SPREAD_MIN_MINUTES == 500 and lock.MAX_TS_GAP_MS == 2_000
    assert lock.REFERENCE_SYMBOLS == ("BTC", "ETH", "SOL")
    assert lock.NOTHING_FROM_MS == 1_782_864_000_000  # 2026-07-01 00:00:00 UTC in epoch milliseconds


def test_the_brackets_are_listed_in_the_order_of_the_brief() -> None:
    assert lock.BRACKETS == BRACKET_NAMES
    assert len(set(lock.BRACKETS)) == len(lock.BRACKETS) == 23
    assert all(hasattr(lock, name) for name in lock.BRACKETS)
    # STRUCK_LEGS is Part D1's
    assert not hasattr(lock, "STRUCK_LEGS")


def test_an_unfilled_module_names_every_bracket(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    assert lock.bracket_problems() == BRACKET_NAMES


def test_the_committed_module_has_no_bracket_filled_yet() -> None:
    # The lead fills the brackets from the checks before the signature, and removes this test with the first one.
    assert lock.bracket_problems() == BRACKET_NAMES


def test_a_bracket_that_is_set_drops_out_of_the_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "SPAN_FIRST", dt.date(2025, 1, 20))
    assert lock.bracket_problems() == BRACKET_NAMES[1:]
    monkeypatch.setattr(lock, "D_Z", 300_000)
    assert lock.bracket_problems() == tuple(n for n in BRACKET_NAMES if n not in ("SPAN_FIRST", "D_Z"))
    # an empty tuple is a filled value (EXCLUDED_MONTHS = NONE), only None is unfilled
    monkeypatch.setattr(lock, "EXCLUDED_MONTHS", ())
    assert "EXCLUDED_MONTHS" not in lock.bracket_problems()
    for name in BRACKET_NAMES:
        monkeypatch.setattr(lock, name, 0)
    assert lock.bracket_problems() == ()


def test_the_holds_agree_when_nothing_is_filled_or_only_one_hold_is(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    assert lock.hold_problems() == ()
    monkeypatch.setattr(lock, "D_Z", 123)
    assert lock.hold_problems() == ()
    monkeypatch.setattr(lock, "D_Z", None)
    monkeypatch.setattr(lock, "D_P", 456)
    assert lock.hold_problems() == ()


def test_hold_problems_names_each_constant_that_disagrees(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "D_Z", 300_000)
    monkeypatch.setattr(lock, "D_P", 140_000)
    assert lock.hold_problems() == ()
    # the standard hold moves: the pair of rule 10 and the hold of rule 10 (e) both differ
    monkeypatch.setattr(lock, "D_Z", 200_000)
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US", "OTHER_CLASS_HOLD_US")
    # the premium hold alone moves: only the pair differs
    monkeypatch.setattr(lock, "D_Z", 300_000)
    monkeypatch.setattr(lock, "D_P", 100_000)
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US",)
    # the holds agree again but rule 10 (e) was edited alone
    monkeypatch.setattr(lock, "D_P", 140_000)
    monkeypatch.setattr(lock, "OTHER_CLASS_HOLD_US", 250_000)
    assert lock.hold_problems() == ("OTHER_CLASS_HOLD_US",)
    # a pair written in the other order is a disagreement too
    monkeypatch.setattr(lock, "OTHER_CLASS_HOLD_US", 300_000)
    monkeypatch.setattr(lock, "VIEW_T_HOLDS_US", (140_000, 300_000))
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US",)


def test_the_long_hold_of_rule_10_c_names_no_hold_and_is_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "D_Z", 300_000)
    monkeypatch.setattr(lock, "D_P", 140_000)
    monkeypatch.setattr(lock, "Z_LONG_HOLD_US", 1)
    assert lock.hold_problems() == ()


def test_the_fee_sets_bracket_is_accepted_by_parse_sets_once_it_is_filled() -> None:
    # a runtime condition, not a skip mark: the committed module is unfilled, a filled one must parse
    if lock.FEE_SETS is None:
        assert "FEE_SETS" in lock.bracket_problems()
    else:
        sets = fields.parse_sets(lock.FEE_SETS)
        assert set(sets.lookup) == {"maker", "taker"}


def test_parse_sets_accepts_the_form_of_the_bracket_and_refuses_what_the_text_forbids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lock, "FEE_SETS", GOOD_SETS)
    assert fields.parse_sets(lock.FEE_SETS).members["maker"]["PLUS"] == ("50",)
    bad_zero = {"maker": {"P": ["0"]}, "taker": {}}
    bad_null = {"maker": {"P": [None]}, "taker": {}}
    bad_twice = {"maker": {"P": ["20"], "ADV": ["20"]}, "taker": {}}
    for content, needle in ((bad_zero, "zero fee value"), (bad_null, "null key"), (bad_twice, "two classes")):
        monkeypatch.setattr(lock, "FEE_SETS", content)
        with pytest.raises(data.DataError, match=needle):
            fields.parse_sets(lock.FEE_SETS)
