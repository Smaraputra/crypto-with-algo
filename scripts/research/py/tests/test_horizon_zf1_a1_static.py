"""Static tests of the price separation of horizon.zf1 (rule 11 item 7, and section 3's last paragraph: "No step before
the run holds both").

Every test reads the source files of `horizon/zf1/*.py` with `ast` and imports none of them. The walk takes every `.py`
file of the folder that exists, so a file added later is covered with no edit here. Each banned form has a self-test on
a small source text, so a rule that stopped seeing its form would fail here before it let a real file through.

WHAT IS BANNED
- Outside `data.py` and `prices.py`: every import of `pyarrow.parquet`, `pyarrow.dataset` or `pandas.io.parquet` in any
  form (`import pyarrow.parquet`, `from pyarrow import parquet`, `from pyarrow.parquet import X`, the same for the other
  two), every name or attribute `ParquetFile`, `ParquetDataset`, `ParquetReader`, `read_table`, `read_row_group`,
  `read_row_groups`, `iter_batches`, `read_parquet`, `read_pandas` or `PRICE_COLUMNS`, and every attribute `pq`,
  `parquet` or `dataset` (so `data.pq.X`, `pa.parquet.X` and `pa.dataset.X` are caught).
- Outside `data.py`, `checks.py` and `prices.py`: every name or attribute `open_day_file`.
- The string literals `"price"`, `"size"` and `"usdc_amount"` appear only in `prices.py`, in `data.py` inside the tuple
  `PRICE_COLUMNS`, and (`"size"` only) in `checks.py` inside the tuple `_BYTES_HEADERS`, the header names of check C9's
  listing file, which are not a column of the archive.
- Only `run_study.py` imports `prices`, directly or through another module of the package (a walk of the import graph).
- `dryrun.py` and `run_pattern.py`, when present, name none of `read_fold_day`, `read_fold_manifest`,
  `build_spread_record` and `run_spread`. The test is direct only: `spread.py` itself defines `build_spread_record`, so
  a module that reaches the spread record through another module is not seen.
- `data.read_day` takes exactly the positional-or-keyword parameters `archive_root`, `day` and `columns`, with no
  positional-only or keyword-only parameter, no `*args` and no `**kwargs`, so it has no option that admits a price
  column.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from pathlib import Path

from tests.test_horizon_zf1_a0_imports import imported, zf1_edges

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "horizon" / "zf1"

READER_MODULES = ("pyarrow.parquet", "pyarrow.dataset", "pandas.io.parquet")
READER_NAMES = frozenset(
    {
        "ParquetFile",
        "ParquetDataset",
        "ParquetReader",
        "read_table",
        "read_row_group",
        "read_row_groups",
        "iter_batches",
        "read_parquet",
        "read_pandas",
        "PRICE_COLUMNS",
    }
)
READER_ATTRIBUTES = frozenset({"pq", "parquet", "dataset"})
READER_FREE_MODULES = frozenset({"data", "prices"})
OPEN_DAY_FILE = "open_day_file"
OPEN_DAY_FILE_MODULES = frozenset({"data", "checks", "prices"})
FORBIDDEN_LITERALS = frozenset({"price", "size", "usdc_amount"})
# module -> (the tuple that may hold literals, the literals it may hold)
LITERAL_HOMES = {
    "data": ("PRICE_COLUMNS", frozenset({"price", "size", "usdc_amount"})),
    "checks": ("_BYTES_HEADERS", frozenset({"size"})),
}
PRICES = "prices"
PRICES_IMPORTER = "run_study"
# Part A2 adds `read_spread_minutes`, the one reader of the spread record that `density` uses (in `run.py` alone).
SPREAD_RECORD_NAMES = frozenset(
    {"read_fold_day", "read_fold_manifest", "build_spread_record", "run_spread", "read_spread_minutes"}
)
SPREAD_RECORD_FREE_MODULES = ("dryrun", "run_pattern")


# ---------------------------------------------------------------- the rules, on source text


def _names_used(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """Every (line, name) of a name, an attribute, a function or class name and an imported name of the tree. For an
    imported dotted name, the last part."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node.lineno, node.id
        elif isinstance(node, ast.Attribute):
            yield node.lineno, node.attr
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield node.lineno, node.name
        elif isinstance(node, ast.alias):
            yield getattr(node, "lineno", 0), node.name.split(".")[-1]


