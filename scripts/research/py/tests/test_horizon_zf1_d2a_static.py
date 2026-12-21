"""Static tests of `report.py` (Part D2a, brief "Hard limits"): its imports, its numeric literals, its purity and its
caveat sentences. Every rule reads the syntax tree of the file or the text of the lock and has a self-test on a small
text. The price-separation rules of `test_horizon_zf1_a1_static.py` already walk `report.py`.

RULES
- `report` imports, of `horizon.zf1`, only `estimate`, `accumulate`, `fields` and `lock`, and from outside only the
  standard library and numpy (so none of `prices`, `f1facts`, `skeleton`, `data`, `spread`, `density`, `dryrun`, `run`
  and `run_study`).
- Only 0, 1, 2 and 12 appear as numeric literals.
- It names no function that reads a file, a clock or the environment, and it prints nothing.
- `CAVEATS` are sentences of the text of `lock.py`, word for word.
"""

from __future__ import annotations

import ast
from pathlib import Path

from horizon.zf1 import lock, report
from tests.test_horizon_zf1_a0_imports import INIT, STDLIB, imported, outside_names, zf1_edges

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "horizon" / "zf1"
REPORT_PATH = PACKAGE_DIR / "report.py"
REPORT_EDGES = {"estimate", "accumulate", "fields", "lock"}
REPORT_OUTSIDE = {"numpy"}
PERMITTED_NUMBERS = {0, 1, 2, 12}
# the names of an I/O, clock, environment or printing function or class
IMPURE_NAMES = frozenset(
    {
        "open",
        "print",
        "input",
        "exec",
        "eval",
        "environ",
        "getenv",
        "now",
        "today",
        "utcnow",
        "monotonic",
        "perf_counter",
        "time",
        "Path",
        "read_text",
        "read_bytes",
        "write_text",
        "write_bytes",
        "stdout",
        "stderr",
        "__import__",
        "breakpoint",
    }
)
IMPURE_MODULES = {
    "os",
    "sys",
    "time",
    "pathlib",
    "io",
    "json",
    "subprocess",
    "socket",
    "random",
    "logging",
    "shutil",
    "warnings",
}


def package_modules() -> set[str]:
    return {path.stem for path in PACKAGE_DIR.glob("*.py")} | {INIT}


def report_problems(source: str, modules: set[str]) -> list[str]:
    """What a source text imports that `report.py` may not."""
    found = imported(source)
    edges = zf1_edges(found, modules)
    outside = outside_names(found)
    problems: list[str] = []
    if edges - REPORT_EDGES:
        problems.append(f"imports {sorted(edges - REPORT_EDGES)} of horizon.zf1")
    if outside - STDLIB - REPORT_OUTSIDE:
        problems.append(f"imports {sorted(outside - STDLIB - REPORT_OUTSIDE)} from outside")
    if outside & IMPURE_MODULES:
        problems.append(f"imports {sorted(outside & IMPURE_MODULES)}")
    return problems


def numbers_of(source: str) -> set[int | float]:
    """The numeric literals of a source text (a `bool` is not counted)."""
    return {
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float) and not isinstance(node.value, bool)
    }


