"""Tests for the preflight, the timing command and the command line of the K1 study (build brief 33f3, section 10).

SANDBOX, exploration, no claim. The file builds on the helpers of the core test file (`test_sandbox_k1_study`, imported
flat as `kt`): the synthetic world, the K1 environment, the `refused` helper and the seeds. Seeds: this file has no seed
literal of its own and builds no generator. The timing seed is patched to `kt.X1_MODULE_SEED` for the whole module by
the autouse fixture `seeds`, and a test that ties the timing figures to `score_family` patches it to
`kt.K1_MODULE_SEED` for its own duration. None of those values is in `k1_seeds.RESERVED_SEEDS`, and no test runs the
timing command on the real timing seed. No test makes a registered run and none reads a component run or a pull.

The numbering continues from the artifacts test file, whose last test is T83. Group I holds T84 to T88, Group J (the
preflight) T89 to T98, Group K (the timing world) T99 to T105, Group L (the run and its lines) T106 to T112, Group M
(the formulas) T113 to T118 and Group N (the existing guards) T119 and T120.
"""

from __future__ import annotations

import ast
import contextlib
import copy
import dataclasses
import hashlib
import inspect
import io
import json
import math
import re
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pytest
import test_sandbox_k1_study as kt

from sandbox import (
    EXPLORE_END_MS,
    book,
    c1m_declaration,
    k1_components,
    k1_declaration,
    k1_seeds,
    runner,
    x1_cells,
    x1_declaration,
    xs2_declaration,
)
from sandbox.bars import DAY_MS
from sandbox.studies import k1_combinations as k1

# Draw counts of the small runs, different from each other so that a swap shows (the module's own defaults are far
# larger and are not used here).
RESAMPLES = 100
SIGN_DRAWS = 120
HEADER = (
    "SANDBOX, exploration, no claim. Preflight of the K1 study: counts, hashes, days and seconds, no return and no "
    "figure of a line."
)
REBUILD_LINE = (
    r"rebuild seconds \d+\.\d\d \(declaration rebuilt from the real runs: the first binding of every artifact, the "
    r"fingerprints, the market views, the code digest\)"
)
DAILY_COLUMNS = ("day", "gross", "cost", "funding", "netExFunding", "net", "testedGross", "testedNet", "held")
TIMING_PREFIXES = (
    "timing world:",
    "world build:",
    "binding:",
    "store open:",
    "sign matrix:",
    "family dailies:",
    "family weights:",
    "draws:",
    "artifacts:",
    "peak memory:",
    "largest case:",
    "whole run terms:",
    "whole run at this rate:",
    "artifacts of the whole run at this rate:",
)


@pytest.fixture(scope="module", autouse=True)
def seeds() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        kt.apply_seeds(patch)
        patch.setattr(k1_seeds, "STUDY_TIMING_SEED", kt.X1_MODULE_SEED)
        yield


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    k1._STATE.clear()
    yield
    k1._STATE.clear()


# Helpers


def _new_record() -> dict[str, Any]:
    return {"rng": [], "signs": [], "boot": [], "project": [], "write": [], "hash": [], "stores": 0}


def _timing_patches(patch: pytest.MonkeyPatch, record: dict[str, Any]) -> None:
    """The patches of a timing run: the draw counts, recording wrappers that call through, and `kt.boom` on every
    function that would read a real component run, a market or a pull."""
    patch.setattr(x1_declaration, "NULL_RESAMPLES", RESAMPLES)
    patch.setattr(x1_declaration, "SIGN_DRAWS", SIGN_DRAWS)
    real_rng = book.cell_rng
    real_signs = x1_cells.sign_matrix
    real_boot = book.bootstrap_indices
    real_project = k1.project_run
    real_write = k1.write_artifacts
    real_hash = k1.r4_data.sha256_file
    real_init = k1_components.ComponentStore.__init__

    def recording_rng(seed: int, ident: str) -> Any:
        record["rng"].append((seed, ident))
        return real_rng(seed, ident)

    def recording_signs(*args: Any, **kwargs: Any) -> Any:
        seed = args[1] if len(args) > 1 else kwargs["sign_seed"]
        draws = args[2] if len(args) > 2 else kwargs["draws"]
        record["signs"].append((seed, draws))
        return real_signs(*args, **kwargs)

    def recording_boot(*args: Any, **kwargs: Any) -> Any:
        record["boot"].append(args[1] if len(args) > 1 else kwargs["n_resamples"])
        return real_boot(*args, **kwargs)

    def recording_project(**kwargs: Any) -> Any:
        result = real_project(**kwargs)
        record["project"].append((kwargs, result))
        return result

    def recording_write(scored: Any, run_dir: Path, *, keep: bool = True) -> Any:
        record["write"].append(keep)
        return real_write(scored, run_dir, keep=keep)

    def recording_hash(path: Any) -> Any:
        record["hash"].append(Path(path))
        return real_hash(path)

    def recording_init(self: Any, *args: Any, **kwargs: Any) -> None:
        record["stores"] += 1
        real_init(self, *args, **kwargs)

    patch.setattr(book, "cell_rng", recording_rng)
    patch.setattr(x1_cells, "sign_matrix", recording_signs)
    patch.setattr(book, "bootstrap_indices", recording_boot)
    patch.setattr(k1, "project_run", recording_project)
    patch.setattr(k1, "write_artifacts", recording_write)
    patch.setattr(k1.r4_data, "sha256_file", recording_hash)
    patch.setattr(k1_components.ComponentStore, "__init__", recording_init)
    patch.setattr(k1, "_open_store", kt.boom)
    patch.setattr(k1_components, "bind_run", kt.boom)
    patch.setattr(k1_components, "check_hashes", kt.boom)
    patch.setattr(k1, "_market_view", kt.boom)
    patch.setattr(k1, "rebuild_check", kt.boom)
    patch.setattr(runner, "fingerprint", kt.boom)


@dataclasses.dataclass(frozen=True)
class SmallRun:
    lines: list[str]
    out: str
    err: str
    code: int
    record: dict[str, Any]
    folder: Path


@pytest.fixture(scope="module")
def small_run(tmp_path_factory: pytest.TempPathFactory, seeds: None) -> SmallRun:
    """One timing run of 3 cells, 60 days and 20 coins, made once (the fixture `seeds` is named so that the seed patch
    is in place first). Every patch ends before the fixture returns."""
    folder = tmp_path_factory.mktemp("k1-timing") / "out"
    record = _new_record()
    lines: list[str] = []
    out, err = io.StringIO(), io.StringIO()
    with pytest.MonkeyPatch.context() as patch:
        _timing_patches(patch, record)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = k1.run_timing(folder, 3, 60, 20, lines.append)
    return SmallRun(lines=lines, out=out.getvalue(), err=err.getvalue(), code=code, record=record, folder=folder)


def _snapshot(root: Path) -> dict[str, int]:
    return {str(path.relative_to(root)): path.stat().st_size for path in sorted(root.rglob("*")) if path.is_file()}


def _write_config(env: kt.Env, config: dict[str, Any] | None = None) -> Path:
    path = env.root / "preflight-config.json"
    path.write_text(json.dumps(env.config if config is None else config), encoding="utf-8")
    return path


def _preflight(
    env: kt.Env, monkeypatch: pytest.MonkeyPatch, config: dict[str, Any] | None = None
) -> tuple[int, list[str]]:
    monkeypatch.setattr(runner, "read_commit", lambda: kt.COMMIT)
    path = _write_config(env, config)
    lines: list[str] = []
    code = k1.run_preflight(str(path), str(env.out), lines.append)
    return code, lines


