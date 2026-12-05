"""Tests for sandbox.studies.xs2_flow_activity (build brief 32e1, draft 3): the config, the declaration rebuilt at run
time, the market, the plan, the look-ahead cases, the results, the run, the report sections and the preflight command.

Every file here is synthetic and lives under a temporary folder: a world of 45 coins over 200 days that end before
2025-01-01 (with one sealed file of 2025-01 per symbol that nothing may open), a classes file, a Stage 0 verdict file
and a price test file that are consistent with it. No real pull, export or verdict file is read. No reserved seed is
passed to anything: the study's seeds are patched to small test seeds (`TEST_MODULE_SEED`, `TEST_SIGN_SEED`) in every
test that builds a config, scores or runs, and tests 1 and 2 only compare with the declared names. Each test name
carries the number of the test table of the brief (`test_NN_...`); the tests that tie a copied helper to its original
carry a letter after the number.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import hashlib
import inspect
import json
import os
import signal
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_x1_universe as ut
import test_sandbox_xs2_declaration as dt
import test_sandbox_xs2_features as ft

from sandbox import EXPLORE_END_MS, book, causality, runner, x1_cells, xs2_cells
from sandbox import xs2_declaration as decl
from sandbox import xs2_features as feat
from sandbox.calibrate_x1 import code_digest
from sandbox.studies import c1m_carry_positioning as c1m_study
from sandbox.studies import x1_cross_section as x1_study
from sandbox.studies import xs2_flow_activity as m
from sandbox.x1_cells import STATUS_OK, CellResult, ControlResult
from sandbox.x1_universe import REQUIRED_COINS, iso_day, load_classes

DAY = 86_400_000
HEX_A, HEX_B, HEX_E = dt.HEX_A, dt.HEX_B, dt.HEX_E
COMMIT = "0" * 40
# Small test seeds, none of them in `decl.SEEDS_IN_USE` or in the reserved list (asserted by `patch_seeds`).
TEST_MODULE_SEED = 3101
TEST_SIGN_SEED = 3102
CAUSAL_TEST_SEED = 3103
WORLD_SEED = 7301
DRAWS = 100
# A sign draw count that differs from DRAWS, so that a run that swaps the two counts is seen.
SIGN_DRAWS_CUT = 120
# Every seed that the brief reserves: the seeds in use of the declaration and its five own seeds, read from the module
# at import time (before any test patches a seed).
RESERVED = (
    *decl.SEEDS_IN_USE,
    decl.CALIBRATION_SEED,
    decl.MODULE_SEED,
    decl.SIGN_SEED,
    decl.TIMING_SEED,
    decl.TRIAL_SEED,
)
CUT_LINES = (
    decl.XS2Cell("tbi", 3, "mom", 7, 30, "q5", 0),
    decl.XS2Cell("tbi", 3, "mom", 7, 30, "q5", 1),
    decl.XS2Cell("clv", 3, "mom", 7, 30, "q5", 0),
    decl.XS2Cell("clv", 3, "mom", 7, 30, "q5", 1),
)
CUT_CONTROLS = ("xs2-eqw-H7-U30", decl.BASELINE_FLAT_ID)
LONG_LINE = decl.XS2Cell("tbi", 30, "mom", 28, 30, "q5", 0)
SHORT_DAYS = 45


# Worlds on disk


def ms_of(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp()) * 1000


def month_of(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m")


# CHOICE: `frame_lines` writes the twelve fields of a kline row (the format of `ft.kline_line`) from a frame of
# `ft.make_frame`, whose high and low differ from the close by a random amount, so that the close location is not
# the constant 0 that `ft.kline_line` gives.
def frame_lines(frame: pd.DataFrame) -> dict[str, list[str]]:
    """The kline rows of a frame, grouped by the month of their open."""
    out: dict[str, list[str]] = {}
    for row in frame.itertuples(index=False):
        t = int(row.openTime)
        o, h, lo, c, v, qv, taker = (
            float(x) for x in (row.open, row.high, row.low, row.close, row.volume, row.quoteVolume, row.takerBuyVolume)
        )
        line = f"{t},{o!r},{h!r},{lo!r},{c!r},{v!r},{t + DAY - 1},{qv!r},10,{taker!r},{taker * c!r},0"
        out.setdefault(month_of(t), []).append(line)
    return out


def funding_lines(first_ms: int, n_days: int) -> dict[str, list[str]]:
    """Three settlements a day from the first day on, the last one on the last day, grouped by month."""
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
    price_path: Path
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
            m.PRICE_TEST_ID: self.price_path,
            m.BARS_ID: self.bars_dir,
            m.FUNDING_ID: self.fund_dir,
        }

    @property
    def datasets(self) -> list[dict[str, str]]:
        return [
            {"id": m.CLASSES_ID, "path": str(self.classes_path), "kind": "file"},
            {"id": m.INPUT_RULE_ID, "path": str(self.rule_path), "kind": "file"},
            {"id": m.PRICE_TEST_ID, "path": str(self.price_path), "kind": "file"},
            {"id": m.BARS_ID, "path": str(self.bars_dir), "kind": "sums"},
            {"id": m.FUNDING_ID, "path": str(self.fund_dir), "kind": "sums"},
        ]


def build_world(
    root: Path, *, start: str, n_days: int, rule_kwargs: dict[str, Any] | None = None, n_extra: int = 35
) -> W:
    """45 coins (the ten of `REQUIRED_COINS` and 35 more, the last five listed late), bars and funding by month, one
    sealed file of 2025-01 per symbol and per pull, a classes file, a Stage 0 file and a price test file."""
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
        for month, lines in frame_lines(frame).items():
            key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-{month}.zip"
            rows.append({"key": key, "symbol": symbol, "period": month})
            zips[key] = "\n".join(lines)
        for month, lines in funding_lines(first, n_days - offset).items():
            key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
            f_rows.append({"key": key, "symbol": symbol, "period": month})
            f_zips[key] = "\n".join(["calc_time,funding_interval_hours,last_funding_rate", *lines])
        # The sealed month: a valid file that holds a row of 2025-01-02, which no reader may open.
        key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-2025-01.zip"
        rows.append({"key": key, "symbol": symbol, "period": "2025-01"})
        zips[key] = ft.kline_line(sealed_ms, 10.0, 100.0, 40.0)
        key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-2025-01.zip"
        f_rows.append({"key": key, "symbol": symbol, "period": "2025-01"})
        f_zips[key] = "calc_time,funding_interval_hours,last_funding_rate\n" + f"{sealed_ms},8,0.0001"
    bars_dir = ft.write_pull(root / "bars", "um-1d", symbols, rows, zips)
    fund_dir = ft.write_pull(root / "fund", "um-funding", symbols, f_rows, f_zips)
    classes_path = ut.write_json(root / "classes.json", ut.classes_body(dict.fromkeys(extras, True)))
    classes = load_classes(classes_path)
    bars_fp = feat.pull_fingerprint(bars_dir, dataset="um-1d")
    rule_path = root / "input_rule.json"
    rule_hash = dt.write_doc(rule_path, dt.rule_document(classes.file_sha256, **(rule_kwargs or {})))
    price_path = root / "price_test.json"
    dt.write_doc(price_path, dt.price_document(classes.file_sha256, fingerprint=bars_fp))
    return W(
        root=root,
        bars_dir=bars_dir,
        fund_dir=fund_dir,
        classes_path=classes_path,
        rule_path=rule_path,
        price_path=price_path,
        pins=decl.Stage0Pins(rule_hash, dt.COVERAGE_HASH, dt.MONTHLY_HASH, classes.file_sha256),
        symbols=symbols,
        start_ms=start_ms,
        n_days=n_days,
        bars_fp=bars_fp,
        fund_fp=feat.pull_fingerprint(fund_dir, dataset="um-funding"),
    )


@pytest.fixture(scope="module")
def main_world(tmp_path_factory: pytest.TempPathFactory) -> W:
    return build_world(tmp_path_factory.mktemp("xs2_study_main"), start="2024-06-15", n_days=200)


@pytest.fixture(scope="module")
def masked_world(tmp_path_factory: pytest.TempPathFactory) -> W:
    """200 days from 2020-02-01 and a Stage 0 file that masks the months 2020-03 and 2020-07 for `tbi` only."""
    bars = list(dt.DEFAULT_COLUMN)
    tbi = list(dt.DEFAULT_COLUMN)
    clv = list(dt.DEFAULT_COLUMN)
    for month in (2, 6):
        bars[month] = 60
        clv[month] = 60
        tbi[month] = 50
    return build_world(
        tmp_path_factory.mktemp("xs2_study_masked"),
        start="2020-02-01",
        n_days=200,
        rule_kwargs={"bars": bars, "tbi": tbi, "clv": clv},
    )


def patch_seeds(mp: pytest.MonkeyPatch) -> None:
    """The declaration's own seed check reads these two module names at call time and holds the patched values."""
    assert TEST_MODULE_SEED != TEST_SIGN_SEED
    for seed in (TEST_MODULE_SEED, TEST_SIGN_SEED, CAUSAL_TEST_SEED, WORLD_SEED):
        assert seed not in RESERVED
    mp.setattr(decl, "MODULE_SEED", TEST_MODULE_SEED)
    mp.setattr(decl, "SIGN_SEED", TEST_SIGN_SEED)


