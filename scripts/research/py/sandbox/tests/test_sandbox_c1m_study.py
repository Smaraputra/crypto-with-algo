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
import time
import zipfile
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END, book, c1m_cells, c1m_single, causality, costs, runner, scan, x1_cells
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
    # the expected value of every raw string is written out here, not derived from the call under test
    expected: dict[str | None, int | str] = {None: 1, "1": 1, "3": 3, "6": 6}
    assert mine == expected.get(raw, "refused")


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


def test_on_the_plain_world_the_signal_scores_equal_the_same_columns_of_the_scores_of_the_whole_panel(
    world: World,
) -> None:
    """The plain world has no listing, hole or gap among the ten coins: this is the baseline of the test below."""
    market = world.market
    at = [market.universe.panel.symbols.index(s) for s in SIGNAL_COINS]
    assert market.signal_inputs.panel.symbols == SIGNAL_COINS
    assert set(market.signal_scores.matrices) == set(market.scores.matrices) and len(market.scores.matrices) == 27
    for key, matrix in market.signal_scores.matrices.items():
        np.testing.assert_array_equal(matrix, market.scores.matrices[key][:, at], err_msg=str(key))
    np.testing.assert_array_equal(market.signal_scores.basis_bound_days, market.scores.basis_bound_days[at])


