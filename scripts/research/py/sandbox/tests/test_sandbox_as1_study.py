"""Tests for sandbox.studies.as1_activity_states (build brief 62f1, draft 6): the config, the declaration rebuilt at run
time, the market, the preflight file, the plan, the look-ahead cases, the results, the run, the starts check, the report
sections and the source rules.

Every file here is synthetic and lives under a temporary folder: a world of 45 coins over 260 days that end before
2025-01-01 (with one sealed file of 2025-01 per symbol and pull that nothing may open), a classes file, a Stage 0
verdict file, a declaration file and a preflight file that are consistent with it. No real pull, export, classes file
or verdict file is read. No reserved seed is passed to anything: the study's seeds are patched to test seeds in every
test that builds a config, scores or runs, and tests 1 and 2 compare the declared names through `getattr` only. Each
test name carries its number (`test_NN_...`), and a letter after the number marks a tie test.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import hashlib
import inspect
import io
import json
import os
import re
import signal
import tokenize
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_as1_declaration as dt
import test_sandbox_as1_features as ft
import test_sandbox_x1_universe as ut

from sandbox import EXPLORE_END_MS, as1_cells, as1_preflight, book, causality, runner, scan, x1_cells
from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox.calibrate_x1 import code_digest
from sandbox.studies import as1_activity_states as m
from sandbox.studies import c1m_carry_positioning as c1m_study
from sandbox.studies import x1_cross_section as x1_study
from sandbox.studies import xs2_flow_activity as xs2_study
from sandbox.x1_cells import STATUS_OK, CellResult, ControlResult
from sandbox.x1_universe import REQUIRED_COINS, UniverseError, iso_day, load_classes
from sandbox.xs2_features import pull_fingerprint

DAY = 86_400_000
HEX_A, HEX_E = dt.HEX_A, dt.HEX_E
COMMIT = "0" * 40
# The six test seeds of this file, in 49170 to 49199 (above the reserved block and the floor of the declaration).
TEST_MODULE_SEED = 49171
TEST_SIGN_SEED = 49172
CAUSAL_TEST_SEED = 49173
WORLD_SEED = 49174
MARKET_SEED = 49175
LEAK_SEED = 49176
SEEDS = (TEST_MODULE_SEED, TEST_SIGN_SEED, CAUSAL_TEST_SEED, WORLD_SEED, MARKET_SEED, LEAK_SEED)
DRAWS = 100
# A sign draw count that differs from DRAWS, so that a run that swaps the two counts is seen.
SIGN_DRAWS_CUT = 120
N_DAYS = 260
START = "2024-01-01"
SHORT_DAYS = 45
TEST_SOURCE = Path(__file__)

# The six cut lines share one carrier per delay (same L, direction, H, U and delay, the signals differ).
CUT_LINES = (
    decl.AS1Cell("avol", 7, "mom", 7, 30, "q5", 0),
    decl.AS1Cell("avol", 7, "mom", 7, 30, "q5", 1),
    decl.AS1Cell("ats", 7, "mom", 7, 30, "q5", 0),
    decl.AS1Cell("ats", 7, "mom", 7, 30, "q5", 1),
    decl.AS1Cell("vret", 7, "mom", 7, 30, "q5", 0),
    decl.AS1Cell("vret", 7, "mom", 7, 30, "q5", 1),
)
CUT_CONTROLS = ("as1-eqw-H7-U30", decl.BASELINE_FLAT_ID)
LONG_LINE = decl.AS1Cell("vret", 30, "mom", 28, 30, "q5", 0)


def declared(name: str) -> int:
    """A declared seed of AS1, read by name (the file never names the attributes)."""
    return int(getattr(decl, name))


def boom(*args: object, **kwargs: object) -> Any:
    raise AssertionError("a score was computed")


# Worlds on disk


def ms_of(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp()) * 1000


def month_of(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m")


# CHOICE: `frame_lines` writes the twelve fields of a kline row (the order of `ft.kline_line`) from a frame of
# `ft.make_frame`, with the real trade count of the frame in field 9. The XS2 study test's helper of the same name is
# the original.
def frame_lines(frame: pd.DataFrame) -> dict[str, list[str]]:
    """The kline rows of a frame, grouped by the month of their open."""
    out: dict[str, list[str]] = {}
    for row in frame.itertuples(index=False):
        t = int(row.openTime)
        o, h, lo, c, v, qv, taker = (
            float(x) for x in (row.open, row.high, row.low, row.close, row.volume, row.quoteVolume, row.takerBuyVolume)
        )
        line = f"{t},{o!r},{h!r},{lo!r},{c!r},{v!r},{t + DAY - 1},{qv!r},{int(row.trades)},{taker!r},{taker * c!r},0"
        out.setdefault(month_of(t), []).append(line)
    return out


def funding_lines(first_ms: int, n_days: int) -> dict[str, list[str]]:
    """Three settlements a day from the first day on, grouped by month."""
    out: dict[str, list[str]] = {}
    for k in range(3 * n_days):
        t = first_ms + k * 8 * 3_600_000
        out.setdefault(month_of(t), []).append(f"{t},8,0.0001")
    return out


@dataclass
class W:
    root: Path
    bars_dir: Path
    fund_dir: Path
    classes_path: Path
    rule_path: Path
    declaration_path: Path
    preflight_path: Path
    pins: decl.Stage0Pins
    symbols: list[str]
    start_ms: int
    n_days: int
    bars_fp: str
    fund_fp: str

    @property
    def paths(self) -> dict[str, Path]:
        return {
            m.CLASSES_ID: self.classes_path,
            m.INPUT_RULE_ID: self.rule_path,
            m.DECLARATION_ID: self.declaration_path,
            m.PREFLIGHT_ID: self.preflight_path,
            m.BARS_ID: self.bars_dir,
            m.FUNDING_ID: self.fund_dir,
        }

    @property
    def datasets(self) -> list[dict[str, str]]:
        return [
            {"id": m.CLASSES_ID, "path": str(self.classes_path), "kind": "file"},
            {"id": m.INPUT_RULE_ID, "path": str(self.rule_path), "kind": "file"},
            {"id": m.DECLARATION_ID, "path": str(self.declaration_path), "kind": "file"},
            {"id": m.PREFLIGHT_ID, "path": str(self.preflight_path), "kind": "file"},
            {"id": m.BARS_ID, "path": str(self.bars_dir), "kind": "sums"},
            {"id": m.FUNDING_ID, "path": str(self.fund_dir), "kind": "sums"},
        ]


def write_sums(folder: Path) -> None:
    """`ft.write_pull` writes no SHA256SUMS. The readers do not parse it, the runner and `pull_fingerprint` hash it."""
    digest = hashlib.sha256((folder / "manifest.jsonl").read_bytes()).hexdigest()
    (folder / "SHA256SUMS").write_text(digest + "  manifest.jsonl\n", encoding="utf-8")


def build_world(root: Path, *, start: str, n_days: int, n_extra: int = 35) -> W:
    """45 coins (the ten of `REQUIRED_COINS` and 35 more, the last five listed late), bars and funding by month, one
    sealed file of 2025-01 per symbol and per pull, a classes file and a Stage 0 file. The declaration file and the
    preflight file are written by `finish_world`."""
    root.mkdir(parents=True, exist_ok=True)
    start_ms = ms_of(start)
    extras = [f"X{j:02d}USDT" for j in range(n_extra)]
    symbols = [*REQUIRED_COINS, *extras]
    rows: list[dict[str, str]] = []
    zips: dict[str, str] = {}
    f_rows: list[dict[str, str]] = []
    f_zips: dict[str, str] = {}
    sealed_ms = ms_of("2025-01-02")
    for i, symbol in enumerate(symbols):
        offset = 0 if i < len(REQUIRED_COINS) + 30 else 15 * (i - len(REQUIRED_COINS) - 29)
        first = start_ms + offset * DAY
        frame = ft.make_frame(WORLD_SEED, i, first, n_days - offset)
        for month, month_rows in frame_lines(frame).items():
            key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-{month}.zip"
            rows.append({"key": key, "symbol": symbol, "period": month})
            zips[key] = "\n".join(month_rows)
        for month, month_rows in funding_lines(first, n_days - offset).items():
            key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
            f_rows.append({"key": key, "symbol": symbol, "period": month})
            f_zips[key] = "\n".join(["calc_time,funding_interval_hours,last_funding_rate", *month_rows])
        # The sealed month: a valid file that holds a row of 2025-01-02, which no reader may open.
        key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-2025-01.zip"
        rows.append({"key": key, "symbol": symbol, "period": "2025-01"})
        zips[key] = ft.kline_line(sealed_ms, 10.0, 100.0, 40)
        key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-2025-01.zip"
        f_rows.append({"key": key, "symbol": symbol, "period": "2025-01"})
        f_zips[key] = "calc_time,funding_interval_hours,last_funding_rate\n" + f"{sealed_ms},8,0.0001"
    bars_dir = ft.write_pull(root / "bars", "um-1d", symbols, rows, zips)
    fund_dir = ft.write_pull(root / "fund", "um-funding", symbols, f_rows, f_zips)
    write_sums(bars_dir)
    write_sums(fund_dir)
    classes_path = ut.write_json(root / "classes.json", ut.classes_body(dict.fromkeys(extras, True)))
    classes = load_classes(classes_path)
    rule_path = root / "input_rule.json"
    rule_hash = dt.write_doc(rule_path, dt.rule_document(classes.file_sha256))
    return W(
        root=root,
        bars_dir=bars_dir,
        fund_dir=fund_dir,
        classes_path=classes_path,
        rule_path=rule_path,
        declaration_path=root / "declaration.json",
        preflight_path=root / "preflight.json",
        pins=decl.Stage0Pins(rule_hash, dt.COVERAGE_HASH, dt.MONTHLY_HASH, classes.file_sha256),
        symbols=symbols,
        start_ms=start_ms,
        n_days=n_days,
        bars_fp=pull_fingerprint(bars_dir, dataset="um-1d"),
        fund_fp=pull_fingerprint(fund_dir, dataset="um-funding"),
    )


def patch_seeds(mp: pytest.MonkeyPatch) -> None:
    """The declaration's own seed check reads these two module names at call time and holds the patched values."""
    assert len(set(SEEDS)) == len(SEEDS)
    for seed in SEEDS:
        assert seed >= decl.TEST_SEED_FLOOR
        assert not decl.seed_is_reserved(seed)
        assert seed not in decl.OWN_SEEDS
    mp.setattr(decl, "MODULE_SEED", TEST_MODULE_SEED)
    mp.setattr(decl, "SIGN_SEED", TEST_SIGN_SEED)