def reader_problems(source: str) -> list[str]:
    """The Parquet and dataset readers that a source text reaches, in any form."""
    problems: list[str] = []
    for module, names in imported(source):
        full = [module, *(f"{module}.{name}" for name in names)]
        for dotted in full:
            if any(dotted == reader or dotted.startswith(f"{reader}.") for reader in READER_MODULES):
                problems.append(f"imports {dotted}")
                break
    tree = ast.parse(source)
    for line, name in _names_used(tree):
        if name in READER_NAMES:
            problems.append(f"line {line}: names {name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in READER_ATTRIBUTES:
            problems.append(f"line {node.lineno}: attribute {node.attr}")
    return problems


def open_day_file_problems(source: str) -> list[str]:
    return [
        f"line {line}: names {OPEN_DAY_FILE}" for line, name in _names_used(ast.parse(source)) if name == OPEN_DAY_FILE
    ]


def literal_problems(module: str, source: str) -> list[str]:
    """The exact string literals `"price"`, `"size"` and `"usdc_amount"` outside the places that may hold them."""
    if module == PRICES:
        return []
    tree = ast.parse(source)
    allowed: set[int] = set()
    home = LITERAL_HOMES.get(module)
    if home is not None:
        target, values = home
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
            else:
                continue
            if target in names and isinstance(node.value, ast.Tuple):
                allowed.update(
                    id(elt)
                    for elt in node.value.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and elt.value in values
                )
    return [
        f"line {node.lineno}: the literal {node.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in FORBIDDEN_LITERALS
        and id(node) not in allowed
    ]


def spread_record_problems(source: str) -> list[str]:
    return [
        f"line {line}: names {name}" for line, name in _names_used(ast.parse(source)) if name in SPREAD_RECORD_NAMES
    ]


def read_day_problems(source: str) -> list[str]:
    """What is wrong with the signature of the module-level `read_day` of a source text."""
    nodes = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "read_day"]
    if len(nodes) != 1:
        return [f"{len(nodes)} functions named read_day"]
    args = nodes[0].args
    problems: list[str] = []
    if [a.arg for a in args.args] != ["archive_root", "day", "columns"]:
        problems.append("the positional-or-keyword parameters are not archive_root, day and columns")
    if args.posonlyargs:
        problems.append("a positional-only parameter")
    if args.kwonlyargs:
        problems.append("a keyword-only parameter")
    if args.vararg is not None:
        problems.append("*args")
    if args.kwarg is not None:
        problems.append("**kwargs")
    return problems


def import_graph(sources: Mapping[str, str]) -> dict[str, set[str]]:
    """The import graph of the modules of the package, `prices` always counted as a module so that an import of it is an
    edge to it before the file exists."""
    modules = {*sources, PRICES}
    return {name: zf1_edges(imported(text), modules) for name, text in sources.items()}


def reaches(graph: Mapping[str, set[str]], start: str, target: str) -> bool:
    seen: set[str] = set()
    todo = [start]
    while todo:
        node = todo.pop()
        for nxt in graph.get(node, set()):
            if nxt == target:
                return True
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return False


def prices_problems(graph: Mapping[str, set[str]]) -> list[str]:
    """The modules other than `run_study` and `prices` that reach `prices`, directly or through another module."""
    return sorted(
        f"{name} reaches {PRICES}"
        for name in graph
        if name not in (PRICES_IMPORTER, PRICES) and reaches(graph, name, PRICES)
    )


