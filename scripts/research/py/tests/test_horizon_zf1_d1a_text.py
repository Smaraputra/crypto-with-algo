"""Tests of the text to sign that `horizon/zf1/lock.py` holds as its docstring (Part D1a), and of the small constants
and sentences that part added. Nothing here reads data. The comparison with the lock draft file runs only where that
file can be found (it lives outside the repository), unless `HORIZON_ZF1_REQUIRE_DRAFT=1`."""

from __future__ import annotations

import ast
import hashlib
import os
from pathlib import Path

import horizon.zf1 as package
from horizon.zf1 import lock

TEXT_SHA256 = "d5ee6e13f013613a4e9ad4ed616dbd4d45dbe5845c7a23f0ec3754b93586a896"
DRAFT_RELATIVE = Path(".superpowers/research/reports/2026-12-01 E1 lock draft.md")
BEGIN_MARK = "## 1. Text to sign (begin)"
END_MARK = "## Text to sign (end)"
LOCK_SOURCE = Path(lock.__file__).resolve()
FIRST_LINE = "# ruff: noqa: E501"
OPENING = "**HORIZON ZF1 LOCK (study id `horizon-zf1`, 0 trials, a measurement).**"


def find_draft() -> Path | None:
    """The lock draft file, from `HORIZON_ZF1_LOCK_DRAFT`, else from each ancestor folder of this file and from a
    sibling `cryptowithalgo` folder of each ancestor."""
    given = os.environ.get("HORIZON_ZF1_LOCK_DRAFT")
    if given:
        if not Path(given).is_file():
            raise FileNotFoundError("HORIZON_ZF1_LOCK_DRAFT names no file")
        return Path(given)
    here = Path(__file__).resolve()
    for ancestor in here.parents:
        for base in (ancestor, ancestor.parent / "cryptowithalgo"):
            candidate = base / DRAFT_RELATIVE
            if candidate.is_file():
                return candidate
    return None


def cut_text(draft: str) -> str:
    """The text to sign: the lines strictly between the begin line and the end line of the draft file, with the empty
    lines at the start and at the end removed, joined by a newline, with no final newline."""
    lines = draft.split("\n")
    begin = lines.index(BEGIN_MARK)
    end = lines.index(END_MARK, begin + 1)
    body = lines[begin + 1 : end]
    while body and body[0] == "":
        body.pop(0)
    while body and body[-1] == "":
        body.pop()
    return "\n".join(body)


def docstring_range() -> tuple[int, int]:
    """The first and the last line of the module docstring of `lock.py`, from the syntax tree (never fixed numbers)."""
    tree = ast.parse(LOCK_SOURCE.read_text(encoding="utf-8"))
    first = tree.body[0]
    assert isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str)
    assert first.end_lineno is not None
    return first.lineno, first.end_lineno


def test_the_docstring_has_the_sha256_of_the_text_to_sign() -> None:
    assert lock.__doc__ is not None
    assert hashlib.sha256(lock.__doc__.encode("utf-8")).hexdigest() == TEXT_SHA256


def test_the_docstring_is_the_text_cut_from_the_lock_draft_file() -> None:
    draft = find_draft()
    if os.environ.get("HORIZON_ZF1_REQUIRE_DRAFT") == "1":
        assert draft is not None, "HORIZON_ZF1_REQUIRE_DRAFT=1 but the lock draft file was not found"
    if draft is None:
        # A runtime condition, not a skip mark: the draft lives outside the repository and is absent in CI.
        return
    assert lock.__doc__ == cut_text(draft.read_text(encoding="utf-8"))


def test_cut_text_takes_the_lines_between_the_marks_without_the_empty_lines_at_both_ends() -> None:
    sample = f"intro\n{BEGIN_MARK}\n\n\nline one\n\n  line two\n\n\n{END_MARK}\ntail\n{END_MARK}"
    assert cut_text(sample) == "line one\n\n  line two"
    assert cut_text(f"{BEGIN_MARK}\nonly\n{END_MARK}") == "only"
    assert cut_text(f"{BEGIN_MARK}\n{END_MARK}") == ""


def test_the_docstring_is_plain_ascii_with_no_quote_run_backslash_tab_or_carriage_return() -> None:
    doc = lock.__doc__
    assert doc is not None
    assert doc.isascii()
    for banned in ('"""', "\\", "\t", "\r"):
        assert banned not in doc, repr(banned)
    assert doc.startswith(OPENING)
    assert not doc.endswith("\n")


def test_every_line_outside_the_docstring_is_at_most_120_characters_and_the_first_line_is_the_waiver() -> None:
    lines = LOCK_SOURCE.read_text(encoding="utf-8").split("\n")
    assert lines[0] == FIRST_LINE
    first, last = docstring_range()
    assert first == 2
    too_long = [number for number, line in enumerate(lines, start=1) if not first <= number <= last and len(line) > 120]
    assert too_long == []


def test_the_waiver_serves_the_docstring_alone_and_the_docstring_is_the_only_long_part() -> None:
    lines = LOCK_SOURCE.read_text(encoding="utf-8").split("\n")
    first, last = docstring_range()
    assert max(len(line) for line in lines[first - 1 : last]) > 120
    assert sum(1 for line in lines if FIRST_LINE in line) == 1


def test_the_usd_amount_scale_is_one_million() -> None:
    assert lock.USD_AMOUNT_SCALE == 10**6 == 1_000_000
    assert type(lock.USD_AMOUNT_SCALE) is int


def test_the_package_docstring_names_lock_draft_30_and_the_part_that_reads_prices() -> None:
    doc = package.__doc__
    assert doc is not None
    flat = " ".join(doc.split())
    assert (
        "lock draft 30" in flat
        and "lock draft 29" not in flat
        and "lock draft 25" not in flat
        and "lock draft 21" not in flat
        and "lock draft 12" not in flat
    )
    assert "joins a fee class to a price through a price source" in flat
    assert "holds the text to sign as its docstring and checks the registration anchor" in flat
    assert "Part D1b's `prices.py`" in flat
    assert max(len(line) for line in doc.split("\n")) <= 120