def activate(mp: pytest.MonkeyPatch, w: W) -> None:
    """Small test seeds, the world's Stage 0 pins in place of the declared ones, the world's pull fingerprint in place
    of the pinned one, and one worker."""
    patch_seeds(mp)
    dt.use_pins(mp, w.pins)
    mp.setattr(decl, "UM_1D_FINGERPRINT", w.bars_fp)
    mp.delenv(m.WORKERS_ENV, raising=False)


def finish_world(w: W) -> None:
    """The declaration file and the preflight file of the world. Called once, under `activate`."""
    classes = load_classes(w.classes_path)
    rule = decl.load_input_rule(w.rule_path)
    declaration = decl.build_declaration(classes, rule, {"um-1d": w.bars_fp, "um-funding": w.fund_fp}, code_digest())
    w.declaration_path.write_bytes(decl.declaration_json(declaration).encode("utf-8"))
    market = feat.open_market(w.bars_dir, w.fund_dir, classes)
    windows = decl.effective_windows(rule)
    text = as1_preflight.preflight_json(as1_preflight.preflight_as1(market, windows, declaration.kept))
    w.preflight_path.write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def main_world(tmp_path_factory: pytest.TempPathFactory) -> W:
    w = build_world(tmp_path_factory.mktemp("as1_study_main"), start=START, n_days=N_DAYS)
    with pytest.MonkeyPatch.context() as mp:
        activate(mp, w)
        finish_world(w)
    return w


def make_config(w: W, **changes: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": declared("MODULE_SEED"),
        "sign_seed": declared("SIGN_SEED"),
        "datasets": w.datasets,
        "declarationHash": HEX_A,
    }
    config.update(changes)
    if "declarationHash" not in changes:
        _, config["declarationHash"] = m.rebuild_declaration(w.paths, runner.fingerprint(config["datasets"]))
    return config


def make_context(config: dict[str, Any], run_dir: Path) -> runner.Context:
    return runner.Context(
        config=config,
        study="sandbox.studies.as1_activity_states",
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=tuple(runner.fingerprint(config["datasets"])),
        paths={e["id"]: Path(e["path"]) for e in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=config["seed"],
        run_dir=run_dir,
    )


def memory_config(**changes: Any) -> dict[str, Any]:
    """A config with six path-only datasets. The seeds default to the declared ones, read at call time."""
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": declared("MODULE_SEED"),
        "sign_seed": declared("SIGN_SEED"),
        "datasets": [
            {"id": m.CLASSES_ID, "path": "/classes.json", "kind": "file"},
            {"id": m.INPUT_RULE_ID, "path": "/input_rule.json", "kind": "file"},
            {"id": m.DECLARATION_ID, "path": "/declaration.json", "kind": "file"},
            {"id": m.PREFLIGHT_ID, "path": "/preflight.json", "kind": "file"},
            {"id": m.BARS_ID, "path": "/um-1d", "kind": "sums"},
            {"id": m.FUNDING_ID, "path": "/um-funding", "kind": "sums"},
        ],
        "declarationHash": HEX_A,
    }
    config.update(changes)
    return config


@dataclass
class Built:
    declaration: decl.Declaration
    digest: str
    market: m.AS1Market


@pytest.fixture(scope="module")
def main_built(main_world: W) -> Built:
    """The declaration and the market of the main world, built once (no seed is drawn from)."""
    with pytest.MonkeyPatch.context() as mp:
        activate(mp, main_world)
        declaration, digest = m.rebuild_declaration(main_world.paths, runner.fingerprint(main_world.datasets))
        return Built(declaration, digest, m.load_market(main_world.paths, declaration))


@pytest.fixture
def main(monkeypatch: pytest.MonkeyPatch, main_world: W) -> W:
    activate(monkeypatch, main_world)
    m._MARKET.clear()
    return main_world


@pytest.fixture
def cut(monkeypatch: pytest.MonkeyPatch, main: W) -> W:
    """Six lines (a delay-0 line and its delay-1 line for each signal), two controls and a few draws. The cut run
    charges 8, so the plan-time check of the charged count is patched out (tests 13 and 14 test it unpatched)."""
    monkeypatch.setattr(m, "lines", lambda kept: CUT_LINES)
    monkeypatch.setattr(m, "controls", lambda: CUT_CONTROLS)
    monkeypatch.setattr(m, "NULL_RESAMPLES", DRAWS)
    monkeypatch.setattr(m, "SIGN_DRAWS", SIGN_DRAWS_CUT)
    monkeypatch.setattr(m, "check_charged", lambda planned, declaration: None)
    return main


def short_market(market: m.AS1Market, n: int = SHORT_DAYS) -> m.AS1Market:
    """The first `n` days of a market: the panel, the trade counts, the score matrices."""
    panel = market.panel
    sliced = {
        f.name: getattr(panel, f.name)[:n] if isinstance(getattr(panel, f.name), np.ndarray) else getattr(panel, f.name)
        for f in dataclasses.fields(panel)
    }
    cut_panel = book.Panel(**sliced)
    universe = dataclasses.replace(market.universe, panel=cut_panel)
    activity = feat.ActivityMarket(universe=universe, trades=market.trades[:n])
    scores = feat.ActivityScores(MappingProxyType({key: matrix[:n] for key, matrix in market.scores.matrices.items()}))
    return m.AS1Market(activity=activity, scores=scores, kept=market.kept, windows=market.windows)


@pytest.fixture(scope="module")
def scored(main_built: Built) -> list[CellResult | ControlResult]:
    """Seven lines (the six cut lines and `LONG_LINE`) and two controls, scored once."""
    return m.score_part(
        main_built.market,
        (*CUT_LINES, LONG_LINE),
        CUT_CONTROLS,
        module_seed=TEST_MODULE_SEED,
        sign_seed=TEST_SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=SIGN_DRAWS_CUT,
    )


def assert_same(a: Any, b: Any, where: str = "value") -> None:
    """Field-by-field equality: arrays with NaN equal, dataclasses by field, sequences and mappings by element."""
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        assert np.array_equal(np.asarray(a), np.asarray(b), equal_nan=True), where
    elif dataclasses.is_dataclass(a) and not isinstance(a, type):
        assert type(a) is type(b), where
        for f in dataclasses.fields(a):
            assert_same(getattr(a, f.name), getattr(b, f.name), f"{where}.{f.name}")
    elif isinstance(a, Mapping):
        assert isinstance(b, Mapping) and list(a) == list(b), where
        for key in a:
            assert_same(a[key], b[key], f"{where}[{key!r}]")
    elif isinstance(a, (list, tuple)):
        assert isinstance(b, (list, tuple)) and len(a) == len(b), where
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            assert_same(x, y, f"{where}[{i}]")
    elif isinstance(a, float) and isinstance(b, float) and np.isnan(a) and np.isnan(b):
        return
    else:
        assert a == b, where


def table_block(text: str) -> list[str]:
    """The first run of table lines (those that start with a bar) of a section."""
    out: list[str] = []
    for line in text.splitlines():
        if line.startswith("|"):
            out.append(line)
        elif out:
            break
    return out