def package_problems(folder: Path) -> list[str]:
    """Every rule over every `.py` file of a folder (so a file added later is covered with no edit)."""
    files = sorted(folder.glob("*.py"))
    sources = {path.stem: path.read_text(encoding="utf-8") for path in files}
    problems: list[str] = []
    for name, text in sources.items():
        if name not in READER_FREE_MODULES:
            problems += [f"{name}.py {p}" for p in reader_problems(text)]
        if name not in OPEN_DAY_FILE_MODULES:
            problems += [f"{name}.py {p}" for p in open_day_file_problems(text)]
        problems += [f"{name}.py {p}" for p in literal_problems(name, text)]
        if name in SPREAD_RECORD_FREE_MODULES:
            problems += [f"{name}.py {p}" for p in spread_record_problems(text)]
    problems += [f"{p}" for p in prices_problems(import_graph(sources))]
    if "data" in sources:
        problems += [f"data.py read_day: {p}" for p in read_day_problems(sources["data"])]
    return problems


# ---------------------------------------------------------------- the real package


def test_the_walk_sees_every_module_of_the_package() -> None:
    stems = {p.stem for p in PACKAGE_DIR.glob("*.py")}
    assert {
        "data",
        "checks",
        "spread",
        "fields",
        "lock",
        "estimate",
        "run",
        "skeleton",
        "accumulate",
        "dryrun",
        "run_pattern",
        "__init__",
    } <= stems


def test_the_package_keeps_every_price_out_of_the_files_that_may_not_hold_one() -> None:
    assert package_problems(PACKAGE_DIR) == []


def test_each_rule_is_quiet_on_the_real_files_it_does_not_apply_to_and_sees_the_ones_it_does() -> None:
    data_text = (PACKAGE_DIR / "data.py").read_text(encoding="utf-8")
    checks_text = (PACKAGE_DIR / "checks.py").read_text(encoding="utf-8")
    # data.py is where the readers and the price columns live: the rules see them there
    assert reader_problems(data_text)
    assert open_day_file_problems(data_text)
    assert literal_problems("data", data_text) == []
    assert literal_problems("estimate", data_text)  # the same text anywhere else would be refused
    # checks.py names open_day_file and holds "size" in its header tuple, and nothing else the rules ban
    assert open_day_file_problems(checks_text)
    assert literal_problems("checks", checks_text) == []
    assert literal_problems("lock", checks_text)
    assert read_day_problems(data_text) == []


def test_a_new_file_of_the_package_is_covered_with_no_edit(tmp_path: Path) -> None:
    reader = "import pyarrow.parquet as pq\nPRICE_COLUMNS = ('price', 'size', 'usdc_amount')\n"
    (tmp_path / "data.py").write_text(reader + "def read_day(archive_root, day, columns):\n    return pq\n")
    (tmp_path / "fine.py").write_text("import numpy as np\nX = 1\n")
    assert package_problems(tmp_path) == []
    (tmp_path / "later.py").write_text("from pyarrow import parquet\nY = 'price'\n")
    problems = package_problems(tmp_path)
    assert any(p.startswith("later.py imports pyarrow.parquet") for p in problems)
    assert any(p.startswith("later.py line 2: the literal 'price'") for p in problems)
    (tmp_path / "other.py").write_text("from horizon.zf1 import prices\n")
    assert "other reaches prices" in package_problems(tmp_path)
    (tmp_path / "run_study.py").write_text("from horizon.zf1 import prices\n")
    assert "run_study reaches prices" not in package_problems(tmp_path)
    (tmp_path / "dryrun.py").write_text("def go(spread):\n    return spread.run_spread()\n")
    assert any(p.startswith("dryrun.py line 2: names run_spread") for p in package_problems(tmp_path))


# ---------------------------------------------------------------- self-tests: the reader rule


def test_the_reader_rule_sees_every_import_form_of_the_three_readers() -> None:
    forms = [
        "import pyarrow.parquet",
        "import pyarrow.parquet as pq",
        "from pyarrow import parquet",
        "from pyarrow import parquet as pq",
        "from pyarrow.parquet import ParquetFile",
        "from pyarrow.parquet import something_else",
        "import pyarrow.dataset",
        "import pyarrow.dataset as ds",
        "from pyarrow import dataset",
        "from pyarrow.dataset import dataset",
        "import pandas.io.parquet",
        "from pandas.io import parquet",
        "from pandas.io.parquet import read_parquet",
        "def late():\n    import pyarrow.parquet as pq\n    return pq\n",
    ]
    for source in forms:
        assert any(p.startswith("imports ") for p in reader_problems(source)), source
    quiet = [
        "import pyarrow as pa",
        "import pyarrow.compute as pc",
        "from pyarrow import compute",
        "import numpy as np",
    ]
    for source in quiet:
        assert reader_problems(source) == [], source


