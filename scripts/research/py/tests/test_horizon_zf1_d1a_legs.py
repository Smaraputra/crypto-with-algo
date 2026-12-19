"""Tests of `lock.STRUCK_LEGS` and `lock.leg_problems` (Part D1a, rule 8 item 6): the registered legs and the struck
legs must agree, each problem a fixed text that names legs and checks only."""

from __future__ import annotations

from typing import Any

import pytest

from horizon.zf1 import lock


def legs(monkeypatch: pytest.MonkeyPatch, registered: Any, struck: Any) -> tuple[str, ...]:
    monkeypatch.setattr(lock, "REGISTERED_LEGS", registered)
    monkeypatch.setattr(lock, "STRUCK_LEGS", struck)
    return lock.leg_problems()


def test_struck_legs_is_a_bracket_after_registered_legs_and_unfilled_in_the_committed_module() -> None:
    assert lock.STRUCK_LEGS is None
    assert lock.BRACKETS.index("STRUCK_LEGS") == lock.BRACKETS.index("REGISTERED_LEGS") + 1
    assert len(lock.BRACKETS) == 24
    assert lock.STRUCK_BY_CHECKS == ("C4", "C8")
    assert "STRUCK_LEGS" in lock.bracket_problems()


def test_an_empty_mapping_is_a_filled_struck_legs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lock, "STRUCK_LEGS", {})
    assert "STRUCK_LEGS" not in lock.bracket_problems()


def test_nothing_filled_is_no_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, None, None) == ()


@pytest.mark.parametrize(
    ("registered", "struck"),
    [
        (("M", "T"), {}),
        (("T", "M"), {}),
        (("M",), {"T": "C8"}),
        (("M",), {"T": "C4"}),
        (("T",), {"M": "C4"}),
        (("T",), {"M": "C8"}),
    ],
)
def test_legs_that_agree_have_no_problem(
    registered: tuple[str, ...], struck: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert legs(monkeypatch, registered, struck) == ()


def test_one_bracket_filled_alone_is_judged_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # "a leg of LEGS in neither" and "a leg in both" need both brackets filled
    assert legs(monkeypatch, ("M",), None) == ()
    assert legs(monkeypatch, None, {"M": "C4"}) == ()
    assert legs(monkeypatch, None, {}) == ()
    assert legs(monkeypatch, (), None) == ("REGISTERED_LEGS is empty",)


def test_an_empty_registration_is_a_problem_with_or_without_struck_legs(monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, (), {"M": "C4", "T": "C8"}) == ("REGISTERED_LEGS is empty",)
    assert legs(monkeypatch, (), {"M": "C4"}) == ("REGISTERED_LEGS is empty", "leg T is neither registered nor struck")


def test_a_leg_that_is_not_a_leg_is_a_problem_without_its_name(monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, ("M", "secret"), {"T": "C8"}) == ("REGISTERED_LEGS holds a leg that is not in LEGS",)
    assert legs(monkeypatch, ("M",), {"secret": "C4"}) == (
        "STRUCK_LEGS holds a leg that is not in LEGS",
        "leg T is neither registered nor struck",
    )
    for problem in (*legs(monkeypatch, ("secret",), {"other": "C4"}),):
        assert "secret" not in problem and "other" not in problem


def test_a_leg_in_both_is_a_problem_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, ("M", "T"), {"T": "C8"}) == ("leg T is both registered and struck",)
    assert legs(monkeypatch, ("M",), {"M": "C4"}) == (
        "leg M is both registered and struck",
        "leg T is neither registered nor struck",
    )


def test_a_leg_in_neither_is_a_problem_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, ("M",), {}) == ("leg T is neither registered nor struck",)
    assert legs(monkeypatch, ("T",), {}) == ("leg M is neither registered nor struck",)


def test_a_repeated_leg_is_a_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, ("M", "M"), {"T": "C8"}) == ("REGISTERED_LEGS repeats a leg",)
    assert legs(monkeypatch, ("M", "T", "M"), {}) == ("REGISTERED_LEGS repeats a leg",)


@pytest.mark.parametrize("check", ["C5", "c4", "", "C4 ", "C84"])
def test_a_check_other_than_c4_or_c8_is_a_problem(check: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, ("M",), {"T": check}) == ("STRUCK_LEGS names a check other than C4 or C8",)


@pytest.mark.parametrize("registered", ["MT", ["M", "T"], ("M", 1), (None,), 5, {"M": "T"}])
def test_registered_legs_that_is_not_a_tuple_of_strings_is_a_problem(
    registered: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert legs(monkeypatch, registered, {}) == ("REGISTERED_LEGS is not a tuple of strings",)


@pytest.mark.parametrize("struck", [[("T", "C8")], {"T": 8}, {1: "C8"}, {"T": None}, "T", 5, ("T",)])
def test_struck_legs_that_is_not_a_dict_of_strings_is_a_problem(struck: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, ("M",), struck) == ("STRUCK_LEGS is not a dict of strings to strings",)


def test_a_badly_formed_bracket_stops_the_judgement_across_the_two(monkeypatch: pytest.MonkeyPatch) -> None:
    # no leg is judged "in both" or "in neither" while one of the two has the wrong form
    assert legs(monkeypatch, "MT", {"T": "C8"}) == ("REGISTERED_LEGS is not a tuple of strings",)
    assert legs(monkeypatch, ("M",), ["T"]) == ("STRUCK_LEGS is not a dict of strings to strings",)


def test_the_problems_come_in_the_order_registered_then_struck_then_across(monkeypatch: pytest.MonkeyPatch) -> None:
    assert legs(monkeypatch, (), {"X": "C9"}) == (
        "REGISTERED_LEGS is empty",
        "STRUCK_LEGS holds a leg that is not in LEGS",
        "STRUCK_LEGS names a check other than C4 or C8",
        "leg M is neither registered nor struck",
        "leg T is neither registered nor struck",
    )


def test_every_problem_is_a_fixed_text_of_legs_and_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = {
        *legs(monkeypatch, (), {"X": "C9"}),
        *legs(monkeypatch, ("M", "M", "Q"), {"M": "C4", "Z": "C1"}),
        *legs(monkeypatch, "MT", {}),
        *legs(monkeypatch, ("M",), 5),
    }
    assert texts
    for text in texts:
        assert not any(character.isdigit() for character in text.replace("C4", "").replace("C8", "").replace("C9", ""))