def activate(mp: pytest.MonkeyPatch, w: W) -> None:
    """Small test seeds, the world's Stage 0 pins in place of the declared ones, and one worker."""
    patch_seeds(mp)
    dt.use_pins(mp, w.pins)
    mp.delenv(m.WORKERS_ENV, raising=False)


def make_config(w: W, **changes: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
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
        study="sandbox.studies.xs2_flow_activity",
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
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "datasets": [
            {"id": m.CLASSES_ID, "path": "/classes.json", "kind": "file"},
            {"id": m.INPUT_RULE_ID, "path": "/input_rule.json", "kind": "file"},
            {"id": m.PRICE_TEST_ID, "path": "/price_test.json", "kind": "file"},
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
    market: m.XS2Market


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
    """Four lines (a delay-0 line and its delay-1 line for each signal), two controls and 100 draws."""
    monkeypatch.setattr(m, "lines", lambda kept: CUT_LINES)
    monkeypatch.setattr(m, "controls", lambda: CUT_CONTROLS)
    monkeypatch.setattr(m, "NULL_RESAMPLES", DRAWS)
    monkeypatch.setattr(m, "SIGN_DRAWS", SIGN_DRAWS_CUT)
    return main


def short_market(market: m.XS2Market, n: int = SHORT_DAYS) -> m.XS2Market:
    """The first `n` days of a market: the panel, the taker array, the score matrices."""
    panel = market.panel
    sliced = {
        f.name: getattr(panel, f.name)[:n] if isinstance(getattr(panel, f.name), np.ndarray) else getattr(panel, f.name)
        for f in dataclasses.fields(panel)
    }
    cut_panel = book.Panel(**sliced)
    universe = replace(market.universe, panel=cut_panel)
    flow = feat.FlowMarket(universe=universe, taker_buy=market.flow.taker_buy[:n])
    scores = feat.FlowScores({key: matrix[:n] for key, matrix in market.scores.matrices.items()})
    return m.XS2Market(flow=flow, scores=scores, kept=market.kept, windows=market.windows)


def score_cut(market: m.XS2Market, line_list: Sequence[decl.XS2Cell], control_list: Sequence[str]) -> list[Any]:
    return m.score_part(
        market,
        line_list,
        control_list,
        module_seed=TEST_MODULE_SEED,
        sign_seed=TEST_SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )


@dataclass
class Scored:
    cells: list[CellResult]
    controls: list[ControlResult]
    no_figure: CellResult


@pytest.fixture(scope="module")
def scored(main_built: Built) -> Scored:
    results = score_cut(main_built.market, CUT_LINES, CUT_CONTROLS)
    short = score_cut(short_market(main_built.market), [LONG_LINE], [])
    return Scored(results[: len(CUT_LINES)], results[len(CUT_LINES) :], short[0])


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


# 1 and 2. The config


def test_01_config_refusals() -> None:
    config = memory_config()
    assert m.parse_config(config).module_seed == decl.MODULE_SEED
    kinds = {e["id"]: e["kind"] for e in config["datasets"]}
    cases: dict[str, Any] = {"not a dict": []}
    for key in m.CONFIG_KEYS:
        cases[f"missing {key}"] = {k: v for k, v in config.items() if k != key}
    cases["unknown key workers"] = memory_config(workers=2)
    cases["holdout false"] = memory_config(include_holdout_a=False)
    cases["lockbox 1"] = memory_config(include_lockbox=1)
    cases["seed True"] = memory_config(seed=True)
    cases["wrong seed"] = memory_config(seed=TEST_MODULE_SEED)
    cases["sign seed True"] = memory_config(sign_seed=True)
    cases["wrong sign seed"] = memory_config(sign_seed=TEST_SIGN_SEED)
    cases["seed as float"] = memory_config(seed=float(decl.MODULE_SEED))
    cases["sign seed as float"] = memory_config(sign_seed=float(decl.SIGN_SEED))
    four = config["datasets"][:4]
    cases["four datasets"] = memory_config(datasets=four)
    wrong_kind = [dict(e) for e in config["datasets"]]
    wrong_kind[3]["kind"] = "file"
    cases["one wrong kind"] = memory_config(datasets=wrong_kind)
    cases["a sixth dataset"] = memory_config(
        datasets=[*config["datasets"], {"id": "um-metrics", "path": "/um-metrics", "kind": "sums"}]
    )
    duplicated = [dict(e) for e in config["datasets"]]
    duplicated[4] = dict(duplicated[3])
    cases["a duplicated id"] = memory_config(datasets=duplicated)
    cases["datasets not a list"] = memory_config(datasets="five")
    cases["a hash of 63 characters"] = memory_config(declarationHash="a" * 63)
    cases["an upper-case hash"] = memory_config(declarationHash="A" + "a" * 63)
    cases["a hash that is not text"] = memory_config(declarationHash=12345)
    assert kinds == m.DATASET_KINDS
    for name, bad in cases.items():
        try:
            m.parse_config(bad)
        except m.ConfigError:
            continue
        pytest.fail(f"not refused: {name}")


def test_02_a_valid_config() -> None:
    settings = m.parse_config(memory_config(declarationHash=HEX_B))
    assert settings == m.Settings(module_seed=decl.MODULE_SEED, sign_seed=decl.SIGN_SEED, declaration_hash=HEX_B)
    assert settings.module_seed == decl.MODULE_SEED and settings.sign_seed == decl.SIGN_SEED
    assert issubclass(m.ConfigError, ValueError)


def test_02_a_the_module_holds_no_seed_value_of_its_own() -> None:
    # The module reads the declaration's names at call time: a patched value is the one the config must hold.
    with pytest.MonkeyPatch.context() as mp:
        patch_seeds(mp)
        settings = m.parse_config(memory_config(seed=TEST_MODULE_SEED, sign_seed=TEST_SIGN_SEED))
        assert (settings.module_seed, settings.sign_seed) == (TEST_MODULE_SEED, TEST_SIGN_SEED)
        with pytest.raises(m.ConfigError):
            m.parse_config(memory_config(seed=TEST_SIGN_SEED))
        with pytest.raises(m.ConfigError):
            m.parse_config(memory_config(sign_seed=TEST_MODULE_SEED))
    tree = ast.parse(inspect.getsource(m))
    for node in tree.body:
        targets = (
            node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        )
        assert not {"MODULE_SEED", "SIGN_SEED", "SEED"} & {t.id for t in targets if isinstance(t, ast.Name)}


# 3. Workers


@pytest.mark.parametrize("text", [None, "1", "6", "7", "0", "-1", "+2", "02", "two", ""])
def test_03_workers_equal_x1s(monkeypatch: pytest.MonkeyPatch, text: str | None) -> None:
    assert m.WORKERS_ENV == "XS2_WORKERS" and x1_cells.WORKERS_ENV == "X1_WORKERS"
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
    assert (theirs is None) == (text in {"7", "0", "-1", "+2", "02", "two", ""})
    assert m.MAX_WORKERS == x1_cells.MAX_WORKERS == 6


# 4. The input labels


def test_04_the_input_labels() -> None:
    assert set(m.INPUT_OF_SIGNAL) == set(decl.SIGNALS)
    assert dict(m.INPUT_OF_SIGNAL) == {"tbi": "volume-taker-flow", "clv": "price-ohlcv"}
    for value in (*m.INPUT_OF_SIGNAL.values(), m.CONTROL_INPUT):
        assert value in runner.INPUTS
    assert "relative-rank" in runner.TARGETS and "control" in runner.TARGETS
    with pytest.raises(TypeError):
        m.INPUT_OF_SIGNAL["tbi"] = "x"  # type: ignore[index]


# 5 to 8. The declaration


def test_05_the_declaration_is_rebuilt(main: W) -> None:
    datasets = runner.fingerprint(main.datasets)
    declaration, digest = m.rebuild_declaration(main.paths, datasets)
    sha = {d["id"]: d["sha256"] for d in datasets}
    classes = load_classes(main.classes_path)
    direct = decl.build_declaration(
        classes,
        decl.load_input_rule(main.rule_path, pins=main.pins),
        decl.load_price_test(main.price_path, sha[m.PRICE_TEST_ID]),
        {"um-1d": sha[m.BARS_ID], "um-funding": sha[m.FUNDING_ID]},
        code_digest(),
        pins=main.pins,
    )
    assert digest == decl.declaration_hash(direct) == decl.declaration_hash(declaration)
    assert declaration.code_digest == code_digest()
    assert declaration.kept == ("tbi", "clv")
    assert dict(declaration.counts) == dict(decl.COUNTS_BY_KEPT[("tbi", "clv")])
    assert declaration.module_seed == TEST_MODULE_SEED and declaration.sign_seed == TEST_SIGN_SEED


def test_06_the_runners_fingerprint_is_the_pulls(main_world: W) -> None:
    by_id = {d["id"]: d["sha256"] for d in runner.fingerprint(main_world.datasets)}
    assert by_id[m.BARS_ID] == feat.pull_fingerprint(main_world.bars_dir) == main_world.bars_fp
    assert by_id[m.FUNDING_ID] == feat.pull_fingerprint(main_world.fund_dir) == main_world.fund_fp
    sums = (main_world.bars_dir / "SHA256SUMS").read_bytes()
    assert by_id[m.BARS_ID] == hashlib.sha256(sums).hexdigest()
    for dataset_id, path in (
        (m.CLASSES_ID, main_world.classes_path),
        (m.INPUT_RULE_ID, main_world.rule_path),
        (m.PRICE_TEST_ID, main_world.price_path),
    ):
        assert by_id[dataset_id] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_07_rebuild_refusals(main: W, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    datasets = runner.fingerprint(main.datasets)

    def with_sha(name: str, sha: str) -> list[dict[str, str]]:
        return [{"id": d["id"], "sha256": sha if d["id"] == name else d["sha256"]} for d in datasets]

    # 1. A classes file that changed after the fingerprint: the file at the path is another one.
    other = load_classes(main.classes_path)
    body = json.loads(main.classes_path.read_text(encoding="utf-8"))
    body["folders"]["ZZZUSDT"] = body["folders"]["BTCUSDT"]
    changed = ut.write_json(tmp_path / "classes_changed.json", body)
    assert load_classes(changed).file_sha256 != other.file_sha256
    paths = {**main.paths, m.CLASSES_ID: changed}
    with pytest.raises(m.ConfigError, match="classes file changed"):
        m.rebuild_declaration(paths, datasets)

    # 2. An input rule file that changed after the fingerprint (the pins follow the new file, so the declaration's own
    # refusal does not come first).
    rule_doc = json.loads(main.rule_path.read_text(encoding="utf-8"))
    rule_doc["field9"]["barRows"] += 1
    rule_copy = tmp_path / "input_rule_changed.json"
    new_hash = dt.write_doc(rule_copy, rule_doc)
    assert new_hash != hashlib.sha256(main.rule_path.read_bytes()).hexdigest()
    dt.use_pins(monkeypatch, replace(main.pins, input_rule_file=new_hash))
    with pytest.raises(m.ConfigError, match="input rule file changed"):
        m.rebuild_declaration({**main.paths, m.INPUT_RULE_ID: rule_copy}, datasets)
    dt.use_pins(monkeypatch, main.pins)

    # 3. A price test file whose fingerprint in `datasets` is another hash.
    with pytest.raises(decl.DeclarationError):
        m.rebuild_declaration(main.paths, with_sha(m.PRICE_TEST_ID, HEX_E))

    # 4. A `datasets` list without `um-funding`.
    without = [d for d in datasets if d["id"] != m.FUNDING_ID]
    with pytest.raises(m.ConfigError, match=m.FUNDING_ID):
        m.rebuild_declaration(main.paths, without)

    # 4b. Any one of the five ids missing is a ConfigError that names it.
    for missing_id in m.DATASET_KINDS:
        with pytest.raises(m.ConfigError, match=missing_id):
            m.rebuild_declaration(main.paths, [d for d in datasets if d["id"] != missing_id])

    # 5. An `um-1d` fingerprint that differs from the bars fingerprint of the price test.
    with pytest.raises(decl.DeclarationError, match="um-1d"):
        m.rebuild_declaration(main.paths, with_sha(m.BARS_ID, HEX_E))

    # The unchanged inputs are accepted.
    declaration, _ = m.rebuild_declaration(main.paths, datasets)
    assert declaration.kept == ("tbi", "clv")


def test_08_no_pins_from_outside() -> None:
    for function in (m.rebuild_declaration, m.plan, m._run, m.run, m.run_preflight):
        assert "pins" not in inspect.signature(function).parameters
    assert "pins=" not in inspect.getsource(m)
    # The declaration's functions keep their default pins, which the module therefore uses.
    assert decl.load_input_rule.__kwdefaults__["pins"] is decl.STAGE0_PINS
    assert decl.build_declaration.__kwdefaults__["pins"] is decl.STAGE0_PINS


# 9. The market


def same_panel(a: book.Panel, b: book.Panel) -> None:
    for f in dataclasses.fields(a):
        assert_same(getattr(a, f.name), getattr(b, f.name), f.name)


def test_09_load_market_calls_its_two_parts(main: W, main_built: Built, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, Any]] = []
    flow = object()
    result = object()

    def fake_flow(paths: Mapping[str, Path]) -> Any:
        calls.append(("load_flow", paths))
        return flow

    def fake_build(got_flow: Any, declaration: Any) -> Any:
        calls.append(("build_market", (got_flow, declaration)))
        return result

    monkeypatch.setattr(m, "load_flow", fake_flow)
    monkeypatch.setattr(m, "build_market", fake_build)
    paths = main.paths
    assert m.load_market(paths, main_built.declaration) is result
    assert [name for name, _ in calls] == ["load_flow", "build_market"]
    assert calls[0][1] is paths
    assert calls[1][1][0] is flow and calls[1][1][1] is main_built.declaration


def test_09_a_load_flow_equals_open_market(main: W) -> None:
    mine = m.load_flow(main.paths)
    direct = feat.open_market(main.bars_dir, main.fund_dir, load_classes(main.classes_path))
    same_panel(mine.panel, direct.panel)
    assert_same(mine.taker_buy, direct.taker_buy)


def test_09_b_the_scores_carry_the_declared_masks(masked_world: W, monkeypatch: pytest.MonkeyPatch) -> None:
    activate(monkeypatch, masked_world)
    datasets = runner.fingerprint(masked_world.datasets)
    declaration, _ = m.rebuild_declaration(masked_world.paths, datasets)
    windows = decl.effective_windows(declaration.input_rule, declaration.price_test)
    assert tuple(windows["tbi"][1]) == ("2020-03", "2020-07") and tuple(windows["clv"][1]) == ()
    market = m.load_market(masked_world.paths, declaration)
    assert market.kept == declaration.kept and dict(market.windows) == windows
    direct = feat.scores_from_flow(
        market.flow.panel,
        market.flow.taker_buy,
        masked_months={s: windows[s][1] for s in declaration.kept},
        signals=declaration.kept,
    )
    assert set(market.scores.matrices) == set(direct.matrices)
    for key, matrix in direct.matrices.items():
        assert_same(market.scores.matrices[key], matrix, str(key))
    months = np.array([month_of(int(d)) for d in market.panel.days])
    for length in decl.LOOKBACKS:
        tbi, clv = (feat.signal_matrix(market.scores, s, length) for s in ("tbi", "clv"))
        for month in ("2020-03", "2020-07"):
            rows = months == month
            assert rows.any()
            # A window that holds a day of a masked month has no tbi score, whatever the coin.
            assert np.isnan(tbi[rows]).all()
        assert clv.shape == tbi.shape
    clv1 = feat.signal_matrix(market.scores, "clv", 1)
    assert np.isfinite(clv1[months == "2020-03"]).any()
    tbi1 = feat.signal_matrix(market.scores, "tbi", 1)
    assert np.isfinite(tbi1[months == "2020-04"]).any()


# 10 and 11. The plan


def test_10_the_plan(main: W, tmp_path: Path) -> None:
    config = make_config(main)
    context = make_context(config, tmp_path)
    planned = m.plan(context)
    declaration, _ = m.rebuild_declaration(main.paths, context.datasets)
    kept = declaration.kept
    ids = [decl.line_id(line) for line in decl.trial_lines(kept)] + list(decl.control_ids())
    assert [p.record_id for p in planned] == ids
    assert len(planned) == 329
    assert sum(p.kind == "trial" for p in planned) == 320 and sum(p.kind == "control" for p in planned) == 9
    assert sum(p.configurations for p in planned) == declaration.counts["charged"] == 329
    by_id = {p.record_id: p for p in planned}
    assert all(p.target == "relative-rank" and p.horizon == "1d" for p in planned if p.kind == "trial")
    assert all(p.target == "control" and p.horizon == "1d" for p in planned if p.kind == "control")
    assert by_id["xs2-tbi-L7-mom-H7-U50-q5-d0"].universe == "top-50-by-quote-volume"
    assert by_id["xs2-tbi-L7-mom-H7-U50-q5-d0"].input == "volume-taker-flow"
    assert by_id["xs2-clv-L7-mom-H7-U50-q5-d0"].input == "price-ohlcv"
    assert by_id["xs2-eqw-H7-U30"].universe == "top-30-by-quote-volume"
    assert by_id[decl.BASELINE_FLAT_ID].universe == m.NO_UNIVERSE == "none"
    line_of = {decl.line_id(line): line for line in decl.trial_lines(kept)}
    assert all(p.input == m.INPUT_OF_SIGNAL[line_of[p.record_id].signal] for p in planned if p.kind == "trial")
    assert all(p.input == m.CONTROL_INPUT == "price-ohlcv" for p in planned if p.kind == "control")
    assert all(p.span[1] <= EXPLORE_END_MS for p in planned)
    carriers = {book.cell_id(decl.carrier(line)) for line in decl.trial_lines(kept)}
    assert not carriers & set(ids)
    assert len(m._MARKET) == 1


def test_11_plan_refusals(main: W, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("reached the market")

    monkeypatch.setattr(m, "load_market", boom)
    context = make_context(make_config(main, declarationHash="f" * 64), tmp_path)
    with pytest.raises(m.ConfigError, match="differs"):
        m.plan(context)
    good = make_context(make_config(main), tmp_path)
    monkeypatch.setenv(m.WORKERS_ENV, "7")
    monkeypatch.setattr(m, "rebuild_declaration", boom)
    with pytest.raises(ValueError, match=m.WORKERS_ENV):
        m.plan(good)
    assert m._MARKET == {}


# 12. The look-ahead cases


def test_12_the_look_ahead_cases() -> None:
    cases = m.causal_cases()
    assert len(cases) == 9
    assert len({c.name for c in cases}) == 9
    assert cases[0].name == "xs2-causal-scores"
    assert [c.name for c in cases[1:]] == [c.name for c in x1_cells.causal_cases()]
    assert causality.check_all(cases, seed=CAUSAL_TEST_SEED) == 9
    assert m.CAUSAL_SEED not in RESERVED and m.CAUSAL_SEED not in decl.SEEDS_IN_USE

    def leaky(frame: pd.DataFrame) -> pd.DataFrame:
        peeked = frame.copy()
        for i in range(m.CAUSAL_COINS):
            peeked[f"taker_{i}"] = frame[f"taker_{i}"].shift(-1)
        return m._score_columns(peeked)

    planted = replace(cases[0], build=leaky)
    with pytest.raises(causality.CausalityError):
        causality.check_all([planted], seed=CAUSAL_TEST_SEED)
    # The frame of the real case has the shape the brief states.
    frame = cases[0].frame
    assert len(frame) == m.CAUSAL_DAYS == 120 and int(frame["dayTime"].iloc[0]) == 18_993 * DAY
    for i in range(m.CAUSAL_COINS):
        assert (frame[f"low_{i}"] <= frame[f"close_{i}"]).all() and (frame[f"close_{i}"] <= frame[f"high_{i}"]).all()
        assert ((frame[f"taker_{i}"] > 0) & (frame[f"taker_{i}"] < frame[f"volume_{i}"])).all()
    out = m._score_columns(frame)
    assert "tbi_L1_0" in out.columns and "clv_L30_3" in out.columns and len(out.columns) == 2 * 5 * m.CAUSAL_COINS
    assert out.index.equals(frame.index)


# 13 and 14. Results


def test_13_results_as_x1s(scored: Scored) -> None:
    assert scored.cells[0].status == STATUS_OK and scored.no_figure.status != STATUS_OK
    assert all(c.status == STATUS_OK for c in scored.controls)
    objects: list[CellResult | ControlResult] = [scored.cells[0], scored.no_figure, scored.controls[0]]
    for obj in objects:
        mine = m.to_result("some-id", obj)
        theirs = x1_study.to_result("some-id", obj)
        for f in dataclasses.fields(runner.Result):
            if f.name != "cost":
                assert_same(getattr(mine, f.name), getattr(theirs, f.name), f.name)
    figure = m.to_result("id", scored.cells[0]).segments[0]
    assert set(figure.extra) == {"pSign", "tail25Net", "tail10Net", "exits"}
    assert figure.null_name == m.NULL_NAME and figure.label == m.SEGMENT_LABEL == "book"
    assert len(figure.null_draws) == DRAWS
    control = m.to_result("id", scored.controls[0]).segments[0]
    assert control.observed is None and control.years
    nothing = m.to_result("id", scored.no_figure)
    assert nothing.notes is not None and nothing.notes.startswith("no figure")


def test_13_a_results_equal_c1ms_book_copy(scored: Scored) -> None:
    for obj in (scored.cells[0], scored.no_figure, scored.controls[0]):
        mine = m.to_result("some-id", obj)
        theirs = c1m_study._book_to_result("some-id", obj)
        for f in dataclasses.fields(runner.Result):
            if f.name != "cost":
                assert_same(getattr(mine, f.name), getattr(theirs, f.name), f.name)
    assert m.to_result("a", scored.cells[0]).cost == m.cost_text()


def test_14_the_cost_text() -> None:
    text = m.cost_text()
    assert f"taker fee {decl.FEE * 1e4:g} bps" in text
    assert f"{decl.TAIL_BPS:g} bps beyond" in text
    assert f"tails of {decl.VIEW_TAIL_BPS[1]:g} and {decl.VIEW_TAIL_BPS[0]:g} bps" in text
    assert "single-coin" not in text
    for upper, bps in m.costs.SLIPPAGE_TIERS:
        assert f"{bps:g} bps up to rank {upper}" in text


# 15. A run end to end


def run_cut(w: W, tmp_path: Path) -> tuple[runner.Context, list[runner.Planned], runner.StudyOutput]:
    context = make_context(make_config(w), tmp_path)
    planned = m.plan(context)
    return context, planned, m.run(context, planned)


def test_15_a_run_end_to_end(cut: W, tmp_path: Path) -> None:
    context, planned, output = run_cut(cut, tmp_path)
    ids = [decl.line_id(line) for line in CUT_LINES] + list(CUT_CONTROLS)
    assert [p.record_id for p in planned] == ids
    assert [r.record_id for r in output.results] == ids
    runner.validate_results(planned, output.results)
    assert output.artifacts == ["daily.parquet", "weights.parquet", "funding.parquet", "features.parquet"]
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(output.artifacts)
    declaration, _ = m.rebuild_declaration(context.paths, context.datasets)
    market = m.load_market(context.paths, declaration)
    direct = xs2_cells.score_all(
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
    assert all(isinstance(r, CellResult) and r.status == STATUS_OK for r in direct[: len(CUT_LINES)])
    assert m._MARKET == {}


# 16. SIGTERM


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


def test_16_sigterm_as_x1s() -> None:
    before = signal.getsignal(signal.SIGTERM)
    mine = raise_sigterm_in(m._sigterm_raises)
    theirs = raise_sigterm_in(x1_study._sigterm_raises)
    assert mine == theirs == 143 == m.TERMINATE_CODE == x1_study.TERMINATE_CODE
    assert signal.getsignal(signal.SIGTERM) is before
    assert issubclass(m.Terminated, SystemExit) and issubclass(x1_study.Terminated, SystemExit)
    assert m.Terminated(143).code == x1_study.Terminated(143).code == 143


def test_16_a_run_ends_with_the_terminate_code(cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = make_context(make_config(cut), tmp_path)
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


# 17. Run refusals


def test_17_run_refusals(cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, main_built: Built) -> None:
    context = make_context(make_config(cut), tmp_path)
    planned = m.plan(context)
    with pytest.raises(ValueError, match="planned records"):
        m.run(context, planned[::-1])
    with pytest.raises(ValueError, match="planned records"):
        m.run(context, planned[:-1])
    wrong = make_context(make_config(cut, declarationHash="f" * 64), tmp_path)
    with pytest.raises(m.ConfigError, match="differs"):
        m.run(wrong, planned)
    market = main_built.market
    key = m._market_key(context)
    other = replace(market.universe, classes_sha256=HEX_E)
    m._MARKET[key] = m.XS2Market(
        flow=feat.FlowMarket(universe=other, taker_buy=market.flow.taker_buy),
        scores=market.scores,
        kept=market.kept,
        windows=market.windows,
    )
    with pytest.raises(m.ConfigError, match="classes file"):
        m.run(context, planned)
    m._MARKET[key] = replace(market, kept=("tbi",))
    with pytest.raises(m.ConfigError, match="keeps"):
        m.run(context, planned)
    # An engine that returns its results in another order is a loud error that names the position.
    real = xs2_cells.score_all

    def swapped(*args: Any, **kwargs: Any) -> list[Any]:
        results = real(*args, **kwargs)
        results[0], results[1] = results[1], results[0]
        return results

    planned = m.plan(context)
    monkeypatch.setattr(xs2_cells, "score_all", swapped)
    with pytest.raises(ValueError, match="result 0"):
        m.run(context, planned)


def test_17_a_same_ids_equals_c1ms() -> None:
    cases = [(["a", "b"], ["a", "b"]), (["a", "b"], ["a", "c"]), (["a"], ["a", "b"]), ([], [])]
    for planned_ids, got_ids in cases:
        outcomes = []
        for function in (m._same_ids, c1m_study._same_ids):
            try:
                function("what", planned_ids, got_ids)
                outcomes.append(None)
            except ValueError as exc:
                outcomes.append(str(exc))
        assert outcomes[0] == outcomes[1]
    assert m._same_ids.__name__ == "_same_ids"


def test_17_b_line_ids() -> None:
    assert m._line_ids(CUT_LINES, CUT_CONTROLS) == [decl.line_id(line) for line in CUT_LINES] + list(CUT_CONTROLS)
    assert m._line_ids([], CUT_CONTROLS) == c1m_study._line_ids([], CUT_CONTROLS) == list(CUT_CONTROLS)
    ids = m._line_ids(CUT_LINES, [])
    assert len(set(ids)) == len(ids) == 4  # the tbi and clv lines of one carrier keep distinct keys


# 18. The panel of the scores


def test_18_the_scores_panel(main: W, main_built: Built, monkeypatch: pytest.MonkeyPatch) -> None:
    market = main_built.market
    assert market.panel is market.flow.panel
    seen: dict[str, Any] = {}
    real = xs2_cells.prepare_xs2

    def spy(panel: Any, funding: Any, scores: Any, *, scores_panel: Any) -> Any:
        seen.update(panel=panel, funding=funding, scores=scores, scores_panel=scores_panel)
        return real(panel, funding, scores, scores_panel=scores_panel)

    monkeypatch.setattr(xs2_cells, "prepare_xs2", spy)
    prepared = m.book_prepared(market)
    assert isinstance(prepared, xs2_cells.XS2Prepared)
    assert seen["panel"] is market.panel and seen["scores_panel"] is market.flow.panel
    assert seen["funding"] is market.universe.funding and seen["scores"] is market.scores
    monkeypatch.setattr(xs2_cells, "prepare_xs2", real)

    # (a) scores of a world with one day fewer, through `book_prepared`
    fewer = m.XS2Market(
        flow=market.flow,
        scores=feat.FlowScores({key: matrix[:-1] for key, matrix in market.scores.matrices.items()}),
        kept=market.kept,
        windows=market.windows,
    )
    with pytest.raises(ValueError, match="shape"):
        m.book_prepared(fewer)
    # (b) `prepare_xs2` with the other panel as `scores_panel`
    short = short_market(market, len(market.panel.days) - 1)
    with pytest.raises(ValueError, match="another panel"):
        xs2_cells.prepare_xs2(market.panel, market.universe.funding, short.scores, scores_panel=short.panel)
    # (c) an `XS2Market` is only built in `build_market` and in `timing_market` (the timing command has no declaration)
    tree = ast.parse(inspect.getsource(m))
    builders = {
        node.name: sum(
            1
            for call in ast.walk(node)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "XS2Market"
        )
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
    }
    assert builders["build_market"] == 1
    assert builders["timing_market"] == 1
    assert {name for name, count in builders.items() if count} == {"build_market", "timing_market"}
    for name in ("plan", "_run", "load_market", "run_preflight"):
        assert builders[name] == 0


# 19. The report sections


def test_19_the_report_sections(cut: W, tmp_path: Path, main_built: Built) -> None:
    context, planned, output = run_cut(cut, tmp_path)
    declaration, digest = main_built.declaration, main_built.digest
    assert len(output.sections) == 6 and all(s.startswith("## ") for s in output.sections)
    headings = [s.splitlines()[0] for s in output.sections]
    assert headings == [
        "## Declaration",
        "## Preflight (return free)",
        "## Cells",
        "## Controls",
        "## Calendar years",
        "## Artifacts",
    ]
    declaration_section, preflight_section, cell_section = output.sections[:3]
    for text in (
        digest,
        declaration.input_rule.file_sha256,
        declaration.price_test.file_sha256,
        declaration.classes_sha256,
        "tbi, clv",
        declaration.code_digest,
    ):
        assert text in declaration_section
    facts = feat.preflight_xs2(main_built.market.flow, main_built.market.windows, main_built.market.kept)
    assert feat.AVAILABILITY_NOTE in preflight_section
    for signal_name, block in facts["xs2"]["usable"].items():
        counts = [block[k] for k in ("barDays", "defectDays", "maskedDays", "usableDays")]
        row = "| " + " | ".join([signal_name, *map(str, counts)]) + " |"
        assert row in preflight_section
    for symbol in main_built.market.panel.symbols:
        assert not any(symbol in section for section in output.sections)
    assert not any(symbol in line for symbol in main_built.market.panel.symbols for line in output.header)
    rows = [line for line in cell_section.splitlines() if line.startswith("| xs2-")]
    assert [line.split(" | ")[0].removeprefix("| ") for line in rows] == [decl.line_id(x) for x in CUT_LINES]
    assert all(len(line.split(" | ")) == 18 for line in rows)
    assert digest in output.header[-1]
    assert output.header[0] == f"{m.MARK}."
    assert planned[0].record_id == decl.line_id(CUT_LINES[0]) and context.seed == TEST_MODULE_SEED


def test_19_a_the_copied_tables_equal_c1ms(scored: Scored) -> None:
    for value in (None, 0, 3, np.int64(4), 0.5, 1234.56789012):
        assert m._fmt(value) == c1m_study._fmt(value)
    headers, rows = ("a", "b"), [["x", 1], ["y", None], ["z", 0.25]]
    assert m._md_table(headers, rows) == c1m_study._md_table(headers, rows)
    ours = table_block(m._cell_table(scored.cells))
    theirs = table_block(c1m_study._book_cell_table(scored.cells))
    assert ours == theirs and len(ours) == 2 + len(scored.cells)
    assert m._control_table(scored.controls) == c1m_study._control_table(scored.controls, None)
    assert table_block(m._year_table(scored.cells)) == table_block(c1m_study._year_table(scored.cells, []))
    assert len(table_block(m._year_table(scored.cells))) > 2


# 20. No figure


def test_20_a_line_with_no_figure(scored: Scored) -> None:
    cell = scored.no_figure
    assert cell.status != STATUS_OK
    result = m.to_result(decl.line_id(LONG_LINE), cell)
    assert len(result.segments) == 1
    segment = result.segments[0]
    assert segment.years == () and segment.gross is None and segment.net is None and segment.observed is None
    assert segment.null_draws is None and not segment.extra
    assert result.notes is not None and result.notes.startswith("no figure")
    row = [line for line in m._cell_table([cell]).splitlines() if line.startswith("| ")][2]
    assert row == "| " + " | ".join([decl.line_id(LONG_LINE), "no figure", *["n/a"] * 16]) + " |"
    year_rows = table_block(m._year_table([cell]))
    assert len(year_rows) == 2  # a header and its rule: a line with no figure adds no calendar year


# 21. The preflight command


def write_config(w: W, path: Path, **changes: Any) -> Path:
    path.write_text(json.dumps(make_config(w, **changes)), encoding="utf-8")
    return path


def test_21_the_preflight_command(
    main: W, tmp_path: Path, capsys: pytest.CaptureFixture[str], main_built: Built
) -> None:
    config_path = write_config(main, tmp_path / "config.json")
    lines: list[str] = []
    assert m.run_preflight(str(config_path), lines.append) == 0
    counts = main_built.declaration.counts
    assert lines[0] == f"declaration hash {main_built.digest}"
    assert lines[1] == "config declarationHash matches"
    assert lines[2] == "signals tbi,clv"
    for key, name in (
        ("pairs", "pairs"),
        ("cells", "cells"),
        ("trialLines", "trial_lines"),
        ("controls", "controls"),
        ("charged", "charged"),
        ("planned", "planned"),
        ("unrun", "unrun"),
    ):
        assert f"{name} {counts[key]}" in lines
    summary = main_built.market.universe.summary()
    for key, value in summary.items():
        assert f"{key} {value}" in lines
    assert f"firstDay {summary['firstDay']}" in lines
    assert "explore end 2025-01-01T00:00:00Z" in lines
    at = lines.index("explore end 2025-01-01T00:00:00Z")
    assert lines[at - 1] == f"firstDay {iso_day(int(main_built.market.panel.days[0]))}"
    facts = feat.preflight_xs2(main_built.market.flow, main_built.market.windows, main_built.market.kept)
    for name, block in facts["xs2"]["usable"].items():
        line = (
            f"usable {name} barDays={block['barDays']} defectDays={block['defectDays']} "
            f"maskedDays={block['maskedDays']} usableDays={block['usableDays']}"
        )
        assert line in lines
    for name in ("tbi", "clv"):
        for length in decl.LOOKBACKS:
            prefix = f"firstDayWith10Fresh {name} L{length} U30="
            assert sum(line.startswith(prefix) for line in lines) == 1
            line = next(line for line in lines if line.startswith(prefix))
            assert " U50=" in line and " U100=" in line
    text = "\n".join(lines)
    assert not any(symbol in text for symbol in main.symbols)
    # Another hash: everything is printed and the code is 1.
    other = write_config(main, tmp_path / "other.json", declarationHash="f" * 64)
    printed: list[str] = []
    assert m.run_preflight(str(other), printed.append) == 1
    assert "config declarationHash DIFFERS" in printed and len(printed) == len(lines)
    # `main` returns the same codes.
    assert m.main(["--preflight", "--config", str(config_path)]) == 0
    assert capsys.readouterr().out.splitlines() == lines
    assert m.main(["--preflight", "--config", str(other)]) == 1
    capsys.readouterr()
    assert m.main(["--preflight", "--config", str(tmp_path / "missing.json")]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("bad input")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"seed": 1}), encoding="utf-8")
    assert m.main(["--preflight", "--config", str(bad)]) == 2
    assert "bad input" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        m.main(["--timing"])
    parser_options = {action.dest for action in m.build_parser()._actions}
    assert parser_options == {"help", "preflight", "timing", "config", "out", "lines", "days", "coins"}


# 22. Ids are line ids


def cell_id_violations(source: str) -> list[str]:
    """What the brief forbids in the study module: a call of `cell_id`, the name imported, `getattr(..., "cell_id")` and
    an import of a module whose dotted name has a part that starts with `c1m`."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "cell_id":
                found.append("a call of an attribute cell_id")
            if isinstance(func, ast.Name) and func.id == "cell_id":
                found.append("a call of the name cell_id")
            if (
                isinstance(func, ast.Name)
                and func.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == "cell_id"
            ):
                found.append("getattr with the constant cell_id")
        if isinstance(node, ast.ImportFrom):
            parts = (node.module or "").split(".")
            if any(p.startswith("c1m") for p in parts) or any(a.name.startswith("c1m") for a in node.names):
                found.append("an import of a c1m module")
            if any(a.name == "cell_id" for a in node.names):
                found.append("the name cell_id imported")
        if isinstance(node, ast.Import) and any(p.startswith("c1m") for a in node.names for p in a.name.split(".")):
            found.append("an import of a c1m module")
    return found


def test_22_the_check_has_self_tests() -> None:
    bad = {
        "book.cell_id(carrier)": "from sandbox import book\nbook.cell_id(carrier)",
        "from sandbox.book import cell_id": "from sandbox.book import cell_id",
        'getattr(book, "cell_id")(c)': 'from sandbox import book\ngetattr(book, "cell_id")(c)',
        "import sandbox.book as b": "import sandbox.book as b\nb.cell_id(c)",
        "from sandbox import c1m_declaration": "from sandbox import c1m_declaration",
        "import sandbox.studies.c1m_x": "import sandbox.studies.c1m_x",
    }
    for name, source in bad.items():
        assert cell_id_violations(source), name
    assert cell_id_violations("def f(result):\n    return result.cell_id") == []


def test_22_ids_are_line_ids(cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert cell_id_violations(inspect.getsource(m)) == []
    recorded: list[str] = []
    real = m.to_result

    def spy(record_id: str, scored_result: Any) -> Any:
        recorded.append(record_id)
        return real(record_id, scored_result)

    context = make_context(make_config(cut), tmp_path)
    planned = m.plan(context)
    monkeypatch.setattr(m, "to_result", spy)
    m.run(context, planned)
    assert recorded == [p.record_id for p in planned]
    carriers = {book.cell_id(decl.carrier(line)) for line in CUT_LINES}
    assert not carriers & set(recorded)
    assert len(set(recorded)) == len(recorded)


# 23. Nothing after the end of exploration


def test_23_nothing_after_the_end_of_exploration(main: W, main_built: Built, tmp_path: Path) -> None:
    market = main_built.market
    assert int(market.panel.days[-1]) < EXPLORE_END_MS
    assert int(market.panel.days[-1]) + DAY == EXPLORE_END_MS
    planned = m.plan(make_context(make_config(main), tmp_path))
    assert all(p.span[1] <= EXPLORE_END_MS for p in planned)
    facts = feat.preflight_xs2(market.flow, market.windows, market.kept)
    reader = facts["base"]["reader"]
    assert reader["bars"]["sealedFiles"] == reader["funding"]["sealedFiles"] == len(main.symbols)
    assert reader["bars"]["sealedRows"] == reader["funding"]["sealedRows"] == 0
    assert reader["bars"]["afterEndRows"] == reader["funding"]["afterEndRows"] == 0
    section = m._preflight_section(facts)
    assert f"| bars sealedFiles | {len(main.symbols)} |" in section
    assert "| bars sealedRows | 0 |" in section


# 24. No reserved seed is drawn


def reserved_hits(recorded: Sequence[int], allowed: Sequence[int]) -> list[int]:
    """The recorded seeds that are reserved or not one of the allowed test seeds."""
    return [seed for seed in recorded if seed in RESERVED or seed not in allowed]


def test_24_the_judge_has_a_self_test() -> None:
    allowed = (TEST_MODULE_SEED, TEST_SIGN_SEED, CAUSAL_TEST_SEED)
    assert reserved_hits([TEST_MODULE_SEED, TEST_SIGN_SEED], allowed) == []
    assert reserved_hits([TEST_MODULE_SEED, 20270112], allowed) == [20270112]  # a list value only, nothing is drawn
    assert reserved_hits([TEST_MODULE_SEED, 99], allowed) == [99]
    assert reserved_hits([decl.SIGN_SEED], (decl.SIGN_SEED,)) == [decl.SIGN_SEED]
    assert reserved_hits([], allowed) == []


def test_24_no_reserved_seed_is_drawn(cut: W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cell_seeds: list[int] = []
    sign_seeds: list[int] = []
    causal_seeds: list[int] = []
    real_rng, real_sign, real_check = book.cell_rng, x1_cells.sign_matrix, causality.check_all

    def rng(module_seed: int, cell: str) -> Any:
        cell_seeds.append(module_seed)
        return real_rng(module_seed, cell)

    def sign(days: Any, sign_seed: int, draws: int = DRAWS) -> Any:
        sign_seeds.append(sign_seed)
        return real_sign(days, sign_seed, draws)

    def check(cases: Any, *, seed: int = 0) -> int:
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


def test_19_b_the_preflight_section_prints_numbers_of_coins_only(main_built: Built) -> None:
    market = main_built.market
    facts = copy.deepcopy(feat.preflight_xs2(market.flow, market.windows, market.kept))
    symbols = list(market.panel.symbols)
    facts["base"]["fundingGaps"]["noFundingFile"] = symbols[:3]
    facts["base"]["missingBars"]["perCoin"] = {s: (2 if i < 4 else 0) for i, s in enumerate(symbols)}
    facts["base"]["missingBars"]["total"] = 8
    section = m._preflight_section(facts)
    assert "| coins with no funding file | 3 |" in section
    assert "| coins with a missing bar inside their life | 4 |" in section
    assert not any(symbol in section for symbol in symbols)


def test_19_c_the_declaration_section_rows(main_built: Built) -> None:
    declaration, digest = main_built.declaration, main_built.digest
    rows = set(table_block(m._declaration_section(declaration, digest)))
    windows = decl.effective_windows(declaration.input_rule, declaration.price_test)
    for name in declaration.kept:
        assert f"| first month {name} | {windows[name][0]} |" in rows
        assert f"| masked months {name} | {len(windows[name][1])} |" in rows
    for key, label in (
        ("pairs", "pairs"),
        ("cells", "cells (delay 0)"),
        ("trialLines", "trial lines (charged)"),
        ("controls", "controls"),
        ("charged", "charged in all"),
        ("planned", "planned"),
        ("unrun", "unrun"),
    ):
        assert f"| {label} | {declaration.counts[key]} |" in rows
    for label, value in (
        ("exchangeInfo sha256", declaration.exchange_info_sha256),
        ("constants source sha256", declaration.constants_source_sha256),
        ("input rule file sha256", declaration.input_rule.file_sha256),
        ("price test file sha256", declaration.price_test.file_sha256),
    ):
        assert f"| {label} | {value} |" in rows
    for name, sha in declaration.fingerprints.items():
        assert f"| fingerprint {name} | {sha} |" in rows


def test_13_b_extras_keep_their_names_and_drop_non_finite(scored: Scored) -> None:
    # The world's coins all rank inside the first tier, so the two view tails equal each other there and NaN never
    # reaches an extra: a hand-set cell tells the keys apart and exercises the finite check.
    cell = replace(scored.cells[0], net_tail25=0.25, net_tail10=0.1, p_sign=float("nan"))
    mine = m.to_result("id", cell)
    theirs = x1_study.to_result("id", cell)
    for f in dataclasses.fields(runner.Result):
        if f.name != "cost":
            assert_same(getattr(mine, f.name), getattr(theirs, f.name), f.name)
    extra = mine.segments[0].extra
    assert extra["tail25Net"] == 0.25 and extra["tail10Net"] == 0.1
    assert extra["pSign"] is None
    infinite = m.to_result("id", replace(scored.cells[0], net_tail25=float("inf")))
    assert infinite.segments[0].extra["tail25Net"] is None
