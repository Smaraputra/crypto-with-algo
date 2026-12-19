"""No stale reference in the docstrings of `horizon/zf1/` (audit rule B, Part D1b item 4).

After Part D1 was split into D1a and D1b and the lock text reached draft 16, a docstring that says "lock draft 12" or
"Part D1's" is stale. `checks.py` and `data.py` are the two exceptions: they say what stage A and Part A0 were built on
(history, not changed). Every docstring (module, class and function) of every other file is read from the source with
`ast` (no module is imported) and flattened before the search, so a phrase that wraps over two lines is found too.
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "horizon" / "zf1"
STALE_PHRASES = ("lock draft 12", "Part D1's")
HISTORY_MODULES = frozenset({"checks", "data"})


def stale_docstrings(source: str) -> list[tuple[int, str]]:
    """(line of the documented node, phrase) for every stale phrase in a module, class or function docstring."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        doc = ast.get_docstring(node)
        if doc is None:
            continue
        flat = " ".join(doc.split())
        found.extend((getattr(node, "lineno", 1), phrase) for phrase in STALE_PHRASES if phrase in flat)
    return found


def test_the_walk_sees_the_modules_it_must() -> None:
    stems = {path.stem for path in PACKAGE_DIR.glob("*.py")}
    assert {"accumulate", "fields", "skeleton", "density", "dryrun", "estimate", "spread", "prices", "f1facts"} <= stems
    assert HISTORY_MODULES <= stems


def test_no_docstring_outside_the_history_modules_names_lock_draft_12_or_part_d1() -> None:
    problems: list[str] = []
    for path in sorted(PACKAGE_DIR.glob("*.py")):
        if path.stem in HISTORY_MODULES:
            continue
        problems += [f"{path.name} line {line}: {phrase}" for line, phrase in stale_docstrings(path.read_text("utf-8"))]
    assert problems == []


def test_the_check_finds_the_phrases_in_module_class_and_function_docstrings() -> None:
    source = '''"""A module written on lock draft 12."""


class Holder:
    """Written for lock draft
    12, rule 3."""


def build():
    """Part D1's source returns rows."""


def async_build():
    pass


async def later():
    """Part
    D1's reader."""
'''
    found = stale_docstrings(source)
    assert sorted(found) == [
        (1, "lock draft 12"),
        (4, "lock draft 12"),
        (9, "Part D1's"),
        (17, "Part D1's"),
    ]


def test_the_check_is_quiet_on_a_comment_a_string_and_the_new_wording() -> None:
    source = '''"""Written on lock draft 16, with Part D1b's source."""

# a comment about lock draft 12 and Part D1's source is history, not a docstring
NOTE = "lock draft 12"


def build():
    """Part D1b's `prices.py` reads the prices."""
    return "Part D1's"
'''
    assert stale_docstrings(source) == []