def impure_names(source: str) -> list[str]:
    """The names and attributes of a source text that read a file, a clock or the environment, or print."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name) and node.id in IMPURE_NAMES:
            found.append(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in IMPURE_NAMES:
            found.append(node.attr)
    return found


def flatten(text: str) -> str:
    return " ".join(text.split())


# ---------------------------------------------------------------- the real file


def test_report_exists_and_reaches_estimate_accumulate_fields_and_lock_of_the_package() -> None:
    source = REPORT_PATH.read_text(encoding="utf-8")
    modules = package_modules()
    assert report_problems(source, modules) == []
    found = imported(source)
    assert zf1_edges(found, modules) == REPORT_EDGES
    assert {"numpy"} <= outside_names(found) <= STDLIB | REPORT_OUTSIDE


def test_report_holds_no_number_but_0_1_2_and_12() -> None:
    numbers = numbers_of(REPORT_PATH.read_text(encoding="utf-8"))
    assert numbers == PERMITTED_NUMBERS


def test_report_reads_no_file_no_clock_no_environment_and_prints_nothing() -> None:
    assert impure_names(REPORT_PATH.read_text(encoding="utf-8")) == []


def test_the_caveats_are_the_sentences_of_the_text_word_for_word() -> None:
    text = flatten(lock.__doc__ or "")
    assert len(report.CAVEATS) == 8
    for caveat in report.CAVEATS:
        assert flatten(caveat) in text, caveat
    assert [caveat.split(" ")[0] for caveat in report.CAVEATS[:7]] == [
        "(i)",
        "(ii)",
        "(iii)",
        "(iv)",
        "(v)",
        "(vi)",
        "(vii)",
    ]
    assert report.CAVEATS[7] == "No figure here is the return of a trading rule."
    # (vii) ends where the closing sentence begins, so a caveat cut short at a sentence boundary fails (gate 287 note 3)
    assert flatten(report.CAVEATS[6] + " " + report.CAVEATS[7]) in text
    assert flatten(report.USD_NOTE) in text


# ---------------------------------------------------------------- self-tests


def test_the_import_rule_accepts_what_it_allows() -> None:
    modules = package_modules() | {"prices", "run_study", "f1facts"}
    allowed = "import datetime as dt\nimport numpy as np\nfrom horizon.zf1 import accumulate, estimate, fields, lock\n"
    assert report_problems(allowed, modules) == []
    assert report_problems("from horizon.zf1 import lock", modules) == []
    assert report_problems("from horizon.zf1.estimate import Sums", modules) == []


def test_the_import_rule_rejects_every_other_module_of_the_package() -> None:
    modules = package_modules() | {"prices", "run_study", "f1facts"}
    for refused in (
        "prices",
        "f1facts",
        "skeleton",
        "data",
        "spread",
        "density",
        "dryrun",
        "run",
        "run_study",
        "checks",
        "run_pattern",
    ):
        assert report_problems(f"from horizon.zf1 import {refused}", modules), refused
        assert report_problems(f"import horizon.zf1.{refused}", modules), refused
    assert report_problems("import horizon.zf1", modules)
    assert report_problems("from horizon.zf1.sub.deep import x", modules)


def test_the_import_rule_rejects_what_it_names_from_outside() -> None:
    modules = package_modules()
    for refused in ("pandas", "scipy.stats", "pyarrow", "requests", "os", "json", "pathlib", "time", "random"):
        assert report_problems(f"import {refused}", modules), refused
    assert report_problems("def late():\n    import pandas\n", modules)
    assert report_problems("from pathlib import Path", modules)
    assert report_problems("from numpy import asarray", modules) == []


def test_the_literal_rule_accepts_the_four_numbers_and_sees_every_other() -> None:
    assert numbers_of("x = (0, 1, 2, 12, True, False, 'ten')") == {0, 1, 2, 12}
    assert numbers_of("x = 2 * y\nz = -1\n") == {1, 2}
    for source, found in (
        ("x = 10", {10}),
        ("x = 0.05", {0.05}),
        ("x = f'{y:04d}'", set()),
        ("x = [3, 4]", {3, 4}),
        ("def f(a=5):\n    return a[7:]\n", {5, 7}),
    ):
        assert numbers_of(source) == found, source
    assert numbers_of("x = 10") != PERMITTED_NUMBERS


def test_the_purity_rule_sees_a_function_a_method_and_an_attribute_of_each_kind() -> None:
    for source in (
        "open('f')",
        "print(1)",
        "input()",
        "import os\nx = os.environ",
        "import os\nx = os.getenv('A')",
        "import datetime\nx = datetime.datetime.now()",
        "import datetime\nx = datetime.date.today()",
        "import time\nx = time.monotonic()",
        "x = Path('a').read_text()",
        "import sys\nsys.stdout.write('a')",
    ):
        assert impure_names(source), source
    assert impure_names("import datetime as dt\nx = dt.date(2025, 1, 1) + dt.timedelta(days=1)") == []
    assert impure_names("x = estimate.view(sums, s_ref, kept, leg, kind)") == []


def test_a_caveat_that_is_not_in_the_text_is_not_found_in_it() -> None:
    text = flatten(lock.__doc__ or "")
    assert flatten("(i) the reference is a perfect copy of the quote") not in text
    assert flatten("No figure here is the return of a trading rule") in text
