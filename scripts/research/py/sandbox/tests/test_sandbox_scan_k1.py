"""Tests for sandbox.scan_k1, the scan reader of the K1 study (build brief 33g, section 10, T121 to T160).

SANDBOX, exploration, no claim. The K1 run under test is a REAL run of the study's `run` through `runner.run_study`
(`ks.run_end_to_end`), on the 40-day world of `test_sandbox_k1_study.py` with stored weights (the study test file's
`make_env` is re-targeted at `weights=True` by a `functools.partial`). The three component markets are a stub (the
module level name `scan_k1._module_view` is patched), except in T141, T154 and T159, which call the real function with
fake loaders (T141, T154) or on the three real small component runs of the study test file (T159).

Seeds: this file makes no generator and holds no seed of the reserved list. The scan's own seed is the test seed 4121
(`SCAN_SEED`, asserted outside the reserved and the study test lists at import). The study test file's helpers patch
the K1, X1, C1m and XS2 test seeds. No test makes a registered run.

Numbering follows section 10 of the brief. Sub-tests are lettered inside one test function.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import functools
import inspect
import json
import re
import shutil
import types
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_k1_study as ks
from test_sandbox_k1_study import real_c1m, real_x1, real_xs2  # noqa: F401  (fixtures of T159)

from sandbox import EXPLORE_END_MS, k1_components, k1_rules, k1_seeds, scan, scan_c1m, scan_k1, scan_x1, scan_xs2
from sandbox.bars import DAY_MS
from sandbox.studies import k1_combinations as k1

SCAN_SEED = 4121  # section 7 of the brief
assert SCAN_SEED not in set(k1_seeds.RESERVED_SEEDS) | set(ks.TEST_SEEDS)
k1_seeds.refuse_reserved(SCAN_SEED)

# The real functions, kept before any patch (a test may call `make_fx` more than once).
REAL_MAKE_ENV = ks.make_env
REAL_WRITE_RUN = ks.write_run
REAL_FAKE_FAMILY = ks.fake_family
REAL_FAMILY_WEIGHTS = k1_components.family_weights

FAST_RESAMPLES = 100
BBB = "BBBUSDT"
HOUR_MS = 3_600_000
FUNDING_STEP_MS = 8 * HOUR_MS
LINE_COLUMNS = ("gross", "cost", "funding", "netExFunding", "net", "testedGross", "testedNet")


@pytest.fixture(scope="module", autouse=True)
def seeds() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        ks.apply_seeds(patch)  # the K1, X1, C1m and XS2 test seeds (the study file's own fixture is not applied here)
        patch.setattr(scan, "SEED", SCAN_SEED)
        yield


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    k1._STATE.clear()
    yield
    k1._STATE.clear()


# Fixture helpers


@dataclasses.dataclass(frozen=True, eq=False)
class Fx:
    env: ks.Env
    run_dir: Path
    pick: scan.RunPick
    rows: dict[str, dict[str, Any]]
    market: scan_k1.K1ScanMarket
    written: dict[tuple[str, str, str], tuple[list[int], list[str], list[float]]]


def make_fx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, twins: bool = False, **world_kwargs: Any) -> Fx:
    """A real K1 run on a world with weights, its folder prepared for the scan, and the weights that the world wrote.

    With `twins` every delay-0 cell also has a second stored book `stale1` (its weights in reverse order), and the
    family says so (`books=(own, twin)`), so that the line's pairs are the union over the own and the twin books."""
    written: dict[tuple[str, str, str], tuple[list[int], list[str], list[float]]] = {}

    def record(module: str, group: Mapping[str, Any]) -> None:
        key = (module, str(group["cell"][0]), str(group["book"][0]))
        written[key] = (list(group["day"]), list(group["symbol"]), list(group["weight"]))

    def write_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        weights = kwargs.get("weights")
        if weights is not None:
            module = str(args[2])
            groups: list[dict[str, Any]] = []
            for group in weights:
                groups.append(group)
                record(module, group)
                own = list(group["book"]) == ["cell"] * len(group["book"])
                if twins and own and not str(group["cell"][0]).endswith("-d1"):
                    twin = {**group, "book": ["stale1"] * len(group["book"]), "weight": list(reversed(group["weight"]))}
                    groups.append(twin)
                    record(module, twin)
            kwargs = {**kwargs, "weights": groups}
        return REAL_WRITE_RUN(*args, **kwargs)

    def twin_family(module: str, signal: str, direction: str, n: int) -> k1_components.Family:
        base = REAL_FAKE_FAMILY(module, signal, direction, n)
        return dataclasses.replace(base, books=tuple(("cell", "stale1") for _ in base.cells))

    monkeypatch.setattr(ks, "write_run", write_run)
    monkeypatch.setattr(ks, "make_env", functools.partial(REAL_MAKE_ENV, weights=True, **world_kwargs))
    if twins:
        monkeypatch.setattr(ks, "fake_family", twin_family)
    _record, _output, env = ks.run_end_to_end(tmp_path, monkeypatch)
    run_dir = next((env.out / "runs" / k1.LOGGED_NAME).iterdir())
    (run_dir / "config.json").write_text(json.dumps(env.config), encoding="utf-8")
    (pick,) = scan.complete_runs(env.out, k1.LOGGED_NAME)
    rows = {str(row["recordId"]): row for row in pick.rows}
    return Fx(env, run_dir, pick, rows, scan_k1.load(env.config, pick.rows[0]), written)


def funding_frame(first_ms: int, last_close_ms: int, drop: tuple[int, int] | None = None) -> pd.DataFrame:
    """One row every 8 hours from `first_ms` to `last_close_ms` inclusive, without the rows `a <= time < b` of `drop`.
    By `scan.funding_gaps` it has no gap over `[first_ms, last_close_ms]` (when nothing is dropped)."""
    times = np.arange(first_ms, last_close_ms + 1, FUNDING_STEP_MS, dtype=np.int64)
    if drop is not None:
        times = times[(times < drop[0]) | (times >= drop[1])]
    return pd.DataFrame({"time": times, "rate": np.full(len(times), 0.0001), "intervalHours": np.full(len(times), 8.0)})


def stub_views(
    *,
    spans: Mapping[str, Mapping[str, tuple[int, int]]] | None = None,
    drops: Mapping[tuple[str, str], tuple[int, int]] | None = None,
    frames: Mapping[tuple[str, str], pd.DataFrame] | None = None,
    days: Mapping[str, np.ndarray] | None = None,
) -> Callable[[str, dict[str, Any], Any], scan_k1.ModuleView]:
    """A replacement of `scan_k1._module_view`: the world's day grid, the three coins, a funding frame per coin that
    covers the whole grid (changed by `drops` and `frames`) and a reference span of the whole grid (changed by
    `spans`)."""
    spans = spans or {}
    drops = drops or {}
    frames = frames or {}
    days = days or {}

    def stub(module: str, config: dict[str, Any], row0: Any) -> scan_k1.ModuleView:
        grid = ks._grid(ks.N_DAYS)
        first, last = int(grid[0]), int(grid[-1]) + DAY_MS
        funding: dict[str, pd.DataFrame] = {}
        for symbol in ks.SYMBOLS:
            given = frames.get((module, symbol))
            funding[symbol] = given if given is not None else funding_frame(first, last, drops.get((module, symbol)))
        span = spans.get(module) or {symbol: (first, last) for symbol in ks.SYMBOLS}
        mine = np.array(days.get(module, grid), dtype=np.int64)
        return scan_k1.ModuleView(module, mine, tuple(ks.SYMBOLS), funding, dict(span))

    return stub


def reader(
    fx: Fx,
    monkeypatch: pytest.MonkeyPatch,
    *,
    market: scan_k1.K1ScanMarket | None = None,
    rows: Mapping[str, Mapping[str, Any]] | None = None,
    **stub_kwargs: Any,
) -> scan_k1.K1BookSeries:
    """Install the stub market and build the reader on the fixture's run, with a FRESH skeleton market by default (the
    reader fills the market it is given, in place)."""
    monkeypatch.setattr(scan_k1, "_module_view", stub_views(**stub_kwargs))
    if market is None:
        market = scan_k1.load(fx.env.config, fx.pick.rows[0])
    return scan_k1.series_reader(fx.run_dir, market, rows if rows is not None else fx.rows)


def line_ids(fx: Fx) -> tuple[list[str], list[str], str]:
    families = fx.env.document["families"]
    return [e["lineId"] for e in families], [e["armId"] for e in families], k1_seeds.BASELINE_ID


def all_ids(fx: Fx) -> list[str]:
    lines, arms, baseline = line_ids(fx)
    return [*lines, *arms, baseline]


def family_of(fx: Fx, entry: Mapping[str, Any]) -> k1_components.Family:
    for family in fx.env.world.families[entry["module"]]:
        if (family.signal, family.direction) == (entry["signal"], entry["direction"]):
            return family
    raise AssertionError(entry["lineId"])


def families_of(fx: Fx) -> list[tuple[Mapping[str, Any], k1_components.Family]]:
    return [(entry, family_of(fx, entry)) for entry in fx.env.document["families"]]