def _families_of(env: kt.Env) -> list[tuple[str, k1_components.Family]]:
    """Every family of the environment, in the order of the document's modules and the module's own order."""
    return [
        (item["module"], family) for item in env.document["modules"] for family in env.world.families[item["module"]]
    ]


def _family_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("family ")]


def _sha_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fake_world(days: int, coins: int) -> k1.TimingWorld:
    """A `TimingWorld` made by hand for the formulas of `project_run`: 10 cells, 30 books, no file."""
    return k1.TimingWorld(
        family=types.SimpleNamespace(n=10),  # type: ignore[arg-type]
        entry={},
        grid=np.zeros(days, dtype=np.int64),
        symbols=tuple(f"S{j:04d}USDT" for j in range(coins)),
        folder=Path("."),
        files=(Path("daily"), Path("weights")),
        rows=0,
        books=30,
        file_bytes=0,
        seconds=0.0,
    )


PHASES = {"dailies0": 1.0, "dailies1": 1.0, "weights0": 3.0, "weights1": 1.0, "draws": 2.0}
SCALE = k1.RunScale(2, 20, 60, 4, 5)


def _project(world: k1.TimingWorld, hash_rate: float = 1e9) -> k1.Projection:
    return k1.project_run(
        world=world,
        scale=SCALE,
        phases=PHASES,
        store_open=0.5,
        sign_matrix=4.0,
        artifacts=1.5,
        artifact_bytes=1000,
        hash_rate=hash_rate,
    )


# Group I: names and commands


def test_84_the_new_public_names() -> None:
    expected = {
        k1.largest_case: (),
        k1.timing_world: ("out", "n_cells", "n_days", "n_coins"),
        k1.timing_family: ("world", "store", "signs", "blocks", "draws"),
        k1.project_run: (
            "world",
            "scale",
            "phases",
            "store_open",
            "sign_matrix",
            "artifacts",
            "artifact_bytes",
            "hash_rate",
        ),
        k1.run_preflight: ("config_path", "out_root", "write"),
        k1.run_timing: ("out", "n_cells", "n_days", "n_coins", "write"),
        k1.build_parser: (),
        k1.main: ("argv",),
    }
    for function, names in expected.items():
        parameters = inspect.signature(function).parameters
        assert tuple(parameters) == names, function.__name__
        defaults = {name for name, parameter in parameters.items() if parameter.default is not inspect.Parameter.empty}
        assert defaults == ({"argv"} if function is k1.main else set()), function.__name__
    assert inspect.signature(k1.main).parameters["argv"].default is None
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for parameter in inspect.signature(k1.project_run).parameters.values()
    )
    args = k1.build_parser().parse_args(["--timing"])
    assert (args.cells, args.days, args.coins) == (k1.TIMING_CELLS, k1.REAL_DAYS, k1.TIMING_COINS)
    for name in k1.__all__:
        obj = getattr(k1, name)
        if inspect.isfunction(obj):
            assert not {"seed", "rng", "generator"} & set(inspect.signature(obj).parameters), name


def test_85_the_constants_tie_to_the_components_and_the_declarations() -> None:
    components = k1._components()
    assert k1.SIZE_LIMIT_BYTES == components.x1.SIZE_LIMIT_BYTES
    assert k1.REAL_DAYS == components.x1.REAL_DAYS
    assert k1.BINDS_PER_RUN == 2
    assert (k1.TIMING_MIN_CELLS, k1.TIMING_MIN_DAYS, k1.TIMING_MIN_COINS) == (2, 40, 10)
    assert components.EXPECTED_N["x1"] % k1.TIMING_CELLS == 0
    assert (k1.TIMING_CELLS, k1.TIMING_COINS) == (14, 400)
    assert k1.COMPONENT_BYTES == 32 * 10**9
    largest_universe = max(
        max(x1_declaration.UNIVERSES), max(c1m_declaration.UNIVERSES), max(xs2_declaration.UNIVERSES)
    )
    assert k1._held_per_day(k1.TIMING_COINS) >= largest_universe
    assert k1._held_per_day(10) == 4
    assert k1._held_per_day(3) == 2
    assert (EXPLORE_END_MS - kt.DAY0) // DAY_MS == k1.REAL_DAYS


def test_86_the_option_names(capsys: pytest.CaptureFixture[str]) -> None:
    parser = k1.build_parser()
    # CHOICE: argparse has no public listing of its option strings, so the private list of actions is read.
    options = {option for action in parser._actions for option in action.option_strings}
    assert options == {
        "-h",
        "--help",
        "--preflight",
        "--timing",
        "--config",
        "--out-root",
        "--out",
        "--cells",
        "--days",
        "--coins",
    }
    for option in options:
        assert not any(word in option.lower() for word in ("seal", "explore", "seed", "draw", "worker", "sign")), option
    for argv in ([], ["--preflight", "--timing"]):
        with pytest.raises(SystemExit) as info:
            parser.parse_args(argv)
        assert info.value.code == 2
    capsys.readouterr()


def test_87_the_main_block_and_no_import_inside_a_function() -> None:
    source = Path(k1.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    last = tree.body[-1]
    assert isinstance(last, ast.If)
    test = last.test
    assert isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"
    assert len(test.comparators) == 1 and isinstance(test.comparators[0], ast.Constant)
    assert test.comparators[0].value == "__main__"
    assert len(last.body) == 2
    statement, raised = last.body
    assert isinstance(statement, ast.ImportFrom) and statement.level == 0
    assert statement.module == "sandbox.studies" and [item.name for item in statement.names] == ["k1_combinations"]
    assert isinstance(raised, ast.Raise) and isinstance(raised.exc, ast.Call)
    assert isinstance(raised.exc.func, ast.Name) and raised.exc.func.id == "SystemExit"
    (argument,) = raised.exc.args
    assert isinstance(argument, ast.Call) and isinstance(argument.func, ast.Attribute)
    assert argument.func.attr == "main"
    assert isinstance(argument.func.value, ast.Name) and argument.func.value.id == "k1_combinations"
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            assert not [n for n in ast.walk(node) if isinstance(n, ast.Import | ast.ImportFrom)], node.name


def test_88_bad_input_is_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["--preflight"], ["--preflight", "--config", str(tmp_path / "c.json")], ["--timing"]):
        with pytest.raises(SystemExit) as info:
            k1.main(argv)
        assert info.value.code == 2, argv
    capsys.readouterr()
    not_a_mapping = tmp_path / "list.json"
    not_a_mapping.write_text("[1, 2]", encoding="utf-8")
    full = tmp_path / "full"
    full.mkdir()
    (full / "kept").write_text("x", encoding="utf-8")
    cases = [
        ["--preflight", "--config", str(tmp_path / "missing.json"), "--out-root", str(tmp_path)],
        ["--preflight", "--config", str(not_a_mapping), "--out-root", str(tmp_path)],
        ["--timing", "--out", str(tmp_path / "o1"), "--cells", "1"],
        ["--timing", "--out", str(tmp_path / "o2"), "--cells", "281"],
        ["--timing", "--out", str(tmp_path / "o3"), "--days", "39"],
        ["--timing", "--out", str(tmp_path / "o4"), "--coins", "9"],
        ["--timing", "--out", str(full)],
    ]
    for argv in cases:
        assert k1.main(argv) == 2, argv
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("bad input: "), captured.err
        text = captured.err.replace(str(tmp_path), "")
        for seed in (*kt.TEST_SEEDS, k1_seeds.STUDY_TIMING_SEED):
            assert str(seed) not in text, argv
    assert [path.name for path in full.iterdir()] == ["kept"]


