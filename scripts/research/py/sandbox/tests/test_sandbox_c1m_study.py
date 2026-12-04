"""Tests for sandbox.studies.c1m_carry_positioning: config, declaration, market, plan, run, results, report, preflight.

Synthetic and hand-made data only: panels drawn here, a tiny classes file and fake pull folders in `tmp_path`. The study
is never run at its registered size: `lines` and `controls` are cut to a dozen lines and 3 controls, and the null and
sign draws to 100. Nothing here is dated 2025-01-01 or later except the lines that test the refusal of it.
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib
import json
import os
import signal
import threading
import zipfile
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END, book, c1m_cells, c1m_single, causality, runner, scan, x1_cells
from sandbox import c1m_declaration as decl
from sandbox import c1m_features as feat
from sandbox.calibrate_x1 import code_digest
from sandbox.checks.c1m_coverage import LOCKED_METRICS_FILES
from sandbox.runlog import MARK
from sandbox.studies import c1m_carry_positioning as m
from sandbox.studies import x1_cross_section as x1_study
from sandbox.x1_universe import ReaderError, UniverseData, UniverseError, load_classes, universe_from_frames

HEX_A = "a" * 64
HEX_B = "b" * 64
COMMIT = "0" * 40
DRAWS = 100
DAY_MS = 86_400_000
SIGNAL_COINS = tuple(sorted(book.COIN_SLIPPAGE_BPS))
EXTRA_COINS = tuple(f"X{i:02d}USDT" for i in range(8))
START_DAY = 18_993  # 2022-01-01 as a day number since 1970-01-01
N_DAYS = 420

m1 = importlib.import_module("sandbox.studies.m1_atlas")


# Fixtures: a synthetic universe, hand-made daily inputs, a market


def make_bars(seed: int = 3, n_days: int = N_DAYS, start_day: int = START_DAY) -> dict[str, pd.DataFrame]:
    """One daily bar frame per coin: the ten signal coins live the whole span, the others list at ragged dates."""
    rng = np.random.default_rng(seed)
    out: dict[str, pd.DataFrame] = {}
    for symbol in (*SIGNAL_COINS, *EXTRA_COINS):
        first = 0 if symbol in SIGNAL_COINS else int(rng.integers(0, 60))
        n = n_days - first
        close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, n)))
        opens = np.concatenate([[100.0], close[:-1]])
        volume = 1_000.0 * np.exp(rng.normal(0.0, 0.3, n))
        size = float(np.exp(rng.normal(0.0, 1.0)))
        out[symbol] = pd.DataFrame(
            {
                "openTime": (start_day + first + np.arange(n, dtype=np.int64)) * DAY_MS,
                "open": opens,
                "high": np.maximum(opens, close) * 1.01,
                "low": np.minimum(opens, close) * 0.99,
                "close": close,
                "volume": volume,
                "quoteVolume": volume * close * size,
            }
        )
    return out


def make_funding(bars: dict[str, pd.DataFrame], seed: int = 5) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    out: dict[str, pd.DataFrame] = {}
    for symbol, frame in bars.items():
        times = (frame["openTime"].to_numpy()[:, None] + np.array([0, 8, 16], dtype=np.int64) * 3_600_000).ravel()
        out[symbol] = pd.DataFrame(
            {"time": times, "rate": rng.normal(0.0001, 0.0003, len(times)), "intervalHours": np.full(len(times), 8.0)}
        )
    return out


def make_spot(bars: dict[str, pd.DataFrame], seed: int = 7) -> dict[str, pd.DataFrame]:
    """A spot frame for each signal coin: its perp close times exp(noise), under the same name."""
    rng = np.random.default_rng(seed)
    out: dict[str, pd.DataFrame] = {}
    for symbol in SIGNAL_COINS:
        frame = bars[symbol].copy()
        factor = np.exp(rng.normal(0.0, 0.003, len(frame)))
        for column in ("open", "high", "low", "close"):
            frame[column] = frame[column] * factor
        out[symbol] = frame
    return out


def make_universe(bars: dict[str, pd.DataFrame] | None = None, classes_sha256: str = HEX_A) -> UniverseData:
    bars = make_bars() if bars is None else bars
    return universe_from_frames(bars, make_funding(bars), classes_sha256=classes_sha256, exchange_info_sha256=HEX_B)


def make_inputs(universe: UniverseData, seed: int = 11) -> tuple[feat.DailyInputs, feat.FundingDaily]:
    """Daily inputs on the universe panel: spot from the pairs list, full positioning rows and the pull funding."""
    panel = universe.panel
    pairs = feat.read_pairs()
    bars = make_bars()
    spot = feat.spot_close_matrix(make_spot(bars), pairs, panel)
    multiplier = feat.multiplier_vector(pairs, panel.symbols)
    rng = np.random.default_rng(seed)
    t_len, n = panel.open.shape
    oi = 1_000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.05, (t_len, n)), axis=0))
    lnsum = {c: rng.normal(0.0, 0.3, (t_len, n)) * 288.0 for c in feat.RATIO_COLUMNS}
    lncount = {c: np.full((t_len, n), 288, dtype=np.int64) for c in feat.RATIO_COLUMNS}
    metrics = feat.DailyMetrics(
        panel.symbols, oi, MappingProxyType(lnsum), MappingProxyType(lncount), np.zeros((t_len, n), dtype=bool)
    )
    funding = feat.funding_daily(universe.funding, panel)
    return feat.daily_inputs(panel, spot, multiplier, metrics, funding), funding


COUNTS = {"rows": 0, "offGridRows": 0, "lockedDays": 0, "lockedFilesRemoved": 0}


@dataclass(frozen=True)
class World:
    universe: UniverseData
    inputs: feat.DailyInputs
    market: m.C1mMarket


@pytest.fixture(scope="module")
def world() -> World:
    universe = make_universe()
    inputs, funding = make_inputs(universe)
    market = m.assemble_market(universe, feat.read_pairs(), inputs, COUNTS, funding.gaps)
    return World(universe, inputs, market)


def cut_lines() -> tuple[decl.C1mCell | decl.C1mSingleCell, ...]:
    """Book and single-coin lines in the order of `trial_lines`: book delay 0, single delay 0, book delay 1, single
    delay 1."""
    book0 = (
        decl.C1mCell("fdelta", 7, "mom", 7, 30, "q5", 0),
        decl.C1mCell("basis", 30, "rev", 1, 100, "rk", 0),
        decl.C1mCell("doi", 7, "mom", 7, 30, "q5", 0),
        decl.C1mCell("oipx", 1, "mom", 1, 30, "q5", 0),
        decl.C1mCell("taker", 7, "rev", 7, 100, "q5", 0),
        decl.C1mCell("lsrTop", 30, "mom", 28, 30, "q5", 0),
        decl.C1mCell("bchg", 7, "mom", 7, 30, "q5", 0),
    )
    single0 = (
        decl.C1mSingleCell("fund", 7, 80, "follow", 0),
        decl.C1mSingleCell("basis", 1, 90, "fade", 0),
        decl.C1mSingleCell("taker", 7, 80, "follow", 0),
    )
    book1 = tuple(replace(c, delay=1) for c in book0)
    single1 = tuple(replace(c, delay=1) for c in single0)
    return (*book0, *single0, *book1, *single1)


CUT_CONTROLS = ("c1m-eqw-H7-U30", decl.BASELINE_FLAT_ID, decl.SINGLE_BASELINE_ID)


# A config, its files and a context


def classes_file(path: Path) -> None:
    folders = {
        symbol: {"include": True, "reason": "exchange:perpetual-coin-usdt", "excluded": False}
        for symbol in ("BTCUSDT", "ETHUSDT")
    }
    path.write_text(
        json.dumps(
            {
                "exchangeInfoSha256": HEX_B,
                "constantsSource": "scripts/research/universe-source.ts",
                "constantsSourceSha256": HEX_A,
                "folders": folders,
            }
        ),
        encoding="utf-8",
    )


def make_config(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    classes = tmp_path / "classes.json"
    if not classes.exists():
        classes_file(classes)
    for name in (m.BARS_ID, m.FUNDING_ID, m.METRICS_ID, m.SPOT_ID, m.HOURLY_ID):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        (folder / "SHA256SUMS").write_text(f"{name}\n", encoding="utf-8")
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "datasets": [
            {"id": m.CLASSES_ID, "path": str(classes), "kind": "file"},
            *({"id": name, "path": str(tmp_path / name), "kind": "sums"} for name in sorted(decl.FINGERPRINT_NAMES)),
        ],
        "declarationHash": HEX_A,
    }
    config.update(changes)
    if "declarationHash" not in changes:
        paths = {e["id"]: Path(e["path"]) for e in config["datasets"]}
        _, config["declarationHash"] = m.rebuild_declaration(paths, runner.fingerprint(config["datasets"]))
    return config


def make_context(config: dict[str, Any], run_dir: Path) -> runner.Context:
    return runner.Context(
        config=config,
        study="sandbox.studies.c1m_carry_positioning",
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=tuple(runner.fingerprint(config["datasets"])),
        paths={e["id"]: Path(e["path"]) for e in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=config["seed"],
        run_dir=run_dir,
    )


def make_config_in_memory(**changes: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "datasets": [
            {"id": m.CLASSES_ID, "path": "/classes.json", "kind": "file"},
            *({"id": name, "path": f"/{name}", "kind": "sums"} for name in sorted(decl.FINGERPRINT_NAMES)),
        ],
        "declarationHash": HEX_A,
    }
    config.update(changes)
    return config


def market_for(universe_world: World, classes_sha256: str) -> m.C1mMarket:
    return replace(universe_world.market, universe=replace(universe_world.universe, classes_sha256=classes_sha256))


@pytest.fixture
def cut(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    """The study with 12 book and 3 single-coin lines and 3 controls, 100 draws, and the synthetic market."""
    monkeypatch.setattr(m, "lines", cut_lines)
    monkeypatch.setattr(m, "controls", lambda: CUT_CONTROLS)
    monkeypatch.setattr(m, "NULL_RESAMPLES", DRAWS)
    monkeypatch.setattr(m, "SIGN_DRAWS", DRAWS)
    monkeypatch.setattr(m, "SINGLE_DRAWS", DRAWS)
    monkeypatch.setattr(
        m, "load_market", lambda paths: market_for(world, load_classes(paths[m.CLASSES_ID]).file_sha256)
    )


# 1. Config


def test_a_valid_config_parses() -> None:
    config = make_config_in_memory()
    settings = m.parse_config(config)
    assert settings.module_seed == decl.MODULE_SEED and settings.sign_seed == decl.SIGN_SEED
    assert settings.declaration_hash == HEX_A and not hasattr(settings, "workers")
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.module_seed = 1  # type: ignore[misc]
    # The number of workers is not a key of the config: it comes from C1M_WORKERS only.
    with pytest.raises(m.ConfigError, match="unknown"):
        m.parse_config({**config, "workers": 3})


def test_the_datasets_are_the_classes_file_and_the_five_pulls_of_the_declaration() -> None:
    assert m.DATASET_KINDS[m.CLASSES_ID] == "file"
    assert {name for name, kind in m.DATASET_KINDS.items() if kind == "sums"} == set(decl.FINGERPRINT_NAMES)
    assert set(decl.FINGERPRINT_NAMES) == {"um-1d", "um-funding", "um-metrics", "spot-1d", "um-1h"}


def datasets_without(name: str) -> list[dict[str, str]]:
    return [d for d in make_config_in_memory()["datasets"] if d["id"] != name]


def datasets_with(name: str, **changes: Any) -> list[dict[str, str]]:
    return [{**d, **changes} if d["id"] == name else d for d in make_config_in_memory()["datasets"]]


@pytest.mark.parametrize(
    "changes",
    [
        {"include_holdout_a": False},
        {"include_holdout_a": 1},
        {"include_lockbox": False},
        {"include_lockbox": None},
        {"seed": decl.MODULE_SEED + 1},
        {"seed": True},
        {"seed": float(decl.MODULE_SEED)},
        {"seed": decl.SIGN_SEED},
        {"sign_seed": decl.SIGN_SEED + 1},
        {"sign_seed": decl.MODULE_SEED},
        {"sign_seed": str(decl.SIGN_SEED)},
        {"sign_seed": True},
        {"declarationHash": "A" * 64},
        {"declarationHash": "a" * 63},
        {"declarationHash": 5},
        {"workers": 1},
        {"datasets": []},
        {"datasets": "x"},
        {"datasets": datasets_with("um-1d", kind="file")},
        {"datasets": datasets_with("x1-classes", kind="sums")},
        {"datasets": datasets_with("um-metrics", id="um-5m")},
        {"datasets": [*make_config_in_memory()["datasets"], {"id": "um-5m", "path": "/x", "kind": "sums"}]},
        {"datasets": [*make_config_in_memory()["datasets"][:-1], {"id": "um-1d", "path": "/y", "kind": "sums"}]},
        *({"datasets": datasets_without(name)} for name in m.DATASET_KINDS),
    ],
)
def test_a_changed_key_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(m.ConfigError):
        m.parse_config(make_config_in_memory(**changes))


def test_a_missing_key_and_a_non_dict_are_refused() -> None:
    config = make_config_in_memory()
    for key in m.CONFIG_KEYS:
        with pytest.raises(m.ConfigError, match="missing"):
            m.parse_config({k: v for k, v in config.items() if k != key})
    with pytest.raises(m.ConfigError, match="dict"):
        m.parse_config([config])


def test_the_seeds_are_the_declared_ones() -> None:
    assert (decl.MODULE_SEED, decl.SIGN_SEED) == (20261211, 20261212)
    assert m.parse_config(make_config_in_memory()).sign_seed == decl.SIGN_SEED


# 2. Workers and the SIGTERM handler


@pytest.mark.parametrize("raw", [None, "1", "3", "6", "7", "0", "01", "-1", "+2", "1.5", "", "two", " 2", "2 "])
def test_c1m_workers_has_the_semantics_of_x1_workers(raw: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    def outcome(name: str, call: Any) -> int | str:
        monkeypatch.delenv(name, raising=False)
        if raw is not None:
            monkeypatch.setenv(name, raw)
        try:
            return int(call())
        except ValueError:
            return "refused"

    mine = outcome(m.WORKERS_ENV, m.worker_count)
    assert m.WORKERS_ENV == "C1M_WORKERS"
    assert x1_cells.WORKERS_ENV == "X1_WORKERS"
    assert mine == outcome(x1_cells.WORKERS_ENV, x1_cells.worker_count)
    assert mine == (1 if raw is None else mine)
    if raw in ("3", "6"):
        assert mine == int(raw)
    if raw in ("7", "0", "01", "-1", "+2", "1.5", "", "two", " 2", "2 "):
        assert mine == "refused"


def test_a_bad_c1m_workers_is_refused_in_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None) -> None:
    config = make_config(tmp_path)
    monkeypatch.setenv("C1M_WORKERS", "7")
    with pytest.raises(ValueError, match="C1M_WORKERS"):
        m.plan(make_context(config, tmp_path / "run"))


def raise_sigterm_in(context_manager: Any) -> int | None:
    """Send this process a SIGTERM inside the context manager and return the exit code that unwinds, if any."""
    try:
        with context_manager():
            os.kill(os.getpid(), signal.SIGTERM)
            for _ in range(100):  # the handler runs between two bytecodes of the main thread
                pass
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else None
    return None


def test_the_sigterm_handler_equals_x1s_and_restores_the_old_one() -> None:
    before = signal.getsignal(signal.SIGTERM)
    mine = raise_sigterm_in(m._sigterm_raises)
    theirs = raise_sigterm_in(x1_study._sigterm_raises)
    assert mine == theirs == 143 == m.TERMINATE_CODE == x1_study.TERMINATE_CODE
    assert signal.getsignal(signal.SIGTERM) is before
    assert issubclass(m.Terminated, SystemExit) and issubclass(x1_study.Terminated, SystemExit)
    assert m.Terminated(143).code == x1_study.Terminated(143).code == 143


def test_the_sigterm_handler_does_nothing_outside_the_main_thread() -> None:
    seen: list[Any] = []

    def target() -> None:
        before = signal.getsignal(signal.SIGTERM)
        with m._sigterm_raises():
            seen.append(signal.getsignal(signal.SIGTERM) is before)

    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    assert seen == [True]


# 3. Declaration


def test_the_declaration_is_rebuilt_from_the_files_and_the_code(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    paths = {e["id"]: Path(e["path"]) for e in config["datasets"]}
    datasets = runner.fingerprint(config["datasets"])
    declaration, digest = m.rebuild_declaration(paths, datasets)
    sha = {d["id"]: d["sha256"] for d in datasets}
    expected = decl.build_declaration(
        load_classes(paths[m.CLASSES_ID]), {n: sha[n] for n in decl.FINGERPRINT_NAMES}, code_digest()
    )
    assert digest == decl.declaration_hash(expected) == config["declarationHash"]
    assert declaration.counts["charged"] == decl.N_CHARGED
    assert declaration.code_digest == code_digest()
    # a changed pull fingerprint changes the hash
    other = [{**d, "sha256": HEX_A} if d["id"] == m.METRICS_ID else d for d in datasets]
    assert m.rebuild_declaration(paths, other)[1] != digest


def test_a_classes_file_that_changed_after_the_fingerprint_is_refused(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    paths = {e["id"]: Path(e["path"]) for e in config["datasets"]}
    datasets = [
        {**d, "sha256": HEX_A} if d["id"] == m.CLASSES_ID else d for d in runner.fingerprint(config["datasets"])
    ]
    with pytest.raises(m.ConfigError, match="changed"):
        m.rebuild_declaration(paths, datasets)


def test_a_missing_fingerprint_is_refused(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    paths = {e["id"]: Path(e["path"]) for e in config["datasets"]}
    datasets = [d for d in runner.fingerprint(config["datasets"]) if d["id"] != m.HOURLY_ID]
    with pytest.raises(m.ConfigError, match="um-1h"):
        m.rebuild_declaration(paths, datasets)


# 4. Market


def test_the_signal_panel_is_the_ten_columns_and_refuses_a_missing_coin(world: World) -> None:
    panel = world.universe.panel
    sub = m.signal_panel(panel)
    assert sub.symbols == SIGNAL_COINS and len(SIGNAL_COINS) == 10
    at = [panel.symbols.index(s) for s in SIGNAL_COINS]
    np.testing.assert_array_equal(sub.close, panel.close[:, at])
    np.testing.assert_array_equal(sub.days, panel.days)
    without = {s: f for s, f in make_bars().items() if s != "SOLUSDT"}
    with pytest.raises(ValueError, match="SOLUSDT"):
        m.signal_panel(make_universe(without).panel)


def test_the_signal_scores_equal_the_same_columns_of_the_scores_of_the_whole_panel(world: World) -> None:
    market = world.market
    at = [market.universe.panel.symbols.index(s) for s in SIGNAL_COINS]
    assert market.signal_inputs.panel.symbols == SIGNAL_COINS
    assert set(market.signal_scores.matrices) == set(market.scores.matrices) and len(market.scores.matrices) == 27
    for key, matrix in market.signal_scores.matrices.items():
        np.testing.assert_array_equal(matrix, market.scores.matrices[key][:, at], err_msg=str(key))
    np.testing.assert_array_equal(market.signal_scores.basis_bound_days, market.scores.basis_bound_days[at])


def test_the_scores_are_those_of_layer_two_on_the_inputs(world: World) -> None:
    direct = feat.scores_from_daily(world.inputs)
    assert set(direct.matrices) == set(world.market.scores.matrices)
    for key, matrix in direct.matrices.items():
        np.testing.assert_array_equal(matrix, world.market.scores.matrices[key], err_msg=str(key))
    assert world.market.inputs is world.inputs and world.market.inputs.panel is world.universe.panel


def test_a_market_on_a_panel_that_reaches_2025_is_refused(world: World) -> None:
    panel = world.universe.panel
    shift = (EXPLORE_END_MS - int(panel.days[-1])) // DAY_MS
    late = replace(panel, days=panel.days + shift * DAY_MS)
    assert int(late.days[-1]) == EXPLORE_END_MS
    with pytest.raises(ValueError, match="2025-01-01"):
        m.assemble_market(replace(world.universe, panel=late), world.market.pairs, world.inputs, COUNTS, {})
    with pytest.raises(ValueError, match="2025-01-01"):
        m.build_market(replace(world.universe, panel=late), world.market.pairs, {}, {})


def test_inputs_built_on_another_panel_are_refused(world: World) -> None:
    shifted = replace(world.universe.panel, days=world.universe.panel.days + DAY_MS)
    with pytest.raises(ValueError, match="another panel"):
        m.assemble_market(replace(world.universe, panel=shifted), world.market.pairs, world.inputs, COUNTS, {})


def test_build_market_equals_the_three_loaders_and_passes_no_gap_info(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    universe, pairs = world.universe, world.market.pairs
    panel = universe.panel
    spot = make_spot(make_bars())
    # a metrics frame for BTCUSDT with 5-minute rows over the last three days, one off-grid row and no other coin
    last = int(panel.days[-1]) + DAY_MS
    times = np.arange(last - 3 * DAY_MS - DAY_MS, last, 300_000, dtype=np.int64)
    rows = pd.DataFrame(
        {
            "time": times,
            "openInterest": 1_000.0 + np.arange(len(times)),
            "openInterestValue": 1.0,
            "topTraderAccountRatio": 1.0,
            "topTraderPositionRatio": 1.5,
            "globalAccountRatio": 0.8,
            "takerLongShortRatio": 1.1,
        }
    )
    odd = rows.iloc[[0]].assign(time=last - 7 * 60_000 - 1)
    metrics = {"BTCUSDT": pd.concat([rows, odd], ignore_index=True)}
    seen: list[dict[str, Any]] = []
    original = feat.funding_daily

    def recording(frames: Any, panel_arg: Any, gap_info: Any = None) -> Any:
        seen.append({"gap_info": gap_info})
        return original(frames, panel_arg, gap_info)

    monkeypatch.setattr(feat, "funding_daily", recording)
    market = m.build_market(universe, pairs, spot, metrics, locked_removed=2)
    assert seen == [{"gap_info": None}]  # the book cells' reference bars are the um-1d first and last bar

    expected_metrics, per_coin = feat.daily_metrics(metrics, panel.symbols, panel.days, LOCKED_METRICS_FILES)
    np.testing.assert_array_equal(market.inputs.oi, expected_metrics.oi)
    btc = panel.symbols.index("BTCUSDT")
    top = feat.RATIO_COLUMNS[1]
    assert int(market.inputs.lncount[top][-1, btc]) == 288
    assert market.metrics_counts == {
        "rows": len(rows) + 1,
        "offGridRows": 1,
        "lockedDays": 0,
        "lockedFilesRemoved": 2,
    }
    assert per_coin["BTCUSDT"]["offGridRows"] == 1
    direct = original(universe.funding, panel)
    np.testing.assert_array_equal(market.inputs.funding_sum, direct.sums)
    np.testing.assert_array_equal(market.inputs.funding_ok, direct.ok)
    assert {s: dict(c) for s, c in market.funding_gaps.items()} == {s: dict(c) for s, c in direct.gaps.items()}
    np.testing.assert_array_equal(market.inputs.spot_close, feat.spot_close_matrix(spot, pairs, panel))
    np.testing.assert_array_equal(market.inputs.multiplier, feat.multiplier_vector(pairs, panel.symbols))
    assert market.inputs.panel is panel


# 4b. The locked metrics files


def write_zip(path: Path, name: str, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as handle:
        handle.writestr(name, text)


def write_pull(root: Path, dataset: str, entries: list[tuple[str, str, str | bytes]]) -> Path:
    """A pull folder: one zip per (symbol, period, content), `bytes` content being written as it is (a file that is not
    a zip), and a SHA256SUMS file."""
    root.mkdir(parents=True, exist_ok=True)
    symbols = [{"symbol": s, "flags": []} for s in sorted({e[0] for e in entries})]
    (root / "plan.json").write_text(
        json.dumps({"dataset": dataset, "historyEnd": HISTORY_END, "symbols": symbols}), encoding="utf-8"
    )
    manifest = []
    for symbol, period, content in entries:
        key = f"data/{dataset}/{symbol}/{symbol}-{period}.zip"
        path = root.joinpath("zips", *key.split("/"))
        if isinstance(content, bytes):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        else:
            write_zip(path, f"{symbol}-{period}.csv", content)
        manifest.append({"key": key, "symbol": symbol, "period": period})
    (root / "manifest.jsonl").write_text("".join(json.dumps(row) + "\n" for row in manifest), encoding="utf-8")
    (root / "SHA256SUMS").write_text(f"{dataset}\n", encoding="utf-8")
    return root


METRICS_HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
    "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio"
)


def metrics_csv(symbol: str, day: str) -> str:
    rows = [f"{day} {hh}:00:00,{symbol},1000.5,5000000.0,1.3,1.5,1.05,0.90" for hh in ("06", "12", "18")]
    return "\n".join([METRICS_HEADER, *rows])


LOCKED_NAMES = {f"{s}-{p}.zip" for s, p in LOCKED_METRICS_FILES}


def locked_metrics_pull(tmp_path: Path) -> pulls_type:
    from sandbox import pulls

    root = write_pull(
        tmp_path / "um-metrics",
        "um-metrics",
        [
            ("AERGOUSDT", "2024-12-30", metrics_csv("AERGOUSDT", "2024-12-30")),
            ("AERGOUSDT", "2024-12-31", b"not a zip"),
            ("BTCUSDT", "2024-12-30", metrics_csv("BTCUSDT", "2024-12-30")),
            ("BTCUSDT", "2024-12-31", metrics_csv("BTCUSDT", "2024-12-31")),
            ("LITUSDT", "2024-12-31", b"not a zip"),
            ("SXPUSDT", "2024-12-31", b"not a zip"),
        ],
    )
    return pulls.open_pull(root)


pulls_type = Any


def test_the_named_locked_entries_are_removed_from_the_file_list(tmp_path: Path) -> None:
    pull = locked_metrics_pull(tmp_path)
    cleaned, removed = m.without_locked_files(pull)
    assert LOCKED_METRICS_FILES == (("AERGOUSDT", "2024-12-31"), ("LITUSDT", "2024-12-31"), ("SXPUSDT", "2024-12-31"))
    assert removed == 3
    assert [p for p, _ in cleaned.files["AERGOUSDT"]] == ["2024-12-30"]
    assert "LITUSDT" not in cleaned.files and "SXPUSDT" not in cleaned.files  # no file left: the symbol is dropped
    assert cleaned.files["BTCUSDT"] == pull.files["BTCUSDT"]  # a 2024-12-31 file of another coin stays
    assert pull.files["LITUSDT"] and cleaned.dataset == pull.dataset and cleaned.directory == pull.directory


def test_the_reader_never_opens_a_locked_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sandbox import pulls

    pull = locked_metrics_pull(tmp_path)
    # the garbage files cannot be read: a reader that is handed the original list fails on them
    with pytest.raises(zipfile.BadZipFile):
        pulls.load_metrics(pull, "LITUSDT")
    opened: list[str] = []
    original = pulls.read_metrics_file

    def recording(path: str | Path) -> pd.DataFrame:
        opened.append(Path(path).name)
        return original(path)

    monkeypatch.setattr(pulls, "read_metrics_file", recording)
    frames, removed = m.read_metrics_frames(pull)
    assert removed == 3
    days = (np.arange(12, dtype=np.int64) + (int(datetime(2024, 12, 20, tzinfo=UTC).timestamp()) // 86_400)) * DAY_MS
    assert int(days[-1]) == EXPLORE_END_MS - DAY_MS
    symbols = ("AERGOUSDT", "BTCUSDT", "LITUSDT", "SXPUSDT")
    metrics, counts = feat.daily_metrics(frames, symbols, days, LOCKED_METRICS_FILES)
    assert sorted(opened) == sorted(["AERGOUSDT-2024-12-30.zip", "BTCUSDT-2024-12-30.zip", "BTCUSDT-2024-12-31.zip"])
    assert not LOCKED_NAMES & set(opened)
    # the second guard: the named days are treated as missing by the feature builder as well
    assert [counts[s]["lockedDays"] for s in symbols] == [1, 0, 1, 1]
    assert metrics.missing[-1].tolist() == [True, False, True, True]
    assert counts["BTCUSDT"]["rows"] == 6 and counts["LITUSDT"]["rows"] == 0


def test_the_metrics_pull_must_be_the_metrics_pull(tmp_path: Path) -> None:
    from sandbox import pulls

    other = pulls.open_pull(write_pull(tmp_path / "um-funding", "um-funding", [("BTCUSDT", "2024-11", "")]))
    with pytest.raises(UniverseError, match="um-metrics"):
        m.read_metrics_frames(other)


def test_a_reader_failure_names_the_class_and_the_path_only(tmp_path: Path) -> None:
    from sandbox import pulls

    pull = pulls.open_pull(write_pull(tmp_path / "um-metrics", "um-metrics", [("BTCUSDT", "2024-12-30", b"junk")]))
    frames, _ = m.read_metrics_frames(pull)
    with pytest.raises(ReaderError, match="BadZipFile") as info:
        frames["BTCUSDT"]
    assert str(tmp_path) in str(info.value)
    with pytest.raises(KeyError):
        frames["ETHUSDT"]
    assert frames.get("ETHUSDT") is None and list(frames) == ["BTCUSDT"] and len(frames) == 1


# 4c. The market from files on disk


def kline_csv(frame: pd.DataFrame) -> str:
    return "\n".join(
        f"{int(t)},{o},{h},{lo},{c},{v},{int(t) + DAY_MS - 1},{q},10,5.0,500.0,0"
        for t, o, h, lo, c, v, q in zip(
            frame["openTime"],
            frame["open"],
            frame["high"],
            frame["low"],
            frame["close"],
            frame["volume"],
            frame["quoteVolume"],
            strict=True,
        )
    )


def funding_csv(frame: pd.DataFrame) -> str:
    rows = [f"{int(t)},8,{r}" for t, r in zip(frame["time"], frame["rate"], strict=True)]
    return "\n".join(["calc_time,funding_interval_hours,last_funding_rate", *rows])


def disk_world(tmp_path: Path) -> dict[str, Path]:
    """Four pulls and a classes file on disk: 60 days ending 2024-12-31, the ten signal coins and LITUSDT, one zip per
    symbol (the period of a file is not compared with its rows by the reader)."""
    n_days = 60
    start = int(datetime(2024, 11, 2, tzinfo=UTC).timestamp()) // 86_400
    symbols = (*SIGNAL_COINS, "LITUSDT")
    bars = {s: f for s, f in make_bars(seed=9, n_days=n_days, start_day=start).items() if s in SIGNAL_COINS}
    bars["LITUSDT"] = bars["BTCUSDT"].copy()
    funding = make_funding(bars)
    spot = make_spot(bars)
    classes = tmp_path / "classes.json"
    classes.write_text(
        json.dumps(
            {
                "exchangeInfoSha256": HEX_B,
                "constantsSource": "scripts/research/universe-source.ts",
                "constantsSourceSha256": HEX_A,
                "folders": {
                    s: {"include": True, "reason": "exchange:perpetual-coin-usdt", "excluded": False} for s in symbols
                },
            }
        ),
        encoding="utf-8",
    )
    write_pull(tmp_path / "um-1d", "um-1d", [(s, "2024-11", kline_csv(bars[s])) for s in symbols])
    write_pull(tmp_path / "um-funding", "um-funding", [(s, "2024-11", funding_csv(funding[s])) for s in symbols])
    write_pull(tmp_path / "spot-1d", "spot-1d", [(s, "2024-11", kline_csv(spot[s])) for s in SIGNAL_COINS])
    write_pull(
        tmp_path / "um-metrics",
        "um-metrics",
        [
            ("AERGOUSDT", "2024-12-31", b"not a zip"),
            ("BTCUSDT", "2024-12-30", metrics_csv("BTCUSDT", "2024-12-30")),
            ("BTCUSDT", "2024-12-31", metrics_csv("BTCUSDT", "2024-12-31")),
            ("LITUSDT", "2024-12-31", b"not a zip"),
        ],
    )
    return {
        m.CLASSES_ID: classes,
        m.BARS_ID: tmp_path / "um-1d",
        m.FUNDING_ID: tmp_path / "um-funding",
        m.SPOT_ID: tmp_path / "spot-1d",
        m.METRICS_ID: tmp_path / "um-metrics",
    }


def test_load_market_reads_the_four_pulls_and_never_opens_a_locked_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sandbox import pulls

    paths = disk_world(tmp_path)
    opened: list[str] = []
    original = pulls.read_metrics_file

    def recording(path: str | Path) -> pd.DataFrame:
        opened.append(Path(path).name)
        return original(path)

    monkeypatch.setattr(pulls, "read_metrics_file", recording)
    market = m.load_market(paths)
    panel = market.universe.panel
    assert panel.symbols == tuple(sorted((*SIGNAL_COINS, "LITUSDT"))) and len(panel.days) == 60
    assert int(panel.days[-1]) == EXPLORE_END_MS - DAY_MS
    assert sorted(opened) == ["BTCUSDT-2024-12-30.zip", "BTCUSDT-2024-12-31.zip"]
    assert market.metrics_counts == {"rows": 6, "offGridRows": 0, "lockedDays": 1, "lockedFilesRemoved": 2}
    btc = panel.symbols.index("BTCUSDT")
    assert np.isfinite(market.inputs.spot_close[-1, btc]) and market.inputs.multiplier[btc] == 1.0
    lit = panel.symbols.index("LITUSDT")
    assert np.isnan(market.inputs.spot_close[:, lit]).all() or "LITUSDT" in feat.read_pairs()
    assert market.signal_inputs.panel.symbols == SIGNAL_COINS
    assert not np.isfinite(market.inputs.oi[-1, lit])  # the locked day of LITUSDT has no open interest


def test_load_market_refuses_a_metrics_pull_that_is_not_the_metrics_pull(tmp_path: Path) -> None:
    paths = disk_world(tmp_path)
    with pytest.raises(UniverseError, match="um-metrics"):
        m.load_market({**paths, m.METRICS_ID: paths[m.FUNDING_ID]})
    with pytest.raises(UniverseError, match="spot-1d"):
        m.load_market({**paths, m.SPOT_ID: paths[m.FUNDING_ID]})


# 5. Plan


def lines_and_controls() -> list[str]:
    return [decl.line_id(line) for line in decl.trial_lines()] + list(decl.control_ids())


def test_the_plan_is_the_1264_lines_then_the_8_controls_and_charges_1272(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World
) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: world.market)
    config = make_config(tmp_path)
    planned = m.plan(make_context(config, tmp_path / "run"))
    runner.validate_plan(planned)
    assert [p.record_id for p in planned] == lines_and_controls()
    assert len(planned) == 1264 + 8 == 1272
    assert [p.kind for p in planned] == ["trial"] * 1264 + ["control"] * 8
    assert sum(p.configurations for p in planned) == decl.N_CHARGED == 1272
    assert sum(p.configurations for p in planned) == scan.PLANNED_BRIEFS["c1m_carry_positioning"]
    assert sum(p.configurations for p in planned if p.kind == "trial") == decl.N_TRIAL_LINES
    assert len({p.record_id for p in planned}) == 1272
    panel = world.universe.panel
    assert {p.span for p in planned} == {(int(panel.days[0]), int(panel.days[-1]) + DAY_MS)}
    assert all(p.span[1] <= EXPLORE_END_MS for p in planned) and all(p.horizon == "1d" for p in planned)


def test_the_plan_labels_universe_input_and_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World
) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: world.market)
    planned = {p.record_id: p for p in m.plan(make_context(make_config(tmp_path), tmp_path / "run"))}
    book_line = planned["c1m-fdelta-L7-mom-H7-U30-q5-d0"]
    assert (book_line.universe, book_line.input, book_line.target) == (
        "top-30-by-quote-volume",
        "funding-premium",
        "relative-rank",
    )
    assert planned["c1m-taker-L30-rev-H28-U100-rk-d1"].universe == "top-100-by-quote-volume"
    assert planned["c1m-taker-L30-rev-H28-U100-rk-d1"].input == "volume-taker-flow"
    single = planned["c1m1-lsrTop-L7-q90-fade-d1"]
    assert (single.universe, single.input, single.target) == (
        "signal-coins-10",
        "open-interest-positioning",
        "direction",
    )
    assert planned["c1m-eqw-H28-U100"].universe == "top-100-by-quote-volume"
    assert planned["c1m-baseline-flat"].universe == "none" and planned["c1m1-baseline"].universe == "signal-coins-10"
    controls_ = [planned[c] for c in decl.control_ids()]
    assert all(p.target == "control" and p.input == "price-ohlcv" for p in controls_)


def test_every_signal_name_maps_to_a_runner_input() -> None:
    for name in (*decl.BOOK_SIGNALS, *decl.SINGLE_SIGNALS, "fund"):
        assert m.INPUT_OF_SIGNAL[name] in runner.INPUTS, name
    assert set(m.INPUT_OF_SIGNAL) == set(feat.SIGNAL_NAMES)
    assert m.CONTROL_INPUT in runner.INPUTS


def test_a_mismatched_declaration_hash_is_refused_in_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World
) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: world.market)
    config = make_config(tmp_path, declarationHash=HEX_A)
    with pytest.raises(m.ConfigError, match="differs"):
        m.plan(make_context(config, tmp_path / "run"))


def test_a_bad_config_is_refused_in_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: world.market)
    config = make_config(tmp_path)
    with pytest.raises(m.ConfigError):
        m.plan(make_context({**config, "seed": 5}, tmp_path / "run"))


def test_plan_reads_the_market_once_and_run_takes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None
) -> None:
    calls: list[int] = []
    original = m.load_market
    monkeypatch.setattr(m, "load_market", lambda paths: (calls.append(1), original(paths))[1])
    context = make_context(make_config(tmp_path), tmp_path / "run")
    planned = m.plan(context)
    m.run(context, planned)
    assert calls == [1]


# 6. Look-ahead case


def test_the_look_ahead_case_passes_and_is_a_case_of_the_feature_layer() -> None:
    cases = m.causal_cases(None)
    assert [c.name for c in cases] == ["c1m-causal-scores"]
    assert causality.check_all(cases, seed=1) == 1
    out = cases[0].build(cases[0].frame.copy())
    assert len(out) == len(cases[0].frame) and out.shape[1] == 27 * m.CAUSAL_COINS


def test_the_look_ahead_case_sees_a_look_ahead() -> None:
    """A builder that reads the next row fails the same check (the case would not be a check otherwise)."""

    def leaky(frame: pd.DataFrame) -> pd.DataFrame:
        scores = m._score_columns(frame)
        return scores.assign(**{"lead": frame["close_0"].shift(-1)})

    case = causality.CausalCase("leaky", leaky, m.causal_cases(None)[0].frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(case)


# 7. Results


@dataclass(frozen=True)
class Ran:
    planned: list[runner.Planned]
    output: runner.StudyOutput
    market: m.C1mMarket
    declaration_hash: str


@pytest.fixture(scope="module")
def ran(world: World, tmp_path_factory: pytest.TempPathFactory) -> Ran:
    tmp_path = tmp_path_factory.mktemp("c1m_study")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(m, "lines", cut_lines)
        mp.setattr(m, "controls", lambda: CUT_CONTROLS)
        mp.setattr(m, "NULL_RESAMPLES", DRAWS)
        mp.setattr(m, "SIGN_DRAWS", DRAWS)
        mp.setattr(m, "SINGLE_DRAWS", DRAWS)
        mp.setattr(m, "load_market", lambda paths: market_for(world, load_classes(paths[m.CLASSES_ID]).file_sha256))
        config = make_config(tmp_path)
        context = make_context(config, tmp_path / "run")
        planned = m.plan(context)
        output = m.run(context, planned)
    return Ran(planned, output, world.market, config["declarationHash"])


def test_run_returns_a_result_for_every_planned_line_and_validate_results_passes(ran: Ran) -> None:
    ids = [decl.line_id(line) for line in cut_lines()] + list(CUT_CONTROLS)
    assert [p.record_id for p in ran.planned] == ids
    assert [r.record_id for r in ran.output.results] == ids
    runner.validate_results(ran.planned, ran.output.results)
    assert ran.output.artifacts == []  # brief 31d2 plugs the artifacts in
    assert all(isinstance(s, str) for s in (*ran.output.sections, *ran.output.header))
    book_ids = [i for i in ids if i.startswith("c1m-") and not i.startswith("c1m-baseline")][:14]
    assert all(ran.output.results[ids.index(i)].segments[0].label in ("book", "perp") for i in book_ids)


def result_of(ran: Ran, record_id: str) -> runner.Result:
    return next(r for r in ran.output.results if r.record_id == record_id)


def direct_book(ran: Ran) -> list[Any]:
    market = ran.market
    prep = c1m_cells.prepare_c1m(
        market.universe.panel, market.universe.funding, market.scores, scores_panel=market.inputs.panel
    )
    book_lines = [line for line in cut_lines() if isinstance(line, decl.C1mCell)]
    return c1m_cells.score_all(
        prep,
        book_lines,
        [c for c in CUT_CONTROLS if c != decl.SINGLE_BASELINE_ID],
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )


def test_the_book_results_equal_a_direct_call_of_the_engine_on_the_same_inputs(ran: Ran) -> None:
    scored = direct_book(ran)
    book_lines = [line for line in cut_lines() if isinstance(line, decl.C1mCell)]
    figures = 0
    for line, direct in zip(book_lines, scored[: len(book_lines)], strict=True):
        got = result_of(ran, decl.line_id(line))
        assert got.record_id == direct.cell_id == decl.line_id(line)
        (segment,) = got.segments
        assert segment.label == "book"
        if direct.status != x1_cells.STATUS_OK:
            assert segment.years == () and segment.observed is None and "no figure" in got.notes
            continue
        figures += 1
        assert segment.observed == direct.observed
        np.testing.assert_array_equal(segment.null_draws, direct.null_draws)
        assert segment.gross == direct.gross_sum and segment.net == direct.net_sum
        assert segment.null_name == "studentized-block-bootstrap"
        assert segment.extra == {
            "pSign": direct.p_sign,
            "tail25Net": direct.net_tail25,
            "tail10Net": direct.net_tail10,
            "exits": float(direct.exits),
        }
        assert [(y.year, y.n, y.gross, y.net) for y in segment.years] == [tuple(y) for y in direct.years or ()]
        # the runner's p is the engine's p
        assert runner._segment_to_figure(segment)["p"] == direct.p
    assert figures >= 8
    for control, direct in zip(CUT_CONTROLS[:2], scored[len(book_lines) :], strict=True):
        got = result_of(ran, control)
        assert direct.control_id == control
        (segment,) = got.segments
        assert segment.observed is None and segment.null_draws is None and segment.net == direct.net_sum


def test_the_single_coin_results_equal_a_direct_call_of_the_engine_on_the_same_inputs(ran: Ran) -> None:
    market = ran.market
    segment = c1m_single.prepare_segment(
        m.signal_panel(market.universe.panel), {s: market.universe.funding.get(s) for s in SIGNAL_COINS}
    )
    single_lines = [line for line in cut_lines() if isinstance(line, decl.C1mSingleCell)]
    direct = c1m_single.score_single_cells(
        segment,
        market.signal_scores,
        single_lines,
        scores_panel=market.signal_inputs.panel,
        draws=DRAWS,
        module_seed=decl.MODULE_SEED,
    )
    assert len(direct) == len(single_lines) == 6
    for line, expected in zip(single_lines, direct, strict=True):
        got = result_of(ran, decl.line_id(line))
        (seg,) = got.segments
        assert seg.label == "perp" and seg.null_name == "joint-block-shuffle"
        assert seg.observed == expected.observed
        np.testing.assert_array_equal(seg.null_draws, expected.null_draws)
        assert seg.extra["pSign"] == expected.p_sign
        assert seg.gross == expected.line.gross and seg.net == expected.line.net
        assert runner._segment_to_figure(seg)["p"] == expected.p
    baseline = c1m_single.baseline_line(segment)
    (control,) = result_of(ran, decl.SINGLE_BASELINE_ID).segments
    assert control.net == baseline.net and control.gross == baseline.gross
    assert control.observed is None and control.null_draws is None and control.null_name is None


def test_the_single_coin_segment_carries_what_the_scans_m1_path_reads(ran: Ran) -> None:
    result = result_of(ran, "c1m1-fund-L7-q80-follow-d0")
    (seg,) = result.segments
    row = {"figures": [runner._segment_to_figure(seg)]}
    figure = scan._figure_of(row)  # the M1 path reads the figure labelled `perp`
    assert figure is not None and figure["label"] == "perp"
    assert figure["extra"]["pSign"] == seg.extra["pSign"] and figure["p"] is not None
    assert scan.item_1(figure["p"]).outcome in ("pass", "fail")
    assert scan.item_5(figure["extra"]["pSign"]).outcome in ("pass", "fail")
    assert set(seg.extra) == {
        "pSign",
        "nullsDisagree",
        "bars",
        "trades",
        "openAtEnd",
        "meanNetPerTrade",
        "fundingCovered",
        "fundingUncovered",
        "fundingUncoveredAtChange",
        "fundingPaidPerTrade",
        "netExFunding",
        "funding",
        "zeroExposure",
    }
    assert seg.extra["bars"] == float(sum(len(f) for f in m.single_segment(ran.market).frames.values()))
    # the M1 keys keep M1's names
    m1_names = {"bars", "trades", "openAtEnd", "meanNetPerTrade", "fundingCovered", "fundingUncovered"}
    assert m1_names <= set(seg.extra) and "nullsDisagree" in seg.extra
    assert seg.extra["nullsDisagree"] in (0.0, 1.0)


def test_a_line_with_no_figure_has_a_segment_with_no_years_and_every_figure_none() -> None:
    scored = x1_cells.CellResult(cell_id="c1m-x", cell=decl.carrier(cut_lines()[0]), status="no-figure", n_days=3)
    result = m.to_result("c1m-x", scored)
    (segment,) = result.segments
    assert segment.label == "book" and segment.years == ()
    assert segment.gross is None and segment.net is None and segment.observed is None and segment.null_draws is None
    assert "no figure" in result.notes and result.cost
    control = x1_cells.ControlResult(control_id="c", status="no-figure", n_days=0)
    assert m.to_result("c", control).segments[0].years == ()


def test_the_result_of_a_line_with_nan_figures_maps_them_to_none() -> None:
    scored = x1_cells.CellResult(
        cell_id="c1m-x",
        cell=decl.carrier(cut_lines()[0]),
        status="ok",
        n_days=40,
        observed=1.5,
        p_sign=float("nan"),
        null_draws=np.linspace(-1, 1, 120),
        gross_sum=0.1,
        net_sum=0.05,
        years=(x1_cells.YearFigure(2022, 40, 0.1, 0.05),),
        net_tail25=float("nan"),
        net_tail10=0.2,
        exits=0,
    )
    (segment,) = m.to_result("c1m-x", scored).segments
    assert segment.extra == {"pSign": None, "tail25Net": None, "tail10Net": 0.2, "exits": 0.0}


def test_the_copied_helpers_equal_their_originals() -> None:
    rng = np.random.default_rng(4)
    days = (np.arange(900, dtype=np.int64) + START_DAY) * DAY_MS
    gross, net = rng.normal(size=900), rng.normal(size=900)
    mine = m._series_years(days, gross, net)
    theirs = c1m_cells._year_figures(days, gross, net)
    assert [(y.year, y.n, y.gross, y.net) for y in mine] == [tuple(y) for y in theirs] and len(mine) == 3
    assert m.SIGNIFICANCE == m1.SIGNIFICANCE
    assert m.SINGLE_NULL_NAME == m1.NULL_NAME and m.BOOK_NULL_NAME == "studentized-block-bootstrap"
    assert m.SINGLE_DRAWS >= 200 and m.NULL_RESAMPLES == decl.NULL_RESAMPLES and m.SIGN_DRAWS == decl.SIGN_DRAWS
    assert c1m_single.ERA_CODE == m1.ERA_CODES["perp"] and c1m_single.SIGN_SEED_TAG == m1.SIGN_SEED_TAG


def test_the_cost_text_names_the_fee_the_tiers_and_the_tails() -> None:
    text = m.cost_text()
    assert "5 bps a side" in text and "10 bps" in text and "funding" in text and "50 bps beyond rank 50" in text
    assert "25 and 10 bps" in text


# 8. The guard on the panel the scores were built on


def test_the_book_part_passes_the_inputs_panel_and_the_single_part_the_signal_inputs_panel(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    market = world.market
    seen: dict[str, Any] = {}
    prepare, score_single = c1m_cells.prepare_c1m, c1m_single.score_single_cells

    def prepare_recording(panel: Any, funding: Any, scores: Any, *, scores_panel: Any) -> Any:
        seen["book"] = (panel, scores, scores_panel)
        return prepare(panel, funding, scores, scores_panel=scores_panel)

    def single_recording(segment: Any, scores: Any, cells: Any, *, scores_panel: Any, **kwargs: Any) -> Any:
        seen["single"] = (segment.panel, scores, scores_panel)
        return score_single(segment, scores, cells, scores_panel=scores_panel, **kwargs)

    monkeypatch.setattr(c1m_cells, "prepare_c1m", prepare_recording)
    monkeypatch.setattr(c1m_single, "score_single_cells", single_recording)
    book_lines = [line for line in cut_lines() if isinstance(line, decl.C1mCell)][:1]
    single_lines = [line for line in cut_lines() if isinstance(line, decl.C1mSingleCell)][:1]
    m.score_book_part(
        market,
        book_lines,
        [],
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    m.score_single_part(market, single_lines, with_baseline=False, module_seed=decl.MODULE_SEED, draws=DRAWS)
    panel, scores, scores_panel = seen["book"]
    assert panel is market.universe.panel and scores is market.scores and scores_panel is market.inputs.panel
    panel, scores, scores_panel = seen["single"]
    assert scores is market.signal_scores and scores_panel is market.signal_inputs.panel
    assert panel is not scores_panel and panel.symbols == scores_panel.symbols == SIGNAL_COINS


def test_a_market_with_a_swapped_panel_is_refused_by_both_parts(world: World) -> None:
    market = world.market
    other_days = replace(market.inputs.panel, days=market.inputs.panel.days + DAY_MS)
    swapped = replace(market, inputs=replace(market.inputs, panel=other_days))
    book_lines = [line for line in cut_lines() if isinstance(line, decl.C1mCell)][:1]
    with pytest.raises(ValueError, match="another panel.*days differ"):
        m.score_book_part(
            swapped,
            book_lines,
            [],
            module_seed=decl.MODULE_SEED,
            sign_seed=decl.SIGN_SEED,
            workers=1,
            draws=DRAWS,
            sign_draws=DRAWS,
        )
    sub = market.signal_inputs.panel
    renamed = replace(sub, symbols=("ADAUSDU", *sub.symbols[1:]))
    swapped_sub = replace(market, signal_inputs=replace(market.signal_inputs, panel=renamed))
    single_lines = [line for line in cut_lines() if isinstance(line, decl.C1mSingleCell)][:1]
    with pytest.raises(ValueError, match="another panel.*symbols differ"):
        m.score_single_part(swapped_sub, single_lines, with_baseline=False, module_seed=decl.MODULE_SEED, draws=DRAWS)
    shifted_sub = replace(
        market, signal_inputs=replace(market.signal_inputs, panel=replace(sub, days=sub.days + DAY_MS))
    )
    with pytest.raises(ValueError, match="another panel.*days differ"):
        m.score_single_part(shifted_sub, single_lines, with_baseline=False, module_seed=decl.MODULE_SEED, draws=DRAWS)


def test_run_refuses_a_market_built_with_another_classes_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None, world: World
) -> None:
    config = make_config(tmp_path)
    context = make_context(config, tmp_path / "run")
    planned = m.plan(context)
    monkeypatch.setattr(m, "load_market", lambda paths: market_for(world, HEX_B))
    m._MARKET.clear()
    with pytest.raises(m.ConfigError, match="classes file"):
        m.run(context, planned)


def test_run_refuses_planned_records_that_are_not_the_lines_and_a_changed_hash(tmp_path: Path, cut: None) -> None:
    config = make_config(tmp_path)
    context = make_context(config, tmp_path / "run")
    planned = m.plan(context)
    with pytest.raises(ValueError, match="not the lines"):
        m.run(context, planned[:-1])
    other = make_context(make_config(tmp_path, declarationHash=HEX_A), tmp_path / "run")
    with pytest.raises(m.ConfigError, match="differs"):
        m.run(other, planned)


# 9. Report


def test_every_section_is_a_string_and_the_declaration_carries_the_hash(ran: Ran) -> None:
    sections = ran.output.sections
    assert len(sections) == 7 and all(isinstance(s, str) and s.startswith("## ") for s in sections)
    assert ran.declaration_hash in sections[0]
    headers = [s.splitlines()[0] for s in sections]
    assert headers == [
        "## Declaration",
        "## Preflight (return free)",
        "## Book cells",
        "## Single-coin cells",
        "## Controls",
        "## Calendar years",
        "## Zero-exposure runs",
    ]
    assert ran.output.header[0] == f"{MARK}." and any(ran.declaration_hash in line for line in ran.output.header)
    assert any("No figure here is a sealed read" in line for line in ran.output.header)


def test_the_declaration_section_prints_counts_seeds_fingerprints_and_the_pairs_hash(ran: Ran) -> None:
    text = ran.output.sections[0]
    for needle in (
        "| charged in all | 1272 |",
        "| trial lines (charged) | 1264 |",
        "| controls | 8 |",
        f"| module seed | {decl.MODULE_SEED} |",
        f"| sign seed | {decl.SIGN_SEED} |",
        f"| pairs file sha256 | {decl.PAIRS_SHA256} |",
        "| fingerprint um-metrics |",
        "| fingerprint um-1h |",
        "| code digest |",
    ):
        assert needle in text, needle


def test_the_preflight_section_prints_counts_and_the_first_day_with_ten_coins(ran: Ran) -> None:
    text = ran.output.sections[1]
    market = ran.market
    panel = market.universe.panel
    bar = book.has_bar(panel)
    rank = book.decision_ranks(panel)
    for name, length in (("basis", 1), ("fdelta", 30), ("oipx", 7)):
        score = np.isfinite(feat.signal_matrix(market.scores, name, length))
        cells = []
        for U in decl.UNIVERSES:
            count = (bar & (rank <= U) & score).sum(axis=1)
            hit = np.flatnonzero(count >= book.MIN_CANDIDATES)
            cells.append(
                datetime.fromtimestamp(int(panel.days[hit[0]]) / 1000, UTC).strftime("%Y-%m-%d") if len(hit) else "n/a"
            )
        assert f"| {name}-L{length} | {cells[0]} | {cells[1]} |" in text, (name, length)
    assert "| pairs of the list | 345 |" in text
    assert "| metrics rows dropped as off-grid | 0 |" in text
    assert "| funding gaps kind b |" in text and "| symbols in the panel | 18 |" in text
    # one row per month of the panel for each universe, 14 months here
    assert text.count("| 2022-01 |") == 2 and text.count("| 2023-02 |") == 2
    assert "no price" in text.lower()


def test_the_preflight_section_counts_days_with_no_basis_because_of_the_bound(world: World) -> None:
    market = world.market
    # a spot close five times the perp's for ten days of one coin: |ln 5| is above ln 2
    spot = world.inputs.spot_close.copy()
    j = market.universe.panel.symbols.index("ETHUSDT")
    spot[100:110, j] = market.universe.panel.close[100:110, j] / 5.0
    bent = replace(world.inputs, spot_close=spot)
    other = m.assemble_market(world.universe, market.pairs, bent, COUNTS, {})
    text = m._preflight_section(other)
    assert "| ETHUSDT | 10 |" in text
    assert "| days with no basis because of the bound, all pairs | 10 |" in text
    assert "| pairs with a day of no basis because of the bound | 1 |" in text


def test_the_cell_tables_have_one_row_per_line_and_no_ranking(ran: Ran) -> None:
    book_text, single_text, control_text = ran.output.sections[2:5]
    n_book = sum(isinstance(line, decl.C1mCell) for line in cut_lines())
    n_single = sum(isinstance(line, decl.C1mSingleCell) for line in cut_lines())
    assert book_text.count("\n| c1m-") == n_book == 14 and single_text.count("\n| c1m1-") == n_single == 6
    assert "(not ranked)" in book_text and "(not ranked)" in single_text
    assert "| c1m-fdelta-L7-mom-H7-U30-q5-d0 |" in book_text and "| c1m1-basis-L1-q90-fade-d1 |" in single_text
    assert "| c1m-eqw-H7-U30 |" in control_text and "| c1m-baseline-flat |" in control_text
    assert "| c1m1-baseline | ok |" in control_text
    assert "net without funding" in book_text and "funding paid per trade" in single_text


def test_the_year_table_has_a_row_per_year_for_both_kinds(ran: Ran) -> None:
    text = ran.output.sections[5]
    assert "Book cells:" in text and "Single-coin cells:" in text
    assert text.count("| 2022 |") == 2 and text.count("| 2023 |") == 2


def test_the_zero_exposure_section_lists_the_lines_with_such_runs() -> None:
    def fake(name: str, n: int) -> Any:
        return SimpleNamespace(line=SimpleNamespace(line_id=name, zero_exposure=n))

    text = m._zero_exposure_section(
        [fake("c1m1-a", 0), fake("c1m1-b", 3), fake("c1m1-c", 1)],
        SimpleNamespace(line_id="c1m1-baseline", zero_exposure=2),
    )
    assert "| c1m1-b | 3 |" in text and "| c1m1-c | 1 |" in text and "| c1m1-baseline | 2 |" in text
    assert "c1m1-a" not in text and "3 of 4 single-coin lines have such runs, 6 in all" in text
    none = m._zero_exposure_section([fake("c1m1-a", 0)], None)
    assert "No single-coin line has such a run." in none and "0 of 1" in none


def test_the_real_run_reports_its_zero_exposure_counts(ran: Ran) -> None:
    text = ran.output.sections[6]
    assert "single-coin lines have such runs" in text and "in all" in text


# 10. The preflight command


def write_config(tmp_path: Path, **changes: Any) -> Path:
    config = make_config(tmp_path, **changes)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_the_preflight_command_exits_0_on_the_right_hash_and_1_on_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], world: World
) -> None:
    monkeypatch.setattr(m, "load_universe_data", lambda paths: world.universe)

    def refuse(paths: Any) -> Any:
        raise AssertionError("the preflight command must not read the metrics, the spot pull or build the market")

    monkeypatch.setattr(m, "load_market", refuse)
    path = write_config(tmp_path)
    digest = json.loads(path.read_text(encoding="utf-8"))["declarationHash"]
    assert m.main(["--preflight", "--config", str(path)]) == 0
    out = capsys.readouterr().out
    for line in (
        f"declaration hash {digest}",
        "config declarationHash matches",
        "book_cells 576",
        "single_cells 56",
        "cells 632",
        "trial_lines 1264",
        "controls 8",
        "charged 1272",
        "symbolsInPanel 18",
        "firstDay 2022-01-01",
        "explore end 2025-01-01T00:00:00Z",
    ):
        assert line in out.splitlines(), line
    other = write_config(tmp_path, declarationHash=HEX_A)
    assert m.main(["--preflight", "--config", str(other)]) == 1
    out = capsys.readouterr().out
    assert f"declaration hash {digest}" in out and "config declarationHash DIFFERS" in out


def test_the_preflight_command_refuses_a_bad_config_with_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], world: World
) -> None:
    path = write_config(tmp_path)
    config = json.loads(path.read_text(encoding="utf-8"))
    config["seed"] = 1
    path.write_text(json.dumps(config), encoding="utf-8")
    assert m.main(["--preflight", "--config", str(path)]) == 2
    assert "bad input" in capsys.readouterr().err
    assert m.main(["--preflight", "--config", str(tmp_path / "missing.json")]) == 2


def test_the_command_line_needs_preflight_and_a_config() -> None:
    with pytest.raises(SystemExit):
        m.main([])
    with pytest.raises(SystemExit):
        m.main(["--preflight"])


# 11. No placeholder, no weakened check


def test_the_module_never_opens_the_one_hour_pull_and_no_input_reaches_2025(world: World) -> None:
    source = Path(m.__file__).read_text(encoding="utf-8")
    assert "open_pull(paths[HOURLY_ID])" not in source and "paths[HOURLY_ID]" not in source
    assert m.DATASET_KINDS[m.HOURLY_ID] == "sums" and m.HOURLY_ID == "um-1h"
    assert int(world.universe.panel.days[-1]) < EXPLORE_END_MS
    assert hashlib.sha256(Path(decl.PAIRS_PATH).read_bytes()).hexdigest() == decl.PAIRS_SHA256