def k1_cells(document: Mapping[str, Any]) -> tuple[scan.CellSpec, ...]:
    return tuple(
        scan.CellSpec(
            record_id=entry["lineId"],
            family=f"{entry['module']}-{entry['signal']}-{entry['direction']}",
            parameter=int(entry["n"]),
            timeframe="1d",
            arm_id=entry["armId"],
            baseline_id=k1_seeds.BASELINE_ID,
        )
        for entry in document["families"]
    )


def k1_spec(document: Mapping[str, Any]) -> scan.StudySpec:
    return scan.StudySpec(
        name="k1_combinations",
        logged_name=k1.LOGGED_NAME,
        planned_cells=document["counts"]["charged"],
        fitted=False,
        fitted_keys=(),
        eras=("perp",),
        timeframes=("1d",),
        cells=k1_cells(document),
        config_of=scan_k1.config_of,
        load=scan_k1.load,
        book=True,
        extra_charged_ids=(),
        reader="sandbox.scan_k1",
    )


def rewrite_k1_daily(run_dir: Path, mutate: Callable[[int, pa.Table], pa.Table]) -> None:
    """Rewrite K1's `daily.parquet` group by group with the file's own schema (one row group per line)."""
    path = run_dir / k1.DAILY_FILE
    source = pq.ParquetFile(path)
    schema = source.schema_arrow
    tables = [source.read_row_group(g) for g in range(source.metadata.num_row_groups)]
    del source
    path.unlink()
    with pq.ParquetWriter(path, schema, compression=k1.PARQUET_COMPRESSION) as writer:
        for g, table in enumerate(tables):
            writer.write_table(mutate(g, table))


def with_column(table: pa.Table, name: str, values: np.ndarray) -> pa.Table:
    index = table.schema.get_field_index(name)
    return table.set_column(index, name, pa.array(values, table.schema.field(name).type))


def group_of(run_dir: Path, record_id: str) -> int:
    file = pq.ParquetFile(run_dir / k1.DAILY_FILE)
    ids = [str(file.read_row_group(g).column("cell")[0].as_py()) for g in range(file.metadata.num_row_groups)]
    return ids.index(record_id)


def stored_columns(run_dir: Path, record_id: str) -> dict[str, np.ndarray]:
    file = pq.ParquetFile(run_dir / k1.DAILY_FILE)
    table = file.read_row_group(group_of(run_dir, record_id))
    return {name: np.array(table.column(name).to_numpy()) for name in table.column_names if name != "cell"}


def edit_daily(run_dir: Path, record_id: str, **edits: Callable[[np.ndarray], np.ndarray]) -> None:
    """Change columns of the row group of one line, arm or baseline, each by a function of a copy of the column."""
    target = group_of(run_dir, record_id)

    def mutate(g: int, table: pa.Table) -> pa.Table:
        if g != target:
            return table
        for name, change in edits.items():
            values = np.array(table.column(name).to_numpy())
            table = with_column(table, name, change(values))
        return table

    rewrite_k1_daily(run_dir, mutate)


def bump(index: int, amount: float) -> Callable[[np.ndarray], np.ndarray]:
    def apply(values: np.ndarray) -> np.ndarray:
        out = np.array(values)
        out[index] = out[index] + amount
        return out

    return apply


def shift_days(values: np.ndarray) -> np.ndarray:
    return np.array(values) + DAY_MS


def refused(call: Callable[[], object], *, equal: str | None = None, match: str | None = None) -> str:
    """The text of the `ScanError` that the call must raise: one line, and equal to or matching what is given."""
    with pytest.raises(scan.ScanError) as info:
        call()
    text = str(info.value)
    assert "\n" not in text, text
    if equal is not None:
        assert text == equal, text
    if match is not None:
        assert re.search(match, text) is not None, text
    return text


def differs(record_id: str, column: str) -> str:
    return f"reconstruction: {record_id}: column {column} differs from the files of the component runs"


def grid_day(day_ms: int) -> int:
    return (int(day_ms) - int(ks._grid(ks.N_DAYS)[0])) // DAY_MS


@dataclasses.dataclass(frozen=True, eq=False)
class Cover:
    pairs: frozenset[tuple[int, str]]  # (day index, coin) pairs held
    rows: int  # nonzero rows read, before the union
    absolute: dict[tuple[int, str], float]  # the summed absolute own-book weights of each pair


def coverage(
    fx: Fx,
    family: k1_components.Family,
    *,
    delay: int,
    books: tuple[str, ...] = ("cell",),
    skip: tuple[str, ...] = (),
    own_first: bool = True,
) -> Cover:
    """The held coin-days of a line (delay 0) or an arm (delay 1) by hand, from the weights that the world wrote: a row
    counts when its weight is not 0.0 and its day is at or after the cell's own first day (`own_first`) or the line's
    first day (not `own_first`), and at or after the line's first day in both."""
    world = fx.env.world
    line_start = ks.hand_line(world, family.cells, skip=skip)[0]
    ids = family.cells if delay == 0 else family.arms
    pairs: set[tuple[int, str]] = set()
    absolute: dict[tuple[int, str], float] = {}
    rows = 0
    for cell, identifier in zip(family.cells, ids, strict=True):
        if cell in skip:
            continue
        first = max(world.starts[cell] + delay if own_first else line_start, line_start)
        for book in books:
            record = fx.written.get((family.module, identifier, book))
            if record is None:
                continue
            days, symbols, weights = record
            for day, symbol, weight in zip(days, symbols, weights, strict=True):
                d = grid_day(day)
                if weight != 0.0 and d >= first:
                    pairs.add((d, symbol))
                    rows += 1
                    if book == "cell":
                        absolute[(d, symbol)] = absolute.get((d, symbol), 0.0) + abs(weight)
    return Cover(frozenset(pairs), rows, absolute)


def in_window(pairs: frozenset[tuple[int, str]], low: int, high: int, symbols: tuple[str, ...]) -> int:
    return len([p for p in pairs if low <= p[0] <= high and p[1] in symbols])


def fake_loader(
    days: np.ndarray,
    symbols: list[str],
    *,
    funding: dict[str, pd.DataFrame] | None = None,
    hour_span: dict[str, tuple[int, int]] | None = None,
    day_span: dict[str, tuple[int, int]] | None = None,
) -> Callable[[Any, Any], Any]:
    panel = types.SimpleNamespace(days=days, symbols=symbols)
    market = types.SimpleNamespace(
        prepared=types.SimpleNamespace(panel=panel),
        funding=funding if funding is not None else {},
        hour_span=hour_span if hour_span is not None else {},
        day_span=day_span if day_span is not None else {},
    )

    def load(config: Any, row: Any) -> Any:
        return market

    return load


def patch_loaders(monkeypatch: pytest.MonkeyPatch, loader: Callable[[Any, Any], Any]) -> None:
    for owner in (scan_x1, scan_c1m, scan_xs2):
        monkeypatch.setattr(owner, "load", loader)


def imported_names(tree: ast.AST, *, top_level_only: bool = False) -> set[str]:
    nodes = tree.body if top_level_only and isinstance(tree, ast.Module) else list(ast.walk(tree))
    names: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module)
            names.update(alias.name for alias in node.names)
    return names


# T121 to T128: surface, imports, plumbing


def test_t121_the_surface_is_the_eight_names_and_the_reader_registers_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert scan_k1.__all__ == [
        "K1BookSeries",
        "K1ScanMarket",
        "ModuleView",
        "config_of",
        "judged_rows",
        "load",
        "series_reader",
        "verify_artifacts",
    ]
    for name in scan_k1.__all__:
        assert hasattr(scan_k1, name), name
    assert issubclass(scan_k1.K1BookSeries, scan_x1.BookSeries)
    assert issubclass(scan_k1.K1ScanMarket, scan.Market)
    forbidden = {"seed", "rng", "generator"}
    callables: list[Any] = [
        scan_k1.config_of,
        scan_k1.judged_rows,
        scan_k1.load,
        scan_k1.series_reader,
        scan_k1.verify_artifacts,
    ]
    callables += [
        member
        for name, member in inspect.getmembers(scan_k1.K1BookSeries, inspect.isfunction)
        if not name.startswith("_") or name in ("__init__", "__call__")
    ]
    for function in callables:
        assert not forbidden & set(inspect.signature(function).parameters), function
    assert "k1_combinations" in scan.STUDIES

    fx = make_fx(tmp_path, monkeypatch)
    capsys.readouterr()
    scan_k1.config_of(fx.run_dir)
    scan_k1.verify_artifacts(fx.run_dir, fx.pick)
    scan_k1.judged_rows(fx.rows)
    scan_k1.load(fx.env.config, fx.pick.rows[0])
    built = reader(fx, monkeypatch)
    for record_id in all_ids(fx):
        built(record_id, "1d")
        built.weighted_uncovered_share(record_id)
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


@pytest.mark.parametrize(
    "code",
    [
        "import sandbox.scan_k1",
        "import sandbox.scan\nimport sandbox.scan_k1",
        "import sandbox.studies.k1_combinations\nimport sandbox.scan_k1\nimport sandbox.scan",
    ],
)
def test_t122a_the_reader_imports_in_any_order_in_a_fresh_interpreter(code: str) -> None:
    done = ks.run_python(code)
    assert done.returncode == 0, done.stderr