def perturbed_world() -> tuple[UniverseData, feat.DailyInputs, feat.FundingDaily]:
    """A world in which the signal coins are not alike: SOLUSDT is listed 50 days late, ETHUSDT has 5 missing bars (days
    100, 101, 200, 201 and 202) and BTCUSDT misses 6 settlements (days 100 and 101, a funding gap of kind a)."""
    bars = make_bars()
    bars["SOLUSDT"] = bars["SOLUSDT"].iloc[50:].reset_index(drop=True)
    bars["ETHUSDT"] = bars["ETHUSDT"].drop(index=[100, 101, 200, 201, 202]).reset_index(drop=True)
    funding = make_funding(bars)
    btc_rows = np.flatnonzero((funding["BTCUSDT"]["time"] // DAY_MS - START_DAY).between(100, 101).to_numpy())
    assert len(btc_rows) == 6
    funding["BTCUSDT"] = funding["BTCUSDT"].drop(index=btc_rows).reset_index(drop=True)
    universe = universe_from_frames(bars, funding, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    inputs, funding_daily = make_inputs(universe)
    return universe, inputs, funding_daily


def test_the_ten_coin_scores_recomputed_by_hand_equal_the_column_slices_of_the_full_scores_bit_for_bit() -> None:
    """With a late listing, missing bars and a funding gap among the signal coins: the scores of the ten coins, built
    here from hand-sliced inputs (not `signal_inputs`), equal the same columns of the scores of all 18 coins in every
    finite value (the bytes) and in the places of the NaN, for each of the 27 matrices, and the market's own signal
    scores are those too."""
    universe, inputs, funding = perturbed_world()
    panel = universe.panel
    market = m.assemble_market(universe, feat.read_pairs(), inputs, COUNTS, funding.gaps)
    at = [panel.symbols.index(s) for s in SIGNAL_COINS]
    sub_panel = book.Panel(
        days=panel.days.copy(),
        symbols=SIGNAL_COINS,
        open=panel.open[:, at],
        high=panel.high[:, at],
        low=panel.low[:, at],
        close=panel.close[:, at],
        volume=panel.volume[:, at],
        quote_volume=panel.quote_volume[:, at],
    )
    sub = feat.DailyInputs(
        panel=sub_panel,
        spot_close=inputs.spot_close[:, at],
        multiplier=inputs.multiplier[at],
        oi=inputs.oi[:, at],
        lnsum={c: inputs.lnsum[c][:, at] for c in feat.RATIO_COLUMNS},
        lncount={c: inputs.lncount[c][:, at] for c in feat.RATIO_COLUMNS},
        funding_sum=inputs.funding_sum[:, at],
        funding_ok=inputs.funding_ok[:, at],
    )
    recomputed = feat.scores_from_daily(sub)
    assert set(recomputed.matrices) == set(market.scores.matrices) and len(recomputed.matrices) == 27
    for key, full in market.scores.matrices.items():
        part = full[:, at]
        for label, other in (("by hand", recomputed.matrices[key]), ("market", market.signal_scores.matrices[key])):
            assert np.array_equal(np.isnan(part), np.isnan(other)), (key, label)
            assert part[~np.isnan(part)].tobytes() == other[~np.isnan(other)].tobytes(), (key, label)
    np.testing.assert_array_equal(recomputed.basis_bound_days, market.scores.basis_bound_days[at])
    # the perturbations are really in the world, and show in the NaN of the scores that are compared
    sol, eth, btc = (panel.symbols.index(s) for s in ("SOLUSDT", "ETHUSDT", "BTCUSDT"))
    fund7 = market.scores.matrices[("fund", 7)]
    assert np.isnan(fund7[:56, sol]).all() and np.isfinite(fund7[56:, sol]).all()  # the listing rule, 50 + 7 - 1
    assert np.isnan(fund7[100:108, btc]).all() and np.isfinite(fund7[99, btc]) and np.isfinite(fund7[108, btc])
    basis1 = market.scores.matrices[("basis", 1)]
    assert np.isnan(basis1[[100, 101, 200, 201, 202], eth]).all() and np.isfinite(basis1[[99, 102, 203], eth]).all()
    assert (~book.has_bar(panel)[:, eth]).sum() == 5 and (~inputs.funding_ok[:, btc]).sum() == 2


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


def test_the_market_funding_flags_equal_a_hand_computation_of_the_amendment_1_gap_rule() -> None:
    """One coin (BTCUSDT) has 3 settlements missing in a row (the 08:00 and 16:00 settlements of day 100 and the 00:00
    one of day 101). By the rule of Amendment 1 (a): the settlements around the hole are s1 = day 100 00:00 and
    s2 = day 101 08:00, both of 8 hours, so the gap is [s1 + 8 h, s2 - 1 ms], which meets days 100 and 101 and no other
    day. The coin's first settlement is at its first bar and its last one is the interval before the close of its last
    bar, which is the one instant `last close` (kind c, which meets no day of the panel). A coin that is listed on day
    f, with funding from its first bar, has no gap of kind b: the reference bar is its own first bar and not the
    panel's. The hand values below are written from the rule and the frame, not read from the market."""
    bars = make_bars()
    funding = make_funding(bars)
    rates_btc = funding["BTCUSDT"]["rate"].to_numpy().copy()
    assert (funding["BTCUSDT"]["time"].iloc[300] - START_DAY * DAY_MS) == 100 * DAY_MS  # row 300 is day 100 00:00
    funding["BTCUSDT"] = funding["BTCUSDT"].drop(index=[301, 302, 303]).reset_index(drop=True)
    universe = universe_from_frames(bars, funding, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    panel = universe.panel
    market = m.build_market(universe, feat.read_pairs(), make_spot(bars), {})
    btc = panel.symbols.index("BTCUSDT")
    expected_ok = np.ones(len(panel.days), dtype=bool)
    expected_ok[[100, 101]] = False
    np.testing.assert_array_equal(market.inputs.funding_ok[:, btc], expected_ok)
    np.testing.assert_array_equal(market.inputs.funding_ok[:, [j for j in range(len(panel.symbols)) if j != btc]], True)
    # the sums of the days around the hole are those of the settlements that exist
    sums = market.inputs.funding_sum[:, btc]
    assert sums[100] == rates_btc[300] and sums[101] == rates_btc[304] + rates_btc[305]
    assert sums[99] == rates_btc[297] + rates_btc[298] + rates_btc[299]
    # gaps by kind: one of kind a for BTCUSDT, and one of kind c (the closing instant) for each coin
    assert dict(market.funding_gaps["BTCUSDT"]) == {"a": 1, "b": 0, "c": 1}
    assert all(dict(counts) == {"a": 0, "b": 0, "c": 1} for s, counts in market.funding_gaps.items() if s != "BTCUSDT")
    late = [s for s in EXTRA_COINS if int(bars[s]["openTime"].iloc[0]) > START_DAY * DAY_MS]
    assert late and all(market.funding_gaps[s]["b"] == 0 for s in late)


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
    # The count the scan charges: the registry entry since the scan reader registered (it was the planned brief).
    assert "c1m_carry_positioning" not in scan.PLANNED_BRIEFS
    assert sum(p.configurations for p in planned) == scan.STUDIES["c1m_carry_positioning"].planned_cells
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


# 6. Look-ahead cases

LAYER_2_CASE = "c1m-causal-scores"
X1_CASE_NAMES = [c.name for c in x1_cells.causal_cases()]


def case_named(name: str) -> causality.CausalCase:
    return next(c for c in m.causal_cases(None) if c.name == name)


def fails_the_check(case: causality.CausalCase, seed: int = 0) -> bool:
    try:
        causality.check_causal(case, seed=seed)
    except causality.CausalityError:
        return True
    return False


def test_the_look_ahead_cases_cover_layer_1_layer_2_the_single_coin_part_and_x1s_book_cases() -> None:
    cases = m.causal_cases(None)
    names = [c.name for c in cases]
    assert names == ["c1m-causal-metrics", LAYER_2_CASE, "c1m-causal-single", *X1_CASE_NAMES]
    assert len(names) == 11 and len(set(names)) == 11 and len(X1_CASE_NAMES) == 8
    # the run's own seed, and two others
    for seed in (decl.MODULE_SEED, 0, 1):
        assert causality.check_all(m.causal_cases(None), seed=seed) == 11
    out = cases[1].build(cases[1].frame.copy())
    assert len(out) == len(cases[1].frame) and out.shape[1] == 27 * m.CAUSAL_COINS


def test_the_look_ahead_case_of_layer_2_sees_a_look_ahead() -> None:
    """A builder that reads the next row fails the same check (the case would not be a check otherwise)."""

    def leaky(frame: pd.DataFrame) -> pd.DataFrame:
        scores = m._score_columns(frame)
        return scores.assign(**{"lead": frame["close_0"].shift(-1)})

    case = causality.CausalCase("leaky", leaky, case_named(LAYER_2_CASE).frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(case)


def test_a_look_ahead_in_a_layer_2_function_fails_its_case(monkeypatch: pytest.MonkeyPatch) -> None:
    real = feat._window_mean

    def ahead(a: np.ndarray, length: int) -> np.ndarray:
        out = np.full(a.shape, np.nan)
        out[:-1] = real(a, length)[1:]
        return out

    monkeypatch.setattr(feat, "_window_mean", ahead)
    assert fails_the_check(case_named(LAYER_2_CASE))


def test_the_layer_1_case_is_not_vacuous_and_its_first_cut_ends_one_row_after_a_cut_off() -> None:
    case = case_named("c1m-causal-metrics")
    frame = case.frame
    out = case.build(frame.copy())
    assert list(out.columns) == ["oi", *(f"{kind}_{c}" for c in feat.RATIO_COLUMNS for kind in ("lnsum", "lncount"))]
    assert len(out) == len(frame) == 2882 and (np.diff(frame["time"].to_numpy()) > 0).all()
    # the 288 rows before the first cut-off have no value, and every column takes several values over the later days
    assert out.isna().all(axis=1).sum() == 288 and out.nunique().min() >= 5
    times = frame["time"].to_numpy()

    def cutoff_of_day(j: int) -> int:  # D(j) less the 1 hour lag, written out from the declaration
        return (START_DAY + j) * DAY_MS + DAY_MS - 3_600_000

    # a run of 15 rows up to the cut-off of day 6 is missing: the open interest of that day is older than 1 hour, so it
    # has no value, while the ratio windows of that day still hold rows
    first_after_day_6 = int(np.searchsorted(times, cutoff_of_day(6), side="right"))
    assert times[first_after_day_6 - 1] == cutoff_of_day(6) - 15 * 300_000
    assert np.isnan(out["oi"].iloc[first_after_day_6])
    assert np.isfinite(out["lnsum_takerLongShortRatio"].iloc[first_after_day_6])
    # the first cut of the check keeps the rows up to and including the cut-off row of day 4
    first_cut = int(len(frame) * 0.5)
    assert int(times[first_cut - 1]) == cutoff_of_day(m.METRICS_CAUSAL_CUT_DAY)
    assert (times % 300_000 != 0).sum() == 3  # three off-grid rows, dropped by the builder


def test_the_layer_1_case_catches_a_cut_off_one_row_later_and_one_day_later(monkeypatch: pytest.MonkeyPatch) -> None:
    case = case_named("c1m-causal-metrics")
    real = feat.metrics_cutoffs
    for delta, label in ((300_000, "one row"), (DAY_MS, "one day")):
        monkeypatch.setattr(feat, "metrics_cutoffs", lambda days, delta=delta: real(days) + delta)
        assert fails_the_check(case), label
    # a cut-off that is EARLIER reads less, never the future: the case does not reject every change
    monkeypatch.setattr(feat, "metrics_cutoffs", lambda days: real(days) - 300_000)
    assert not fails_the_check(case)


def test_the_single_coin_case_is_not_vacuous() -> None:
    case = case_named("c1m-causal-single")
    out = case.build(case.frame.copy())
    n = m.SINGLE_CAUSAL_COINS
    assert out.shape == (m.SINGLE_CAUSAL_DAYS, 2 * 5 * n)
    for tag, _ in m.SINGLE_CAUSAL_CELLS:
        states = out[[f"{tag}_state_{i}" for i in range(n)]].to_numpy()
        positions = out[[f"{tag}_pos_{i}" for i in range(n)]].to_numpy()
        costs = out[[f"{tag}_cost_{i}" for i in range(n)]].to_numpy()
        assert (states == 1).sum() > 40 and (states == -1).sum() > 40  # both signs, from day 250 on
        assert (np.nan_to_num(positions) != 0.0).sum() > 100 and (np.nan_to_num(costs) > 0.0).sum() > 100
        assert np.isnan(positions[:40, 2]).all() and np.isnan(positions[[200, 201, 202, 400], 1]).all()
        assert (states[:250] == 0).all()
    follow, fade = (out[[f"{tag}_state_{i}" for i in range(n)]].to_numpy() for tag, _ in m.SINGLE_CAUSAL_CELLS)
    np.testing.assert_array_equal(follow, -fade)  # the fade cell is the mirror of the follow cell


def test_a_look_ahead_in_the_bands_the_signal_or_the_position_fails_the_single_coin_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = case_named("c1m-causal-single")
    bands, signal, hold = c1m_single.percentile_bands, c1m_single.signal_matrix, c1m_single._holding

    def whole_sample_bands(values: np.ndarray, q: int) -> tuple[np.ndarray, np.ndarray]:
        """Thresholds from the whole sample of each coin, which a later value moves."""
        high, low = np.full(values.shape, np.nan), np.full(values.shape, np.nan)
        for j in range(values.shape[1]):
            held = values[np.isfinite(values[:, j]), j]
            high[:, j], low[:, j] = np.percentile(held, [q, 100 - q])
        return high, low

    def next_day_signal(scores: Any, name: str, length: int) -> np.ndarray:
        values = signal(scores, name, length)
        out = np.full_like(values, np.nan)
        out[:-1] = values[1:]
        return out

    def position_one_row_early(n: int, trades: pd.DataFrame) -> np.ndarray:
        held = hold(n, trades)
        out = held.copy()
        out[:-1] = held[1:]
        return out

    for attribute, leak in (
        ("percentile_bands", whole_sample_bands),
        ("signal_matrix", next_day_signal),
        ("_holding", position_one_row_early),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(c1m_single, attribute, leak)
            assert fails_the_check(case), attribute
    assert not fails_the_check(case) and bands is c1m_single.percentile_bands


def test_a_look_ahead_in_the_book_code_fails_the_book_cases_of_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    real = book.signal

    def ahead(panel: book.Panel, kind: str, L: int, S: int, **kw: Any) -> np.ndarray:
        values = real(panel, kind, L, S, **kw)
        out = np.full_like(values, np.nan)
        out[:-1] = values[1:]
        return out

    monkeypatch.setattr(book, "signal", ahead)
    failed = [c.name for c in m.causal_cases(None) if fails_the_check(c)]
    assert {"x1-causal-ret-mom", "x1-causal-res-mom", "x1-causal-high-mom"} <= set(failed)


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
    assert ran.output.artifacts == list(m.ARTIFACT_FILES)  # brief 31d2: the six files, in this order
    assert all(isinstance(s, str) for s in (*ran.output.sections, *ran.output.header))
    # one segment each, labelled `book` for a book line or control and `perp` for a single-coin line or its baseline
    expected = {decl.line_id(line): "book" if isinstance(line, decl.C1mCell) else "perp" for line in cut_lines()}
    expected.update({c: "perp" if c == decl.SINGLE_BASELINE_ID else "book" for c in CUT_CONTROLS})
    assert set(expected) == set(ids)
    for result in ran.output.results:
        assert [segment.label for segment in result.segments] == [expected[result.record_id]], result.record_id
    labels = [result.segments[0].label for result in ran.output.results]
    assert (labels.count("book"), labels.count("perp")) == (14 + 2, 6 + 1)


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


def run_with(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **stubs: Any) -> None:
    """Plan the cut run, replace the named engine calls of `m` by `stubs` (each gets the real result and returns the
    one to use) and run it."""
    context = make_context(make_config(tmp_path), tmp_path / "run")
    planned = m.plan(context)
    with monkeypatch.context() as patch:
        for name, stub in stubs.items():
            real = getattr(m, name)
            patch.setattr(m, name, lambda *a, real=real, stub=stub, **k: stub(real(*a, **k)))
        m.run(context, planned)


def test_a_reordered_book_line_result_is_refused_with_the_first_difference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None
) -> None:
    def swap_first_two(results: list[Any]) -> list[Any]:
        return [results[1], results[0], *results[2:]]

    first, second = decl.line_id(cut_lines()[0]), decl.line_id(cut_lines()[1])
    with pytest.raises(ValueError, match=rf"book lines: result 0 is '{second}', the plan has '{first}'"):
        run_with(monkeypatch, tmp_path, score_book_part=swap_first_two)


def test_a_reordered_book_control_result_is_refused_with_the_first_difference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None
) -> None:
    n_book = sum(isinstance(line, decl.C1mCell) for line in cut_lines())

    def swap_controls(results: list[Any]) -> list[Any]:
        return [*results[:n_book], results[n_book + 1], results[n_book]]

    with pytest.raises(
        ValueError, match=rf"book controls: result 0 is '{CUT_CONTROLS[1]}', the plan has '{CUT_CONTROLS[0]}'"
    ):
        run_with(monkeypatch, tmp_path, score_book_part=swap_controls)


def test_a_result_that_moved_between_the_book_lines_and_the_controls_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None
) -> None:
    n_book = sum(isinstance(line, decl.C1mCell) for line in cut_lines())

    def control_first(results: list[Any]) -> list[Any]:
        return [results[n_book], *results[:n_book], *results[n_book + 1 :]]

    with pytest.raises(ValueError, match="book lines: result 0 is 'c1m-eqw-H7-U30'"):
        run_with(monkeypatch, tmp_path, score_book_part=control_first)


def test_a_missing_book_result_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None) -> None:
    with pytest.raises(ValueError, match=r"book part: 15 results for 16 planned"):
        run_with(monkeypatch, tmp_path, score_book_part=lambda results: results[:-1])


def test_a_reordered_single_coin_result_and_a_wrong_baseline_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None
) -> None:
    single = [line for line in cut_lines() if isinstance(line, decl.C1mSingleCell)]

    def reverse(parts: tuple[list[Any], Any, Any]) -> tuple[list[Any], Any, Any]:
        return list(reversed(parts[0])), parts[1], parts[2]

    with pytest.raises(
        ValueError,
        match=rf"single-coin lines: result 0 is '{decl.line_id(single[-1])}', the plan has '{decl.line_id(single[0])}'",
    ):
        run_with(monkeypatch, tmp_path, score_single_part=reverse)

    def other_baseline(parts: tuple[list[Any], Any, Any]) -> tuple[list[Any], Any, Any]:
        return parts[0], replace(parts[1], line_id="c1m1-other"), parts[2]

    with pytest.raises(ValueError, match="single-coin baseline: the result is 'c1m1-other'"):
        run_with(monkeypatch, tmp_path, score_single_part=other_baseline)


def test_results_in_the_planned_order_pass_the_id_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: None
) -> None:
    run_with(monkeypatch, tmp_path, score_book_part=lambda results: results)  # the stub changes nothing