# Group J: the preflight


def test_89_a_good_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env = kt.make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "read_commit", lambda: kt.COMMIT)
    path = _write_config(env)
    assert not k1._STATE
    before = _snapshot(env.root)
    capsys.readouterr()
    lines: list[str] = []
    code = k1.run_preflight(str(path), str(env.out), lines.append)
    assert code == 0
    assert lines[0] == HEADER
    assert lines[1] == "config declarationHash matches"
    # CHOICE: `_output_lines` is a private name of the declaration module, read because the brief orders the status
    # lines to be the very text of the declaration command.
    block = k1_declaration._output_lines(env.document, env.declaration_hash)
    assert lines[2 : 2 + len(block)] == block
    rest = lines[2 + len(block) :]
    modules = env.document["modules"]
    head = ["kept xs2 signals none"]
    head += [
        f"module {item['module']} run {item['runId']} commit {item['commit']} config {item['configHash']}"
        for item in modules
    ]
    head += [
        f"artifact {item['module']} {artifact['path']} {artifact['sha256']}"
        for item in modules
        for artifact in item["artifacts"]
    ]
    assert rest[: len(head)] == head
    rest = rest[len(head) :]
    assert rest[0] == f"planned rows {2 * len(env.document['families']) + 1}"
    assert rest[1] == f"families declared {len(env.document['families'])}"
    rest = rest[2:]
    position = 0
    for item in modules:
        module = item["module"]
        found = re.fullmatch(rf"bound {module} artifact_bytes (\d+) seconds \d+\.\d\d", rest[position])
        assert found is not None, rest[position]
        run_dir = env.world.info[module]["run_dir"]
        assert int(found.group(1)) == sum((run_dir / artifact["path"]).stat().st_size for artifact in item["artifacts"])
        assert rest[position + 1] == f"symbols {module} {len(kt.SYMBOLS)}"
        position += 2
        for family in env.world.families[module]:
            entry = next(
                one
                for one in env.document["families"]
                if (one["module"], one["signal"], one["direction"]) == (module, family.signal, family.direction)
            )
            expected = (
                f"family {module} {family.signal} {family.direction} cells {family.n} "
                f"with_figure_declared {entry['withFigure']} with_figure_stored {entry['withFigure']} equal"
            )
            assert rest[position] == expected
            position += 1
        assert re.fullmatch(rf"families {module} seconds \d+\.\d\d", rest[position]), rest[position]
        position += 1
    assert re.fullmatch(REBUILD_LINE, rest[position]), rest[position]
    assert position == len(rest) - 1
    assert len([line for line in lines if line.startswith("module ")]) == len(modules)
    assert len([line for line in lines if line.startswith("artifact ")]) == sum(
        len(item["artifacts"]) for item in modules
    )
    assert len(_family_lines(lines)) == len(env.document["families"])
    assert not k1._STATE
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    assert _snapshot(env.root) == before


def test_90_the_preflight_prints_counts_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = kt.make_env(tmp_path, monkeypatch)
    code, lines = _preflight(env, monkeypatch)
    assert code == 0
    ids = [family.line_id(delay) for _, family in _families_of(env) for delay in (0, 1)]
    for line in lines:
        for symbol in kt.SYMBOLS:
            assert symbol not in line, line
        assert "pSign" not in line and "tested" not in line, line
        for ident in ids:
            assert ident not in line, line
        numbers = re.findall(r"\d+\.\d+", line)
        if line.startswith(("rebuild seconds", "bound ", "families ")):
            assert all(re.fullmatch(r"\d+\.\d\d", number) for number in numbers), line
        else:
            assert not numbers, line