def test_t122b_importing_the_scan_alone_leaves_the_reader_and_the_loader_unimported() -> None:
    done = ks.run_python(
        "import sys\nimport sandbox.scan\n"
        "print('sandbox.scan_k1' in sys.modules, 'sandbox.k1_components' in sys.modules)"
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["False", "False"], done.stdout


def test_t123_no_module_imports_the_reader_and_the_scan_imports_no_k1_module_at_its_top() -> None:
    base = ks.package_dir() / "sandbox"
    files = sorted(base.glob("*.py")) + sorted((base / "studies").glob("*.py"))
    assert len(files) > 10
    for path in files:
        if path.name == "scan_k1.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name in imported_names(tree):
            assert name.split(".")[-1] != "scan_k1", (path.name, name)
    top = imported_names(ast.parse((base / "scan.py").read_text(encoding="utf-8")), top_level_only=True)
    assert top
    # `k1_declaration` is the one `k1_*` module that the scan imports at its top (K1 rulings 162, 216 and 328): it
    # imports no reader, no loader and no study at its own top.
    assert "k1_declaration" in top
    for name in top:
        assert name == "k1_declaration" or not any(piece.startswith("k1_") for piece in name.split(".")), name


def test_t124_no_generator_and_no_reserved_seed_in_the_reader_or_this_file() -> None:
    forbidden = {"default_rng", "Generator", "SeedSequence", "RandomState", "cell_rng", "sign_matrix"}
    reserved = set(k1_seeds.RESERVED_SEEDS)
    for path in (Path(scan_k1.__file__), Path(__file__)):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
                assert name not in forbidden, (path.name, name)
            if isinstance(node, ast.Import):
                assert "random" not in {alias.name for alias in node.names}, path.name
            if isinstance(node, ast.ImportFrom):
                assert node.module != "random", path.name
            if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
                assert node.value not in reserved, (path.name, node.value)


def test_t125_verify_artifacts_is_the_scan_check_with_the_required_names_of_k1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    run_dir, pick = fx.run_dir, fx.pick
    checked = scan_k1.verify_artifacts(run_dir, pick)
    assert [entry["path"] for entry in checked] == list(k1.ARTIFACT_FILES)
    monkeypatch.setattr(ks.x1_study, "ARTIFACT_FILES", ("daily.parquet",))

    def outcome(check: Callable[[Path, scan.RunPick], list[dict[str, Any]]]) -> tuple[str, Any]:
        try:
            return "ok", check(run_dir, pick)
        except scan.ScanError as exc:
            return "error", str(exc)

    result_path = run_dir / scan.RESULT_FILE
    daily_path = run_dir / k1.DAILY_FILE
    result_text = result_path.read_text(encoding="utf-8")
    daily_bytes = daily_path.read_bytes()
    payload = json.loads(result_text)
    outside = run_dir.parent / "outside.parquet"

    def restore() -> None:
        result_path.write_text(result_text, encoding="utf-8")
        daily_path.write_bytes(daily_bytes)
        if outside.exists():
            outside.unlink()

    def case(name: str) -> tuple[tuple[str, Any], tuple[str, Any]]:
        mine, theirs = outcome(scan_k1.verify_artifacts), outcome(scan_x1.verify_artifacts)
        assert mine == theirs, name
        return mine

    assert case("clean")[0] == "ok"
    result_path.write_text(json.dumps({**payload, "runId": "changed"}), encoding="utf-8")
    assert "disagrees with the rows of run" in case("run id")[1]
    restore()
    result_path.write_text(json.dumps({**payload, "artifacts": "none"}), encoding="utf-8")
    assert "lists no artifacts" in case("artifacts is not a list")[1]
    restore()
    result_path.write_text("{", encoding="utf-8")
    assert "is unreadable" in case("not json")[1]
    restore()
    with daily_path.open("ab") as handle:
        handle.write(b"x")
    assert re.search(r"artifact daily\.parquet of run .* does not match its hash", case("hash")[1])
    restore()
    without = {**payload, "artifacts": [a for a in payload["artifacts"] if a["path"] != "daily.parquet"]}
    result_path.write_text(json.dumps(without), encoding="utf-8")
    assert "lists no artifact daily.parquet" in case("entry removed")[1]
    restore()
    shutil.copyfile(daily_path, outside)
    moved = [{**a, "path": f"../{outside.name}"} if a["path"] == "daily.parquet" else a for a in payload["artifacts"]]
    result_path.write_text(json.dumps({**payload, "artifacts": moved}), encoding="utf-8")
    assert re.match(r"artifact \.\./outside\.parquet of run \S+ is missing from ", case("outside")[1])
    restore()
    # a listed artifact that is not on disk, and rows of result.json that differ from the run log
    daily_path.unlink()
    assert re.match(r"artifact daily\.parquet of run \S+ is missing from ", case("listed but missing")[1])
    restore()
    result_path.write_text(json.dumps({**payload, "rows": payload["rows"][:-1]}), encoding="utf-8")
    assert "disagrees with the rows of run" in case("rows")[1]
    restore()
    assert case("restored")[0] == "ok"


def test_t126_config_of_is_the_x1_function(tmp_path: Path) -> None:
    printed = tmp_path / "printed"
    printed.mkdir()
    (printed / "report.md").write_text('# Run\n\n## Config\n\n```json\n{"a": 1}\n```\n', encoding="utf-8")
    (printed / scan_x1.CONFIG_FILE).write_text('{"a": 2}', encoding="utf-8")
    filed = tmp_path / "filed"
    filed.mkdir()
    (filed / scan_x1.CONFIG_FILE).write_text('{"b": 3}', encoding="utf-8")
    neither = tmp_path / "neither"
    neither.mkdir()
    assert scan_k1.config_of(filed) == scan_x1.config_of(filed) == {"b": 3}
    # CHOICE: the case with a "## Config" report section uses the literal report text of `test_sandbox_scan_x1.py`
    # (its test of the report section) and not a helper, since that file has none.
    assert scan_k1.config_of(printed) == scan_x1.config_of(printed) == {"a": 1}
    mine = refused(lambda: scan_k1.config_of(neither))
    assert mine == refused(lambda: scan_x1.config_of(neither))
    assert "prints no config" in mine


def test_t127_has_figure_and_judged_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    assert k1.SEGMENT_LABEL == ks.x1_study.SEGMENT_LABEL
    judged = scan_k1.judged_rows(fx.rows)
    assert set(judged) == set(fx.rows)
    assert judged == scan_x1.judged_rows(copy.deepcopy(fx.rows))
    for record_id, row in fx.rows.items():
        mine = [f for f in judged[record_id]["figures"]]
        assert [f["label"] for f in mine] == ["perp"], record_id
        original = [f for f in row["figures"] if f["label"] == k1.SEGMENT_LABEL]
        assert [f.get("net") for f in mine] == [f.get("net") for f in original]
        assert [f.get("extra") for f in mine] == [f.get("extra") for f in original]
    lines, arms, baseline = line_ids(fx)
    hand = {
        lines[0]: {"recordId": lines[0], "figures": []},
        arms[0]: {"recordId": arms[0], "figures": []},
        "not-a-k1-id": {"recordId": "not-a-k1-id", "figures": []},
        baseline: fx.rows[baseline],
        lines[1]: {"recordId": lines[1], "figures": [{"label": "perp", "net": 1.0}]},
        # a book figure beside a figure of another label: only the book figure is kept, relabelled
        lines[2]: {
            "recordId": lines[2],
            "figures": [{"label": k1.SEGMENT_LABEL, "net": 0.5}, {"label": "other", "net": 2.0}],
        },
        # an empty segment (a book figure with no net) is no figure: the arm is left out
        arms[1]: {"recordId": arms[1], "figures": [{"label": k1.SEGMENT_LABEL, "net": None}]},
    }
    kept = scan_k1.judged_rows(hand)
    assert set(kept) == {lines[0], baseline, lines[1], lines[2]}
    assert kept[lines[2]]["figures"] == [{"label": "perp", "net": 0.5}]
    assert scan_k1._has_figure(hand[arms[1]]) is False
    assert kept[lines[0]]["figures"] == [] and kept[lines[1]]["figures"] == []
    assert [f["label"] for f in kept[baseline]["figures"]] == ["perp"]
    for row in hand.values():
        assert scan_k1._has_figure(row) == scan_x1._has_figure(row)
    assert scan_k1._has_figure(hand[lines[1]]) is False
    assert scan_k1._has_figure(hand[baseline]) is True


def test_t128_load_reads_no_file_and_refuses_what_the_study_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan_k1, "_module_view", ks.boom)
    config = ks.good_config()
    market = scan_k1.load(config, {})
    assert isinstance(market, scan_k1.K1ScanMarket)
    assert market.bars == {"1d": {}} and market.costs == {"1d": {}}
    assert market.funding == {} and market.hour_span == {} and market.config == config
    refused(lambda: scan_k1.load({**config, "seed": 1}, {}), match="the config of the K1 run is refused by the study")
    refused(
        lambda: scan_k1.load({**config, "unknown": 1}, {}), match="the config of the K1 run is refused by the study"
    )


# T129 to T141: construction, hash order, bindings


def test_t129_the_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    built = reader(fx, monkeypatch, market=fx.market)
    assert isinstance(built, scan_k1.K1BookSeries)
    assert set(fx.market.funding) == set(ks.SYMBOLS) and len(fx.market.funding) == len(ks.SYMBOLS)
    for frame in fx.market.funding.values():
        assert {"time", "rate", "intervalHours"} <= set(frame.columns)
        assert scan.funding_flags(frame) == {"noInterval": 0, "tooClose": 0}
    for record_id in all_ids(fx):
        series = built(record_id, "1d")
        assert isinstance(series, scan.SeriesBuild)
        assert built(record_id, "1d") is series


