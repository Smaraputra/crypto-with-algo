"""Tests of `lock.placeholder_problems` (Part D1a): the square brackets of the text to sign that are placeholders still
to fill, against the text as it stands (draft 16)."""

from __future__ import annotations

import re

import pytest

from horizon.zf1 import lock

PLAIN_WORDS = "plain words"

# The 26 placeholders of lock draft 16, in order of position (gate 222 counted 33 brackets in all and 7 exceptions).
FLAGGED = (
    "[a Monday, from C2]",
    "[months from C4 and C7, or NONE]",
    "[market ids with their symbols, from C5]",
    "[transaction_time in integer microseconds, from C4]",
    "[unit, from C4]",
    "[maker fee column name, C1]",
    "[taker fee column name, C1]",
    "[PREMIUM_MAKER set, C2]",
    "[PREMIUM_TAKER set, C2]",
    "[PLUS set, C2]",
    "[ADV set, C2]",
    "[bps, from C11]",
    "[number, from C11]",
    "[C6: kept as written, or market, taker account, side and x]",
    "[C10: kept as documented, or the dated values C10 finds]",
    "[M and T, or M alone, or T alone, from C4 and C8]",
    "[from the dry run]",
    "[from the dry run]",
    "[from the dry run]",
    "[from the dry run]",
    "[tag and image id]",
    "[cap]",
    "[path]",
    "[output path]",
    "[from C8]",
    "[the lead's own, see section 6 of the draft for a proposal]",
)
EXCEPTIONS = ("[-CLIP, CLIP]", "[x_e - 2D, x_e - D]", "[seed, market_id]", "[U_v]")


def text() -> str:
    assert lock.__doc__ is not None
    return lock.__doc__


def filled(doc: str) -> str:
    """The text with every flagged placeholder replaced by plain words, the exceptions kept."""
    for form in dict.fromkeys(lock.placeholder_problems(doc)):
        doc = doc.replace(form, PLAIN_WORDS)
    return doc


def test_the_text_as_it_stands_holds_exactly_the_26_placeholders_in_order() -> None:
    assert lock.placeholder_problems() == FLAGGED
    assert lock.placeholder_problems(text()) == FLAGGED
    assert len(FLAGGED) == 26


def test_the_text_holds_33_brackets_and_seven_of_them_are_the_exceptions() -> None:
    every = re.findall(r"\[[^\[\]]*\]", text())
    assert len(every) == 33
    assert [form for form in every if form not in FLAGGED] == [
        "[-CLIP, CLIP]",
        "[-CLIP, CLIP]",
        "[U_v]",
        "[x_e - 2D, x_e - D]",
        "[-CLIP, CLIP]",
        "[-CLIP, CLIP]",
        "[seed, market_id]",
    ]


def test_the_default_reads_the_docstring_of_the_module_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lock, "__doc__", "a [first] and a [second] one")
    assert lock.placeholder_problems() == ("[first]", "[second]")
    monkeypatch.setattr(lock, "__doc__", None)
    assert lock.placeholder_problems() == ()


def test_a_text_with_every_flagged_placeholder_replaced_by_plain_words_has_no_problem() -> None:
    replaced = filled(text())
    assert replaced != text()
    assert lock.placeholder_problems(replaced) == ()
    # the exceptions are still in it
    for form in EXCEPTIONS:
        assert form in replaced, form


def test_the_four_forms_of_the_text_that_are_not_placeholders_are_kept() -> None:
    sample = "`[-CLIP, CLIP]` and [x_e - 2D, x_e - D] and ([seed, market_id]) and E[U_v] = 0"
    assert lock.placeholder_problems(sample) == ()


def test_u_v_not_preceded_by_e_is_a_placeholder() -> None:
    assert lock.placeholder_problems("the value [U_v] here") == ("[U_v]",)
    assert lock.placeholder_problems("[U_v] at the very start") == ("[U_v]",)
    assert lock.placeholder_problems("e[U_v] with a small e") == ("[U_v]",)
    assert lock.placeholder_problems("E [U_v] with a space") == ("[U_v]",)
    assert lock.placeholder_problems("E[U_v] and [U_v]") == ("[U_v]",)
    assert lock.placeholder_problems("E[U_v]") == ()


def test_a_form_that_only_looks_like_an_exception_is_a_placeholder() -> None:
    assert lock.placeholder_problems("[-CLIP, CLIP ]") == ("[-CLIP, CLIP ]",)
    assert lock.placeholder_problems("[seed, market_id, day]") == ("[seed, market_id, day]",)
    assert lock.placeholder_problems("[clip, CLIP]") == ("[clip, CLIP]",)


def test_the_problems_are_in_order_of_position_with_repeats_kept() -> None:
    assert lock.placeholder_problems("[b] then [a] then [b]") == ("[b]", "[a]", "[b]")


def test_a_bracket_may_span_lines_and_an_inner_bracket_pair_is_the_match() -> None:
    assert lock.placeholder_problems("[one\ntwo]") == ("[one\ntwo]",)
    assert lock.placeholder_problems("[[inner]]") == ("[inner]",)
    assert lock.placeholder_problems("") == ()
    assert lock.placeholder_problems("no brackets here") == ()
    assert lock.placeholder_problems("an open [ bracket only") == ()
    assert lock.placeholder_problems("a close ] bracket only") == ()
    assert lock.placeholder_problems("a close ] before an open [ one") == ()


def test_filling_a_placeholder_with_a_list_in_square_brackets_does_not_count_as_filled() -> None:
    # Filled values are written with no square brackets, lists as plain comma lists
    assert lock.placeholder_problems("EXCLUDED_MONTHS = [2025-02, 2025-03]") == ("[2025-02, 2025-03]",)
    assert lock.placeholder_problems("EXCLUDED_MONTHS = 2025-02, 2025-03") == ()