def table_after(text: str, header_prefix: str) -> list[str]:
    """The run of table lines that starts at the line that begins with `header_prefix`."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(header_prefix))
    out: list[str] = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        out.append(line)
    return out


def cells_of(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def sha_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_facts(w: W) -> dict[str, Any]:
    return json.loads(w.preflight_path.read_text(encoding="utf-8"))


def write_facts(path: Path, facts: Any) -> str:
    """Write a JSON document and return its sha256."""
    data = json.dumps(facts).encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def tamper(facts: dict[str, Any], sig: str, length: int, group: str, universe: int, value: Any) -> dict[str, Any]:
    """A deep copy of `facts` with one candidate entry replaced."""
    out = copy.deepcopy(facts)
    out["as1"]["availability"][sig][str(length)]["firstDayWith10Candidates"][group][str(universe)] = value
    return out


def run_cut(w: W, base: Path) -> tuple[runner.Context, list[runner.Planned], runner.StudyOutput]:
    """Plan and run the cut. The context's run folder is `base / "out"`, created empty:
    the study writes the four artifacts there."""
    out = base / "out"
    out.mkdir(parents=True, exist_ok=True)
    context = make_context(make_config(w), out)
    planned = m.plan(context)
    return context, planned, m.run(context, planned)


# 1 and 2. The config


REFUSALS: dict[str, tuple[str, Callable[[], Any]]] = {
    "not a dict": ("config must be a dict", lambda: []),
    "a missing key": ("config keys", lambda: {k: v for k, v in memory_config().items() if k != "seed"}),
    "an unknown key": ("config keys", lambda: memory_config(workers=2)),
    "holdout false": ("must be true", lambda: memory_config(include_holdout_a=False)),
    "lockbox false": ("must be true", lambda: memory_config(include_lockbox=False)),
    "seed plus one": ("module seed", lambda: memory_config(seed=declared("MODULE_SEED") + 1)),
    "seed a bool": ("module seed", lambda: memory_config(seed=True)),
    "seed a float": ("module seed", lambda: memory_config(seed=float(declared("MODULE_SEED")))),
    "sign seed wrong": ("sign seed", lambda: memory_config(sign_seed=declared("SIGN_SEED") + 1)),
    "datasets missing one": ("exactly the datasets", lambda: memory_config(datasets=memory_config()["datasets"][:-1])),
    "datasets one id twice": (
        "exactly the datasets",
        lambda: memory_config(datasets=[*memory_config()["datasets"][:-1], memory_config()["datasets"][0]]),
    ),
    "classes of kind sums": (
        "exactly the datasets",
        lambda: memory_config(
            datasets=[{**d, "kind": "sums"} if d["id"] == m.CLASSES_ID else d for d in memory_config()["datasets"]]
        ),
    ),
    "datasets with an extra entry": (
        "exactly the datasets",
        lambda: memory_config(
            datasets=[*memory_config()["datasets"], {"id": "um-metrics", "path": "/um-metrics", "kind": "sums"}]
        ),
    ),
    "a hash of 63 characters": ("64 lowercase hex", lambda: memory_config(declarationHash="a" * 63)),
    "an upper-case hash": ("64 lowercase hex", lambda: memory_config(declarationHash="A" + "a" * 63)),
    "a hash that is not text": ("64 lowercase hex", lambda: memory_config(declarationHash=12345)),
}


@pytest.mark.parametrize("label", list(REFUSALS))
def test_01_config_refusals(monkeypatch: pytest.MonkeyPatch, label: str) -> None:
    patch_seeds(monkeypatch)
    fragment, build = REFUSALS[label]
    with pytest.raises(m.ConfigError, match=fragment):
        m.parse_config(build())


def test_02_a_valid_config_and_no_seed_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    # (a) With the seeds patched the config holds the test seeds and the settings equal them.
    with monkeypatch.context() as mp:
        patch_seeds(mp)
        settings = m.parse_config(memory_config(seed=TEST_MODULE_SEED, sign_seed=TEST_SIGN_SEED))
        assert settings == m.Settings(TEST_MODULE_SEED, TEST_SIGN_SEED, "a" * 64)
        with pytest.raises(m.ConfigError, match="module seed"):
            m.parse_config(memory_config(seed=TEST_SIGN_SEED))
    # Unpatched, the module reads the declared seeds (no literal of them here: the comparison is by name).
    real = m.parse_config(memory_config(seed=declared("MODULE_SEED"), sign_seed=declared("SIGN_SEED")))
    assert real.module_seed == declared("MODULE_SEED")
    assert real.sign_seed == declared("SIGN_SEED")
    # (b) An ast walk of the module source.
    tree = ast.parse(inspect.getsource(m))
    parse_config = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "parse_config")
    low, high = parse_config.lineno, int(parse_config.end_lineno or 0)
    big: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert node.value not in decl.OWN_SEEDS, node.value
            assert not decl.seed_is_reserved(node.value), node.value
            if node.value >= 1000:
                big.add(node.value)
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            assert called not in {"default_rng", "RandomState", "seed"}, called
        if isinstance(node, ast.Import):
            assert all(alias.name != "random" and not alias.name.startswith("numpy.random") for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.module != "random" and not (node.module or "").startswith("numpy.random")
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"CALIBRATION_SEED", "CALIBRATION_TIMING_SEED", "STUDY_TIMING_SEED", "VIEW_SEED"}
            assert node.attr != "TRIAL_SEED"
            if node.attr in {"MODULE_SEED", "SIGN_SEED"}:
                assert low <= node.lineno <= high, "a declared seed is read outside parse_config"
    # 1_000 is the base of the volume formula of the closed-form look-ahead frame, 18_993 is `CAUSAL_START_DAY` (the
    # day number of 2022-01-01). Neither is a seed.
    assert big == {1_000, 18_993}


@pytest.mark.parametrize("text", [None, "1", "2", "6", "7", "0", "01", "-1", "abc", ""])
def test_03_workers_equal_x1s(monkeypatch: pytest.MonkeyPatch, text: str | None) -> None:
    assert m.WORKERS_ENV == "AS1_WORKERS" and x1_cells.WORKERS_ENV == "X1_WORKERS"
    for name in (m.WORKERS_ENV, x1_cells.WORKERS_ENV):
        if text is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, text)
    try:
        theirs: int | None = x1_cells.worker_count()
    except ValueError:
        theirs = None
    if theirs is None:
        with pytest.raises(ValueError, match=m.WORKERS_ENV):
            m.worker_count()
    else:
        assert m.worker_count() == theirs
    assert (theirs is None) == (text in {"7", "0", "01", "-1", "abc", ""})
    assert m.MAX_WORKERS == x1_cells.MAX_WORKERS == 6


def test_04_the_input_labels() -> None:
    assert set(m.INPUT_OF_SIGNAL) == set(decl.SIGNALS)
    for value in (*m.INPUT_OF_SIGNAL.values(), m.CONTROL_INPUT):
        assert value in runner.INPUTS
    assert "relative-rank" in runner.TARGETS and "control" in runner.TARGETS
    assert "1d" in runner.HORIZONS
    assert m.NO_UNIVERSE == "none"
    with pytest.raises(TypeError):
        m.INPUT_OF_SIGNAL["avol"] = "x"  # type: ignore[index]


# 5 to 8. The declaration


def test_05_the_declaration_is_rebuilt(main: W) -> None:
    datasets = runner.fingerprint(main.datasets)
    declaration, digest = m.rebuild_declaration(main.paths, datasets)
    classes = load_classes(main.classes_path)
    direct = decl.build_declaration(
        classes,
        decl.load_input_rule(main.rule_path),
        {"um-1d": main.bars_fp, "um-funding": main.fund_fp},
        code_digest(),
    )
    assert digest == decl.declaration_hash(declaration) == decl.declaration_hash(direct)
    assert digest == hashlib.sha256(main.declaration_path.read_bytes()).hexdigest()
    assert declaration.kept == decl.SIGNALS
    assert declaration.counts["charged"] == 425
    assert declaration.code_digest == code_digest()
    assert dict(declaration.fingerprints) == {"um-1d": main.bars_fp, "um-funding": main.fund_fp}


def test_06_the_runners_fingerprint_is_the_pulls_and_the_files(main_world: W, main_built: Built) -> None:
    by_id = {d["id"]: d["sha256"] for d in runner.fingerprint(main_world.datasets)}
    assert by_id[m.BARS_ID] == pull_fingerprint(main_world.bars_dir) == main_world.bars_fp
    assert by_id[m.FUNDING_ID] == pull_fingerprint(main_world.fund_dir) == main_world.fund_fp
    assert by_id[m.BARS_ID] == hashlib.sha256((main_world.bars_dir / "SHA256SUMS").read_bytes()).hexdigest()
    for dataset_id, path in (
        (m.CLASSES_ID, main_world.classes_path),
        (m.INPUT_RULE_ID, main_world.rule_path),
        (m.DECLARATION_ID, main_world.declaration_path),
        (m.PREFLIGHT_ID, main_world.preflight_path),
    ):
        assert by_id[dataset_id] == sha_of(path)
    assert by_id[m.DECLARATION_ID] == main_built.digest
    assert by_id[m.PREFLIGHT_ID] == hashlib.sha256(main_world.preflight_path.read_bytes()).hexdigest()


def test_07_rebuild_refusals(main: W, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    good = runner.fingerprint(main.datasets)

    def with_sha(name: str, sha: str) -> list[dict[str, str]]:
        return [{"id": d["id"], "sha256": sha if d["id"] == name else d["sha256"]} for d in good]

    # (g) None of the refusals opens a pull: the loaders raise if they are reached.
    def reached(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("reached the market")

    monkeypatch.setattr(m, "load_activity", reached)
    monkeypatch.setattr(feat, "open_market", reached)
    # (a) An entry dropped.
    with pytest.raises(m.ConfigError, match="no fingerprint for the datasets"):
        m.rebuild_declaration(main.paths, [d for d in good if d["id"] != m.PREFLIGHT_ID])
    for missing_id in m.DATASET_KINDS:
        with pytest.raises(m.ConfigError, match=missing_id):
            m.rebuild_declaration(main.paths, [d for d in good if d["id"] != missing_id])
    # (b) A wrong classes fingerprint, (c) a wrong input rule fingerprint, (d) a wrong declaration fingerprint.
    with pytest.raises(m.ConfigError, match="the classes file changed"):
        m.rebuild_declaration(main.paths, with_sha(m.CLASSES_ID, HEX_E))
    with pytest.raises(m.ConfigError, match="the input rule file changed"):
        m.rebuild_declaration(main.paths, with_sha(m.INPUT_RULE_ID, HEX_E))
    with pytest.raises(m.ConfigError, match="is not the declaration rebuilt here"):
        m.rebuild_declaration(main.paths, with_sha(m.DECLARATION_ID, HEX_E))
    # (e) Another pull fingerprint than the pinned one: the declaration's own refusal propagates.
    with monkeypatch.context() as mp:
        mp.setattr(decl, "UM_1D_FINGERPRINT", HEX_E)
        with pytest.raises(decl.DeclarationError, match="pinned pull"):
            m.rebuild_declaration(main.paths, good)
    # (f) A classes file whose bytes changed on disk (one newline appended): `load_classes` still accepts it, so the
    # fingerprint check is what refuses it.
    changed = tmp_path / "classes_copy.json"
    changed.write_bytes(main.classes_path.read_bytes() + b"\n")
    assert load_classes(changed).file_sha256 != load_classes(main.classes_path).file_sha256
    with pytest.raises(m.ConfigError, match="the classes file changed"):
        m.rebuild_declaration({**main.paths, m.CLASSES_ID: changed}, good)
    # The unchanged inputs are accepted.
    declaration, digest = m.rebuild_declaration(main.paths, good)
    assert declaration.kept == decl.SIGNALS and digest == sha_of(main.declaration_path)


def test_08_no_pins_from_outside(main_world: W, monkeypatch: pytest.MonkeyPatch) -> None:
    source = inspect.getsource(m)
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.keyword):
            assert node.arg != "pins"
        if isinstance(node, ast.Name):
            assert node.id not in {"STAGE0_PINS", "Stage0Pins"}
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"STAGE0_PINS", "Stage0Pins"}
    assert "pins=" not in source
    # Without the world's pins the pinned Stage 0 verdict file is the only one that loads, so the world's is refused.
    patch_seeds(monkeypatch)
    with pytest.raises(decl.DeclarationError):
        m.rebuild_declaration(main_world.paths, runner.fingerprint(main_world.datasets))


# 9 to 12. The market


def test_09_load_activity_equals_open_market(main: W, main_built: Built, monkeypatch: pytest.MonkeyPatch) -> None:
    mine = m.load_activity(main.paths)
    direct = feat.open_market(main.bars_dir, main.fund_dir, load_classes(main.classes_path))
    assert mine.panel.symbols == direct.panel.symbols
    assert np.array_equal(mine.panel.days, direct.panel.days)
    assert np.array_equal(mine.trades, direct.trades, equal_nan=True)
    assert np.array_equal(mine.panel.quote_volume, direct.panel.quote_volume, equal_nan=True)
    assert mine.universe.summary() == direct.universe.summary()
    calls: list[str] = []
    activity, result = object(), object()
    seen: dict[str, Any] = {}

    def fake_activity(paths: Mapping[str, Path]) -> Any:
        calls.append("load_activity")
        seen["paths"] = paths
        return activity

    def fake_build(got: Any, declaration: Any) -> Any:
        calls.append("build_market")
        seen["got"], seen["declaration"] = got, declaration
        return result

    monkeypatch.setattr(m, "load_activity", fake_activity)
    monkeypatch.setattr(m, "build_market", fake_build)
    paths = main.paths
    assert m.load_market(paths, main_built.declaration) is result
    assert calls == ["load_activity", "build_market"]
    assert seen["paths"] is paths and seen["got"] is activity and seen["declaration"] is main_built.declaration


def test_10_build_market_ties_to_the_features(main_built: Built) -> None:
    market, declaration = main_built.market, main_built.declaration
    windows = decl.effective_windows(declaration.input_rule)
    assert market.kept == decl.SIGNALS
    assert market.windows == windows
    keys = {(s, length) for s in decl.SIGNALS for length in decl.LOOKBACKS_BY_SIGNAL[s]}
    assert set(market.scores.matrices) == keys and len(market.scores.matrices) == 13
    direct = feat.scores_from_activity(
        market.panel,
        market.trades,
        masked_months={s: windows[s][1] for s in market.kept},
        signals=market.kept,
    )
    for key, matrix in direct.matrices.items():
        assert np.array_equal(market.scores.matrices[key], matrix, equal_nan=True), key
    assert market.panel is market.activity.panel
    assert market.universe is market.activity.universe
    assert market.trades is market.activity.trades
    with pytest.raises(dataclasses.FrozenInstanceError):
        market.kept = ()  # type: ignore[misc]


def test_11_the_scores_carry_the_declared_masks(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = ft.make_frames(MARKET_SEED, 12, 230, ft.D0_2020)
    activity = ft.market_of(frames)
    windows = {"avol": ("2020-01", ()), "ats": ("2020-01", ("2020-05",)), "vret": ("2020-01", ())}
    monkeypatch.setattr(decl, "effective_windows", lambda rule: windows)
    stub = SimpleNamespace(kept=decl.SIGNALS, input_rule=object())
    market = m.build_market(activity, stub)
    # (a) the windows of the declaration are kept.
    assert market.windows["ats"] == ("2020-01", ("2020-05",))
    # (b) the ats matrices equal the masked call, the others equal the unmasked call.
    masked = feat.scores_from_activity(
        activity.panel, activity.trades, masked_months={"ats": ("2020-05",), "avol": (), "vret": ()}
    )
    plain = feat.scores_from_activity(activity.panel, activity.trades)
    for (name, length), matrix in market.scores.matrices.items():
        expected = masked.matrices[(name, length)] if name == "ats" else plain.matrices[(name, length)]
        assert np.array_equal(matrix, expected, equal_nan=True), (name, length)
    # (c) Hand rows (UNVERIFIED): 2020-05 is the rows 121 to 151 of the panel (January 31, February 29, March 31 and
    # April 30 days come first). A score at row t needs the rows t - 60 to t (L = 1), so the ats L1 score is missing on
    # the rows 121 to 211 and present again on row 212 and on the rows 60 to 120. The avol L1 score is present on the
    # rows 60 to 229 and missing on the rows 0 to 59.
    ats1 = market.scores.matrices[("ats", 1)]
    assert np.isnan(ats1[121:212]).all()
    assert np.isfinite(ats1[212]).all()
    assert np.isfinite(ats1[60:121]).all()
    avol1 = market.scores.matrices[("avol", 1)]
    assert np.isnan(avol1[:60]).all()
    assert np.isfinite(avol1[60:230]).all()


def test_12_book_prepared_and_its_refusals(main_built: Built) -> None:
    market = main_built.market
    prep = m.book_prepared(market)
    assert isinstance(prep, as1_cells.AS1Prepared)
    assert prep.panel is market.panel and prep.scores is market.scores
    matrices = dict(market.scores.matrices)
    shorter = {**matrices, ("avol", 1): matrices[("avol", 1)][:-1]}
    wide = dataclasses.replace(market, scores=feat.ActivityScores(MappingProxyType(shorter)))
    with pytest.raises(ValueError, match="must be a float64 array of shape"):
        m.book_prepared(wide)
    single = {**matrices, ("avol", 1): matrices[("avol", 1)].astype(np.float32)}
    thin = dataclasses.replace(market, scores=feat.ActivityScores(MappingProxyType(single)))
    with pytest.raises(ValueError, match="must be a float64 array of shape"):
        m.book_prepared(thin)
    assert isinstance(m.book_prepared(short_market(market, SHORT_DAYS)), as1_cells.AS1Prepared)


# 13 and 14. The plan


def test_13_the_plan(main: W, tmp_path: Path) -> None:
    context = make_context(make_config(main), tmp_path)
    planned = m.plan(context)
    declaration, _ = m.rebuild_declaration(main.paths, context.datasets)
    trial_lines = decl.trial_lines(decl.SIGNALS)
    ids = [decl.line_id(line) for line in trial_lines] + list(decl.control_ids())
    assert [p.record_id for p in planned] == ids
    assert len(planned) == 425 and len(set(ids)) == 425
    assert sum(p.kind == "trial" for p in planned) == 416 and sum(p.kind == "control" for p in planned) == 9
    total = sum(p.configurations for p in planned)
    registry = scan.STUDIES[decl.PLANNED_KEY].planned_cells
    assert total == declaration.counts["charged"] == decl.PLANNED_CHARGED == registry == 425
    assert all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", p.record_id) for p in planned)
    by_id = {p.record_id: p for p in planned}
    line_of = {decl.line_id(line): line for line in trial_lines}
    for p in planned:
        if p.kind == "trial":
            assert p.target == "relative-rank" and p.horizon == "1d"
            assert p.input == m.INPUT_OF_SIGNAL[line_of[p.record_id].signal]
        else:
            assert p.target == "control" and p.horizon == "1d" and p.input == m.CONTROL_INPUT
    assert by_id["as1-avol-L7-mom-H7-U50-q5-d0"].universe == "top-50-by-quote-volume"
    assert by_id["as1-eqw-H7-U30"].universe == "top-30-by-quote-volume"
    assert by_id[decl.BASELINE_FLAT_ID].universe == "none"
    panel = main_world_panel(main)
    assert all(p.span == (int(panel.days[0]), int(panel.days[-1]) + DAY) for p in planned)
    assert all(p.span[1] <= EXPLORE_END_MS for p in planned)
    # The carriers' ids are disjoint from the planned ids (a test may call `book.cell_id` and `decl.carrier`).
    carriers = {book.cell_id(decl.carrier(line)) for line in trial_lines}
    assert not carriers & set(ids)
    assert len(m._MARKET) == 1
    runner.validate_plan(planned)
    # The 416 lines are the 208 delay-0 cells, then the same cells at delay 1.
    assert all(line.delay == 0 for line in trial_lines[:208]) and all(line.delay == 1 for line in trial_lines[208:])
    for first, second in zip(trial_lines[:208], trial_lines[208:], strict=True):
        assert decl.line_id(first).removesuffix("-d0") == decl.line_id(second).removesuffix("-d1")


def main_world_panel(w: W) -> book.Panel:
    return m.load_activity(w.paths).panel


def test_14_plan_refusals(main: W, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    good = make_context(make_config(main), tmp_path)
    planned = m.plan(good)
    declaration, _ = m.rebuild_declaration(main.paths, good.datasets)
    m._MARKET.clear()

    # (a) A wrong declaration hash is refused before the market is read.
    def reached(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("reached the market")

    with monkeypatch.context() as mp:
        mp.setattr(m, "load_market", reached)
        wrong = make_context(make_config(main, declarationHash="f" * 64), tmp_path)
        with pytest.raises(m.ConfigError, match="differs"):
            m.plan(wrong)
    # (b) A bad AS1_WORKERS is refused before the declaration is rebuilt.
    with monkeypatch.context() as mp:
        mp.setenv(m.WORKERS_ENV, "7")
        mp.setattr(m, "rebuild_declaration", reached)
        with pytest.raises(ValueError, match=m.WORKERS_ENV):
            m.plan(good)
    assert m._MARKET == {}
    # (c) The tie of the plan to the declaration and to the registry.
    with pytest.raises(m.ConfigError, match="charges 424"):
        m.check_charged(planned[:-1], declaration)
    assert m.check_charged(planned, declaration) is None
    with pytest.raises(m.ConfigError, match="charges"):
        m.check_charged(planned, SimpleNamespace(counts={"charged": 424}))
    with pytest.raises(m.ConfigError, match="the registry plans"):
        m.check_charged(planned[:-1], SimpleNamespace(counts={"charged": 424}))
    # (d) A config that `parse_config` refuses is refused by the plan.
    bad = make_context(make_config(main, include_holdout_a=False, declarationHash=HEX_A), tmp_path)
    with pytest.raises(m.ConfigError, match="must be true"):
        m.plan(bad)


# 15 and 16. The preflight file


def test_15_the_preflight_file_reader(main: W, tmp_path: Path) -> None:
    facts = m.read_preflight(main.preflight_path, sha_of(main.preflight_path))
    assert set(facts) == {"base", "as1"}
    with pytest.raises(m.ConfigError, match="changed after the runner fingerprinted it"):
        m.read_preflight(main.preflight_path, HEX_E)
    broken = tmp_path / "broken.json"
    broken.write_text("not json", encoding="utf-8")
    with pytest.raises(m.ConfigError, match="not valid JSON"):
        m.read_preflight(broken, sha_of(broken))
    document = read_facts(main)
    without_missing_bars = copy.deepcopy(document)
    del without_missing_bars["base"]["missingBars"]
    without_totals = copy.deepcopy(document)
    del without_totals["base"]["fundingGaps"]["totals"]
    without_availability = copy.deepcopy(document)
    del without_availability["as1"]["availability"]
    cases: dict[str, Any] = {
        "a JSON list": [],
        "a dict without as1": {"base": document["base"]},
        "an as1 without availability": without_availability,
        "a base without missingBars": without_missing_bars,
        "a fundingGaps without totals": without_totals,
    }
    for label, bad in cases.items():
        path = tmp_path / f"{label.replace(' ', '_')}.json"
        sha = write_facts(path, bad)
        with pytest.raises(m.ConfigError, match="the preflight file"):
            m.read_preflight(path, sha)


def test_16_the_preflight_check(main: W, main_built: Built, monkeypatch: pytest.MonkeyPatch) -> None:
    facts = read_facts(main)
    declaration, market = main_built.declaration, main_built.market
    assert m.check_preflight(facts, declaration, market) is None
    candidates = [
        entry
        for per_signal in facts["as1"]["availability"].values()
        for per_length in per_signal.values()
        for group in per_length["firstDayWith10Candidates"].values()
        for entry in group.values()
    ]
    assert len(candidates) == 208

    def refused(bad: dict[str, Any], fragment: str) -> None:
        with pytest.raises(m.ConfigError, match="the preflight file") as caught:
            m.check_preflight(bad, declaration, market)
        assert fragment in str(caught.value)

    kept = copy.deepcopy(facts)
    kept["as1"]["keptSignals"] = ["avol"]
    refused(kept, "kept signals")
    windows = copy.deepcopy(facts)
    windows["as1"]["windows"]["ats"]["firstMonth"] = "1999-01"
    refused(windows, "windows differ")
    removed = copy.deepcopy(facts)
    del removed["as1"]["availability"]["avol"]["1"]["firstDayWith10Candidates"]["H1-d0"]["30"]
    refused(removed, "candidate entry avol L1 H1-d0 U30")
    excluded = tamper(facts, "avol", 1, "H1-d0", 100, None)
    refused(excluded, "candidate entry avol L1 H1-d0 U100")
    refused(tamper(facts, "avol", 7, "H7-d0", 30, "1999-01-01"), "candidate entry avol L7 H7-d0 U30")
    refused(tamper(facts, "avol", 7, "H7-d0", 30, 5), "candidate entry avol L7 H7-d0 U30")
    absent = copy.deepcopy(facts)
    del absent["as1"]["availability"]["ats"]
    refused(absent, "candidate entry ats")
    summary = copy.deepcopy(facts)
    summary["base"]["summary"]["symbolsInPanel"] += 1
    refused(summary, "universe summary differs")
    # Ruling 13.3 of build brief 62f2: a file from which the report section cannot be built is refused here.
    no_bar_days = copy.deepcopy(facts)
    del no_bar_days["as1"]["usable"]["avol"]["barDays"]
    refused(no_bar_days, "report section cannot be built")
    no_defects = copy.deepcopy(facts)
    no_defects["as1"]["defects"] = []
    refused(no_defects, "report section cannot be built")
    no_reader = copy.deepcopy(facts)
    no_reader["base"]["reader"] = []
    refused(no_reader, "report section cannot be built")

    # An exception outside the five classes is not turned into a ConfigError.
    def interrupted(_facts: Any) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(m, "_preflight_section", interrupted)
    with pytest.raises(KeyboardInterrupt):
        m.check_preflight(facts, declaration, market)


# 17 to 19. The look-ahead cases


def test_17_the_look_ahead_cases() -> None:
    cases = m.causal_cases()
    assert len(cases) == 9 and len({c.name for c in cases}) == 9
    assert cases[0].name == "as1-causal-scores"
    assert [c.name for c in cases[1:]] == [c.name for c in x1_cells.causal_cases()]
    assert causality.check_all(cases, seed=CAUSAL_TEST_SEED) == 9
    assert [c.name for c in m.causal_cases(None)] == [c.name for c in m.causal_cases(SimpleNamespace())]
    doc = " ".join((m.causal_cases.__doc__ or "").split())
    for text in ("x1-causal-res-mom", "book.signal", "is never run under the patches of tests 36 and 37"):
        assert text in doc, text


def test_18_the_causal_frame_and_a_planted_look_ahead() -> None:
    cases = m.causal_cases()
    frame = cases[0].frame
    assert frame.shape == (160, 29)
    assert int(frame["dayTime"].iloc[0]) == 18_993 * DAY
    assert frame["dayTime"].diff().dropna().eq(DAY).all()
    assert int(frame["dayTime"].iloc[-1]) + DAY <= EXPLORE_END_MS
    for i in range(m.CAUSAL_COINS):
        open_, high, low, close = (frame[f"{name}_{i}"].to_numpy() for name in ("open", "high", "low", "close"))
        volume, quote, trades = (frame[f"{name}_{i}"].to_numpy() for name in ("volume", "quote_volume", "trades"))
        assert (low <= np.minimum(open_, close)).all() and (np.maximum(open_, close) <= high).all()
        assert (volume > 0).all()
        assert np.allclose(quote, volume * close)
        assert (trades > 0).all() and np.array_equal(trades, np.floor(trades))
        assert np.array_equal(open_[1:], close[:-1])
    # Hand values (UNVERIFIED): close_0[0] = 100 + 5 sin(0.3), open_0[0] = 100, volume_0[0] = 1050 (cos 0 is 1).
    assert np.isclose(frame["close_0"].iloc[0], 100 + 5 * np.sin(0.3))
    assert frame["open_0"].iloc[0] == 100.0
    assert frame["volume_0"].iloc[0] == 1050.0
    out = m._score_columns(frame)
    assert len(out.columns) == 52 and "avol_L1_0" in out.columns and "vret_L30_3" in out.columns
    assert out.index.equals(frame.index)
    # The first finite row of a score is L + 59 (UNVERIFIED): 60 for L = 1 and 89 for L = 30.
    assert out["avol_L1_0"].iloc[:60].isna().all() and np.isfinite(out["avol_L1_0"].iloc[60])
    assert out["vret_L30_0"].iloc[:89].isna().all() and np.isfinite(out["vret_L30_0"].iloc[89])

    # A planted look-ahead: a builder that reads the next row's trade count (or close) is caught by the check.
    def leaky_of(column: str) -> Callable[[pd.DataFrame], pd.DataFrame]:
        def build(f: pd.DataFrame) -> pd.DataFrame:
            peeked = f.copy()
            for i in range(m.CAUSAL_COINS):
                peeked[f"{column}_{i}"] = f[f"{column}_{i}"].shift(-1)
            return m._score_columns(peeked)

        return build

    for column in ("trades", "close"):
        planted = dataclasses.replace(cases[0], build=leaky_of(column))
        with pytest.raises(causality.CausalityError):
            causality.check_all([planted], seed=LEAK_SEED)


@pytest.mark.parametrize("which", ["book.signal", "Prepared.score"])
def test_19_the_x1_cases_are_not_carrier_cases(monkeypatch: pytest.MonkeyPatch, which: str) -> None:
    cases = m.causal_cases()
    if which == "book.signal":
        monkeypatch.setattr(book, "signal", boom)
    else:
        monkeypatch.setattr(x1_cells.Prepared, "score", boom)
    # The AS1 scores case computes no X1 score, so it passes under either patch.
    assert causality.check_all([cases[0]], seed=CAUSAL_TEST_SEED) == 1
    # The X1 case that scores a real `res` raises under either patch: it is not a carrier use.
    x1_case = next(c for c in cases if c.name == "x1-causal-res-mom")
    with pytest.raises(AssertionError):
        causality.check_all([x1_case], seed=CAUSAL_TEST_SEED)


# 20 and 21. Results


def test_20_results_as_x1s(scored: list[CellResult | ControlResult]) -> None:
    assert scored[0].status == STATUS_OK
    # By hand (UNVERIFIED): the first candidate row of LONG_LINE is 4 * 30 + 28 + 0 + 120 = 268, past the 260 days.
    assert scored[6].status != STATUS_OK
    assert all(r.status == STATUS_OK for r in scored[7:])
    for obj in (scored[0], scored[6], scored[7]):
        mine = m.to_result("some-id", obj)
        theirs = x1_study.to_result("some-id", obj)
        for f in dataclasses.fields(runner.Result):
            if f.name != "cost":
                assert_same(getattr(mine, f.name), getattr(theirs, f.name), f.name)
        assert_same(mine, xs2_study.to_result("some-id", obj))
    figure = m.to_result("id", scored[0]).segments[0]
    assert len(m.to_result("id", scored[0]).segments) == 1 and figure.label == m.SEGMENT_LABEL == "book"
    assert set(figure.extra) == {"pSign", "tail25Net", "tail10Net", "exits"}
    assert figure.null_name == "studentized-block-bootstrap"
    assert len(figure.null_draws) == DRAWS
    control = m.to_result("id", scored[7]).segments[0]
    assert control.observed is None and control.years
    nothing = m.to_result("id", scored[6])
    assert len(nothing.segments) == 1 and nothing.segments[0].years == ()
    assert nothing.notes.startswith("no figure: the series has")


def test_21_the_cost_text() -> None:
    text = m.cost_text()
    assert text == xs2_study.cost_text()
    for fragment in ("taker fee 5 bps a side", "50 bps beyond rank", "book views at tails of 25 and 10 bps"):
        assert fragment in text, fragment


# 22 to 26. The run


def test_22_a_run_end_to_end(cut: W, tmp_path: Path) -> None:
    context, planned, output = run_cut(cut, tmp_path)
    ids = [decl.line_id(line) for line in CUT_LINES] + list(CUT_CONTROLS)
    assert [p.record_id for p in planned] == ids
    assert [r.record_id for r in output.results] == ids
    runner.validate_results(planned, output.results)
    assert output.artifacts == ["daily.parquet", "weights.parquet", "funding.parquet", "features.parquet"]
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == sorted(output.artifacts)
    assert len(output.sections) == 7
    assert output.header[:2] == list(m.HEADER_LINES) and len(output.header) == 4
    declaration, _ = m.rebuild_declaration(context.paths, context.datasets)
    market = m.load_market(context.paths, declaration)
    direct = as1_cells.score_all(
        m.book_prepared(market),
        CUT_LINES,
        CUT_CONTROLS,
        module_seed=TEST_MODULE_SEED,
        sign_seed=TEST_SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=SIGN_DRAWS_CUT,
    )
    expected = [m.to_result(record_id, result) for record_id, result in zip(ids, direct, strict=True)]
    assert_same(output.results, expected)
    # By hand (UNVERIFIED): the first candidate row is 155, so each series holds at least 104 days.
    assert all(isinstance(r, CellResult) and r.status == STATUS_OK for r in direct[: len(CUT_LINES)])
    assert m._MARKET == {}


def raise_sigterm_in(context_manager: Callable[[], Any]) -> int | None:
    """Send this process a SIGTERM inside the context manager and return the exit code that unwinds, if any."""
    try:
        with context_manager():
            os.kill(os.getpid(), signal.SIGTERM)
            for _ in range(100):  # the handler runs between two bytecodes of the main thread
                pass
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else None
    return None


def test_23_sigterm_as_x1s() -> None:
    before = signal.getsignal(signal.SIGTERM)
    mine = raise_sigterm_in(m._sigterm_raises)
    theirs = raise_sigterm_in(x1_study._sigterm_raises)
    assert mine == theirs == 143 == m.TERMINATE_CODE == x1_study.TERMINATE_CODE
    assert signal.getsignal(signal.SIGTERM) is before
    assert issubclass(m.Terminated, SystemExit) and issubclass(x1_study.Terminated, SystemExit)
    assert m.Terminated(143).code == x1_study.Terminated(143).code == 143


def test_23_a_a_run_ends_with_the_terminate_code(cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    out.mkdir()
    context = make_context(make_config(cut), out)
    planned = m.plan(context)

    def killed(*args: Any, **kwargs: Any) -> Any:
        os.kill(os.getpid(), signal.SIGTERM)
        for _ in range(100):
            pass
        raise AssertionError("the handler did not run")

    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(m, "score_part", killed)
    with pytest.raises(m.Terminated) as caught:
        m.run(context, planned)
    assert caught.value.code == m.TERMINATE_CODE
    assert signal.getsignal(signal.SIGTERM) is before


def test_24_run_refusals(cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, main_built: Built) -> None:
    out = tmp_path / "out"
    out.mkdir()
    context = make_context(make_config(cut), out)
    planned = m.plan(context)
    with pytest.raises(ValueError, match="planned records"):
        m.run(context, planned[::-1])
    with pytest.raises(ValueError, match="planned records"):
        m.run(context, planned[:-1])
    wrong = make_context(make_config(cut, declarationHash="f" * 64), out)
    with pytest.raises(m.ConfigError, match="differs"):
        m.run(wrong, planned)
    market = main_built.market
    key = m._market_key(context)
    other = dataclasses.replace(market.universe, classes_sha256=HEX_E)
    m._MARKET[key] = m.AS1Market(
        activity=feat.ActivityMarket(universe=other, trades=market.trades),
        scores=market.scores,
        kept=market.kept,
        windows=market.windows,
    )
    with pytest.raises(m.ConfigError, match="classes file"):
        m.run(context, planned)
    m._MARKET[key] = dataclasses.replace(market, kept=("avol",))
    with pytest.raises(m.ConfigError, match="keeps"):
        m.run(context, planned)
    # A preflight file that changed on disk after the fingerprint (a copy with one space appended).
    copied = tmp_path / "preflight_copy.json"
    copied.write_bytes(cut.preflight_path.read_bytes() + b" ")
    changed = dataclasses.replace(context, paths={**context.paths, m.PREFLIGHT_ID: copied})
    with pytest.raises(m.ConfigError, match="changed after the runner fingerprinted it"):
        m.run(changed, planned)
    # An engine that returns its results in another order is a loud error that names the position.
    real = as1_cells.score_all

    def swapped(*args: Any, **kwargs: Any) -> list[Any]:
        results = real(*args, **kwargs)
        results[0], results[1] = results[1], results[0]
        return results

    planned = m.plan(context)
    monkeypatch.setattr(as1_cells, "score_all", swapped)
    with pytest.raises(ValueError, match="result 0"):
        m.run(context, planned)


def test_24_a_same_ids_equals_the_copies() -> None:
    cases = [(["a", "b"], ["a", "b"]), (["a", "b"], ["a", "c"]), (["a"], ["a", "b"]), ([], [])]
    for planned_ids, got_ids in cases:
        outcomes = []
        for function in (m._same_ids, xs2_study._same_ids, c1m_study._same_ids):
            try:
                function("what", planned_ids, got_ids)
                outcomes.append(None)
            except ValueError as exc:
                outcomes.append(str(exc))
        assert outcomes[0] == outcomes[1] == outcomes[2]
    assert m._line_ids(CUT_LINES, CUT_CONTROLS) == [decl.line_id(line) for line in CUT_LINES] + list(CUT_CONTROLS)
    assert m._line_ids([], CUT_CONTROLS) == xs2_study._line_ids([], CUT_CONTROLS) == list(CUT_CONTROLS)


def test_25_keys_are_line_ids_when_lines_share_a_carrier(
    cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scored: list[CellResult | ControlResult]
) -> None:
    avol0, avol1, ats0, ats1, vret0, vret1 = CUT_LINES
    # By hand (UNVERIFIED): equal L, direction, H, U, weights and delay give an equal carrier whatever the signal.
    assert decl.carrier(avol0) == decl.carrier(ats0) == decl.carrier(vret0)
    assert decl.carrier(avol1) == decl.carrier(ats1) == decl.carrier(vret1)
    recorded: list[str] = []
    real = m.to_result

    def spy(record_id: str, scored_result: Any) -> Any:
        recorded.append(record_id)
        return real(record_id, scored_result)

    out = tmp_path / "out"
    out.mkdir()
    context = make_context(make_config(cut), out)
    planned = m.plan(context)
    monkeypatch.setattr(m, "to_result", spy)
    m.run(context, planned)
    assert recorded == [p.record_id for p in planned]
    assert len(set(recorded)) == len(recorded) == 8
    assert not {book.cell_id(decl.carrier(line)) for line in CUT_LINES} & set(recorded)
    # Three signals on one carrier give three different tested statistics (UNVERIFIED).
    assert len({scored[k].observed for k in (0, 2, 4)}) == 3
    assert [r.cell_id for r in scored[:7] if isinstance(r, CellResult)] == [
        decl.line_id(line) for line in (*CUT_LINES, LONG_LINE)
    ]


def test_26_no_carrier_score_is_ever_computed_in_a_run(cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reference = run_cut(cut, tmp_path / "ref")[2].results
    monkeypatch.setattr(book, "signal", boom)
    monkeypatch.setattr(x1_cells.Prepared, "score", boom)
    # One worker: a patch does not reach a spawned worker. The two-worker path is covered by the cells tests. The
    # look-ahead cases are not run here (the docstring of `causal_cases` says why), and `book.residual_returns` is not
    # patched.
    patched = run_cut(cut, tmp_path / "patched")[2].results
    assert_same(patched, reference)


# 27 and 28. The starts check


def test_27_the_starts_check_by_hand(main: W, main_built: Built, scored: list[CellResult | ControlResult]) -> None:
    facts = read_facts(main)
    panel = main_built.market.panel
    line_results = [r for r in scored[:6] if isinstance(r, CellResult)]
    assert len(line_results) == 6
    # By hand (UNVERIFIED): the first candidate row of an L = 7, H = 7, delay-0 line is 4 * 7 + 7 + 0 + 120 = 155, and
    # the first series day is the decision day plus one.
    for k, name in ((0, "avol"), (2, "ats"), (4, "vret")):
        entry = facts["as1"]["availability"][name]["7"]["firstDayWith10Candidates"]["H7-d0"]["30"]
        assert entry == iso_day(int(panel.days[155]))
        assert line_results[k].start == 156
    report = m.check_starts(facts, list(CUT_LINES), line_results, panel)
    assert (report.checked, report.delay_one, report.no_figure) == (3, 3, 0)
    assert (report.min_gap, report.max_gap) == (0, 0)
    section = m._starts_section(report)
    assert section.startswith("## Starts and the preflight")
    for row in (
        "| delay-0 lines checked | 3 |",
        "| lines with no figure | 0 |",
        "| delay-1 lines with a figure (not checked) | 3 |",
        "| smallest gap in days | 0 |",
        "| largest gap in days | 0 |",
    ):
        assert row in section
    empty = m._starts_section(m.StartsReport(0, 7, 0, None, None))
    assert "| smallest gap in days | n/a |" in empty and "| largest gap in days | n/a |" in empty


def test_28_the_starts_check_refuses(main: W, main_built: Built, scored: list[CellResult | ControlResult]) -> None:
    facts = read_facts(main)
    panel = main_built.market.panel
    line_results = [r for r in scored[:6] if isinstance(r, CellResult)]
    start = line_results[0].start
    assert start is not None
    # (a) A day later than the start: the earliest row would be start + 1 > start.
    late = tamper(facts, "avol", 7, "H7-d0", 30, iso_day(int(panel.days[start])))
    with pytest.raises(m.ConfigError, match="before the first day the preflight allows"):
        m.check_starts(late, list(CUT_LINES), line_results, panel)
    # (b) No day for a line with a figure.
    none = tamper(facts, "avol", 7, "H7-d0", 30, None)
    with pytest.raises(m.ConfigError, match="names no day with 10 candidates"):
        m.check_starts(none, list(CUT_LINES), line_results, panel)
    # (c) An earlier day than the real one passes, and the gap is reported (UNVERIFIED: 156 - 101 = 55).
    early = tamper(facts, "avol", 7, "H7-d0", 30, iso_day(int(panel.days[100])))
    report = m.check_starts(early, list(CUT_LINES), line_results, panel)
    assert report.max_gap == start - 101 and report.min_gap == 0 and report.checked == 3
    # (d) A delay-1 line is not checked.
    delayed = tamper(facts, "avol", 7, "H7-d1", 30, None)
    assert m.check_starts(delayed, list(CUT_LINES), line_results, panel).delay_one == 3
    # (e) A line with no figure and no day is not an error.
    blank = tamper(facts, "vret", 30, "H28-d0", 30, None)
    report = m.check_starts(blank, [LONG_LINE], [scored[6]], panel)  # type: ignore[list-item]
    assert (report.no_figure, report.checked) == (1, 0)
    # (f) Lines and results of different lengths are refused.
    with pytest.raises(ValueError, match="zip"):
        m.check_starts(facts, list(CUT_LINES[:5]), line_results, panel)


# 29 to 32. The report sections


def test_29_the_report_sections(cut: W, tmp_path: Path, main_built: Built) -> None:
    _, _, output = run_cut(cut, tmp_path)
    declaration, digest = main_built.declaration, main_built.digest
    assert len(output.sections) == 7 and all(s.startswith("## ") for s in output.sections)
    assert [s.splitlines()[0] for s in output.sections] == [
        "## Declaration",
        "## Preflight (return free)",
        "## Starts and the preflight",
        "## Cells",
        "## Controls",
        "## Calendar years",
        "## Artifacts",
    ]
    assert output.header[0] == f"{m.MARK}."
    assert output.header[1] == "History ends 2025-01-01 (exploration end, exclusive). No figure here is a sealed read."
    cost = [line for line in output.header if line.startswith("Cost model:")]
    assert len(cost) == 1 and m.cost_text() in cost[0]
    last = output.header[-1]
    assert last.count(digest) == 2
    assert f"declaration file {digest}" in last and f"Declaration {digest}." in last
    assert f"preflight file {sha_of(cut.preflight_path)}" in last
    assert declaration.classes_sha256 in last and declaration.input_rule.file_sha256 in last
    text = "\n".join([*output.sections, *output.header])
    assert not any(symbol in text for symbol in cut.symbols)


def test_30_the_declaration_section_rows(main_built: Built) -> None:
    declaration, digest = main_built.declaration, main_built.digest
    rows = set(table_block(m._declaration_section(declaration, digest)))
    windows = decl.effective_windows(declaration.input_rule)
    for name in declaration.kept:
        assert f"| first month {name} | {windows[name][0]} |" in rows
        assert f"| masked months {name} | {len(windows[name][1])} |" in rows
    for key, label, value in (
        ("pairs", "pairs", 13),
        ("cells", "cells (delay 0)", 208),
        ("trialLines", "trial lines (charged)", 416),
        ("controls", "controls", 9),
        ("charged", "charged in all", 425),
        ("planned", "planned", 425),
        ("unrun", "unrun", 0),
    ):
        assert declaration.counts[key] == value
        assert f"| {label} | {value} |" in rows
    for label, value in (
        ("declaration hash", digest),
        ("kept signals", ", ".join(declaration.kept)),
        ("module seed", declaration.module_seed),
        ("sign seed", declaration.sign_seed),
        ("calibration seed", declaration.calibration_seed),
        ("exchangeInfo sha256", declaration.exchange_info_sha256),
        ("constants source sha256", declaration.constants_source_sha256),
        ("input rule file sha256", declaration.input_rule.file_sha256),
        ("classes file sha256", declaration.classes_sha256),
        ("code digest", declaration.code_digest),
    ):
        assert f"| {label} | {value} |" in rows
    for name, sha in declaration.fingerprints.items():
        assert f"| fingerprint {name} | {sha} |" in rows
    assert not any("price test" in row for row in rows)


def test_31_the_preflight_section_prints_numbers_of_coins_only(main_built: Built, main: W) -> None:
    facts = read_facts(main)
    symbols = list(main_built.market.panel.symbols)
    facts["base"]["fundingGaps"]["noFundingFile"] = symbols[:3]
    facts["base"]["missingBars"]["perCoin"] = {s: (2 if i < 4 else 0) for i, s in enumerate(symbols)}
    facts["base"]["missingBars"]["total"] = 8
    facts["as1"]["availability"]["avol"]["1"]["firstDayWith10Candidates"]["H7-d0"]["30"] = None
    section = m._preflight_section(facts)
    assert "| coins with no funding file | 3 |" in section
    assert "| coins with a missing bar inside their life | 4 |" in section
    assert not any(symbol in section for symbol in symbols)
    assert facts["as1"]["availabilityNote"] in section
    # 13 pairs times 6 groups is 78 data rows of 7 columns (UNVERIFIED).
    candidates = table_after(section, "| signal | lookback | hold | delay |")
    assert len(candidates) == 2 + 78 and all(len(cells_of(line)) == 7 for line in candidates)
    rows = {tuple(cells_of(line)[:4]): cells_of(line)[4:] for line in candidates[2:]}
    assert len(rows) == 78
    assert rows[("avol", "L1", "H1", "d0")][2] == "n/a"
    assert rows[("avol", "L1", "H1", "d1")][2] == "n/a"
    assert rows[("avol", "L1", "H7", "d0")][0] == "n/a"
    assert rows[("avol", "L1", "H7", "d0")][1] != "n/a"
    fresh = table_after(section, "| signal | lookback | U = 30 |")
    assert len(fresh) == 2 + 13


def test_32_the_cell_table_and_the_year_table(scored: list[CellResult | ControlResult], main_built: Built) -> None:
    panel = main_built.market.panel
    line_list = [*CUT_LINES, LONG_LINE]
    line_results = [r for r in scored[:7] if isinstance(r, CellResult)]
    control_results = [r for r in scored[7:] if isinstance(r, ControlResult)]
    assert len(line_results) == 7 and len(control_results) == 2
    table = table_block(m._cell_table(line_results, panel))
    headers = cells_of(table[0])
    assert headers == [
        "cell",
        "start day",
        "days",
        "observed t",
        "p",
        "pSign",
        "gross sum",
        "net sum",
        "turnover a day",
        "mean held",
        "share beyond rank 50",
        "long gross",
        "short gross",
        "net without funding",
        "raw t",
        "twin raw t",
        "net tail 25",
        "net tail 10",
        "exits",
    ]
    assert len(table) == 2 + 7
    for line, row in zip(line_list, table[2:], strict=True):
        cells = cells_of(row)
        assert len(cells) == 19 and cells[0] == decl.line_id(line)
    # By hand (UNVERIFIED): the first series day of the six cut lines is row 156.
    for row in table[2:8]:
        assert cells_of(row)[1] == iso_day(int(panel.days[156]))
    assert cells_of(table[8]) == [decl.line_id(LONG_LINE), "no figure", *["n/a"] * 17]
    assert len(table_block(m._control_table(control_results))) == 2 + 2
    years = table_block(m._year_table(line_list, line_results))
    row_2024 = next(row for row in years if row.startswith("| 2024 |"))
    assert cells_of(row_2024)[1] == "3"
    # The delay comes from the AS1Cell and not from the carrier: with every line at delay 1 no cell is counted.
    delayed = [dataclasses.replace(line, delay=1) for line in line_list]
    assert len(table_block(m._year_table(delayed, line_results))) == 2
    assert (m._fmt(None), m._fmt(3), m._fmt(0.5)) == ("n/a", "3", "0.5")


# 33 and 34. The sealed span


def test_33_nothing_after_the_end_of_exploration(main: W, main_built: Built, tmp_path: Path) -> None:
    market = main_built.market
    assert int(market.panel.days[-1]) < EXPLORE_END_MS
    assert int(market.panel.days[-1]) + DAY <= EXPLORE_END_MS
    planned = m.plan(make_context(make_config(main), tmp_path))
    assert all(p.span[1] <= EXPLORE_END_MS for p in planned)
    reader = read_facts(main)["base"]["reader"]
    assert reader["bars"]["sealedFiles"] == reader["funding"]["sealedFiles"] == len(main.symbols)
    for pull in ("bars", "funding"):
        assert reader[pull]["sealedRows"] == reader[pull]["afterEndRows"] == 0
    section = m._preflight_section(read_facts(main))
    assert f"| bars sealedFiles | {len(main.symbols)} |" in section
    assert "| bars sealedRows | 0 |" in section


def test_34_the_sealed_span_is_refused_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    # (a) A frame set that runs past the end of exploration is refused by the loader.
    frames = ft.make_frames(MARKET_SEED, 12, 15, ms_of("2024-12-20"))
    with pytest.raises(UniverseError, match="beyond the end of exploration"):
        feat.market_from_frames(frames, ft.funding_of(frames), **ft.IDS)
    # (b) A market built any other way is refused at the study, before anything else is read.
    sealed = SimpleNamespace(panel=SimpleNamespace(days=np.array([ms_of("2025-01-01")], dtype=np.int64)), trades=None)
    with pytest.raises(ValueError, match="holds a day in the sealed span"):
        m.build_market(sealed, SimpleNamespace(kept=decl.SIGNALS, input_rule=object()))
    # (c) A last day of 2024-12-31 ends exactly at the end of exploration and passes that refusal.
    edge = SimpleNamespace(panel=SimpleNamespace(days=np.array([ms_of("2024-12-31")], dtype=np.int64)), trades=None)
    sentinel = object()
    monkeypatch.setattr(decl, "effective_windows", lambda rule: {name: ("2020-01", ()) for name in decl.SIGNALS})
    monkeypatch.setattr(feat, "scores_from_activity", lambda *args, **kwargs: sentinel)
    market = m.build_market(edge, SimpleNamespace(kept=decl.SIGNALS, input_rule=object()))
    assert isinstance(market, m.AS1Market) and market.scores is sentinel
    # (d) The book part refuses a panel that reaches 2025-01-01.
    reaching = m.AS1Market(
        activity=SimpleNamespace(
            panel=SimpleNamespace(days=np.array([ms_of("2025-01-01")], dtype=np.int64)),
            universe=SimpleNamespace(funding={}),
            trades=None,
        ),  # type: ignore[arg-type]
        scores=SimpleNamespace(matrices={}),  # type: ignore[arg-type]
        kept=decl.SIGNALS,
        windows={},
    )
    with pytest.raises(ValueError, match="reaches 2025-01-01 or later"):
        m.book_prepared(reaching)


# 35. No reserved seed is drawn


def reserved_hits(recorded: Sequence[int], allowed: Sequence[int]) -> list[int]:
    """The recorded seeds that are reserved or not one of the allowed test seeds."""
    return [seed for seed in recorded if decl.seed_is_reserved(seed) or seed not in allowed]


def test_35_the_judge_has_a_self_test() -> None:
    allowed = (TEST_MODULE_SEED, TEST_SIGN_SEED, CAUSAL_TEST_SEED)
    assert reserved_hits([TEST_MODULE_SEED, TEST_SIGN_SEED], allowed) == []
    later = decl.LATER_STUDY_SEEDS[0]  # a list value only, nothing is drawn with it
    assert reserved_hits([TEST_MODULE_SEED, later], allowed) == [later]
    assert reserved_hits([TEST_MODULE_SEED, 99], allowed) == [99]
    assert reserved_hits([], allowed) == []


def test_35_a_no_reserved_seed_is_drawn(cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cell_seeds: list[int] = []
    sign_seeds: list[int] = []
    causal_seeds: list[int] = []
    real_rng, real_sign, real_check = book.cell_rng, x1_cells.sign_matrix, causality.check_all

    def rng(module_seed: int, cell_name: str) -> Any:
        cell_seeds.append(module_seed)
        return real_rng(module_seed, cell_name)

    def sign(days: Any, sign_seed: int, draws: int = DRAWS) -> Any:
        sign_seeds.append(sign_seed)
        return real_sign(days, sign_seed, draws)

    def check(cases: Any, *, seed: int) -> int:
        causal_seeds.append(seed)
        return real_check(cases, seed=seed)

    monkeypatch.setattr(book, "cell_rng", rng)
    monkeypatch.setattr(x1_cells, "sign_matrix", sign)
    monkeypatch.setattr(causality, "check_all", check)
    run_cut(cut, tmp_path)
    causality.check_all(m.causal_cases(), seed=CAUSAL_TEST_SEED)
    assert cell_seeds and sign_seeds and causal_seeds
    allowed = (TEST_MODULE_SEED, TEST_SIGN_SEED, CAUSAL_TEST_SEED)
    assert set(cell_seeds) == {TEST_MODULE_SEED} and set(sign_seeds) == {TEST_SIGN_SEED}
    assert set(causal_seeds) == {CAUSAL_TEST_SEED}
    assert reserved_hits([*cell_seeds, *sign_seeds, *causal_seeds], allowed) == []
    assert len(cell_seeds) >= len(CUT_LINES)


# 36. The source has no carrier use


# The imports of the module, as (module, name) pairs. A plain `import x` is (x, None).
ALLOWED_IMPORTS: frozenset[tuple[str, str | None]] = frozenset(
    {
        ("contextlib", None),
        ("hashlib", None),
        ("json", None),
        ("math", None),
        ("os", None),
        ("re", None),
        ("signal", None),
        ("threading", None),
        ("numpy", None),
        ("pandas", None),
        ("__future__", "annotations"),
        ("collections.abc", "Iterator"),
        ("collections.abc", "Mapping"),
        ("collections.abc", "Sequence"),
        ("dataclasses", "dataclass"),
        ("pathlib", "Path"),
        ("types", "MappingProxyType"),
        ("typing", "Any"),
        ("sandbox", "EXPLORE_END_MS"),
        ("sandbox", "as1_artifacts"),
        ("sandbox", "as1_cells"),
        ("sandbox", "book"),
        ("sandbox", "costs"),
        ("sandbox", "runner"),
        ("sandbox", "x1_cells"),
        ("sandbox", "as1_declaration"),
        ("sandbox", "as1_features"),
        ("sandbox.calibrate_x1", "code_digest"),
        ("sandbox.causality", "CausalCase"),
        ("sandbox.runlog", "MARK"),
        ("sandbox.runner", "Context"),
        ("sandbox.runner", "Planned"),
        ("sandbox.runner", "Result"),
        ("sandbox.runner", "Segment"),
        ("sandbox.runner", "StudyOutput"),
        ("sandbox.runner", "Year"),
        ("sandbox.x1_cells", "MAX_WORKERS"),
        ("sandbox.x1_cells", "STATUS_OK"),
        ("sandbox.x1_cells", "CellResult"),
        ("sandbox.x1_cells", "ControlResult"),
        ("sandbox.x1_universe", "iso_day"),
        ("sandbox.x1_universe", "load_classes"),
    }
)
BOOK_ALLOWED = {"DAY_MS", "MIN_STAT_DAYS", "Panel", "has_bar"}
FORBIDDEN_ATTRIBUTES = {
    "carrier",
    "stale_lags",
    "stale_lag_values",
    "warmup_days",
    "score_cell",
    "score_book_cell",
    "_cell_books",
    "cell",
}
GENERATOR_CALLS = {"default_rng", "RandomState", "seed"}


def choice_violations(source: str) -> list[str]:
    """Every `# CHOICE:` comment block must name an original (XS2, X1 or C1m) in its consecutive comment lines."""
    comments = [
        (tok.start[0], tok.string)
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT
    ]
    found: list[str] = []
    for at, (row, text) in enumerate(comments):
        if not text.startswith("# CHOICE:"):
            continue
        joined, last = text, row
        for next_row, next_text in comments[at + 1 :]:
            if next_row != last + 1:
                break
            joined += " " + next_text
            last = next_row
        if not any(name in joined for name in ("XS2", "X1", "C1m")):
            found.append(f"a CHOICE comment at line {row} names no original")
    return found


def source_violations(source: str) -> list[str]:
    """The rules of test 36 on a source text: a message per violation."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (alias.name, None) not in ALLOWED_IMPORTS:
                    found.append(f"import outside the allowed list: {alias.name}")
                if alias.name == "random" or alias.name.startswith("numpy.random"):
                    found.append("an import of random")
                if alias.name == "argparse":
                    found.append("an import of argparse")
                if any(part.startswith(("xs2_", "c1m")) for part in alias.name.split(".")):
                    found.append("an import of an xs2 or c1m module")
                if "as1_preflight" in alias.name.split("."):
                    found.append("an import of as1_preflight")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                if (module, alias.name) not in ALLOWED_IMPORTS:
                    found.append(f"import outside the allowed list: {module}.{alias.name}")
                if alias.name.startswith("_"):
                    found.append("an underscore name imported")
                if alias.name == "cell_id":
                    found.append("the name cell_id imported")
                if alias.name == "as1_preflight" or module.endswith("as1_preflight"):
                    found.append("an import of as1_preflight")
                parts = [*module.split("."), alias.name]
                if any(part.startswith(("xs2_", "c1m")) for part in parts):
                    found.append("an import of an xs2 or c1m module")
                if module.startswith("sandbox.studies"):
                    found.append("an import of a study module")
                if module == "random" or module.startswith("numpy.random"):
                    found.append("an import of random")
                if module == "argparse":
                    found.append("an import of argparse")
        elif isinstance(node, ast.Attribute):
            owner = node.value.id if isinstance(node.value, ast.Name) else None
            if owner == "book" and node.attr not in BOOK_ALLOWED:
                found.append(f"book.{node.attr} is not an allowed use of X1's book code")
            if owner == "x1_cells" and node.attr != "causal_cases":
                found.append(f"x1_cells.{node.attr} is not an allowed use of X1's cells code")
            if node.attr in FORBIDDEN_ATTRIBUTES:
                found.append(f"a use of the attribute {node.attr}")
            if owner == "decl" and node.attr == "carrier":
                found.append("decl.carrier is the guard of the carrier")
        elif isinstance(node, ast.Name):
            if node.id in {"cell", "carrier"}:
                found.append(f"a name {node.id}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "cell_id":
                found.append("a call of an attribute cell_id")
            if isinstance(func, ast.Name) and func.id in {"cell_id", "print"}:
                found.append(f"a call of {func.id}")
            called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if called in GENERATOR_CALLS:
                found.append(f"a call of {called}")
        elif isinstance(node, ast.FunctionDef):
            if node.name in {"main", "build_parser"}:
                found.append(f"a function {node.name}")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.startswith("EXPLORE_END"):
                    found.append("a definition of EXPLORE_END")
        elif isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            if node.value in decl.OWN_SEEDS or decl.seed_is_reserved(node.value):
                found.append("an integer that is a reserved or own seed")
    return [*found, *choice_violations(source)]


def test_36_the_source_has_no_carrier_use() -> None:
    assert source_violations(inspect.getsource(m)) == []


def test_36_a_the_check_has_self_tests() -> None:
    bad = {
        "book.signal(x)": "book.signal(x)",
        "from sandbox.book import cell_id": "from sandbox.book import cell_id",
        "book.cell_id(c)": "book.cell_id(c)",
        "x1_cells.score_cell(p, c)": "x1_cells.score_cell(p, c)",
        "decl.carrier(line)": "decl.carrier(line)",
        "result.cell": "x = result.cell",
        "import random": "import random",
        "np.random.default_rng(1)": "import numpy as np\nnp.random.default_rng(1)",
        "from sandbox.studies import x1_cross_section": "from sandbox.studies import x1_cross_section",
        "import sandbox.as1_preflight": "import sandbox.as1_preflight",
        'print("x")': 'print("x")',
        "import argparse": "import argparse",
        "from sandbox import xs2_cells": "from sandbox import xs2_cells",
        "EXPLORE_END_MS = 5": "EXPLORE_END_MS = 5",
        "an own seed": f"x = {declared('CALIBRATION_SEED')}",
        "a CHOICE that names no original": "# CHOICE: copy of something\nx = 1\n",
    }
    for name, snippet in bad.items():
        assert source_violations(snippet), name
    assert source_violations("def f(result):\n    return result.cell_id") == []
    assert source_violations("# CHOICE: copy of XS2's thing\nx = 1\n") == []


def test_36_b_mutated_copies_of_the_module_are_flagged() -> None:
    real = inspect.getsource(m)
    assert source_violations(real) == []
    for extra in ("x = book.signal", "y = decl.carrier", "z = np.random.default_rng(1)"):
        assert source_violations(real + "\n" + extra + "\n"), extra


# 37. The text rules


def line_scan(text: str) -> list[str]:
    """The lines that name the end of exploration and let something other than the code set it."""
    return [
        line
        for line in text.splitlines()
        if re.search(r"EXPLORE_END|explore_end|exploreEnd", line)
        and re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line)
    ]