@pytest.mark.parametrize("module", ["x1", "c1m"])
def test_t130_a_changed_component_file_is_refused_before_any_series_is_built(
    module: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    run_dir = Path(fx.env.world.info[module]["run_dir"])
    study = ks.STUDIES[module]
    monkeypatch.setattr(scan_k1, "_module_view", ks.boom)
    monkeypatch.setattr(k1_components, "family_dailies", ks.boom)
    monkeypatch.setattr(k1_components, "family_weights", ks.boom)
    for name in (study.DAILY_FILE, study.WEIGHTS_FILE):
        path = run_dir / name
        original = path.read_bytes()
        with path.open("ab") as handle:
            handle.write(b"x")
        market = scan_k1.load(fx.env.config, fx.pick.rows[0])
        wanted = f"reconstruction: {module}: artifact {name} of run run-{module} does not match its hash in result.json"
        refused(functools.partial(scan_k1.series_reader, fx.run_dir, market, fx.rows), equal=wanted)
        path.write_bytes(original)


def test_t131_a_component_that_is_another_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)

    def mutate(document: dict[str, Any]) -> None:
        document["modules"][0]["runId"] = "no-such-run"

    changed = ks.rewrite(fx.env, monkeypatch, mutate)
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    refused(
        functools.partial(scan_k1.series_reader, fx.run_dir, market, fx.rows),
        match="reconstruction: x1: run no-such-run is not a complete run of the study in the run log",
    )


def test_t132_the_declaration_files_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    with fx.env.k1_path.open("ab") as handle:
        handle.write(b" ")
    refused(
        functools.partial(scan_k1.series_reader, fx.run_dir, fx.market, fx.rows),
        match="reconstruction: the declaration file differs from the expected hash",
    )


def test_t133_the_documents_recorded_artifact_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)

    def mutate(document: dict[str, Any]) -> None:
        document["modules"][0]["artifacts"][0]["sha256"] = "0" * 64

    changed = ks.rewrite(fx.env, monkeypatch, mutate)
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    refused(
        functools.partial(scan_k1.series_reader, fx.run_dir, market, fx.rows),
        match="reconstruction: x1: .* does not match its recorded hash",
    )


def test_t134_the_bound_run_against_the_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)

    def commit(document: dict[str, Any]) -> None:
        document["modules"][0]["commit"] = "9" * 40

    def config_hash(document: dict[str, Any]) -> None:
        document["modules"][0]["configHash"] = "f" * 64

    for number, mutate in enumerate((commit, config_hash)):
        changed = ks.rewrite(fx.env, monkeypatch, mutate, name=f"k1-changed-{number}.json")
        market = scan_k1.load(changed.config, fx.pick.rows[0])
        refused(
            functools.partial(scan_k1.series_reader, fx.run_dir, market, fx.rows),
            match="reconstruction: bound run differs from the declaration: x1",
        )


def test_t135_the_components_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    path = Path(fx.env.world.info["x1"]["run_dir"]) / "config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["note"] = 1
    path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(scan_k1, "_module_view", ks.boom)
    refused(
        functools.partial(scan_k1.series_reader, fx.run_dir, fx.market, fx.rows),
        match="reconstruction: x1: the config of the run does not give its configHash",
    )


def test_t136_the_components_datasets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    pull = Path(fx.env.world.info["x1"]["config"]["datasets"][0]["path"])
    assert pull.name == "data-x1-run-x1.bin" and pull.parent == tmp_path
    with pull.open("ab") as handle:
        handle.write(b"x")
    monkeypatch.setattr(scan_k1, "_module_view", ks.boom)
    refused(
        functools.partial(scan_k1.series_reader, fx.run_dir, fx.market, fx.rows),
        match="reconstruction: x1: the datasets do not have the fingerprints that the declaration recorded",
    )