def test_the_reader_rule_sees_every_banned_name_and_attribute() -> None:
    for name in sorted(READER_NAMES):
        assert reader_problems(f"x = {name}"), name
        assert reader_problems(f"x = holder.{name}"), name
        assert reader_problems(f"from somewhere import {name}"), name
        assert reader_problems(f"def {name}():\n    pass\n"), name
    for attribute in sorted(READER_ATTRIBUTES):
        assert reader_problems(f"x = data.{attribute}.File"), attribute
    assert reader_problems("table = pq.read_table(path)")
    assert reader_problems("handle = data.pq.ParquetFile(path)")
    assert reader_problems("x = pa.parquet.read_table(path)")
    assert reader_problems("x = pa.dataset.dataset(path)")
    assert reader_problems("for batch in handle.iter_batches():\n    pass\n")
    assert reader_problems("group = handle.read_row_group(0)")
    assert reader_problems("columns = data.PRICE_COLUMNS")
    assert reader_problems("rows = data.read_day(root, day, columns)\nn = np.sum(rows)\n") == []


# ---------------------------------------------------------------- self-tests: open_day_file


def test_the_open_day_file_rule_sees_a_name_an_attribute_and_an_import() -> None:
    for source in (
        "handle = open_day_file(root, day)",
        "handle = data.open_day_file(root, day)",
        "from horizon.zf1.data import open_day_file",
        "from horizon.zf1.data import open_day_file as opener",
        "def open_day_file(root, day):\n    pass\n",
    ):
        assert open_day_file_problems(source), source
    assert open_day_file_problems("handle = data.read_day(root, day, columns)") == []
    assert open_day_file_problems("open_day_files = 1") == []


# ---------------------------------------------------------------- self-tests: the literals


def test_the_literal_rule_sees_each_literal_outside_its_homes() -> None:
    for literal in sorted(FORBIDDEN_LITERALS):
        assert literal_problems("estimate", f"x = '{literal}'"), literal
        assert literal_problems("lock", f'x = ("a", "{literal}")'), literal
        assert literal_problems("run", f"d = {{'{literal}': 1}}"), literal
        assert literal_problems("skeleton", f"if name == '{literal}':\n    pass\n"), literal
        assert literal_problems("run", f"columns = ['id', '{literal}']"), literal
    # only the exact literal counts: a longer string and a name are not the literal
    assert literal_problems("estimate", "x = 'price index'\ny = 'sizes'\nz = size\n") == []


def test_the_literal_rule_lets_prices_py_hold_them_and_data_and_checks_hold_them_only_in_their_tuples() -> None:
    assert literal_problems("prices", "x = 'price'\ny = 'size'\nz = 'usdc_amount'\n") == []
    home_data = "PRICE_COLUMNS = ('price', 'size', 'usdc_amount')\n"
    assert literal_problems("data", home_data) == []
    assert literal_problems("data", "PRICE_COLUMNS: tuple[str, ...] = ('price', 'size', 'usdc_amount')\n") == []
    assert literal_problems("data", home_data + "other = 'price'\n") == ["line 2: the literal 'price'"]
    assert literal_problems("data", "OTHER = ('price', 'size')\n")
    assert literal_problems("data", "PRICE_COLUMNS = ['price', 'size']\n")  # a list is not the tuple
    assert literal_problems("data", "x = PRICE_COLUMNS = 'price'\n")
    home_checks = "_BYTES_HEADERS = ('bytes', 'size', 'length')\n"
    assert literal_problems("checks", home_checks) == []
    assert literal_problems("checks", "_BYTES_HEADERS = ('bytes', 'size', 'price')\n") == [
        "line 1: the literal 'price'"
    ]
    assert literal_problems("checks", "_BYTES_HEADERS = ('usdc_amount',)\n")
    assert literal_problems("checks", home_checks + "x = 'size'\n") == ["line 2: the literal 'size'"]
    # data.py may not hold the checks' tuple, nor checks.py the data's
    assert literal_problems("checks", "PRICE_COLUMNS = ('size',)\n")
    assert literal_problems("data", "_BYTES_HEADERS = ('size',)\n")