def test_37_the_text_rules() -> None:
    text = inspect.getsource(m)
    assert (m.__doc__ or "").splitlines()[0] == (
        "Study AS1, the core: activity states as a cross-sectional book. SANDBOX, exploration, no claim."
    )
    assert line_scan(text) == []
    assert not re.search(r"^EXPLORE_END(_MS)?\s*=", text, flags=re.MULTILINE)
    assert re.findall(r"environ(?:\.get)?\(\s*\"([A-Z0-9_]+)\"|getenv\(\s*\"([A-Z0-9_]+)\"", text) == []
    assert "add_argument(" not in text
    assert all(ord(char) < 128 for char in text)
    assert "\u2013" not in text and "\u2014" not in text
    assert not re.search(r"^\s*-{3,}\s*$", text, flags=re.MULTILINE)
    assert "pins=" not in text
    # No semicolon in a comment or a docstring.
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            assert ";" not in tok.string, tok.string
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            doc = ast.get_docstring(node)
            assert doc is None or ";" not in doc, getattr(node, "name", "module")
    # The judge has a self-test.
    flagged = "x = EXPLORE_END_MS  # os.environ"
    assert line_scan(flagged) == [flagged]


# 38 and 39. The test seeds and the charged count


def test_38_the_seeds_of_the_test_file_are_taken_and_not_reserved() -> None:
    assert len(SEEDS) == 6 and len(set(SEEDS)) == 6
    for seed in SEEDS:
        assert isinstance(seed, int) and 49170 <= seed <= 49199
        assert seed >= decl.TEST_SEED_FLOOR
        assert not decl.seed_is_reserved(seed)
        assert seed not in decl.OWN_SEEDS
    tree = ast.parse(TEST_SOURCE.read_text(encoding="utf-8"))
    named: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in ("seed", "module_seed", "sign_seed"):
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, int) and not isinstance(value.value, bool):
                named.append(value.value)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            positional = [*node.args.posonlyargs, *node.args.args]
            for arg, default in zip(reversed(positional), reversed(node.args.defaults), strict=False):
                if (
                    arg.arg == "seed"
                    and isinstance(default, ast.Constant)
                    and isinstance(default.value, int)
                    and not isinstance(default.value, bool)
                ):
                    named.append(default.value)
            for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True):
                if (
                    arg.arg == "seed"
                    and isinstance(default, ast.Constant)
                    and isinstance(default.value, int)
                    and not isinstance(default.value, bool)
                ):
                    named.append(default.value)
    assert all(isinstance(value, int) and 49170 <= value <= 49199 for value in named)
    own_names = {
        "MODULE_SEED",
        "SIGN_SEED",
        "CALIBRATION_SEED",
        "CALIBRATION_TIMING_SEED",
        "STUDY_TIMING_SEED",
        "VIEW_SEED",
        "TRIAL_SEED",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in own_names, node.attr
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert not decl.seed_is_reserved(node.value), node.value
            assert node.value not in decl.OWN_SEEDS, node.value


def test_39_the_charged_count_ties_to_the_registry_and_the_declaration() -> None:
    assert decl.COUNTS["charged"] == 425
    assert decl.PLANNED_CHARGED == 425
    assert decl.PLANNED_KEY not in scan.PLANNED_BRIEFS
    assert scan.STUDIES[decl.PLANNED_KEY].planned_cells == 425
    assert len(decl.trial_lines(decl.SIGNALS)) == 416
    assert len(decl.control_ids()) == 9
    assert len(m.lines(decl.SIGNALS)) + len(m.controls()) == 425
    assert m.STUDY_ID == decl.STUDY_ID == "as1-activity-states"
    assert m.__name__ == "sandbox.studies.as1_activity_states"