def test_91_the_study_s_own_checks_are_the_ones_called(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = kt.make_env(tmp_path, monkeypatch, kept=kt.KEPT_TWO)
    events: list[tuple[Any, ...]] = []
    real_rebuild = k1.rebuild_check
    real_planned = k1._planned_rows
    real_open = k1._open_store
    real_entry = k1._check_entry
    real_families = k1_components.families
    real_dailies = k1_components.family_dailies
    real_weights = k1_components.family_weights

    def rebuild(*args: Any, **kwargs: Any) -> Any:
        events.append(("rebuild_check",))
        return real_rebuild(*args, **kwargs)

    def planned(*args: Any, **kwargs: Any) -> Any:
        events.append(("planned_rows",))
        return real_planned(*args, **kwargs)

    def opened(root: Any, module_entry: Any) -> Any:
        events.append(("open_store", module_entry["module"]))
        return real_open(root, module_entry)

    def check_entry(family: Any, entry: Any) -> Any:
        events.append(("check_entry", family.line_id(0)))
        return real_entry(family, entry)

    def families(module: str, **kwargs: Any) -> Any:
        events.append(("families", module, kwargs.get("xs2_signals")))
        return real_families(module, **kwargs)

    def dailies(store: Any, family: Any, grid: Any, **kwargs: Any) -> Any:
        events.append(("dailies", family.line_id(0), kwargs["delay"]))
        return real_dailies(store, family, grid, **kwargs)

    def weights(store: Any, family: Any, daily: Any, grid: Any, symbols: Any, **kwargs: Any) -> Any:
        events.append(("weights", family.line_id(0), kwargs["delay"], kwargs["line_start"], tuple(symbols)))
        return real_weights(store, family, daily, grid, symbols, **kwargs)

    monkeypatch.setattr(k1, "rebuild_check", rebuild)
    monkeypatch.setattr(k1, "_planned_rows", planned)
    monkeypatch.setattr(k1, "_open_store", opened)
    monkeypatch.setattr(k1, "_check_entry", check_entry)
    monkeypatch.setattr(k1_components, "families", families)
    monkeypatch.setattr(k1_components, "family_dailies", dailies)
    monkeypatch.setattr(k1_components, "family_weights", weights)
    for owner, name in (
        (k1, "score_family"),
        (k1, "score_run"),
        (book, "cell_rng"),
        (x1_cells, "sign_matrix"),
    ):
        monkeypatch.setattr(owner, name, kt.boom)
    code, lines = _preflight(env, monkeypatch)
    assert code == 0, lines
    modules = [item["module"] for item in env.document["modules"]]
    assert modules == ["x1", "c1m", "xs2"]
    assert len([event for event in events if event[0] == "rebuild_check"]) == 1
    assert len([event for event in events if event[0] == "planned_rows"]) == 1
    assert [event[1] for event in events if event[0] == "open_store"] == modules
    pairs = _families_of(env)
    assert [event[1] for event in events if event[0] == "check_entry"] == [family.line_id(0) for _, family in pairs]
    for module in modules:
        passed = [event[2] for event in events if event[0] == "families" and event[1] == module]
        expected = tuple(env.kept) if module == "xs2" else None
        assert len(passed) == 2, module
        assert all((None if one is None else tuple(one)) == expected for one in passed), module
    reads = [event for event in events if event[0] in ("dailies", "weights")]
    expected_reads = []
    for _, family in pairs:
        ident = family.line_id(0)
        expected_reads += [("dailies", ident, 0), ("dailies", ident, 1), ("weights", ident, 0), ("weights", ident, 1)]
    assert [event[:3] for event in reads] == expected_reads
    weight_events = [event for event in reads if event[0] == "weights"]
    for zero, one in zip(weight_events[0::2], weight_events[1::2], strict=True):
        assert zero[3] == one[3]
    assert all(event[4] == kt.SYMBOLS for event in weight_events)


def test_92_the_order_of_the_families(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = kt.make_env(tmp_path, monkeypatch, kept=kt.KEPT_TWO)
    code, lines = _preflight(env, monkeypatch)
    assert code == 0
    kept = env.document["xs2"]["keptSignals"]
    assert len(kept) == 2 and f"kept xs2 signals {','.join(kept)}" in lines
    printed = [tuple(line.split()[1:4]) for line in _family_lines(lines)]
    rebuilt = k1.rebuild_check(env.context)
    declared = [(family.module, family.signal, family.direction) for family, _ in k1._declared_families(rebuilt)]
    recorded: list[tuple[str, str, str]] = []
    real = k1.score_family

    def recording(store: Any, family: Any, *args: Any, **kwargs: Any) -> Any:
        recorded.append((family.module, family.signal, family.direction))
        return real(store, family, *args, **kwargs)

    monkeypatch.setattr(k1, "score_family", recording)
    k1.score_run(env.context, rebuilt)
    assert printed == declared == recorded
    assert len(printed) == len(env.document["families"])


def test_93_a_wrong_hash_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = kt.make_env(tmp_path, monkeypatch)
    config = copy.deepcopy(env.config)
    config["declarationHash"] = kt.HEX_B
    assert config["declarationHash"] != env.declaration_hash
    code, lines = _preflight(env, monkeypatch, config)
    assert code == 1
    expected = kt.refused(k1.rebuild_check, kt.make_context(config, env.out), root=tmp_path)
    assert "declaration file hash differs" in expected
    assert lines[-1] == f"refused: {expected}"
    assert lines == [lines[-1]]
    assert not [line for line in lines if line.startswith(("family", "bound", "rebuild seconds"))]
    kt.check_plain(lines[-1], tmp_path)


def test_94_the_with_figure_check_ties_to_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = kt.fake_family("x1", kt.SIGNAL["x1"], "mom", len(kt.STARTS))

    def expected_text(env: kt.Env, root: Path, match: str) -> str:
        """The text that `score_family` raises on the same environment and family."""
        rebuilt = k1.rebuild_check(env.context)
        signs, blocks = kt.sign_pair(rebuilt)
        _, store = k1._open_store(env.out, env.document["modules"][0])
        family = env.world.families["x1"][0]
        with monkeypatch.context() as inner:
            inner.setattr(book, "cell_rng", kt.boom)
            return kt.refused(
                k1.score_family,
                store,
                family,
                env.document["families"][0],
                rebuilt.grid,
                kt.SYMBOLS,
                signs,
                blocks,
                draws=kt.DRAWS,
                root=root,
                match=match,
            )

    # (a) every cell of the first family is shorter than book.MIN_STAT_DAYS (the plant of T42)
    short_dir = tmp_path / "short"
    short_dir.mkdir()
    env = kt.make_env(short_dir, monkeypatch, short_cells=first.cells)
    code, lines = _preflight(env, monkeypatch)
    text = expected_text(
        env, tmp_path, f"^family with-figure count differs from the declaration: {re.escape(first.line_id(0))}$"
    )
    family_lines = _family_lines(lines)
    assert code == 1 and len(family_lines) == len(env.document["families"])
    assert family_lines[0] == f"family x1 {first.signal} {first.direction} refused: {text}"
    assert all(line.endswith(" equal") for line in family_lines[1:])
    # (b) the delay-0 cells have row groups and the arms have none (the other plant of T42)
    arm_dir = tmp_path / "arms"
    arm_dir.mkdir()
    env = kt.make_env(arm_dir, monkeypatch, arms=False)
    code, lines = _preflight(env, monkeypatch)
    text = expected_text(env, tmp_path, f"^arm has no figure: {re.escape(first.line_id(1))}$")
    family_lines = _family_lines(lines)
    assert code == 1 and len(family_lines) == len(env.document["families"])
    assert family_lines[0] == f"family x1 {first.signal} {first.direction} refused: {text}"
    assert all(" refused: arm has no figure: " in line for line in family_lines)
    assert len([line for line in lines if line.startswith("families ")]) == len(env.document["modules"]) + 1
    # (c) one cell has a row group that fails the figure rule: the declaration counts it and the loader does not
    one_dir = tmp_path / "one"
    one_dir.mkdir()
    env = kt.make_env(one_dir, monkeypatch, short_cells=(first.cells[1],))
    code, lines = _preflight(env, monkeypatch)
    declared = env.document["families"][0]["withFigure"]
    assert declared == len(kt.STARTS)
    family_lines = _family_lines(lines)
    assert code == 1
    assert family_lines[0] == (
        f"family x1 {first.signal} {first.direction} cells {first.n} "
        f"with_figure_declared {declared} with_figure_stored {declared - 1} DIFFERS"
    )
    assert all(line.endswith(" equal") for line in family_lines[1:])


def test_94b_the_arm_start_check_and_the_weight_reads_are_the_run_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shifted_dir = tmp_path / "shifted"
    shifted_dir.mkdir()
    env = kt.make_env(shifted_dir, monkeypatch)
    real = k1_components.family_weights

    def shifted(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        if kwargs["delay"] == 1:
            return dataclasses.replace(out, line_start=out.line_start + 1)
        return out

    monkeypatch.setattr(k1_components, "family_weights", shifted)
    code, lines = _preflight(env, monkeypatch)
    expected = [
        f"family {module} {family.signal} {family.direction} refused: arm start differs from its line start: "
        f"{family.line_id(0)}"
        for module, family in _families_of(env)
    ]
    assert code == 1
    assert _family_lines(lines) == expected
    assert len([line for line in lines if re.fullmatch(r"families \w+ seconds \d+\.\d\d", line)]) == len(
        env.document["modules"]
    )
    monkeypatch.setattr(k1_components, "family_weights", real)
    record_dir = tmp_path / "record"
    record_dir.mkdir()
    env = kt.make_env(record_dir, monkeypatch)
    seen: list[tuple[str, int]] = []
    real = k1_components.family_weights

    def recording(store: Any, family: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append((family.line_id(0), kwargs["delay"]))
        return real(store, family, *args, **kwargs)

    monkeypatch.setattr(k1_components, "family_weights", recording)
    code, lines = _preflight(env, monkeypatch)
    assert code == 0, lines
    order = [(family.line_id(0), delay) for _, family in _families_of(env) for delay in (0, 1)]
    assert seen == order


def test_94c_a_differing_count_is_not_replaced_by_a_later_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The plant of T94 (c) (one cell fails the figure rule) and the plant of T94b (a) (every delay-1 weight read gives
    # another line start) together: the family whose counts differ prints DIFFERS and reads no weights, every other
    # family is refused by the arm-start check.
    first = kt.fake_family("x1", kt.SIGNAL["x1"], "mom", len(kt.STARTS))
    env = kt.make_env(tmp_path, monkeypatch, short_cells=(first.cells[1],))
    real = k1_components.family_weights
    seen: list[str] = []

    def shifted(store: Any, family: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(family.line_id(0))
        out = real(store, family, *args, **kwargs)
        if kwargs["delay"] == 1:
            return dataclasses.replace(out, line_start=out.line_start + 1)
        return out

    monkeypatch.setattr(k1_components, "family_weights", shifted)
    code, lines = _preflight(env, monkeypatch)
    declared = env.document["families"][0]["withFigure"]
    family_lines = _family_lines(lines)
    assert code == 1
    assert family_lines[0] == (
        f"family x1 {first.signal} {first.direction} cells {first.n} "
        f"with_figure_declared {declared} with_figure_stored {declared - 1} DIFFERS"
    )
    expected = [
        f"family {module} {family.signal} {family.direction} refused: arm start differs from its line start: "
        f"{family.line_id(0)}"
        for module, family in _families_of(env)[1:]
    ]
    assert family_lines[1:] == expected
    assert first.line_id(0) not in seen
    assert len(seen) == 2 * len(expected)


def test_95_a_changed_family_is_refused_before_any_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = kt.make_env(tmp_path, monkeypatch)

    def swap_ids(document: dict[str, Any]) -> None:
        cells = document["families"][0]["cells"]
        cells[0]["id"], cells[1]["id"] = cells[1]["id"], cells[0]["id"]

    changed = kt.rewrite(env, monkeypatch, swap_ids)
    monkeypatch.setattr(k1, "_open_store", kt.boom)
    code, lines = _preflight(changed, monkeypatch)
    family_id = env.world.families["x1"][0].line_id(0)
    assert code == 1
    assert lines[-1] == f"refused: family differs from the declaration: {family_id}"
    assert not [line for line in lines if line.startswith(("bound", "symbols", "family ", "rebuild seconds"))]


def test_95b_a_refused_store_ends_the_preflight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = kt.make_env(tmp_path, monkeypatch)

    def refuse(root: Any, module_entry: Any) -> Any:
        raise k1.StudyError(f"{module_entry['module']}: a planted refusal")

    monkeypatch.setattr(k1, "_open_store", refuse)
    code, lines = _preflight(env, monkeypatch)
    first = env.document["modules"][0]["module"]
    assert code == 1
    assert lines[-1] == f"refused: {first}: a planted refusal"
    assert lines[-2] == f"families declared {len(env.document['families'])}"
    assert not [line for line in lines if line.startswith(("bound", "symbols", "family ", "rebuild seconds"))]
    assert not [line for line in lines if re.fullmatch(r"families \w+ seconds .*", line)]


def test_96_the_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = kt.make_env(tmp_path, monkeypatch)
    reads = [0.0, 2.5, 3.0, 4.0, 4.5, 6.0]
    calls: list[int] = []

    def perf_counter() -> float:
        index = len(calls)
        calls.append(index)
        return reads[index] if index < len(reads) else 6.0 + (index - len(reads) + 1)

    monkeypatch.setattr(k1, "time", types.SimpleNamespace(perf_counter=perf_counter))
    code, lines = _preflight(env, monkeypatch)
    assert code == 0, lines
    assert len(calls) == 2 + 4 * len(env.document["modules"])
    assert re.fullmatch(r"rebuild seconds 2\.50 .*", lines[-1])
    first_bound = next(line for line in lines if line.startswith("bound "))
    assert first_bound.endswith(" seconds 1.00")
    first_families = next(line for line in lines if line.startswith("families ") and line.endswith(" seconds 1.50"))
    assert first_families.startswith(f"families {env.document['modules'][0]['module']} seconds ")


def test_97_a_bad_config_is_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    unknown = kt.good_config()
    unknown["extra"] = 1
    flag = kt.good_config()
    flag["include_lockbox"] = False
    wrong_seed = kt.good_config()
    wrong_seed["seed"] = kt.X1_MODULE_SEED
    cases = (
        (unknown, "unknown config key: extra"),
        (flag, "include_lockbox must be true"),
        (wrong_seed, "seed is not the declared module seed"),
    )
    for number, (config, message) in enumerate(cases):
        path = tmp_path / f"config-{number}.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        capsys.readouterr()
        assert k1.main(["--preflight", "--config", str(path), "--out-root", str(tmp_path)]) == 2, number
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("bad input: "), captured.err
        # The refusal is parse_config's, made before the datasets are fingerprinted (their paths do not exist).
        assert captured.err == f"bad input: {message}\n", captured.err


def test_98_the_commit_is_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env = kt.make_env(tmp_path, monkeypatch)

    def no_commit() -> str:
        raise runner.RunnerError("no revision file")

    monkeypatch.setattr(runner, "read_commit", no_commit)
    path = _write_config(env)
    capsys.readouterr()
    assert k1.main(["--preflight", "--config", str(path), "--out-root", str(env.out)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("bad input: ")


def test_98b_the_plan_and_the_draw_parameters_are_checked_before_any_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases: list[tuple[Any, str]] = [
        (lambda d: d["counts"].__setitem__("baselines", 2), "planned line count differs from the declaration"),
        (
            lambda d: d["parameters"].__setitem__("nullResamples", kt.DRAWS + 1),
            "draw parameters differ from the declaration",
        ),
    ]
    for number, (mutate, message) in enumerate(cases):
        folder = tmp_path / f"case{number}"
        folder.mkdir()
        env = kt.make_env(folder, monkeypatch)
        changed = kt.rewrite(env, monkeypatch, mutate)
        monkeypatch.setattr(k1, "_open_store", kt.boom)
        code, lines = _preflight(changed, monkeypatch)
        assert code == 1, number
        assert lines == [f"refused: {message}"], lines


# Group K: the timing world


def test_99_the_world_s_shape(tmp_path: Path) -> None:
    world = k1.timing_world(tmp_path / "w", 4, 50, 12)
    spec = k1._components().x1
    assert {path.name for path in world.folder.iterdir()} == {spec.DAILY_FILE, spec.WEIGHTS_FILE}
    k1._components().ComponentStore("x1", world.folder)
    daily, weights = (pq.ParquetFile(path) for path in world.files)
    family = world.family
    assert daily.metadata.num_row_groups == 8
    assert weights.metadata.num_row_groups == world.books == sum(len(names) for names in family.books) + 4
    held = k1._held_per_day(12)
    assert held == min(12, max(2, 2 * (12 // 5))) == 4
    for group in range(8):
        table = daily.read_row_group(group)
        columns = {name: table.column(name).to_numpy() for name in DAILY_COLUMNS}
        ident = table.column("cell").to_pylist()
        expected = family.cells[group] if group < 4 else family.arms[group - 4]
        assert set(ident) == {expected}
        days = columns["day"]
        assert np.array_equal(days, world.grid if group < 4 else world.grid[1:])
        assert np.array_equal(columns["net"], columns["netExFunding"] - columns["funding"])
        assert np.array_equal(columns["testedNet"], columns["netExFunding"])
        assert np.array_equal(columns["testedGross"], columns["gross"])
        assert (columns["held"] == held).all()
    for group in range(weights.metadata.num_row_groups):
        table = weights.read_row_group(group)
        days = table.column("day").to_numpy()
        _, counts = np.unique(days, return_counts=True)
        assert (counts == held).all()
        values = table.column("weight").to_numpy()
        assert set(np.unique(values)) == {-0.05, 0.05}
        assert int((values > 0).sum()) == int((values < 0).sum())
    assert world.rows == weights.metadata.num_rows
    assert world.file_bytes == sum(path.stat().st_size for path in world.files)
    real_cells = k1._components().families("x1")[0].cells
    assert set(family.cells) <= set(real_cells)
    assert family.line_id(0) and family.line_id(1)
    assert world.books == sum(len(names) for names in family.books) + family.n
    # The sample: every (280 // 4)-th cell of the first real X1 family, with its real arm and books.
    real = k1._components().families("x1")[0]
    picks = [position * (len(real.cells) // 4) for position in range(4)]
    assert family.cells == tuple(real.cells[i] for i in picks)
    assert family.arms == tuple(real.arms[i] for i in picks)
    assert family.books == tuple(real.books[i] for i in picks)
    assert (family.module, family.signal, family.direction) == ("x1", real.signal, real.direction)
    # The weights rows of section 6.1 step 6, group by group, day by day and coin by coin.
    names = [f"T{j:04d}USDT" for j in range(12)]
    assert list(world.symbols) == names
    keys = [(cell, name, b, i, 0) for i, cell in enumerate(family.cells) for b, name in enumerate(family.books[i])]
    keys += [(arm, spec.BOOK_CELL, 0, i, 1) for i, arm in enumerate(family.arms)]
    assert len(keys) == weights.metadata.num_row_groups
    for group, (ident, name, b, i, first) in enumerate(keys):
        table = weights.read_row_group(group)
        assert set(table.column("cell").to_pylist()) == {ident}
        assert set(table.column("book").to_pylist()) == {name}
        want = [
            (int(world.grid[d]), names[(13 * i + 7 * d + 3 * b + k) % 12], 0.05 if k % 2 == 0 else -0.05)
            for d in range(first, 50)
            for k in range(held)
        ]
        columns = (table.column(column).to_pylist() for column in ("day", "symbol", "weight"))
        assert list(zip(*columns, strict=True)) == want
        assert set(table.column("traded").to_pylist()) == {0.0}
        assert set(table.column("cost").to_pylist()) == {0.0}
    # The cost column of section 6.1 step 5 lies in [0.0002, 0.0003].
    for group in range(8):
        cost = daily.read_row_group(group).column("cost").to_numpy()
        assert ((cost >= 0.0002) & (cost <= 0.0003)).all()


def test_100_the_loader_reads_it_and_the_draws_tie_to_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The tie covers the draws of each line and their keys. It does not cover the figure-rule and divisor refusals
    # (every line of the world has a figure) nor the order of the two lines (each line has its own keyed generator).
    monkeypatch.setattr(k1_seeds, "STUDY_TIMING_SEED", kt.K1_MODULE_SEED)
    world = k1.timing_world(tmp_path / "w", 4, 60, 12)
    store = k1._components().ComponentStore("x1", world.folder)
    signs, blocks = x1_cells.sign_matrix(world.grid, kt.K1_SIGN_SEED, RESAMPLES)
    (line0, line1), phases = k1.timing_family(world, store, signs, blocks, RESAMPLES)
    real0, real1 = k1.score_family(
        store, world.family, world.entry, world.grid, world.symbols, signs, blocks, draws=RESAMPLES
    )
    assert line0.line is not None and line0.line.with_figure == 4
    for timed, real in ((line0, real0), (line1, real1)):
        assert timed.line_id == real.line_id and timed.figures is not None and real.figures is not None
        assert timed.figures.observed == real.figures.observed
        assert timed.figures.p == real.figures.p and timed.figures.p_sign == real.figures.p_sign
        assert np.array_equal(timed.figures.null_draws, real.figures.null_draws)
        assert timed.held is not None and real.held is not None and np.array_equal(timed.held, real.held)
    assert line1.line is not None and line1.line.with_figure == 4
    assert phases["draws"] >= 0.0


def test_100b_a_differing_count_is_refused_as_the_run_refuses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No draw is reached: the generator of a line is a refusal, and the sign matrix is a stand-in of ones.
    world = k1.timing_world(tmp_path / "w", 3, 50, 12)
    store = k1._components().ComponentStore("x1", world.folder)
    signs, blocks = np.ones((RESAMPLES, 1)), np.zeros(len(world.grid), dtype=np.int64)
    changed = dataclasses.replace(world, entry={**world.entry, "withFigure": world.family.n - 1})
    monkeypatch.setattr(book, "cell_rng", kt.boom)
    with pytest.raises(k1.StudyError) as timed:
        k1.timing_family(changed, store, signs, blocks, RESAMPLES)
    with pytest.raises(k1.StudyError) as real:
        k1.score_family(
            store, changed.family, changed.entry, changed.grid, changed.symbols, signs, blocks, draws=RESAMPLES
        )
    expected = f"family with-figure count differs from the declaration: {world.family.line_id(0)}"
    assert str(timed.value) == str(real.value) == expected


def test_101_the_phases(tmp_path: Path) -> None:
    world = k1.timing_world(tmp_path / "w", 3, 50, 12)
    store = k1._components().ComponentStore("x1", world.folder)
    signs, blocks = x1_cells.sign_matrix(world.grid, kt.X1_SIGN_SEED, RESAMPLES)
    _, phases = k1.timing_family(world, store, signs, blocks, RESAMPLES)
    assert list(phases) == ["dailies0", "dailies1", "weights0", "weights1", "draws"]
    assert all(isinstance(value, float) and value >= 0.0 for value in phases.values())


def test_102_the_refusals_of_the_world(tmp_path: Path) -> None:
    for number, (args, message) in enumerate(
        (
            ((1, 50, 12), "cells must be between 2 and 280"),
            ((281, 50, 12), "cells must be between 2 and 280"),
            ((True, 50, 12), "cells must be between 2 and 280"),
            ((3, 39, 12), "days must be between 40 and 1827"),
            ((3, 1828, 12), "days must be between 40 and 1827"),
            ((3, 50, 9), "coins must be at least 10"),
        )
    ):
        with pytest.raises(ValueError, match=f"^{message}$"):
            k1.timing_world(tmp_path / f"w{number}", *args)
        assert not (tmp_path / f"w{number}").exists()
    full = tmp_path / "full"
    full.mkdir()
    (full / "kept").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="^the folder is not empty$"):
        k1.timing_world(full, 3, 50, 12)
    a_file = tmp_path / "a-file"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="^the folder is not empty$"):
        k1.timing_world(a_file, 3, 50, 12)
    assert [path.name for path in full.iterdir()] == ["kept"]
    # The bounds themselves are accepted: the last day of exploration and the whole largest family.
    edge = k1.timing_world(tmp_path / "edge-days", 2, k1.REAL_DAYS, 10)
    assert len(edge.grid) == k1.REAL_DAYS
    limit = k1._components().EXPECTED_N["x1"]
    whole = k1.timing_world(tmp_path / "edge-cells", limit, 40, 10)
    assert whole.family.n == limit
    assert whole.family.cells == k1._components().families("x1")[0].cells


def test_103_the_world_is_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    one = k1.timing_world(tmp_path / "a", 4, 50, 12)
    two = k1.timing_world(tmp_path / "b", 4, 50, 12)
    assert [_sha_of(path) for path in one.files] == [_sha_of(path) for path in two.files]
    monkeypatch.setattr(k1_seeds, "STUDY_TIMING_SEED", kt.K1_SIGN_SEED)
    other = k1.timing_world(tmp_path / "c", 4, 50, 12)
    assert _sha_of(other.files[0]) != _sha_of(one.files[0])
    assert _sha_of(other.files[1]) == _sha_of(one.files[1])


def test_104_no_declared_seed_is_used(small_run: SmallRun) -> None:
    record = small_run.record
    seed = k1_seeds.STUDY_TIMING_SEED
    assert record["rng"] and all(used == seed for used, _ in record["rng"])
    assert seed != k1_seeds.MODULE_SEED and seed != k1_seeds.SIGN_SEED
    assert record["signs"] == [(seed, SIGN_DRAWS)]
    assert record["boot"] == [RESAMPLES, RESAMPLES]
    family = k1._components().families("x1")[0]
    assert [ident for _, ident in record["rng"]][-2:] == [family.line_id(0), family.line_id(1)]
    assert all(ident.startswith("world|") for _, ident in record["rng"][:-2])


def test_105_no_real_data_is_read(small_run: SmallRun) -> None:
    record = small_run.record
    spec = k1._components().x1
    assert small_run.code == 0
    assert len(record["hash"]) == 2
    assert {path.name for path in record["hash"]} == {spec.DAILY_FILE, spec.WEIGHTS_FILE}
    assert {path.parent for path in record["hash"]} == {small_run.folder / "world"}
    assert record["stores"] == 1
    assert record["write"] == [False]


# Group L: the run and its lines


def test_106_the_small_run(small_run: SmallRun) -> None:
    assert small_run.code == 0
    assert small_run.out == "" and small_run.err == ""
    assert list(small_run.folder.iterdir()) == []
    assert not list(small_run.folder.parent.rglob("*.partial"))


def test_106b_the_world_is_removed_when_the_run_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The cleanup sits in a `finally`: a refusal after the world is built must leave the folder empty and must reach
    # the caller as itself, not as the OSError of a folder that cannot be removed.
    record = _new_record()
    lines: list[str] = []
    folder = tmp_path / "out"

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise k1.StudyError("a planted refusal")

    with monkeypatch.context() as patch:
        _timing_patches(patch, record)
        patch.setattr(k1, "timing_family", refuse)
        with pytest.raises(k1.StudyError, match="^a planted refusal$"):
            k1.run_timing(folder, 2, 40, 10, lines.append)
    assert len(record["hash"]) == 2 and record["stores"] == 1
    assert record["write"] == [] and lines == []
    assert list(folder.iterdir()) == []


def test_107_the_lines(small_run: SmallRun) -> None:
    lines = small_run.lines
    assert len(lines) == 16
    for line, prefix in zip(lines, TIMING_PREFIXES, strict=False):
        assert line.startswith(prefix), (prefix, line)
    assert lines[14].startswith(f"UNDER the limit of {k1.SIZE_LIMIT_BYTES // 10**9} GB")
    assert re.fullmatch(r"PROJECTED_TOTAL_BYTES \d+", lines[-1])
    for text in ("3 cells", "60 days", "20 coins", "seed ", "none of the declared seeds"):
        assert text in lines[0], text


def test_107b_the_lines_word_for_word(small_run: SmallRun) -> None:
    ((kwargs, result),) = small_run.record["project"]
    world, scale, phases = kwargs["world"], kwargs["scale"], kwargs["phases"]
    assert scale == k1.largest_case()
    lines = small_run.lines
    assert len(lines) == 16
    seed = k1_seeds.STUDY_TIMING_SEED
    assert lines[0] == (
        f"timing world: 3 cells and their arms of one family of the X1 shape, 60 days, 20 coins, {world.rows} weight "
        f"rows in {world.books} books, 1 worker, seed {seed}, none of the declared seeds"
    )
    file_mb = f"{world.file_bytes / 10**6:.1f}"
    assert lines[1] == f"world build: {world.seconds:.2f} s, {file_mb} MB written (not part of the projection)"
    rate_mb = re.escape(f"{kwargs['hash_rate'] / 10**6:.1f}")
    assert re.fullmatch(
        rf"binding: {re.escape(file_mb)} MB hashed in \d+\.\d\d s, {rate_mb} MB/s \(the files were just written, "
        r"the cache is warm, so the real rate on a cold disk is lower\)",
        lines[2],
    ), lines[2]
    assert lines[3] == f"store open: {kwargs['store_open']:.2f} s for {2 * 3 + world.books} row groups"
    assert lines[4] == f"sign matrix: {kwargs['sign_matrix']:.2f} s for {SIGN_DRAWS} draws on 60 days"
    assert lines[5] == (
        f"family dailies: {phases['dailies0']:.2f} s at delay 0, {phases['dailies1']:.2f} s at delay 1 for 3 cells"
    )
    assert lines[6] == (
        f"family weights: {phases['weights0']:.2f} s at delay 0, {phases['weights1']:.2f} s at delay 1 "
        f"for {world.books} books"
    )
    assert lines[7] == (
        f"draws: {phases['draws']:.2f} s for 2 lines, {phases['draws'] / 2:.2f} s a line, {RESAMPLES} resamples"
    )
    artifact_mb = re.escape(f"{kwargs['artifact_bytes'] / 10**6:.2f}")
    artifact_s = re.escape(f"{kwargs['artifacts']:.2f}")
    assert re.fullmatch(
        rf"artifacts: {artifact_s} s to write and check \d+ rows for 2 lines and the baseline, {artifact_mb} MB",
        lines[8],
    ), lines[8]
    assert re.fullmatch(r"peak memory: \d+ MB", lines[9]), lines[9]
    assert lines[10] == (
        f"largest case: {scale.families} families, {scale.cells} cells, {scale.books} books, {scale.lines} lines "
        f"and arms, charged {scale.charged}"
    )
    terms = result.seconds
    assert lines[11] == (
        f"whole run terms: binding {terms['binding']:.0f} s, store open {terms['store_open']:.0f} s, "
        f"dailies {terms['dailies']:.0f} s, weights {terms['weights']:.0f} s, draws {terms['draws']:.0f} s, "
        f"sign matrix {terms['sign_matrix']:.0f} s, artifacts {terms['artifacts']:.0f} s"
    )
    assert lines[12] == (
        f"whole run at this rate: {result.hours:.2f} hours (binding of 32 GB assumed, 2 times, at the measured "
        f"rate. Not timed: {k1.NOT_TIMED}). This is an estimate and not a bound."
    )
    assert lines[13] == f"artifacts of the whole run at this rate: {result.artifact_bytes / 10**6:.2f} MB on 1827 days"
    assert lines[14] == "UNDER the limit of 40 GB on 1827 days (an estimate, not a bound)"
    assert lines[15] == f"PROJECTED_TOTAL_BYTES {result.artifact_bytes}"


def test_108_the_estimate_wording(small_run: SmallRun) -> None:
    lines = small_run.lines
    whole = next(line for line in lines if line.startswith("whole run at this rate:"))
    assert "This is an estimate and not a bound." in whole
    assert k1.NOT_TIMED in whole
    assert k1.NOT_TIMED == (
        "the rebuild of the declaration from the real runs beyond its binding (the fingerprints of the datasets, "
        "the market views, the code digest, its store open), the real size of the component files (the 32 GB is "
        "the sum of three size projections, not read from any run), cold-disk reads (the timing files are hashed "
        "warm), the weight files of C1m and XS2 (their row counts and twin books may differ from the X1 shape), "
        "weight rows that are zero, to_result and runner.validate_results, the report tables, and the runner's "
        "own steps (dataset fingerprints, the look-ahead check of causal_cases, the sha256 of the artifact, the log)"
    )
    under = next(line for line in lines if line.startswith("UNDER the limit"))
    assert "an estimate, not a bound" in under


def test_109_the_printed_total_is_the_projection(small_run: SmallRun) -> None:
    ((kwargs, result),) = small_run.record["project"]
    assert int(small_run.lines[-1].split()[1]) == result.artifact_bytes
    assert result.hours == pytest.approx(sum(result.seconds.values()) / 3600)
    assert kwargs["hash_rate"] > 0 and kwargs["artifact_bytes"] > 0
    assert list(result.seconds) == ["binding", "store_open", "dailies", "weights", "draws", "sign_matrix", "artifacts"]


def test_110_no_figure_of_a_line(small_run: SmallRun) -> None:
    family = k1._components().families("x1")[0]
    ids = (family.line_id(0), family.line_id(1))
    for line in small_run.lines:
        assert not any(ident in line for ident in ids), line
        assert "USDT" not in line and "pSign" not in line, line
        for symbol in kt.SYMBOLS:
            assert symbol not in line, line
    assert not re.search(r"\d+\.\d+", small_run.lines[-1])
    assert not re.search(r"\d+\.\d+", small_run.lines[14])


def test_111_over_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record = _new_record()
    lines: list[str] = []
    with monkeypatch.context() as patch:
        _timing_patches(patch, record)
        patch.setattr(k1, "SIZE_LIMIT_BYTES", 1)
        code = k1.run_timing(tmp_path / "out", 2, 40, 10, lines.append)
    assert code == 1
    limit = f"OVER the limit of {1 // 10**9} GB on {k1.REAL_DAYS} days (an estimate, not a bound)"
    assert limit in lines
    assert "STOP: the projected artifacts pass the limit. Do not start the registered run." in lines
    assert len(lines) == 17
    assert re.fullmatch(r"PROJECTED_TOTAL_BYTES \d+", lines[-1])
    assert list((tmp_path / "out").iterdir()) == []


def test_112_the_main_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _new_record()
    with monkeypatch.context() as patch:
        _timing_patches(patch, record)
        code = k1.main(["--timing", "--out", str(tmp_path / "out"), "--cells", "2", "--days", "40", "--coins", "10"])
    captured = capsys.readouterr()
    assert code == 0
    printed = captured.out.splitlines()
    assert len(printed) == 16
    for line, prefix in zip(printed, TIMING_PREFIXES, strict=False):
        assert line.startswith(prefix), (prefix, line)
    assert re.fullmatch(r"PROJECTED_TOTAL_BYTES \d+", printed[-1])
    assert captured.err == ""
    assert list((tmp_path / "out").iterdir()) == []


# Group M: the formulas


def _terms(days_scale: float, coin_scale: float) -> dict[str, float]:
    """The seven terms of the hand arithmetic of T113, written out from the table of section 6.5 of the brief."""
    return {
        "binding": 64.0,
        "store_open": 0.5 * 2,
        "dailies": (1.0 + 1.0) * 2 * days_scale,
        "weights": (3.0 + 1.0) * 2 * days_scale * coin_scale,
        "draws": 2.0 / 2 * 4 * days_scale,
        "sign_matrix": 4.0 * days_scale,
        "artifacts": 1.5 * (5 / 3) * days_scale,
    }


def test_113_hand_arithmetic() -> None:
    result = _project(_fake_world(1827, 400))
    expected = {
        "binding": 64.0,
        "store_open": 1.0,
        "dailies": 4.0,
        "weights": 8.0,
        "draws": 4.0,
        "sign_matrix": 4.0,
        "artifacts": 2.5,
    }
    assert list(result.seconds) == list(expected)
    for key, value in expected.items():
        assert result.seconds[key] == pytest.approx(value, abs=1e-9), key
    assert result.hours == pytest.approx(87.5 / 3600)
    assert result.artifact_bytes == 1667
    assert result.over is False


def test_114_a_smaller_sample_scales_up() -> None:
    result = _project(_fake_world(914, 200))
    days_scale = 1827 / 914
    expected = _terms(days_scale, 2.0)
    for key, value in expected.items():
        assert result.seconds[key] == pytest.approx(value, rel=1e-9), key
    assert result.seconds["binding"] == pytest.approx(64.0) and result.seconds["store_open"] == pytest.approx(1.0)
    assert result.artifact_bytes == math.ceil(1000 * (1827 / 914) * 5 / 3)
    assert result.hours == pytest.approx(sum(expected.values()) / 3600)


def test_115_a_larger_sample_never_lowers_a_figure() -> None:
    base = _project(_fake_world(1827, 400))
    larger = _project(_fake_world(3000, 800))
    assert dict(larger.seconds) == pytest.approx(dict(base.seconds))
    assert larger.artifact_bytes == base.artifact_bytes and larger.hours == pytest.approx(base.hours)


def test_116_the_binding_term() -> None:
    base = _project(_fake_world(1827, 400))
    slower = _project(_fake_world(1827, 400), hash_rate=5e8)
    assert slower.seconds["binding"] == pytest.approx(128.0)
    for key in ("store_open", "dailies", "weights", "draws", "sign_matrix", "artifacts"):
        assert slower.seconds[key] == pytest.approx(base.seconds[key]), key


def test_116b_cells_books_lines_and_charged_scale_apart() -> None:
    # T113 has cell scale and book scale both 2. Here they are 3 and 6, the lines 6 and the charged count 7.
    world = dataclasses.replace(_fake_world(1827, 400), books=20)
    result = k1.project_run(
        world=world,
        scale=k1.RunScale(3, 30, 120, 6, 7),
        phases=PHASES,
        store_open=0.5,
        sign_matrix=4.0,
        artifacts=1.5,
        artifact_bytes=1000,
        hash_rate=1e9,
    )
    expected = {
        "binding": 64.0,
        "store_open": 1.5,
        "dailies": 6.0,
        "weights": 24.0,
        "draws": 6.0,
        "sign_matrix": 4.0,
        "artifacts": 3.5,
    }
    assert list(result.seconds) == list(expected)
    for key, value in expected.items():
        assert result.seconds[key] == pytest.approx(value, abs=1e-9), key
    assert result.hours == pytest.approx(109.0 / 3600)
    assert result.artifact_bytes == 2334


def test_117_the_largest_case() -> None:
    components = k1._components()
    scale = k1.largest_case()
    families = [family for module in k1_seeds.MODULES for family in components.families(module)]
    cells = sum(family.n for family in families)
    # The numbers are read from the loader and the declaration here and not written as literals: the brief expects 53
    # charged lines (K1 ruling 79), which the lead reads in the first server run. The test ties the three sources.
    assert scale.families == len(families)
    assert scale.lines == 2 * scale.families and scale.charged == scale.lines + 1
    assert scale.charged == k1_declaration.counts_for(tuple(xs2_declaration.SIGNALS))["charged"]
    assert scale.cells == cells
    assert scale.books == sum(len(names) for family in families for names in family.books) + cells


def test_118_the_scale_of_the_world_s_books(tmp_path: Path) -> None:
    world = k1.timing_world(tmp_path / "w", 4, 50, 12)
    assert world.books == sum(len(names) for names in world.family.books) + world.family.n


# Group N: existing guards


def test_119_the_new_file_keeps_the_seed_rule() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    banned = {"default_rng", "Generator", "SeedSequence", "cell_rng"}
    reserved = set(k1_seeds.RESERVED_SEEDS)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            function = node.func
            name = function.id if isinstance(function, ast.Name) else getattr(function, "attr", None)
            assert name not in banned, (name, node.lineno)
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert node.value not in reserved, (node.value, node.lineno)
    for seed in (kt.X1_MODULE_SEED, kt.K1_MODULE_SEED, kt.K1_SIGN_SEED):
        k1_seeds.refuse_reserved(seed)


def test_120_the_sealed_rule_stays_true() -> None:
    # The sealed test D (tests/test_sandbox_sealed.py) is run with the others. This test pins what part 33f3 adds: no
    # new line of the module names the end of exploration, and the command line holds no word of the sealed span.
    source = Path(k1.__file__).read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(source) if line.startswith("# 7. Preflight and timing (part 33f3)"))
    assert not [line for line in source[start:] if "EXPLORE_END" in line]
    words = ("argparse", "add_argument", ".get(", "environ", "getenv", "argv", "config[")
    for line in source:
        if "EXPLORE_END" in line:
            assert not any(word in line for word in words), line
    parser_source = inspect.getsource(k1.build_parser).lower()
    assert "explore" not in parser_source and "seal" not in parser_source
