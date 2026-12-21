"""Tests of the constants, the re-exports and the brackets that Part A1a added to horizon.zf1.lock."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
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
    "STRUCK_LEGS",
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
    "taker": {"P": ["200"], "PLUS": ["50"], "ADV": ["7"]},
}

# Rule 6 of lock draft 25, written out again here (the test does not read it from the lock): the hold of each taker fee
# value of class P in microseconds. 200 is the flat fee of before the tiers.
RULE6_HOLDS: dict[str, int] = {
    "280": 200_000,
    "273": 195_000,
    "266": 190_000,
    "252": 180_000,
    "238": 170_000,
    "224": 160_000,
    "210": 150_000,
    "196": 140_000,
    "200": 150_000,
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
        "DRY_PRICE_SCALE": 10**11,
        "NULL_MAX_EXCLUDING": {"N": 2, "W": 1},
        "PLANT_M_SEEDS": (21, 22, 23),
        "PLANT_T_SEEDS": (24, 25, 26),
        "PLANT_SIZE": 0.20,
        "PLANT_M_DELAY_US": 100_000,
        "PLANT_T_LEAD_US": 250_000,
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
    assert len(set(lock.BRACKETS)) == len(lock.BRACKETS) == 24
    assert all(hasattr(lock, name) for name in lock.BRACKETS)
    # STRUCK_LEGS is Part D1a's, directly after REGISTERED_LEGS
    assert hasattr(lock, "STRUCK_LEGS")
    assert lock.BRACKETS.index("STRUCK_LEGS") == lock.BRACKETS.index("REGISTERED_LEGS") + 1


def test_an_unfilled_module_names_every_bracket(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    assert lock.bracket_problems() == BRACKET_NAMES


# The brackets that the dry run S15 and the registration S16 filled (lock draft 29), in `BRACKETS` order. Every other
# bracket was filled from the checks S1 to S13 (step S14).
FILLED_AT_S16 = (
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


def test_the_committed_module_leaves_no_bracket_open() -> None:
    assert lock.bracket_problems() == ()
    assert all(name in lock.BRACKETS for name in FILLED_AT_S16)


def test_the_brackets_filled_at_s16_hold_the_values_of_the_text_and_the_dry_run() -> None:
    # rule 9 item 1 (z): the recovery factors of the dry run S15 (record 8f187c71), the BES values equal to the pooled
    assert lock.RECOVERY_M == lock.RECOVERY_M_BES == 7.010901992931987
    assert lock.RECOVERY_T == lock.RECOVERY_T_BES == 4.038514176111263
    assert all(
        type(value) is float and value >= lock.RECOVERY_MIN
        for value in (lock.RECOVERY_M, lock.RECOVERY_T, lock.RECOVERY_M_BES, lock.RECOVERY_T_BES)
    )
    # rule 12: the research image, the cap of the dry run and the run, and the folders inside the container
    assert lock.IMAGE_TAG == "crypto-ops:round4-py-740e6a14"
    assert lock.IMAGE_ID == "sha256:27bb2923c98398eeb136133e1ac2984bfe953c463c445158f59381ee0b384a04"
    assert lock.MEMORY_CAP == "19g"
    assert (lock.ARCHIVE_PATH, lock.OUTPUT_PATH) == ("/archive", "/out")


def test_the_brackets_filled_at_s14_hold_the_values_of_the_text_and_the_checks() -> None:
    assert lock.SPAN_FIRST == dt.date(2026, 2, 9) and lock.SPAN_FIRST.weekday() == 0
    assert lock.EXCLUDED_MONTHS == tuple(f"2025-{month:02d}" for month in range(1, 13))
    assert (lock.CLOCK_COLUMN, lock.CLOCK_UNIT) == ("transaction_time", "us")
    assert (lock.MAKER_FEE_COLUMN, lock.TAKER_FEE_COLUMN) == ("maker_fee", "taker_fee")
    assert lock.TAKER_EVENT_RULE == "side" and lock.TAKER_EVENT_RULE in lock.EVENT_RULES
    assert lock.D_Z == 300_000
    assert lock.FEE_SETS is not None
    assert sorted(lock.FEE_SETS["taker"]["P"]) == sorted(RULE6_HOLDS)
    assert lock.FEE_SETS["maker"]["P"] == ["20", "28", "30", "32", "34", "36", "38", "39", "40"]
    assert lock.FEE_SETS["maker"]["PLUS"] == lock.FEE_SETS["taker"]["PLUS"] == ["50"]
    assert lock.FEE_SETS["maker"]["ADV"] == lock.FEE_SETS["taker"]["ADV"] == ["100"]
    assert lock.D_P == RULE6_HOLDS and type(lock.D_P) is dict
    assert lock.REGISTERED_LEGS == ("M", "T") and lock.STRUCK_LEGS == {}
    assert lock.NON_CRYPTO is not None and len(lock.NON_CRYPTO) == 109
    assert all(type(key) is int and isinstance(value, str) for key, value in lock.NON_CRYPTO.items())
    assert lock.S_REF == 0.5715069191350133
    # rule 4 item 4: SHARE is 0.10 / S_ref, in floating point exactly
    assert lock.SHARE == 0.10 / lock.S_REF == 0.17497600930423018
    # byte pins: the two source files of S7 and S10b, rebuilt from the lock's values
    assert (
        hashlib.sha256(
            (json.dumps({str(k): v for k, v in lock.NON_CRYPTO.items()}, separators=(",", ":")) + "\n").encode()
        ).hexdigest()
        == "f1a04507749c9bf6c7f838b4199720e1bf38dc19a0f741522f4db1559c32027a"
    )
    assert (
        hashlib.sha256((json.dumps(lock.FEE_SETS, sort_keys=True) + "\n").encode()).hexdigest()
        == "1323c89b16e457bcab9f1d6469b75626c5620474d0ed1c70d64730b90d3cb923"
    )


def test_the_committed_module_has_no_hold_or_leg_problem() -> None:
    assert lock.hold_problems() == ()
    assert lock.leg_problems() == ()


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


def test_rule_6_names_nine_taker_fee_values_in_a_read_only_map() -> None:
    assert dict(lock.D_P_RULE6_US) == RULE6_HOLDS
    assert len(lock.D_P_RULE6_US) == 9
    # eight distinct holds: the flat fee 200 of before the tiers and the tier value 210 share 150 ms
    assert len(set(lock.D_P_RULE6_US.values())) == 8
    assert lock.D_P_RULE6_US["200"] == lock.D_P_RULE6_US["210"] == 150_000
    assert min(lock.D_P_RULE6_US.values()) == 140_000 == lock.VIEW_T_HOLDS_US[1]
    assert max(lock.D_P_RULE6_US.values()) == 200_000 < lock.PLANT_T_LEAD_US < 300_000
    mutable: Any = lock.D_P_RULE6_US
    with pytest.raises(TypeError):
        mutable["999"] = 1
    with pytest.raises(TypeError):
        del mutable["200"]
    assert dict(lock.D_P_RULE6_US) == RULE6_HOLDS


def test_the_view_holds_are_checked_only_when_both_holds_are_filled(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    assert lock.hold_problems() == ()
    # D_Z alone is checked for the plant only (123 is before the 250 ms of the taker plant), never for the view holds
    monkeypatch.setattr(lock, "D_Z", 123)
    assert lock.hold_problems() == ("PLANT_T_LEAD_US",)
    monkeypatch.setattr(lock, "D_Z", None)
    # a hold map that is not a map of rule 6 is the problem D_P, whatever D_Z
    monkeypatch.setattr(lock, "D_P", 456)
    assert lock.hold_problems() == ("D_P",)


def test_hold_problems_names_each_constant_that_disagrees(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "D_Z", 300_000)
    monkeypatch.setattr(lock, "D_P", {"196": 140_000})
    assert lock.hold_problems() == ()
    # the standard hold moves: the pair of rule 10 differs (rule 10 (e) is no longer compared with D_Z)
    monkeypatch.setattr(lock, "D_Z", 260_000)
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US",)
    # the premium hold alone moves, to another value of rule 6: the map is right, only the pair differs
    monkeypatch.setattr(lock, "D_Z", 300_000)
    monkeypatch.setattr(lock, "D_P", {"200": 150_000})
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US",)
    monkeypatch.setattr(lock, "VIEW_T_HOLDS_US", (300_000, 150_000))
    assert lock.hold_problems() == ()
    # rule 10 (e) was edited alone: no problem, it is taken at the hold C10 finds for it
    monkeypatch.setattr(lock, "OTHER_CLASS_HOLD_US", 250_000)
    assert lock.hold_problems() == ()
    # a pair written in the other order is a disagreement too
    monkeypatch.setattr(lock, "OTHER_CLASS_HOLD_US", 300_000)
    monkeypatch.setattr(lock, "VIEW_T_HOLDS_US", (150_000, 300_000))
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US",)


def test_the_view_pair_takes_the_shortest_hold_of_the_map(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "D_Z", 300_000)
    monkeypatch.setattr(lock, "D_P", dict(RULE6_HOLDS))
    assert lock.hold_problems() == ()  # VIEW_T_HOLDS_US is (300_000, 140_000), the minimum over the nine values
    monkeypatch.setattr(lock, "D_P", {"280": 200_000, "200": 150_000})
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US",)
    monkeypatch.setattr(lock, "VIEW_T_HOLDS_US", (300_000, 150_000))
    assert lock.hold_problems() == ()


@pytest.mark.parametrize(
    "value",
    [
        {},  # empty
        {"200": 140_000},  # a value that differs from rule 6
        {"200": 150_001},  # off by one
        {"200": True},  # a bool is not a hold
        {"200": 150_000.0},  # not an int
        {"200": "150000"},
        {"999": 150_000},  # a key that rule 6 does not name
        {200: 150_000},  # a key that is not a string
        [("200", 150_000)],  # not a dict
        150_000,
    ],
)
def test_a_hold_map_that_disagrees_with_rule_6_is_the_problem_d_p(value: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "D_P", value)
    assert lock.hold_problems() == ("D_P",)
    # a map with the problem D_P is not used for the view or the plant
    monkeypatch.setattr(lock, "D_Z", 300_000)
    assert lock.hold_problems() == ("D_P",)


def test_the_keys_of_the_hold_map_are_the_taker_p_keys_of_the_fee_sets(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "D_P", {"200": 150_000})
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": {"P": ["20"]}, "taker": {"P": ["200"]}})
    assert lock.hold_problems() == ()
    # a taker P key with no hold, and a hold with no taker P key, are both a disagreement
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": {"P": ["20"]}, "taker": {"P": ["200", "196"]}})
    assert lock.hold_problems() == ("D_P",)
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": {"P": ["20"]}, "taker": {"P": ["196"]}})
    assert lock.hold_problems() == ("D_P",)
    # no taker P class at all counts as no keys
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": {"P": ["20"]}, "taker": {"PLUS": ["50"]}})
    assert lock.hold_problems() == ("D_P",)
    # a FEE_SETS with no taker mapping is not compared here: `fields.parse_sets` refuses it at its own stage (refusal 9)
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": {"P": ["20"]}})
    assert lock.hold_problems() == ()
    # a taker P value that is not a list of strings is not compared either (a list of lists would make `set()` raise a
    # TypeError): `fields.parse_sets` refuses it at its own stage (refusal 9)
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": {"P": ["20"]}, "taker": {"P": [["200"]]}})
    assert lock.hold_problems() == ()
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": {"P": ["20"]}, "taker": {"P": "200"}})
    assert lock.hold_problems() == ()


def test_the_hold_of_rule_10_e_differing_from_the_standard_hold_is_no_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "D_Z", 260_000)
    monkeypatch.setattr(lock, "D_P", {"196": 140_000})
    monkeypatch.setattr(lock, "VIEW_T_HOLDS_US", (260_000, 140_000))
    assert lock.OTHER_CLASS_HOLD_US == 300_000 != lock.D_Z
    assert lock.hold_problems() == ()


def test_the_taker_plant_must_lie_strictly_between_the_longest_premium_hold_and_the_zero_fee_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # rule 11 item 5: the plant starts 250 ms before the event, so a D_Z of 250 ms or less puts it inside the reference
    clear_brackets(monkeypatch)
    assert lock.PLANT_T_LEAD_US == 250_000
    monkeypatch.setattr(lock, "D_Z", 250_000)
    assert lock.hold_problems() == ("PLANT_T_LEAD_US",)  # D_P is None and the plant is still flagged
    monkeypatch.setattr(lock, "D_Z", 250_001)
    assert lock.hold_problems() == ()
    # with both holds filled the problems come in the order VIEW_T_HOLDS_US, then PLANT_T_LEAD_US
    monkeypatch.setattr(lock, "D_Z", 250_000)
    monkeypatch.setattr(lock, "D_P", {"196": 140_000})
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US", "PLANT_T_LEAD_US")
    monkeypatch.setattr(lock, "VIEW_T_HOLDS_US", (250_000, 140_000))
    assert lock.hold_problems() == ("PLANT_T_LEAD_US",)
    # the plant must also be after the longest hold of the map: 200 ms for "280", so 200_000 is flagged and 200_001 not
    monkeypatch.setattr(lock, "D_Z", 300_000)
    monkeypatch.setattr(lock, "VIEW_T_HOLDS_US", (300_000, 200_000))
    monkeypatch.setattr(lock, "D_P", {"280": 200_000})
    monkeypatch.setattr(lock, "PLANT_T_LEAD_US", 200_000)
    assert lock.hold_problems() == ("PLANT_T_LEAD_US",)
    monkeypatch.setattr(lock, "PLANT_T_LEAD_US", 200_001)
    assert lock.hold_problems() == ()
    # the two bounds from the lock's own values: 250 ms is after 200 ms and before 300 ms
    monkeypatch.setattr(lock, "PLANT_T_LEAD_US", 250_000)
    assert lock.hold_problems() == ()
    monkeypatch.setattr(lock, "PLANT_T_LEAD_US", 300_000)
    assert lock.hold_problems() == ("PLANT_T_LEAD_US",)


def test_the_long_hold_of_rule_10_c_names_no_hold_and_is_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_brackets(monkeypatch)
    monkeypatch.setattr(lock, "D_Z", 300_000)
    monkeypatch.setattr(lock, "D_P", {"196": 140_000})
    monkeypatch.setattr(lock, "Z_LONG_HOLD_US", 1)
    assert lock.hold_problems() == ()


def test_the_fee_sets_bracket_is_accepted_by_parse_sets_once_it_is_filled() -> None:
    # a runtime condition, not a skip mark: the committed module has FEE_SETS filled since S14, and a filled one must
    # parse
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