def test_t137_a_store_is_made_only_on_a_bound_run_that_passed_its_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    events: list[tuple[str, str, Path]] = []
    real_bind, real_check = k1_components.bind_run, k1_components.check_hashes
    real_init = k1_components.ComponentStore.__init__

    def bind(*args: Any, **kwargs: Any) -> Any:
        bound = real_bind(*args, **kwargs)
        events.append(("bind", bound.module, Path(bound.run_dir)))
        return bound

    def check(bound: Any, expected: Any) -> Any:
        events.append(("hashes", bound.module, Path(bound.run_dir)))
        return real_check(bound, expected)

    def init(self: Any, module: str, run_dir: Any) -> None:
        events.append(("store", module, Path(run_dir)))
        real_init(self, module, run_dir)

    monkeypatch.setattr(k1_components, "bind_run", bind)
    monkeypatch.setattr(k1_components, "check_hashes", check)
    monkeypatch.setattr(k1_components.ComponentStore, "__init__", init)
    reader(fx, monkeypatch)
    for module in ("x1", "c1m"):
        mine = [event for event in events if event[1] == module]
        assert [event[0] for event in mine] == ["bind", "hashes", "store"], (module, mine)
        assert len({event[2] for event in mine}) == 1
    tree = ast.parse(Path(scan_k1.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            assert name != "ComponentStore"


def test_t138_the_day_grid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    short = ks._grid(ks.N_DAYS)[:-1]
    refused(
        lambda: reader(fx, monkeypatch, days={"x1": short}),
        match="reconstruction: x1 and c1m: the day grids differ",
    )
    refused(
        lambda: reader(fx, monkeypatch, days={"x1": short, "c1m": short}),
        equal="reconstruction: the day grid differs from the declaration",
    )


def test_t139_rows_and_row_groups(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    lines, arms, _ = line_ids(fx)
    daily_path = fx.run_dir / k1.DAILY_FILE
    original = daily_path.read_bytes()

    # (a) the run log gives no figure to an arm that the file holds
    rows = {key: dict(value) for key, value in fx.rows.items()}
    rows[arms[0]]["figures"] = []
    refused(
        lambda: reader(fx, monkeypatch, rows=rows),
        match=r"daily\.parquet holds rows for 1 line\(s\) that the run log gives no figure, and none for 0",
    )

    # (b) two families swapped in the document
    def swap(document: dict[str, Any]) -> None:
        entries = document["families"]
        entries[0], entries[1] = entries[1], entries[0]

    changed = ks.rewrite(fx.env, monkeypatch, swap)
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    refused(
        lambda: reader(fx, monkeypatch, market=market),
        match="the row groups differ from the declared lines in number or order",
    )

    # (c) a wrong schema (written without the writer of `rewrite_k1_daily`, which refuses another schema)
    table = pq.read_table(daily_path)
    index = table.schema.get_field_index("held")
    table = table.set_column(index, "held", table.column("held").cast(pa.int64()))
    pq.write_table(table, daily_path)
    refused(lambda: reader(fx, monkeypatch), match="the schema differs from the declared one")
    daily_path.write_bytes(original)

    # (d) no file at all
    daily_path.unlink()
    refused(lambda: reader(fx, monkeypatch), match=r"daily\.parquet of the K1 run is unreadable")
    daily_path.write_bytes(original)
    assert lines


def test_t140_the_folder_the_families_the_module_the_declaration_the_with_figure_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    refused(
        functools.partial(scan_k1.series_reader, Path("/a/b"), fx.market, fx.rows),
        equal="reconstruction: the run folder is not below an out root",
    )
    # R1 in both places, and R3 (a config that the study refuses) at construction
    not_a_market: Any = object()
    for make in (scan_k1.series_reader, scan_k1.K1BookSeries):
        refused(
            functools.partial(make, fx.run_dir, not_a_market, fx.rows),
            equal="reconstruction: the market of a K1 run is not a K1ScanMarket",
        )
    refused_config = dataclasses.replace(fx.market, config={**fx.env.config, "unknown": 1})
    refused(
        functools.partial(scan_k1.series_reader, fx.run_dir, refused_config, fx.rows),
        match="^reconstruction: the config of the K1 run is refused by the study: ",
    )

    def signal(document: dict[str, Any]) -> None:
        document["families"][0]["signal"] = "zzz"

    changed = ks.rewrite(fx.env, monkeypatch, signal, name="k1-signal.json")
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    refused(
        lambda: reader(fx, monkeypatch, market=market), match="reconstruction: family differs from the declaration: "
    )

    def module(document: dict[str, Any]) -> None:
        document["modules"][0]["module"] = "t1"

    changed = ks.rewrite(fx.env, monkeypatch, module, name="k1-module.json")
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    refused(
        lambda: reader(fx, monkeypatch, market=market),
        match="reconstruction: .*the module must be one of the K1 modules",
    )

    # R6: a document with no module entry
    def no_modules(document: dict[str, Any]) -> None:
        document["modules"] = []

    changed = ks.rewrite(fx.env, monkeypatch, no_modules, name="k1-no-modules.json")
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    refused(
        lambda: reader(fx, monkeypatch, market=market),
        equal="reconstruction: the declaration document is malformed",
    )

    # the family pairing against the document (`k1._check_entry`): the cells of a family in another order
    def cells(document: dict[str, Any]) -> None:
        document["families"][0]["cells"].reverse()

    changed = ks.rewrite(fx.env, monkeypatch, cells, name="k1-cells.json")
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    wanted = f"reconstruction: family differs from the declaration: {changed.document['families'][0]['lineId']}"
    refused(lambda: reader(fx, monkeypatch, market=market), equal=wanted)

    # R13, second branch: a document family that the loader does not give
    def extra(document: dict[str, Any]) -> None:
        added = copy.deepcopy(document["families"][0])
        added.update({"signal": "zzz", "lineId": "extra-line", "armId": "extra-arm"})
        document["families"].append(added)

    changed = ks.rewrite(fx.env, monkeypatch, extra, name="k1-extra.json")
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    refused(
        lambda: reader(fx, monkeypatch, market=market),
        equal="reconstruction: family differs from the declaration: extra-line",
    )

    moved = copy.deepcopy(fx.env.config)
    for entry in moved["datasets"]:
        if entry["id"] == k1.K1_DECLARATION_ID:
            entry["path"] = str(tmp_path / "missing.json")
    market = scan_k1.load(moved, fx.pick.rows[0])
    refused(
        lambda: reader(fx, monkeypatch, market=market),
        equal="reconstruction: the declaration file cannot be read",
    )

    def with_figure(document: dict[str, Any]) -> None:
        document["families"][0]["withFigure"] -= 1

    changed = ks.rewrite(fx.env, monkeypatch, with_figure, name="k1-figure.json")
    market = scan_k1.load(changed.config, fx.pick.rows[0])
    built = reader(fx, monkeypatch, market=market)
    line_id = changed.document["families"][0]["lineId"]
    refused(
        functools.partial(built, line_id, "1d"),
        equal=f"reconstruction: family with-figure count differs from the declaration: {line_id}",
    )


def test_t141_the_view_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    grid = ks._grid(3)
    patch_loaders(monkeypatch, fake_loader(np.array([EXPLORE_END_MS], dtype=np.int64), ["AAAUSDT"]))
    refused(
        lambda: scan_k1._module_view("x1", {}, {}),
        equal="reconstruction: x1: the reloaded bars close after the end of exploration",
    )
    # the boundary: a panel whose last day closes exactly at the end of exploration is kept
    edge = np.array([EXPLORE_END_MS - DAY_MS], dtype=np.int64)
    patch_loaders(monkeypatch, fake_loader(edge, ["AAAUSDT"]))
    assert int(scan_k1._module_view("x1", {}, {}).days[-1]) == EXPLORE_END_MS - DAY_MS
    late = pd.DataFrame(
        {
            "time": np.array([EXPLORE_END_MS], dtype=np.int64),
            "rate": [0.0001],
            "intervalHours": [8.0],
        }
    )
    patch_loaders(monkeypatch, fake_loader(grid, ["AAAUSDT"], funding={"AAAUSDT": late}))
    refused(
        lambda: scan_k1._module_view("x1", {}, {}),
        equal="reconstruction: x1: the reloaded funding of AAAUSDT holds a row at or after the end of exploration",
    )

    def broken(config: Any, row: Any) -> Any:
        raise ValueError("no")

    patch_loaders(monkeypatch, broken)
    refused(
        lambda: scan_k1._module_view("x1", {}, {}),
        equal="reconstruction: x1: the market of the run cannot be loaded (ValueError)",
    )


# T142 to T148: the series


def test_t142_a_line_rebuilt_equal_to_the_stored_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    built = reader(fx, monkeypatch)
    grid = ks._grid(ks.N_DAYS)
    for entry, family in families_of(fx):
        for delay, record_id in ((0, entry["lineId"]), (1, entry["armId"])):
            series = built(record_id, "1d")
            stored = stored_columns(fx.run_dir, record_id)
            assert np.array_equal(series.days, stored["day"]), record_id
            assert np.array_equal(series.values, stored["net"]), record_id
            assert np.array_equal(series.drift_free, stored["testedNet"]), record_id
            line_start, columns = ks.hand_line(fx.env.world, family.cells, delay=delay)
            assert len(series.values) == ks.N_DAYS - line_start
            assert np.array_equal(series.days, grid[line_start:])
            assert float(np.max(np.abs(series.values - columns["net"]))) <= 1e-12, record_id
    baseline = built(k1_seeds.BASELINE_ID, "1d")
    assert np.all(baseline.values == 0.0) and np.array_equal(baseline.days, grid)
    assert baseline.held_coin_days == 0


@pytest.mark.parametrize("name", [*LINE_COLUMNS, "day", "held"])
def test_t143_a_changed_stored_value_is_refused_with_the_line_and_the_column(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    lines, arms, _ = line_ids(fx)
    if name == "day":
        change = shift_days
    elif name == "held":
        change = bump(3, 1)
    else:
        change = bump(7, 1e-6)
    edit_daily(fx.run_dir, lines[0], **{name: change})
    built = reader(fx, monkeypatch)  # construction does not compare
    refused(functools.partial(built, lines[0], "1d"), equal=differs(lines[0], name))
    fresh = reader(fx, monkeypatch)
    refused(functools.partial(fresh, arms[0], "1d"), equal=differs(lines[0], name))


def test_t143b_the_first_changed_column_in_the_order_is_named_and_the_tolerance_is_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    lines, _, _ = line_ids(fx)
    daily_path = fx.run_dir / k1.DAILY_FILE
    original = daily_path.read_bytes()
    cases = (
        ({"net": bump(7, 1e-6), "gross": bump(7, 1e-6)}, "gross"),
        ({"testedNet": bump(7, 1e-6), "net": bump(7, 1e-6)}, "net"),
        ({"held": bump(3, 1), "testedNet": bump(7, 1e-6)}, "testedNet"),
        ({"held": bump(3, 1), "day": shift_days}, "day"),
    )
    for edits, first in cases:
        edit_daily(fx.run_dir, lines[0], **edits)
        built = reader(fx, monkeypatch)
        refused(functools.partial(built, lines[0], "1d"), equal=differs(lines[0], first))
        daily_path.write_bytes(original)
    edit_daily(fx.run_dir, lines[0], net=bump(7, 1e-13))
    accepted = reader(fx, monkeypatch)(lines[0], "1d")
    assert isinstance(accepted, scan.SeriesBuild)
    # the series handed to the scan is the stored one, not the recomputed one (brief choice 8)
    assert np.array_equal(accepted.values, stored_columns(fx.run_dir, lines[0])["net"])
    daily_path.write_bytes(original)
    edit_daily(fx.run_dir, lines[0], net=bump(7, 1e-11))
    refused(functools.partial(reader(fx, monkeypatch), lines[0], "1d"), equal=differs(lines[0], "net"))
    # a NaN fails the comparison
    daily_path.write_bytes(original)
    edit_daily(fx.run_dir, lines[0], net=lambda values: np.where(np.arange(len(values)) == 7, np.nan, values))
    refused(functools.partial(reader(fx, monkeypatch), lines[0], "1d"), equal=differs(lines[0], "net"))
    # a difference of exactly TOL is accepted (`<=`, ruling 165): TOL is set to the difference itself
    daily_path.write_bytes(original)
    recomputed: list[Any] = []
    real_family_line = k1_rules.family_line

    def recorder(components: Any, *, t_len: int, start: int | None = None) -> Any:
        line = real_family_line(components, t_len=t_len, start=start)
        if start is None:
            recomputed.append(line)
        return line

    with monkeypatch.context() as patch:
        patch.setattr(k1_rules, "family_line", recorder)
        reader(fx, patch)(lines[0], "1d")
    edit_daily(fx.run_dir, lines[0], net=bump(7, 1e-9))
    gap = float(abs(stored_columns(fx.run_dir, lines[0])["net"][7] - recomputed[0].net[7]))
    assert 1e-10 < gap < 1e-8
    monkeypatch.setattr(k1_rules, "TOL", gap)
    assert isinstance(reader(fx, monkeypatch)(lines[0], "1d"), scan.SeriesBuild)


@pytest.mark.parametrize("name", [*LINE_COLUMNS, "day", "held"])
def test_t144_the_arm_is_compared_column_by_column_and_a_line_and_its_arm_are_built_together(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    lines, arms, _ = line_ids(fx)
    if name == "day":
        change = shift_days
    elif name == "held":
        change = bump(3, 1)
    else:
        change = bump(7, 1e-6)
    edit_daily(fx.run_dir, arms[0], **{name: change})
    built = reader(fx, monkeypatch)
    refused(functools.partial(built, arms[0], "1d"), equal=differs(arms[0], name))
    # asked through the line, the arm's difference is still named with the arm's id
    fresh = reader(fx, monkeypatch)
    refused(functools.partial(fresh, lines[0], "1d"), equal=differs(arms[0], name))


def test_t144b_the_line_is_compared_before_its_arm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    lines, arms, _ = line_ids(fx)
    edit_daily(fx.run_dir, lines[0], net=bump(7, 1e-6))
    edit_daily(fx.run_dir, arms[0], net=bump(7, 1e-6))
    built = reader(fx, monkeypatch)
    refused(functools.partial(built, arms[0], "1d"), equal=differs(lines[0], "net"))


def test_t145_the_baseline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    baseline = k1_seeds.BASELINE_ID
    daily_path = fx.run_dir / k1.DAILY_FILE
    original = daily_path.read_bytes()
    flat = f"reconstruction: {baseline} is not a flat series in daily.parquet"
    edit_daily(fx.run_dir, baseline, net=bump(5, 1e-6))
    refused(functools.partial(reader(fx, monkeypatch), baseline, "1d"), equal=flat)  # (a)
    daily_path.write_bytes(original)
    edit_daily(fx.run_dir, baseline, held=bump(3, 1))
    refused(functools.partial(reader(fx, monkeypatch), baseline, "1d"), equal=flat)  # (b)
    daily_path.write_bytes(original)
    edit_daily(fx.run_dir, baseline, day=shift_days)
    refused(
        functools.partial(reader(fx, monkeypatch), baseline, "1d"),
        equal=f"reconstruction: {baseline}: column day differs from the day grid",
    )  # (c)
    daily_path.write_bytes(original)
    edit_daily(fx.run_dir, baseline, testedNet=lambda values: np.zeros(len(values)))
    refused(
        functools.partial(reader(fx, monkeypatch), baseline, "1d"),
        equal=f"reconstruction: {baseline}: the tested columns must hold only nulls",
    )  # (d)
    daily_path.write_bytes(original)
    # (d2) each other figure column on its own, the other tested column, and the day before the figure columns
    for name in ("gross", "cost", "funding", "netExFunding"):
        edit_daily(fx.run_dir, baseline, **{name: bump(5, 1e-6)})
        refused(functools.partial(reader(fx, monkeypatch), baseline, "1d"), equal=flat)
        daily_path.write_bytes(original)
    edit_daily(fx.run_dir, baseline, testedGross=lambda values: np.zeros(len(values)))
    refused(
        functools.partial(reader(fx, monkeypatch), baseline, "1d"),
        equal=f"reconstruction: {baseline}: the tested columns must hold only nulls",
    )
    daily_path.write_bytes(original)
    edit_daily(fx.run_dir, baseline, day=shift_days, net=bump(5, 1e-6))
    refused(
        functools.partial(reader(fx, monkeypatch), baseline, "1d"),
        equal=f"reconstruction: {baseline}: column day differs from the day grid",
    )
    daily_path.write_bytes(original)
    # (e) the clean baseline against what the X1 reader gives for an all-zero series
    grid = ks._grid(ks.N_DAYS)
    zeros = np.zeros(len(grid))
    theirs = scan_x1.BookSeries._flat(
        baseline,
        grid,
        {"net": zeros, "testedNet": np.full(len(grid), np.nan), "held": np.zeros(len(grid), dtype=np.int64)},
    )
    mine = reader(fx, monkeypatch)(baseline, "1d")
    assert np.array_equal(mine.values, theirs.values) and np.array_equal(mine.days, theirs.days)
    assert mine.held_coin_days == theirs.held_coin_days == 0
    assert mine.uncovered_coin_days == theirs.uncovered_coin_days == 0
    assert dict(mine.uncovered_by_kind) == dict(theirs.uncovered_by_kind)
    assert dict(mine.funding_flags) == dict(theirs.funding_flags)
    # CHOICE (brief choice 11): the reader's drift-free series of the baseline is zeros, the X1 function's is NaN.
    assert np.all(mine.drift_free == 0.0) and np.all(np.isnan(theirs.drift_free))


def test_t146_a_cell_with_no_figure_stays_in_the_divisor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first_cell = ks.fake_family("x1", ks.SIGNAL["x1"], k1_seeds.DIRECTIONS[0], 3).cells[0]
    fx = make_fx(tmp_path, monkeypatch, figureless=(first_cell,))
    entry = fx.env.document["families"][0]
    family = family_of(fx, entry)
    assert entry["module"] == "x1" and family.cells[0] == first_cell
    assert entry["withFigure"] == 2 and entry["n"] == 3
    built = reader(fx, monkeypatch)
    series = built(entry["lineId"], "1d")
    line_start, columns = ks.hand_line(fx.env.world, family.cells, skip=(first_cell,))
    assert float(np.max(np.abs(series.values - columns["net"]))) <= 1e-12
    cover = coverage(fx, family, delay=0, skip=(first_cell,))
    assert cover.pairs and series.held_coin_days == len(cover.pairs)
    assert line_start == ks.STARTS[1]
    # the weighted share reads each row on the line's own days (here the line starts at day 4, not day 0)
    grid = ks._grid(ks.N_DAYS)
    total = sum(cover.absolute.values())
    uncovered = sum(v for (d, s), v in cover.absolute.items() if s == BBB and 7 <= d <= 10)
    shifted = sum(v for (d, s), v in cover.absolute.items() if s == BBB and 7 + line_start <= d <= 10 + line_start)
    assert 0.0 < uncovered < total and abs(shifted - uncovered) > 1e-12
    dropped = reader(fx, monkeypatch, drops={("x1", BBB): (int(grid[8]), int(grid[11]))})
    assert dropped.weighted_uncovered_share(entry["lineId"]) == pytest.approx(uncovered / total, rel=1e-9)


def test_t147_ids_the_reader_does_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    lines, _, _ = line_ids(fx)
    built = reader(fx, monkeypatch)
    refused(functools.partial(built, lines[0], "4h"), equal="reconstruction: K1 has no series on the timeframe 4h")
    for record_id in ("x1-baseline-flat", "garbage", "k1-fam-t1-ret-mom-d0", "k1-fam-x1-zzz-mom-d0"):
        wanted = f"reconstruction: the scan reads no series of {record_id}"
        refused(functools.partial(built, record_id, "1d"), equal=wanted)
        refused(functools.partial(built.weighted_uncovered_share, record_id), equal=wanted)


def test_t148_the_series_tie_to_the_study_s_own_scored_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    k1._STATE.clear()
    _rebuilt, scored = ks.scored_env(fx.env)
    held: dict[str, np.ndarray] = {}

    def recorder(store: Any, family: Any, dailies: Any, grid: Any, symbols: Any, *, delay: int, line_start: int) -> Any:
        result = REAL_FAMILY_WEIGHTS(store, family, dailies, grid, symbols, delay=delay, line_start=line_start)
        held[family.line_id(delay)] = np.array(result.held)
        return result

    monkeypatch.setattr(k1_components, "family_weights", recorder)
    built = reader(fx, monkeypatch)
    assert scored.lines
    for scored_line in scored.lines:
        series = built(scored_line.line_id, "1d")
        line = scored_line.line
        assert line is not None
        assert float(np.max(np.abs(series.values - line.net))) <= 1e-12, scored_line.line_id
        assert float(np.max(np.abs(series.drift_free - line.tested_net))) <= 1e-12, scored_line.line_id
        assert np.array_equal(series.days, scored.grid[line.start :]), scored_line.line_id
    for scored_line in scored.lines:
        assert scored_line.held is not None
        assert np.array_equal(held[scored_line.line_id], scored_line.held), scored_line.line_id
        assert held[scored_line.line_id].dtype == scored_line.held.dtype == np.int64

    # the ruling-225 assert: an arm whose weights start one day after its line is refused
    def shifted(store: Any, family: Any, dailies: Any, grid: Any, symbols: Any, *, delay: int, line_start: int) -> Any:
        result = REAL_FAMILY_WEIGHTS(store, family, dailies, grid, symbols, delay=delay, line_start=line_start)
        return dataclasses.replace(result, line_start=result.line_start + 1) if delay == 1 else result

    monkeypatch.setattr(k1_components, "family_weights", shifted)
    fresh = reader(fx, monkeypatch)
    lines, arms, _ = line_ids(fx)
    refused(
        functools.partial(fresh, arms[0], "1d"),
        equal=f"reconstruction: arm start differs from its line start: {lines[0]}",
    )


def test_t148b_the_refusals_of_a_family_build_and_the_arm_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    lines, arms, _ = line_ids(fx)
    real_family_line, real_arm_line, real_figure_rule = k1_rules.family_line, k1_rules.arm_line, k1_rules.figure_rule

    def family_line(on_arm: bool) -> Callable[..., Any]:
        # shortens the tested net of the line (on_arm False) or of the arm (on_arm True) below the figure rule
        def call(components: Any, *, t_len: int, start: int | None = None) -> Any:
            result = real_family_line(components, t_len=t_len, start=start)
            if result is None or (start is not None) != on_arm:
                return result
            return dataclasses.replace(result, tested_net=result.tested_net[:5])

        return call

    def no_arm(components: Any, *, t_len: int, line: Any) -> Any:
        return None

    def wider(components: Any, *, t_len: int, line: Any) -> Any:
        arm = real_arm_line(components, t_len=t_len, line=line)
        return dataclasses.replace(arm, n=arm.n + 1)

    cases = (
        ("family_line", family_line(False), f"reconstruction: line has no figure: {lines[0]}"),
        ("family_line", family_line(True), f"reconstruction: line has no figure: {arms[0]}"),
        ("arm_line", no_arm, f"reconstruction: arm has no figure: {arms[0]}"),
        ("arm_line", wider, f"reconstruction: arm divisor differs from its line: {lines[0]}"),
    )
    for name, replacement, wanted in cases:
        with monkeypatch.context() as patch:
            patch.setattr(k1_rules, name, replacement)
            built = reader(fx, patch)
            refused(functools.partial(built, lines[0], "1d"), equal=wanted)
            assert built._built == {} and built._shares == {}

    # the arm takes the length rule only (`arm_components_of`): an arm cell of 39 days whose tested t would be NaN
    # stays in the arm. The first cell starts on day 0, so its arm cell holds 39 days, and nothing else of the
    # reconstruction asks the figure rule about a series of that length.
    family = family_of(fx, fx.env.document["families"][0])
    assert fx.env.world.starts[family.cells[0]] == 0

    def nan_t_at_39(tested_net: Any) -> bool:
        if tested_net is not None and len(tested_net) == ks.N_DAYS - 1:
            return False
        return bool(real_figure_rule(tested_net))

    with monkeypatch.context() as patch:
        patch.setattr(k1_rules, "figure_rule", nan_t_at_39)
        built = reader(fx, patch)
        assert isinstance(built(arms[0], "1d"), scan.SeriesBuild)


# T149 to T155: coverage


def test_t149_coverage_is_the_union_over_the_cells_own_and_twin_books_and_the_own_books_only_for_the_arm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch, twins=True)
    entry = fx.env.document["families"][0]
    family = family_of(fx, entry)
    assert (family.module, family.books[0]) == ("x1", ("cell", "stale1"))
    built = reader(fx, monkeypatch)
    cover_line = coverage(fx, family, delay=0, books=("cell", "stale1"))
    cover_own = coverage(fx, family, delay=0, books=("cell",))
    cover_arm = coverage(fx, family, delay=1, books=("cell",))
    assert built(entry["lineId"], "1d").held_coin_days == len(cover_line.pairs)
    assert built(entry["armId"], "1d").held_coin_days == len(cover_arm.pairs)
    assert len(cover_line.pairs) != len(cover_arm.pairs)
    assert len(cover_line.pairs) > len(cover_own.pairs)  # a reader that drops the twin books fails
    assert cover_line.rows > len(cover_line.pairs)  # a pair that two cells or two books hold counts once


def test_t150_each_cells_own_first_day_not_the_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    entry = fx.env.document["families"][0]
    family = family_of(fx, entry)
    world = fx.env.world
    assert [world.starts[cell] for cell in family.cells] == list(ks.STARTS)
    day = 3  # the weight rows of a cell with first day 4 start at day 3
    holds: dict[str, set[str]] = {}
    for cell in family.cells:
        days, symbols, weights = fx.written[(family.module, cell, "cell")]
        holds[cell] = {
            symbol
            for d, symbol, weight in zip(days, symbols, weights, strict=True)
            if grid_day(d) == day and weight != 0.0 and day >= world.starts[cell]
        }
    days, symbols, weights = fx.written[(family.module, family.cells[1], "cell")]
    early = {s for d, s, w in zip(days, symbols, weights, strict=True) if grid_day(d) == day and w != 0.0}
    others = holds[family.cells[0]] | holds[family.cells[2]]
    assert early - others  # a coin that only the early rows of the second cell hold (BBBUSDT in this world)
    own = coverage(fx, family, delay=0, own_first=True)
    floor = coverage(fx, family, delay=0, own_first=False)
    assert len(own.pairs) != len(floor.pairs)
    built = reader(fx, monkeypatch)
    assert built(entry["lineId"], "1d").held_coin_days == len(own.pairs)


def test_t151_uncovered_coin_days(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    grid = ks._grid(ks.N_DAYS)
    # (a) one coin of the x1 module loses the settlements from grid[10] to grid[13]: a gap of kind (a), days 9 to 12
    built = reader(fx, monkeypatch, drops={("x1", BBB): (int(grid[10]), int(grid[13]))})
    for entry, family in families_of(fx):
        for delay, record_id in ((0, entry["lineId"]), (1, entry["armId"])):
            series = built(record_id, "1d")
            cover = coverage(fx, family, delay=delay)
            expected = in_window(cover.pairs, 9, 12, (BBB,)) if family.module == "x1" else 0
            assert series.held_coin_days == len(cover.pairs)
            assert series.uncovered_coin_days == expected, record_id
            assert dict(series.uncovered_by_kind) == {"a": expected, "b": 0, "c": 0}, record_id
            assert series.has_series == (expected * 100 <= len(cover.pairs))
            if family.module == "x1":
                assert expected > 0
    # (b) a window wide enough to take the series away: all three coins, days 1 to 29
    wide = {("x1", symbol): (int(grid[2]), int(grid[30])) for symbol in ks.SYMBOLS}
    built = reader(fx, monkeypatch, drops=wide)
    entry, family = families_of(fx)[0]
    cover = coverage(fx, family, delay=0)
    expected = in_window(cover.pairs, 1, 29, tuple(ks.SYMBOLS))
    assert expected * 100 > len(cover.pairs)
    series = built(entry["lineId"], "1d")
    assert series.uncovered_coin_days == expected
    assert series.has_series is False


def test_t152_each_line_uses_its_own_modules_market(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    grid = ks._grid(ks.N_DAYS)
    first, last = int(grid[0]), int(grid[-1]) + DAY_MS
    spans = {
        "x1": {symbol: (int(grid[5]), last) for symbol in ks.SYMBOLS},
        "c1m": {symbol: (first, last) for symbol in ks.SYMBOLS},
    }
    drops = {(module, symbol): (first, int(grid[5])) for module in ("x1", "c1m") for symbol in ks.SYMBOLS}
    built = reader(fx, monkeypatch, spans=spans, drops=drops)
    seen_c1m = 0
    for entry, family in families_of(fx):
        for delay, record_id in ((0, entry["lineId"]), (1, entry["armId"])):
            series = built(record_id, "1d")
            cover = coverage(fx, family, delay=delay)
            if family.module == "x1":
                assert series.uncovered_coin_days == 0, record_id
                continue
            expected = in_window(cover.pairs, 0, 4, tuple(ks.SYMBOLS))
            assert expected > 0
            assert series.uncovered_coin_days == expected, record_id
            assert dict(series.uncovered_by_kind) == {"a": 0, "b": expected, "c": 0}, record_id
            seen_c1m += 1
    assert seen_c1m == 4


def test_t153_the_weighted_uncovered_share(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    grid = ks._grid(ks.N_DAYS)
    entry = fx.env.document["families"][0]
    family = family_of(fx, entry)
    n = len(family.cells)
    cover = coverage(fx, family, delay=0)
    total = sum(cover.absolute.values()) / n
    uncovered = sum(v for (d, s), v in cover.absolute.items() if s == BBB and 9 <= d <= 12) / n
    expected = uncovered / total
    unweighted = in_window(cover.pairs, 9, 12, (BBB,)) / len(cover.pairs)
    assert 0.0 < expected < 1.0 and abs(expected - unweighted) > 1e-6
    # a record never built: the call builds its family first
    built = reader(fx, monkeypatch, drops={("x1", BBB): (int(grid[10]), int(grid[13]))})
    assert built._built == {}
    value = built.weighted_uncovered_share(entry["lineId"])
    assert built._built
    assert 0.0 < value < 1.0 and value == pytest.approx(expected, rel=1e-9)
    assert abs(value - unweighted) > 1e-6
    # no drop: exactly zero. The baseline: zero.
    clean = reader(fx, monkeypatch)
    assert clean.weighted_uncovered_share(entry["lineId"]) == 0.0
    assert clean.weighted_uncovered_share(entry["armId"]) == 0.0
    assert clean.weighted_uncovered_share(k1_seeds.BASELINE_ID) == 0.0


def test_t154a_the_span_attribute_of_each_module_is_the_one_its_own_reader_reads() -> None:
    sources = {
        "x1": inspect.getsource(scan_x1.BookSeries.__init__),
        "c1m": inspect.getsource(scan_c1m.C1mBookSeries.__init__),
        "xs2": inspect.getsource(scan_xs2.XS2BookSeries.__init__),
    }
    assert "market.hour_span" in sources["x1"] and "market.day_span" not in sources["x1"]
    assert "market.day_span" in sources["c1m"] and "market.hour_span" not in sources["c1m"]
    assert "market.hour_span" in sources["xs2"] and "market.day_span" not in sources["xs2"]
    assert scan_k1.SPAN_ATTRIBUTE == {"x1": "hour_span", "c1m": "day_span", "xs2": "hour_span"}


@pytest.mark.parametrize("module", ["x1", "c1m", "xs2"])
def test_t154bc_the_view_copies_the_right_span_and_ties_to_the_study_s_view(
    module: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    days = ks._grid(5)
    kept = days.copy()
    hour_span = {"AAAUSDT": (1, 2)}
    day_span = {"AAAUSDT": (3, 4)}
    loader = fake_loader(days, ["AAAUSDT", "BBBUSDT"], hour_span=hour_span, day_span=day_span)
    patch_loaders(monkeypatch, loader)
    view = scan_k1._module_view(module, {}, {})
    assert dict(view.span) == (day_span if module == "c1m" else hour_span)
    view.days[0] = -5
    assert np.array_equal(days, kept)
    assert view.days.dtype == np.int64
    assert isinstance(view.symbols, tuple) and all(isinstance(s, str) for s in view.symbols)
    assert not hasattr(view, "prepared")
    study_days, study_symbols = k1._market_view(module, {}, {})
    assert np.array_equal(study_days, kept) and study_symbols == view.symbols


def test_t155_the_merged_funding_and_the_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    grid = ks._grid(ks.N_DAYS)
    first, last = int(grid[0]), int(grid[-1]) + DAY_MS
    frame_x1 = funding_frame(first, last)
    frame_c1m = funding_frame(first, last)
    frame_c1m["rate"] = 0.0003
    frame_c1m.loc[3, "intervalHours"] = np.nan
    market = scan_k1.load(fx.env.config, fx.pick.rows[0])
    built = reader(fx, monkeypatch, market=market, frames={("x1", "AAAUSDT"): frame_x1, ("c1m", "AAAUSDT"): frame_c1m})
    assert set(market.funding) == set(ks.SYMBOLS)
    assert market.funding["AAAUSDT"] is frame_x1  # the first module of the document's order wins
    assert scan.funding_flags(market.funding["AAAUSDT"]) == {"noInterval": 0, "tooClose": 0}
    entries = fx.env.document["families"]
    x1_line = next(e["lineId"] for e in entries if e["module"] == "x1")
    c1m_line = next(e["lineId"] for e in entries if e["module"] == "c1m")
    c1m_series = built(c1m_line, "1d")
    assert "AAAUSDT" in c1m_series.coins
    assert c1m_series.funding_flags["AAAUSDT"]["noInterval"] == 1
    assert dict(built(x1_line, "1d").funding_flags) == {}


# T156 to T158: the scan end to end, without a registry entry


def test_t156_evaluate_run_on_the_real_small_k1_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    spec = k1_spec(fx.env.document)
    monkeypatch.setattr(scan, "RESAMPLES", FAST_RESAMPLES)
    monkeypatch.setattr(scan_k1, "_module_view", stub_views())
    evaluation = scan.evaluate_run(
        fx.env.out, spec, fx.pick, trials=9, program_count=4500, listed_before=set(), closed=[]
    )
    lines, _, _ = line_ids(fx)
    assert list(evaluation.outcomes) == lines
    for entry, family in families_of(fx):
        outcome = evaluation.outcomes[entry["lineId"]]
        assert outcome.status == "eligible", (outcome.status, outcome.reason)
        line_start = ks.hand_line(fx.env.world, family.cells)[0]
        assert outcome.series["days"] == ks.N_DAYS - line_start
        assert outcome.series["heldCoinDays"] == len(coverage(fx, family, delay=0).pairs)
        assert outcome.arm_series
        assert outcome.baseline_series["days"] == ks.N_DAYS
        assert outcome.items[5].outcome in ("pass", "fail")
    assert set(evaluation.funding_checks) == set(ks.SYMBOLS)
    for counts in evaluation.funding_checks.values():
        assert counts == {"noInterval": 0, "tooClose": 0}
    assert "k1_combinations" in scan.STUDIES


def complete_run_logs(root: Path) -> None:
    """Give the hand-made rows of the component runs the fields `runlog._load_logs` requires (`time`, `configurations`,
    the two flags, and for an intent the context of the rows of its run). The rows of the K1 run itself are the
    runner's and are left as they are. The world of the study test file writes only what its own readers need."""
    runs = [json.loads(line) for line in (root / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    intents = [json.loads(line) for line in (root / "intents.jsonl").read_text(encoding="utf-8").splitlines()]
    context: dict[str, Mapping[str, Any]] = {}
    completed: dict[str, list[dict[str, Any]]] = {}
    for row in runs:
        if "time" not in row:
            row.update({"time": "2026-12-01T00:00:00Z", "configurations": 1})
            row.update({"include_holdout_a": False, "include_lockbox": False})
            completed.setdefault(str(row["runId"]), []).append(row)
        context.setdefault(str(row["runId"]), row)
    for run_id, rows in completed.items():
        # `result.json` of a run repeats the rows of the log, and the scan's `verify_artifacts` compares the two.
        (result,) = (root / "runs").glob(f"*/{run_id}/result.json")
        payload = json.loads(result.read_text(encoding="utf-8"))
        payload["rows"] = rows
        result.write_text(json.dumps(payload), encoding="utf-8")
    for line in intents:
        if "time" not in line:
            base = context[str(line["runId"])]
            line.update({key: base[key] for key in ("configHash", "commit", "datasets", "include_holdout_a")})
            line.update({"include_lockbox": base["include_lockbox"], "time": base["time"]})
    (root / "runs.jsonl").write_text("".join(json.dumps(row) + "\n" for row in runs), encoding="utf-8")
    (root / "intents.jsonl").write_text("".join(json.dumps(line) + "\n" for line in intents), encoding="utf-8")


def test_t157_run_scan_with_the_registry_patched_for_the_length_of_the_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    spec = k1_spec(fx.env.document)
    # The whole registry plus K1, never K1 alone: the loader reads the components' registry keys at call time.
    monkeypatch.setattr(scan, "STUDIES", {**scan.STUDIES, "k1_combinations": spec})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {})
    monkeypatch.setattr(scan, "RESAMPLES", FAST_RESAMPLES)
    monkeypatch.setattr(scan_k1, "_module_view", stub_views())
    target = tmp_path / "scan-out"
    shutil.copytree(fx.env.out, target)
    complete_run_logs(target)
    scan.check_registry_counts({"k1_combinations": spec})
    assert len(spec.charged_ids) == spec.planned_cells == 9
    json_path, md_path = scan.run_scan(
        target, "k1_combinations", 4500, now=lambda: datetime(2026, 12, 12, 6, tzinfo=UTC)
    )
    assert json_path.is_file() and md_path.is_file()
    (pick,) = scan.complete_runs(target, k1.LOGGED_NAME)
    assert pick.planned_ids == spec.charged_ids


def test_t158_the_scan_stops_on_a_changed_k1_file_before_any_market_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    spec = k1_spec(fx.env.document)
    target = tmp_path / "scan-out"
    shutil.copytree(fx.env.out, target)
    (pick,) = scan.complete_runs(target, k1.LOGGED_NAME)
    run_dir = target / "runs" / k1.LOGGED_NAME / pick.run_id
    with (run_dir / k1.DAILY_FILE).open("ab") as handle:
        handle.write(b"x")
    monkeypatch.setattr(scan_k1, "_module_view", ks.boom)
    refused(
        lambda: scan.evaluate_run(target, spec, pick, trials=9, program_count=4500, listed_before=set(), closed=[]),
        match=r"artifact daily\.parquet of run .* does not match its hash in result\.json",
    )


# T159 and T160: the real view and the span guard


@pytest.mark.parametrize("name", ["real_x1", "real_c1m", "real_xs2"])
def test_t159_the_real_module_view_on_the_three_real_small_component_runs(
    name: str, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    real: ks.RealRun = request.getfixturevalue(name)
    spec = scan.STUDIES[ks.REGISTRY[real.module]]
    (pick,) = [p for p in scan.complete_runs(real.out, spec.logged_name) if p.run_id == real.run_id]
    config = spec.config_of(real.run_dir)
    real.patch(monkeypatch)
    view = scan_k1._module_view(real.module, config, pick.rows[0])
    assert view.days.dtype == np.int64 and np.array_equal(view.days, real.panel.days)
    assert view.symbols == tuple(real.panel.symbols)
    study_days, study_symbols = k1._market_view(real.module, config, pick.rows[0])
    assert np.array_equal(study_days, view.days) and study_symbols == view.symbols
    for key, frame in view.funding.items():
        assert isinstance(key, str) and isinstance(frame, pd.DataFrame)
        assert {"time", "intervalHours"} <= set(frame.columns)
    for key, pair in view.span.items():
        assert isinstance(key, str)
        first, last = pair
        assert isinstance(first, int | np.integer) and isinstance(last, int | np.integer) and first < last
    assert not hasattr(view, "prepared")
    # Section 15.1 item 12 of the brief: every panel symbol has a reference span. Not weakened if it fails.
    assert [s for s in view.symbols if s not in view.span] == []


def test_t160_the_span_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = make_fx(tmp_path, monkeypatch)
    lines, _, _ = line_ids(fx)
    entries = fx.env.document["families"]
    x1_line = next(e["lineId"] for e in entries if e["module"] == "x1")
    c1m_lines = [e["lineId"] for e in entries if e["module"] == "c1m"]
    clean = reader(fx, monkeypatch)
    assert BBB in clean(x1_line, "1d").coins
    grid = ks._grid(ks.N_DAYS)
    first, last = int(grid[0]), int(grid[-1]) + DAY_MS
    spans = {"x1": {symbol: (first, last) for symbol in ks.SYMBOLS if symbol != BBB}}
    guarded = reader(fx, monkeypatch, spans=spans)  # the guard is not at construction
    wanted = f"reconstruction: x1: no reference bars for {BBB}"
    refused(functools.partial(guarded, x1_line, "1d"), equal=wanted)
    refused(functools.partial(guarded.weighted_uncovered_share, x1_line), equal=wanted)
    for record_id in c1m_lines:
        assert isinstance(guarded(record_id, "1d"), scan.SeriesBuild)
    assert "_gaps_of" in vars(scan_k1.K1BookSeries)
    assert lines
    # the module named in the refusal is the module of the family being built (`_use` sets it)
    c1m_spans = {"c1m": {symbol: (first, last) for symbol in ks.SYMBOLS if symbol != BBB}}
    assert BBB in clean(c1m_lines[0], "1d").coins
    refused(
        functools.partial(reader(fx, monkeypatch, spans=c1m_spans), c1m_lines[0], "1d"),
        equal=f"reconstruction: c1m: no reference bars for {BBB}",
    )
