"""Tests of `lock.placeholder_problems` (Part D1a): the square brackets of the text to sign that are placeholders still
to fill, against the text as it stands (draft 29, no placeholder left)."""

from __future__ import annotations

import re

import pytest

from horizon.zf1 import lock

PLAIN_WORDS = "plain words"

# Lock draft 29 holds no placeholder: the dry run S15 and the registration S16 filled the last nine. Its 8 brackets are
# all exceptions.
FLAGGED: tuple[str, ...] = ()
# A sample with every flagged form of lock draft 27 (the nine that S15 and S16 filled), for the replacement test.
DRAFT_27_FORMS = (
    "[from the dry run]",
    "[tag and image id]",
    "[cap]",
    "[from their logs]",
    "[path]",
    "[output path]",
)
EXCEPTIONS = ("[-CLIP, CLIP]", "[x_e - 2D, x_e - D]", "[seed, market_id]", "[U_v]", "[-0.02, 0.08]")


def text() -> str:
    assert lock.__doc__ is not None
    return lock.__doc__


def filled(doc: str) -> str:
    """The text with every flagged placeholder replaced by plain words, the exceptions kept."""
    for form in dict.fromkeys(lock.placeholder_problems(doc)):
        doc = doc.replace(form, PLAIN_WORDS)
    return doc


def test_the_text_as_it_stands_holds_no_placeholder() -> None:
    assert lock.placeholder_problems() == FLAGGED == ()
    assert lock.placeholder_problems(text()) == ()
    for form in DRAFT_27_FORMS:
        assert form not in text(), form


def test_the_text_holds_8_brackets_and_all_of_them_are_the_exceptions() -> None:
    every = re.findall(r"\[[^\[\]]*\]", text())
    assert len(every) == 8
    assert every == [
        "[-CLIP, CLIP]",
        "[-CLIP, CLIP]",
        "[U_v]",
        "[-0.02, 0.08]",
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
    # the committed text has nothing to replace, so it stays as it is and keeps the exceptions
    assert filled(text()) == text()
    for form in EXCEPTIONS:
        assert form in text(), form
    # a sample with the forms of lock draft 27 and the exceptions: only the forms are replaced
    sample = " and ".join(DRAFT_27_FORMS + EXCEPTIONS).replace("[U_v]", "E[U_v]")
    assert lock.placeholder_problems(sample) == DRAFT_27_FORMS
    replaced = filled(sample)
    assert replaced != sample
    assert lock.placeholder_problems(replaced) == ()
    for form in EXCEPTIONS:
        assert form in replaced, form


def test_the_five_forms_of_the_text_that_are_not_placeholders_are_kept() -> None:
    sample = "`[-CLIP, CLIP]` and [x_e - 2D, x_e - D] and ([seed, market_id]) and E[U_v] = 0 and `[-0.02, 0.08]`"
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