# 9. Report


def test_every_section_is_a_string_and_the_declaration_carries_the_hash(ran: Ran) -> None:
    sections = ran.output.sections
    assert len(sections) == 8 and all(isinstance(s, str) and s.startswith("## ") for s in sections)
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
        "## Artifacts",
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


def month_end_days(universe: UniverseData) -> dict[str, int]:
    """The index of the last panel day of each calendar month, from the dates of the days (written by hand)."""
    names = [datetime.fromtimestamp(int(d) / 1000, UTC).strftime("%Y-%m") for d in universe.panel.days]
    return {name: max(i for i, n in enumerate(names) if n == name) for name in dict.fromkeys(names)}


def test_the_preflight_counts_per_month_and_universe_equal_a_hand_count(world: World) -> None:
    """Counts of the synthetic market from the bar frames alone: the ten signal coins live from day 0, the eight other
    coins from their own first day and every coin has a bar on each day after it. A coin has a volume rank at the
    decision of a month's last day d when it has at least `costs.MIN_RANKING_BARS` (20) bars in the 30 days up to d,
    that is when its first bar is on or before day d - 19 (no month has more than 30 such coins: the universe never
    binds). The signals are counted from their definitions: `basis` needs a spot bar (only the ten have spot), `doi`
    and the ratio means need only the coin's own history (open interest and ratios exist from day 0), and `fdelta` of
    30 days needs the coin's first bar on or before day d - 59 (fund over days d - 29 to d, and again 30 days
    earlier)."""
    facts = m.preflight_facts(world.market)
    first = {s: int(f["openTime"].iloc[0]) // DAY_MS - START_DAY for s, f in make_bars().items()}
    ends = month_end_days(world.universe)
    assert facts["months"] == list(ends) == [f"2022-{i:02d}" for i in range(1, 13)] + ["2023-01", "2023-02"]
    assert ends["2022-01"] == 30 and ends["2022-02"] == 58 and ends["2022-04"] == 119 and ends["2023-02"] == 419
    assert sorted(first.values())[:10] == [0] * 10 and any(0 < v < 59 for v in first.values())
    assert costs.RANKING_WINDOW_DAYS == 30 and costs.MIN_RANKING_BARS == 20
    for U in decl.UNIVERSES:
        by_month = {entry["month"]: entry for entry in facts["coins"][U]}
        for month, d in ends.items():
            entry = by_month[month]
            ranked = sum(f <= d - 19 for f in first.values())
            assert entry["ranked"] == ranked, (U, month)
            signals = entry["signals"]
            assert signals["basis-L1"] == 10 and signals["basis-L30"] == (10 if d >= 29 else 0), (U, month)
            assert signals["doi-L7"] == signals["lsrTop-L7"] == signals["taker-L7"] == ranked, (U, month)
            assert signals["fdelta-L30"] == sum(f <= d - 59 for f in first.values()), (U, month)


def test_the_preflight_first_day_with_ten_candidates_equals_a_hand_computation(world: World) -> None:
    """A rank is read on the last day of the first month at the earliest (the decision of day d is the instant d + 1
    day, and the month's rank is read from the volumes of the month before it, so the decision of 31 January is the
    first that has a rank). `basis`, `doi` and the ratio means exist from day 0 for the ten signal coins, so their
    first day is 2022-01-31. `fdelta` of 30 days needs the first bar on or before day t - 59, so day 59 is the first
    on which the ten signal coins (first bar day 0) all have it."""
    facts = m.preflight_facts(world.market)
    jan_31 = datetime.fromtimestamp((START_DAY + 30) * 86_400, UTC).strftime("%Y-%m-%d")
    day_59 = datetime.fromtimestamp((START_DAY + 59) * 86_400, UTC).strftime("%Y-%m-%d")
    assert (jan_31, day_59) == ("2022-01-31", "2022-03-01")
    for label in ("basis-L1", "basis-L7", "doi-L7", "lsrTop-L30", "taker-L1"):
        assert facts["firstDay"][label] == {30: jan_31, 100: jan_31}, label
    assert facts["firstDay"]["fdelta-L30"] == {30: day_59, 100: day_59}
    assert set(facts["firstDay"]) == set(facts["labels"]) and len(facts["labels"]) == len(m._signal_keys())


def test_a_signal_that_never_has_ten_candidates_is_n_a_in_the_facts_the_section_and_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cut_day = (START_DAY + 40) * DAY_MS
    short = make_universe({s: f[f["openTime"] < cut_day].reset_index(drop=True) for s, f in make_bars().items()})
    assert len(short.panel.days) == 40  # fdelta of 30 days needs day 59: never within 40 days
    inputs, funding = make_inputs(short)
    market = m.assemble_market(short, feat.read_pairs(), inputs, COUNTS, funding.gaps)
    facts = m.preflight_facts(market)
    assert facts["firstDay"]["fdelta-L30"] == {30: None, 100: None} and facts["firstDay"]["basis-L1"][30] is not None
    assert "| fdelta-L30 | n/a | n/a |" in m._preflight_section(market)
    monkeypatch.setattr(m, "load_market", lambda paths: market)
    assert m.main(["--preflight", "--config", str(write_config(tmp_path))]) == 0
    assert "firstDayWith10 fdelta-L30 U30=n/a U100=n/a" in capsys.readouterr().out.splitlines()


def counted_world() -> tuple[m.C1mMarket, dict[str, Any]]:
    """A market built by `build_market` from frames made to carry known counts, and those counts, written by hand:

    - funding: every coin's funding runs to the settlement at the close of its last bar (so no kind c). BTCUSDT misses
      3 settlements in a row (one gap of kind a), ETHUSDT its first 6 (kind b), ADAUSDT its last 7 (kind c) and SOLUSDT
      has no funding frame at all (kind b over the whole span). So a = 1, b = 2, c = 1, one coin each for a and c, two
      for b, and four coins in all.
    - metrics: frames of 576 on-grid rows for 7 coins, with off-grid rows: DOGE 7, BNB 6, ETH 5, XRP 5, BTC 3, ADA 2 and
      DOT 1 (29 in all). The five with most: DOGE, BNB, then ETH before XRP (a tie is ordered by name), then BTC.
    - spot: no spot frame for DOTUSDT, so it is the one pair with no overlap of perp and spot bars.
    - basis bound: ETHUSDT's spot close is a fifth of its perp close for 10 days, 10 days with |ln 5| above ln 2.
    """
    bars = make_bars()
    funding = make_funding(bars)
    for symbol, frame in funding.items():
        closing = int(bars[symbol]["openTime"].iloc[-1]) + DAY_MS
        funding[symbol] = pd.concat(
            [frame, pd.DataFrame({"time": [closing], "rate": [0.0001], "intervalHours": [8.0]})], ignore_index=True
        )
    funding["BTCUSDT"] = funding["BTCUSDT"].drop(index=[301, 302, 303]).reset_index(drop=True)
    funding["ETHUSDT"] = funding["ETHUSDT"].iloc[6:].reset_index(drop=True)
    funding["ADAUSDT"] = funding["ADAUSDT"].iloc[:-7].reset_index(drop=True)
    del funding["SOLUSDT"]
    universe = universe_from_frames(bars, funding, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    spot = make_spot(bars)
    del spot["DOTUSDT"]
    eth = spot["ETHUSDT"].copy()
    eth.loc[100:109, "close"] = bars["ETHUSDT"]["close"].iloc[100:110].to_numpy() / 5.0
    spot["ETHUSDT"] = eth
    off_grid = {"DOGEUSDT": 7, "BNBUSDT": 6, "ETHUSDT": 5, "XRPUSDT": 5, "BTCUSDT": 3, "ADAUSDT": 2, "DOTUSDT": 1}
    last = int(universe.panel.days[-1]) + DAY_MS
    on_grid = np.arange(last - 2 * DAY_MS, last, 300_000, dtype=np.int64)
    metrics: dict[str, pd.DataFrame] = {}
    for symbol, extra in off_grid.items():
        times = np.sort(np.concatenate([on_grid, on_grid[10 : 10 + extra] + 60_000 + 7]))
        metrics[symbol] = pd.DataFrame(
            {
                "time": times,
                "openInterest": 1_000.0,
                "openInterestValue": 1.0,
                "topTraderAccountRatio": 1.0,
                "topTraderPositionRatio": 1.0,
                "globalAccountRatio": 1.0,
                "takerLongShortRatio": 1.0,
            }
        )
    market = m.build_market(universe, feat.read_pairs(), spot, metrics)
    expected = {
        "gaps": {"a": 1, "b": 2, "c": 1},
        "gap_coins": {"a": 1, "b": 2, "c": 1},
        "coins_with_gap": 4,
        "rows": 7 * len(on_grid) + sum(off_grid.values()),
        "off_grid": sum(off_grid.values()),
        "top": [("DOGEUSDT", 7), ("BNBUSDT", 6), ("ETHUSDT", 5), ("XRPUSDT", 5), ("BTCUSDT", 3)],
    }
    return market, expected


@pytest.fixture(scope="module")
def counted() -> tuple[m.C1mMarket, dict[str, Any]]:
    return counted_world()


def test_the_preflight_funding_gaps_by_kind_equal_a_hand_count(counted: tuple[m.C1mMarket, dict[str, Any]]) -> None:
    market, expected = counted
    facts = m.preflight_facts(market)
    assert facts["fundingGaps"] == expected["gaps"] and facts["fundingGapCoins"] == expected["gap_coins"]
    assert facts["coinsWithFundingGap"] == expected["coins_with_gap"]
    assert {s: dict(c) for s, c in market.funding_gaps.items() if any(c.values())} == {
        "BTCUSDT": {"a": 1, "b": 0, "c": 0},
        "ETHUSDT": {"a": 0, "b": 1, "c": 0},
        "ADAUSDT": {"a": 0, "b": 0, "c": 1},
        "SOLUSDT": {"a": 0, "b": 1, "c": 0},
    }


def test_the_preflight_off_grid_rows_total_and_top_five_equal_a_hand_count(
    counted: tuple[m.C1mMarket, dict[str, Any]],
) -> None:
    market, expected = counted
    facts = m.preflight_facts(market)
    assert facts["metricsOffGridRows"] == expected["off_grid"] == 29 and facts["metricsRows"] == expected["rows"]
    assert facts["metricsOffGridTop"] == expected["top"] and len(facts["metricsOffGridTop"]) == m.OFF_GRID_TOP
    assert dict(market.metrics_off_grid) == {
        "DOGEUSDT": 7,
        "BNBUSDT": 6,
        "ETHUSDT": 5,
        "XRPUSDT": 5,
        "BTCUSDT": 3,
        "ADAUSDT": 2,
        "DOTUSDT": 1,
    }
    assert market.metrics_counts["offGridRows"] == 29


def test_the_preflight_pairs_with_no_overlap_and_the_basis_bound_days_equal_a_hand_count(
    counted: tuple[m.C1mMarket, dict[str, Any]],
) -> None:
    market, _ = counted
    facts = m.preflight_facts(market)
    assert facts["pairsNoOverlap"] == ["DOTUSDT"] and facts["symbolsWithPair"] == 10
    assert facts["basisBoundDays"] == {"ETHUSDT": 10} and facts["basisBoundDaysTotal"] == 10


def test_the_preflight_section_shows_the_counted_facts(counted: tuple[m.C1mMarket, dict[str, Any]]) -> None:
    market, _ = counted
    text = m._preflight_section(market)
    for line in (
        "| funding gaps kind a | 1 |",
        "| funding gaps kind b | 2 |",
        "| funding gaps kind c | 1 |",
        "| coins with a funding gap of kind b | 2 |",
        "| coins with a funding gap | 4 |",
        "| metrics rows dropped as off-grid | 29 |",
        "| pairs in the panel with no overlap of perp and spot bars | 1 |",
        "| days with no basis because of the bound, all pairs | 10 |",
        "| ETHUSDT | 10 |",
        "| DOTUSDT |",
    ):
        assert line in text, line
    top = text.split("the 5 coins with the most (none if no coin has one):")[1].split("Pairs of the panel")[0]
    assert [row.split(" | ")[0].strip("| ") for row in top.strip().splitlines()[2:]] == [
        "DOGEUSDT",
        "BNBUSDT",
        "ETHUSDT",
        "XRPUSDT",
        "BTCUSDT",
    ]
    # nothing in the section is a price, a rate or a ratio: the numbers are counts, and the dates are day names
    assert "price" not in text.lower().replace("no price", "")


def test_the_preflight_command_prints_the_counted_facts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    counted: tuple[m.C1mMarket, dict[str, Any]],
) -> None:
    market, _ = counted
    monkeypatch.setattr(m, "load_market", lambda paths: market)
    assert m.main(["--preflight", "--config", str(write_config(tmp_path))]) == 0
    lines = capsys.readouterr().out.splitlines()
    for line in (
        "months 14",
        'fundingGaps {"a": 1, "b": 2, "c": 1}',
        'fundingGapCoins {"a": 1, "b": 2, "c": 1}',
        "coinsWithFundingGap 4",
        "metricsOffGridRows 29",
        "pairsNoOverlap 1",
        "pairNoOverlap DOTUSDT",
        "basisBoundDays 10",
        "basisBoundPair ETHUSDT 10",
        # only 9 coins have a spot bar (DOTUSDT has none), and open interest and ratios exist on the last two days only
        "firstDayWith10 basis-L1 U30=n/a U100=n/a",
        "firstDayWith10 doi-L7 U30=n/a U100=n/a",
        "firstDayWith10 taker-L1 U30=n/a U100=n/a",
    ):
        assert line in lines, line
    assert [ln for ln in lines if ln.startswith("metricsOffGridTop ")] == [
        "metricsOffGridTop DOGEUSDT 7",
        "metricsOffGridTop BNBUSDT 6",
        "metricsOffGridTop ETHUSDT 5",
        "metricsOffGridTop XRPUSDT 5",
        "metricsOffGridTop BTCUSDT 3",
    ]
    monthly = [ln for ln in lines if ln.startswith("coins U")]
    assert len(monthly) == 2 * 14 and monthly[0].startswith("coins U30 2022-01 ranked ")
    assert len(decl.BOOK_SIGNALS) * len(decl.BOOK_LOOKBACKS) == 24 and all(ln.count("=") == 24 for ln in monthly)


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
    loaded: list[dict[str, Path]] = []

    def load(paths: Any) -> m.C1mMarket:
        loaded.append(paths)
        return world.market

    monkeypatch.setattr(m, "load_market", load)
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
        "months 14",
        "firstDayWith10 basis-L1 U30=2022-01-31 U100=2022-01-31",
        "firstDayWith10 fdelta-L30 U30=2022-03-01 U100=2022-03-01",
        "pairsNoOverlap 0",
        "metricsOffGridRows 0",
        "coinsWithFundingGap 18",
    ):
        assert line in out.splitlines(), line
    assert "coins U100 2023-02 ranked 18 fdelta-L1=18" in out and "coins U30 2022-01 ranked 10 " in out
    other = write_config(tmp_path, declarationHash=HEX_A)
    assert m.main(["--preflight", "--config", str(other)]) == 1
    out = capsys.readouterr().out
    assert f"declaration hash {digest}" in out and "config declarationHash DIFFERS" in out
    assert len(loaded) == 2 and all(set(paths) == set(m.DATASET_KINDS) for paths in loaded)  # once per command, no run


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