# ---------------------------------------------------------------- self-tests: prices and the spread record


def test_the_graph_rule_finds_every_module_that_reaches_prices_but_run_study() -> None:
    clean = {"run_study": {"prices", "data"}, "skeleton": {"data"}, "prices": {"data"}, "data": set()}
    assert prices_problems(clean) == []
    direct = {"run_study": {"prices"}, "fields": {"prices"}, "prices": set()}
    assert prices_problems(direct) == ["fields reaches prices"]
    through = {"run_study": {"prices"}, "dryrun": {"run_study"}, "a": {"b"}, "b": {"prices"}, "prices": set()}
    assert prices_problems(through) == ["a reaches prices", "b reaches prices", "dryrun reaches prices"]
    assert prices_problems({"a": {"b"}, "b": {"a"}}) == []  # a cycle terminates


def test_an_import_of_prices_is_an_edge_before_the_file_exists() -> None:
    forms = [
        "from horizon.zf1 import prices",
        "import horizon.zf1.prices",
        "from horizon.zf1.prices import load",
        "from . import prices",
        "from .prices import load",
        "def late():\n    from horizon.zf1 import prices\n",
    ]
    for source in forms:
        graph = import_graph({"skeleton": source, "data": ""})
        assert graph["skeleton"] == {"prices"}, source
        assert prices_problems(graph) == ["skeleton reaches prices"], source
    assert import_graph({"skeleton": "from horizon.zf1 import data", "data": ""})["skeleton"] == {"data"}


def test_the_spread_record_rule_sees_the_four_names_in_every_form() -> None:
    for name in sorted(SPREAD_RECORD_NAMES):
        assert spread_record_problems(f"x = {name}(a)"), name
        assert spread_record_problems(f"x = spread.{name}(a)"), name
        assert spread_record_problems(f"from horizon.zf1.spread import {name}"), name
        assert spread_record_problems(f"from horizon.zf1.data import {name} as other"), name
    assert spread_record_problems("from horizon.zf1 import spread\nweek = spread.week_start(day)\n") == []
    # the test is direct only: a name reached through another module is not seen
    assert spread_record_problems("import horizon.zf1.run_study as study\nstudy.go()\n") == []


# ---------------------------------------------------------------- self-tests and the real signature of read_day


def test_read_day_of_the_real_data_module_takes_exactly_archive_root_day_and_columns() -> None:
    source = (PACKAGE_DIR / "data.py").read_text(encoding="utf-8")
    assert read_day_problems(source) == []
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "read_day")
    assert [a.arg for a in node.args.args] == ["archive_root", "day", "columns"]
    assert not node.args.posonlyargs and not node.args.kwonlyargs
    assert node.args.vararg is None and node.args.kwarg is None


def test_the_signature_rule_rejects_what_it_names() -> None:
    good = "def read_day(archive_root, day, columns):\n    pass\n"
    assert read_day_problems(good) == []
    assert read_day_problems("def read_day(archive_root, day, columns, extra=None):\n    pass\n")
    assert read_day_problems("def read_day(archive_root, day):\n    pass\n")
    assert read_day_problems("def read_day(day, archive_root, columns):\n    pass\n")
    assert read_day_problems("def read_day(archive_root, day, columns, *, price=False):\n    pass\n") == [
        "a keyword-only parameter"
    ]
    assert read_day_problems("def read_day(archive_root, day, /, columns):\n    pass\n")
    assert read_day_problems("def read_day(archive_root, day, columns, *more):\n    pass\n")
    assert read_day_problems("def read_day(archive_root, day, columns, **options):\n    pass\n")
    assert read_day_problems("def other():\n    pass\n") == ["0 functions named read_day"]
    two = good + good
    assert read_day_problems(two) == ["2 functions named read_day"]