# 11. The one hour pull and the end of exploration


def test_plan_and_load_market_open_no_file_of_the_one_hour_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The config names a `um-1h` pull that exists on disk with data files. `load_market` and `plan` are run for real
    on the four pulls, every path that a `pulls` reader or `open_pull` is given is recorded, and none of them is the
    one hour pull's (nor is a data file of it, by any reader)."""
    from sandbox import pulls

    paths = disk_world(tmp_path)
    hourly_frames = make_bars(seed=2, n_days=60, start_day=int(datetime(2024, 11, 2, tzinfo=UTC).timestamp()) // 86_400)
    hourly = write_pull(
        tmp_path / "um-1h", "um-1h", [(s, "2024-11", kline_csv(hourly_frames[s])) for s in ("BTCUSDT", "ETHUSDT")]
    )
    config = make_config(tmp_path)
    context = make_context(config, tmp_path / "run")
    assert context.paths[m.HOURLY_ID] == hourly and any(d["id"] == "um-1h" for d in config["datasets"])
    assert list(hourly.joinpath("zips", "data", "um-1h", "BTCUSDT").glob("*.zip"))
    files: list[Path] = []
    opened: list[Path] = []
    for name in ("read_kline_file", "read_funding_file", "read_metrics_file"):
        original = getattr(pulls, name)
        monkeypatch.setattr(pulls, name, lambda path, original=original: (files.append(Path(path)), original(path))[1])
    real_open = pulls.open_pull
    monkeypatch.setattr(pulls, "open_pull", lambda directory: (opened.append(Path(directory)), real_open(directory))[1])
    m.load_market(paths)
    assert files and opened
    files_after_load, opened_after_load = len(files), len(opened)
    m._MARKET.clear()
    planned = m.plan(context)
    assert len(planned) == 1272 and len(files) == 2 * files_after_load and len(opened) == 2 * opened_after_load
    for directory in (paths[m.BARS_ID], paths[m.FUNDING_ID], paths[m.SPOT_ID], paths[m.METRICS_ID]):
        assert directory in opened and any(directory in file.parents for file in files), directory
    assert hourly not in opened and not any(hourly in file.parents for file in files)
    assert sorted(opened_pull.name for opened_pull in set(opened)) == ["spot-1d", "um-1d", "um-funding", "um-metrics"]


def test_the_datasets_name_the_one_hour_pull_and_no_input_reaches_2025(world: World) -> None:
    assert m.DATASET_KINDS[m.HOURLY_ID] == "sums" and m.HOURLY_ID == "um-1h"
    assert int(world.universe.panel.days[-1]) < EXPLORE_END_MS
    assert hashlib.sha256(Path(decl.PAIRS_PATH).read_bytes()).hexdigest() == decl.PAIRS_SHA256


# 12. The timing command (build brief 31d3)


def small_timing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The nulls cut to a few draws: the command times what it times, and a test only needs it to run."""
    monkeypatch.setattr(m, "NULL_RESAMPLES", 40)
    monkeypatch.setattr(m, "SIGN_DRAWS", 40)
    monkeypatch.setattr(m, "SINGLE_DRAWS", 5)


def test_the_timing_constants_are_x1s_and_the_seed_is_not_registered() -> None:
    assert m.SIZE_LIMIT_BYTES == x1_study.SIZE_LIMIT_BYTES == 40 * 10**9
    assert (m.REAL_DAYS, m.PROJECTED_DAYS) == (x1_study.REAL_DAYS, x1_study.PROJECTED_DAYS) == (1_827, (1_827, 3_000))
    assert (m.TIMING_START_DAY, m.TIMING_DAYS, m.TIMING_COINS) == (
        x1_study.TIMING_START_DAY,
        x1_study.TIMING_DAYS,
        x1_study.TIMING_COINS,
    )
    assert (m.TIMING_START_DAY + m.TIMING_DAYS - 1) * DAY_MS < EXPLORE_END_MS
    registered = {decl.MODULE_SEED, decl.SIGN_SEED, decl.CALIBRATION_SEED, *decl.SEEDS_IN_USE}
    assert m.TIMING_SEED not in registered and m.TIMING_SEED != x1_study.TIMING_SEED


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_the_peak_memory_helper_equals_x1s(platform: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import resource

    def fake(who: int) -> Any:
        return SimpleNamespace(ru_maxrss=2_000_000 if who == resource.RUSAGE_SELF else 3_000_000)

    monkeypatch.setattr(resource, "getrusage", fake)
    monkeypatch.setattr("sys.platform", platform)
    assert m._peak_memory_mb() == x1_study._peak_memory_mb()
    scale = 1.0 / (1024.0 * 1024.0) if platform == "darwin" else 1.0 / 1024.0
    assert m._peak_memory_mb() == (2_000_000 * scale, 3_000_000 * scale)


def test_the_parser_takes_one_mode_and_the_timing_options() -> None:
    parser = m.build_parser()
    args = parser.parse_args(["--timing", "--out", "x"])
    assert args.timing and not args.preflight and args.out == "x"
    assert (args.days, args.coins) == (2_900, 400) and args.lines == 384 + 28
    args = parser.parse_args(["--timing", "--out", "x", "--lines", "6", "--days", "60", "--coins", "12"])
    assert (args.lines, args.days, args.coins) == (6, 60, 12)
    assert parser.parse_args(["--preflight", "--config", "c.json"]).preflight
    for bad in ([], ["--preflight", "--timing"], ["--out", "x"], ["--timing", "--lines", "x"]):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)
    with pytest.raises(SystemExit):
        m.main(["--timing"])  # no --out


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--lines", "3"], "at least 4"),
        (["--days", "39"], "--days must be from 40"),
        (["--days", "5000"], "--days must be from 40"),
        (["--coins", "10"], "--coins must be at least 11"),
    ],
)
def test_the_timing_command_refuses_bad_numbers_with_exit_2(
    options: list[str], message: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert m.main(["--timing", "--out", str(tmp_path / "out"), *options]) == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_the_timing_command_refuses_a_folder_that_is_not_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    full = tmp_path / "full"
    full.mkdir()
    (full / "keep.txt").write_text("mine", encoding="utf-8")
    assert m.main(["--timing", "--out", str(full), "--days", "60", "--coins", "12", "--lines", "4"]) == 2
    assert "empty folder" in capsys.readouterr().err
    assert [p.name for p in full.iterdir()] == ["keep.txt"] and (full / "keep.txt").read_text() == "mine"
    a_file = tmp_path / "file"
    a_file.write_text("x", encoding="utf-8")
    assert m.main(["--timing", "--out", str(a_file), "--days", "60", "--coins", "12", "--lines", "4"]) == 2
    assert a_file.read_text() == "x"


def test_the_timing_panel_has_the_signal_coins_whole_life_and_the_real_shape() -> None:
    panel, funding = m.timing_panel(25, 120)
    assert panel.open.shape == (120, 25) and list(panel.symbols) == sorted(panel.symbols)
    assert set(SIGNAL_COINS) <= set(panel.symbols) and len(set(panel.symbols)) == 25
    at = [panel.symbols.index(s) for s in SIGNAL_COINS]
    assert book.has_bar(panel)[:, at].all()
    assert (~book.has_bar(panel)).any()  # the other coins have ragged lives
    assert int(panel.days[0]) == m.TIMING_START_DAY * DAY_MS and int(panel.days[-1]) < EXPLORE_END_MS
    assert set(funding) == set(panel.symbols)
    frame = funding[SIGNAL_COINS[0]]
    assert list(frame.columns) == ["time", "rate", "intervalHours"] and len(frame) == 3 * 120
    assert (frame["intervalHours"] == 8.0).all()
    again, _ = m.timing_panel(25, 120)
    assert np.array_equal(panel.close, again.close, equal_nan=True)  # the same seed gives the same panel
    # the longest panel ends before the end of exploration
    most = EXPLORE_END_MS // DAY_MS - m.TIMING_START_DAY
    assert int(m.timing_panel(11, most)[0].days[-1]) < EXPLORE_END_MS
    with pytest.raises(ValueError, match="at least 11 coins"):
        m.timing_panel(10, 120)


def test_the_timing_inputs_make_a_market_through_assemble_market() -> None:
    panel, funding = m.timing_panel(14, 80)
    inputs = m.timing_inputs(panel, funding)
    assert inputs.panel is panel and inputs.lncount["takerLongShortRatio"].max() == 288
    market, inputs_seconds, scores_seconds = m.timing_market(panel, funding)
    assert len(market.scores.matrices) == c1m_cells.N_MATRICES == 27
    assert market.universe.panel is panel and market.signal_inputs.panel.symbols == tuple(SIGNAL_COINS)
    assert inputs_seconds >= 0.0 and scores_seconds >= 0.0
    # the market feeds the same entry points `run` uses
    prep = m.book_prepared(market)
    assert prep.panel is panel and m.single_segment(market).symbols == tuple(SIGNAL_COINS)


def test_the_sizing_sample_covers_every_group_signal_lookback_and_both_delays() -> None:
    book_cells, single_cells = m.size_sample_cells()
    assert len(book_cells) == 12 * 8 * 2 * 2 == 384 and len(single_cells) == 7 * 2 * 2 == 28
    grid = set(decl.trial_lines())
    assert set(book_cells) <= grid and set(single_cells) <= grid
    assert len(set(book_cells)) == 384 and len(set(single_cells)) == 28
    assert {(c.weights, c.H, c.U) for c in book_cells} == set(m.grid_groups()) and len(m.grid_groups()) == 12
    assert {c.signal for c in book_cells} == set(decl.BOOK_SIGNALS)
    assert {c.L for c in book_cells} == {1, 30} and {c.direction for c in book_cells} == {"mom"}
    assert {c.delay for c in book_cells} == {c.delay for c in single_cells} == {0, 1}
    assert {c.signal for c in single_cells} == set(decl.SINGLE_SIGNALS)
    assert {(c.L, c.q, c.direction) for c in single_cells} == {(1, 80, "follow"), (7, 90, "fade")}
    # each line is followed by its delay-1 partner, so a pair is one task of the engine
    for lines_ in (book_cells, single_cells):
        for first, second in zip(lines_[0::2], lines_[1::2], strict=True):
            assert (first.delay, second.delay) == (0, 1) and dataclasses.replace(first, delay=1) == second
    # the one-lag branch of D14 (a double-window signal at L = 30) and the three-lag branch are both sampled
    counts = {len(m.expected_books(c)) for c in book_cells if c.delay == 0}
    assert counts == {2, 4}


def test_a_prefix_of_the_sample_covers_the_kinds_early_and_the_lines_asked_for_are_taken() -> None:
    book_all, single_all = m.size_sample_cells()
    book_cells, single_cells = m.timing_sample(6)
    assert (len(book_cells), len(single_cells)) == (4, 2)  # book pair, single pair, book pair
    assert book_cells == book_all[:4] and single_cells == single_all[:2]
    assert m.timing_sample(7) == m.timing_sample(6)  # an odd number is rounded down to a whole pair
    assert m.timing_sample(4) == (book_all[:2], single_all[:2])
    full = m.timing_sample(384 + 28)
    assert full == (book_all, single_all)
    # the first pairs of a larger sample are the pairs of a smaller one
    big_book, big_single = m.timing_sample(40)
    assert big_book[:4] == book_cells and big_single[:2] == single_cells and len(big_book) + len(big_single) == 40
    # the first 12 book pairs are the 12 groups, so a short sample still names several groups
    groups = {(c.weights, c.H, c.U) for c in m.timing_sample(12 * 4 * 2)[0]}
    assert len(groups) == 12
    with pytest.raises(ValueError, match="at least 4"):
        m.timing_sample(3)


def test_the_grid_counts_are_those_of_the_declaration() -> None:
    counts = m.grid_counts()
    assert sum(counts.book_lines.values()) == 2 * decl.N_BOOK_CELLS == 1152
    assert len(counts.book_lines) == 24 and set(counts.book_lines.values()) == {48}
    assert sum(counts.single_lines.values()) == 2 * decl.N_SINGLE_CELLS == 112
    assert set(counts.single_lines) == {(80, 0), (80, 1), (90, 0), (90, 1)} and set(counts.single_lines.values()) == {
        28
    }
    assert counts.daily_lines == 1152 + 7 and counts.single_daily_lines == 112 + 1
    # twins: three per delay-0 line, one for a double-window signal at L = 30 (written out, not derived from the code)
    one_lag = 2 * 1 * 2 * 3 * 2 * 2  # fdelta and bchg, L 30, both directions, three holds, two universes, two weights
    assert one_lag == 48 and sum(counts.book_twins.values()) == one_lag + (decl.N_BOOK_CELLS - one_lag) * 3 == 1632
    assert len(counts.book_twins) == 12


def project_fixture() -> tuple[list[m.BookSample], list[m.SingleSample], m.GridCounts, m.FileRates]:
    group = ("q5", 1, 30)
    book_sample = [
        m.BookSample("a", group, 0, 2, 10, own_weights=100, own_funding=50, twin_weights=60, twin_funding=40),
        m.BookSample("b", group, 0, 2, 20, own_weights=100, own_funding=80, twin_weights=100, twin_funding=40),
        m.BookSample("c", group, 1, 0, 10, own_weights=70, own_funding=30, twin_weights=0, twin_funding=0),
    ]
    single_sample = [
        m.SingleSample("s1", (80, 0), 1000, 999, 20, 500),
        m.SingleSample("s2", (80, 0), 500, 999, 5, 400),
        m.SingleSample("s3", (80, 1), 1000, 999, 10, 300),
    ]
    counts = m.GridCounts(
        book_lines={("q5", 1, 30, 0): 2, ("q5", 1, 30, 1): 2},
        book_twins={group: 4},
        single_lines={(80, 0): 3, (80, 1): 3},
        daily_lines=5,
        single_daily_lines=7,
    )
    rates = m.FileRates(
        daily_per_line_day=1.5,
        single_daily_per_row=2.0,
        features_per_coin_day=0.25,
        baseline_trade_bytes=77,
        coins=4,
    )
    return book_sample, single_sample, counts, rates


def test_the_projection_arithmetic_equals_a_hand_count_on_a_tiny_sample() -> None:
    book_sample, single_sample, counts, rates = project_fixture()
    # By hand, on 100 days. Own book per line-day, the largest of the samples of the kind: weights delay 0 max(100 / 10,
    # 100 / 20) = 10 and delay 1 70 / 10 = 7, funding delay 0 max(50 / 10, 80 / 20) = 5 and delay 1 3. Twin book per
    # twin-day: weights max(60 / (2 x 10), 100 / (2 x 20)) = 3, funding max(40 / 20, 40 / 40) = 2.
    weights = 10 * 2 * 100 + 7 * 2 * 100 + 3 * 4 * 100
    funding = 5 * 2 * 100 + 3 * 2 * 100 + 2 * 4 * 100
    # Trades per daily row: s1 500 / 1000 = 0.5, s2 400 / 500 = 0.8 (the largest of kind (80, 0)), s3 300 / 1000 = 0.3.
    trades = 77 + 0.8 * 3 * 10 * 100 + 0.3 * 3 * 10 * 100
    expected = {
        m.DAILY_FILE: round(1.5 * 5 * 100),
        m.WEIGHTS_FILE: weights,
        m.FUNDING_FILE: funding,
        m.SINGLE_DAILY_FILE: round(2.0 * 7 * 10 * 100),
        m.SINGLE_TRADES_FILE: round(trades),
        m.FEATURES_FILE: round(0.25 * 4 * 100),
    }
    assert (weights, funding, round(trades)) == (4600, 2400, 3377)
    projection = m.project_bytes(book_sample, single_sample, counts, rates, days=100)
    assert dict(projection.files) == expected and projection.days == 100 and projection.missing == ()
    assert projection.total == sum(expected.values()) == 4600 + 2400 + 750 + 14000 + 3377 + 100 == 25227
    assert set(projection.files) == set(m.ARTIFACT_FILES)
    # on 50 days every per-day term halves and the baseline's trades stay: 77 + 1200 + 450
    half = m.project_bytes(book_sample, single_sample, counts, rates, days=50)
    assert half.files[m.WEIGHTS_FILE] == 2300 and half.files[m.FUNDING_FILE] == 1200
    assert half.files[m.SINGLE_TRADES_FILE] == 77 + 1200 + 450 and half.files[m.DAILY_FILE] == 375


def test_a_kind_with_no_sample_is_estimated_by_the_largest_figure_of_its_delay_and_named() -> None:
    book_sample, single_sample, counts, rates = project_fixture()
    wider = m.GridCounts(
        book_lines={**counts.book_lines, ("q5", 7, 30, 0): 1, ("q5", 7, 30, 1): 1},
        book_twins={**counts.book_twins, ("q5", 7, 30): 2},
        single_lines={**counts.single_lines, (90, 0): 1},
        daily_lines=counts.daily_lines,
        single_daily_lines=counts.single_daily_lines,
    )
    projection = m.project_bytes(book_sample, single_sample, wider, rates, days=100)
    assert set(projection.missing) == {
        "book ('q5', 7, 30, 0)",
        "book ('q5', 7, 30, 1)",
        "twin ('q5', 7, 30)",
        "single (90, 0)",
    }
    # the delay-0 kind takes 10 per line-day (the largest delay-0 figure), the delay-1 kind 7, the twins 3
    assert projection.files[m.WEIGHTS_FILE] == 4600 + 10 * 1 * 100 + 7 * 1 * 100 + 3 * 2 * 100
    assert projection.files[m.SINGLE_TRADES_FILE] == round(77 + 0.8 * 3000 + 0.3 * 3000 + 0.8 * 1 * 10 * 100)
    with pytest.raises(ValueError, match="no book line"):
        m.project_bytes([], single_sample, counts, rates, days=100)
    with pytest.raises(ValueError, match="no single-coin line"):
        m.project_bytes(book_sample, [], counts, rates, days=100)
    only_delay_one = [s for s in book_sample if s.delay == 1]
    with pytest.raises(ValueError, match="no sample"):
        m.project_bytes(only_delay_one, single_sample, counts, rates, days=100)


def test_a_small_timing_run_prints_each_line_kind_and_leaves_the_folder_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    small_timing(monkeypatch)
    calls: list[str] = []
    for name in ("score_book_part", "score_single_part", "write_artifacts", "assemble_market", "book_prepared"):
        real = getattr(m, name)
        monkeypatch.setattr(m, name, lambda *a, _real=real, _name=name, **k: (calls.append(_name), _real(*a, **k))[1])
    out_dir = tmp_path / "timing"
    assert m.main(["--timing", "--out", str(out_dir), "--days", "90", "--coins", "12", "--lines", "6"]) == 0
    printed = capsys.readouterr().out.splitlines()
    text = "\n".join(printed)
    # the functions `run` calls, each once
    assert calls.count("score_book_part") == calls.count("score_single_part") == calls.count("write_artifacts") == 1
    assert calls.count("assemble_market") == 1
    assert out_dir.is_dir() and list(out_dir.iterdir()) == []
    for line in (
        "timing panel: 12 coins, 90 days (synthetic), 4 book lines (4 with a figure)",
        "inputs from arrays and funding_daily:",
        "features, scores of the whole panel and of the signal coins:",
        "book scoring:",
        "single-coin scoring:",
        "artifacts: prepare",
        "book check, funding re-derived",
        "peak memory:",
        "book own-book rows: 4 lines with a figure",
        "book twin rows:",
        "single-coin daily rows:",
        "single-coin trade rows: 0 trades",
        "artifact size projection on 1827 days",
        "artifact size projection on 3000 days",
    ):
        assert line in text, line
    for name in m.ARTIFACT_FILES:
        assert sum(1 for p in printed if p.startswith(f"  projected bytes of {name}: ")) == 2  # one for each span
    assert "NOTE: no single-coin trade in the sample" in text and "NOT SAMPLED" in text
    assert "is UNDER the limit of 40000000000 bytes" in text
    assert "the sample is incomplete or the panel has fewer than 400 coins, so this is an estimate" in text
    # the last line is the total on the real span and the comparison with the limit is printed before it
    assert printed[-1].startswith("PROJECTED_TOTAL_BYTES ") and int(printed[-1].split()[1]) > 0
    total_1827 = next(p for p in printed if p.startswith("  total on 1827 days"))
    assert f"{int(printed[-1].split()[1]) / 1e9:.3f} GB" in total_1827
    # no figure of a cell: no line id of the grid is printed
    assert "c1m-" not in text and "c1m1-" not in text and "sharpe" not in text.lower()


def test_a_panel_too_short_for_any_book_figure_prints_the_kinds_then_refuses_the_projection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """On 60 days every book series is shorter than `book.MIN_STAT_DAYS` (the rank window takes the first 30 days),
    so no book line has a figure: the command prints what it measured, exits 2 without a projection and leaves no
    file."""
    small_timing(monkeypatch)
    out_dir = tmp_path / "short"
    assert m.main(["--timing", "--out", str(out_dir), "--days", "60", "--coins", "12", "--lines", "6"]) == 2
    captured = capsys.readouterr()
    for line in (
        "book own-book rows: 0 lines with a figure",
        "book twin rows: 0 twin books",
        "single-coin daily rows:",
    ):
        assert line in captured.out, line
    assert "single-coin trade rows: 0 trades" in captured.out and "PROJECTED_TOTAL_BYTES" not in captured.out
    assert "no book line of the sample has a figure" in captured.err
    assert out_dir.is_dir() and list(out_dir.iterdir()) == []


def test_the_timing_command_stops_when_the_projection_is_over_the_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    small_timing(monkeypatch)
    monkeypatch.setattr(m, "SIZE_LIMIT_BYTES", 1)
    code = m.main(["--timing", "--out", str(tmp_path / "t"), "--days", "90", "--coins", "12", "--lines", "4"])
    printed = capsys.readouterr().out.splitlines()
    assert code == 1 and any(p.startswith("STOP: the projection on 1827 days exceeds") for p in printed)
    assert any("is OVER the limit of 1 bytes" in p for p in printed)
    assert printed[-1].startswith("PROJECTED_TOTAL_BYTES ") and list((tmp_path / "t").iterdir()) == []


def test_a_failing_artifact_write_still_removes_every_file_of_the_timing_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small_timing(monkeypatch)
    real = m.book_samples

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("measuring failed after the files were written")

    monkeypatch.setattr(m, "book_samples", fail)
    out_dir = tmp_path / "t"
    with pytest.raises(RuntimeError, match="after the files were written"):
        m.run_timing(out_dir, 4, 60, 12, 1, lambda line: None)
    assert list(out_dir.iterdir()) == []
    monkeypatch.setattr(m, "book_samples", real)


def test_a_sigterm_during_the_timing_run_removes_every_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The six files exist while the timing run measures them. A SIGTERM then must unwind through the `finally` that
    deletes them (lead L1 of the narrow review of the timing command), and the old handler is restored."""
    small_timing(monkeypatch)
    out_dir = tmp_path / "t"
    seen: list[list[str]] = []

    def terminate(*args: Any, **kwargs: Any) -> Any:
        seen.append(sorted(p.name for p in out_dir.iterdir()))
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)  # the handler raises before this returns
        raise AssertionError("the SIGTERM was not turned into an exception")

    monkeypatch.setattr(m, "book_samples", terminate)
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(m.Terminated) as caught:
        m.run_timing(out_dir, 4, 90, 12, 1, lambda line: None)
    assert caught.value.code == m.TERMINATE_CODE
    assert seen == [sorted(m.ARTIFACT_FILES)]  # the files were there when the signal came
    assert list(out_dir.iterdir()) == []
    assert signal.getsignal(signal.SIGTERM) is before


def test_a_small_panel_is_called_an_estimate_even_when_every_kind_is_sampled() -> None:
    """Lead L2: fewer coins than the real panel makes the projection an estimate, whatever the sample covers."""
    assert m.TIMING_COINS == 400
    assert m.projection_is_estimate(0, 5, 400) is False and m.projection_is_estimate(0, 5, 1_000) is False
    assert m.projection_is_estimate(0, 5, 399) is True  # the panel alone
    assert m.projection_is_estimate(1, 5, 400) is True  # a kind with no sample
    assert m.projection_is_estimate(0, 0, 400) is True  # no single-coin trade in the sample
