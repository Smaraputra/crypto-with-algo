"""Tests for sandbox.studies.ab1_absorption_retest, part 1: config, market with profiles, plan, the real pass, the
look-ahead cases and the preflight (build brief 37g1, draft 1).

SANDBOX, exploration, no claim. Synthetic data only: ten coins of seeded minutes in fake pull folders and a fake export
in `tmp_path`, and bar and profile arrays drawn in memory. No surrogate is drawn and no null is run: that is part 2.

Seeds: 37,600 to 37,699 only, and every generator that a test builds is given one of them (or a seed plus a small
index). The map:

    37,600 to 37,609  the ten coins of the world of pulled folders
    37,610 to 37,659  bar panels and profiles of the tests of the real pass
    37,660 to 37,669  the case seed of the preflight tests
    37,680 to 37,697  the look-ahead cases and their planted defects
    37,698            the generator of the look-ahead checker itself (`check_cases`)
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import fields, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_checks_ab1_stage0 as s0
import test_sandbox_t1_bars as bt

from r4.costs import BINANCE_FUTURES_TAKER_FEE, COIN_SLIPPAGE_BPS
from sandbox import (
    ab1_declaration,
    ab1_profile,
    ab1_signals,
    atlas,
    causality,
    pulls,
    runner,
    t1_cells,
    t1_signals,
)
from sandbox.bars import INTERVAL_MS
from sandbox.causality import CausalCase
from sandbox.checks import ab1_stage0
from sandbox.studies import ab1_absorption_retest as m
from sandbox.studies import t1_time_series as t1_study

COMMIT = "b" * 40
HOUR = 3_600_000
MINUTE = 60_000
SMALL_FLOOR = 4
DAYS = 6
MINUTES = DAYS * 24 * 60
START_MS = int(datetime(2024, 12, 10, tzinfo=UTC).timestamp()) * 1000
TIMEFRAMES = ("1h", "4h", "1d")
BTC = "BTCUSDT"
ETH = "ETHUSDT"
# The two coins of the world whose 1m pull lacks a minute: the minute index, and the index of the hourly, 4h and daily
# bar that holds it.
HOLES = {BTC: (3010, (50, 12, 2)), ETH: (5000, (83, 20, 3))}
CASE_TEST_SEED = 37_660
CHECK_SEED = 37_698
DECIMAL = re.compile(r"\d\.\d")
Cell = ab1_declaration.Cell
BUCKETS = ab1_profile.K


def check_cases(cases: Any) -> int:
    """`causality.check_all` with the checker's generator on a seed of this file, never on its default."""
    return causality.check_all(cases, seed=CHECK_SEED)


# 1. A world of ten coins, its config and its context


def world_minutes(seed: int, price: float) -> pd.DataFrame:
    """Seeded minute bars of one coin: every bar holds its own open and close in its range, volumes are positive."""
    rng = np.random.default_rng(seed)
    close = price * np.exp(np.cumsum(rng.normal(0.0, 0.0008, MINUTES)))
    opens = np.concatenate(([price], close[:-1]))
    high = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.0004, MINUTES)))
    low = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.0004, MINUTES)))
    volume = rng.uniform(0.5, 1.5, MINUTES)
    taker = volume * rng.uniform(0.2, 0.8, MINUTES)
    return pd.DataFrame(
        {
            "openTime": START_MS + np.arange(MINUTES, dtype=np.int64) * MINUTE,
            "open": opens,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(MINUTES, 100.0),
            "takerBuyVolume": taker,
        }
    )


def aggregate(minutes: pd.DataFrame, step_ms: int) -> pd.DataFrame:
    """Bars of `step_ms` from whole minutes: first open, largest high, smallest low, last close, summed volumes."""
    group = minutes["openTime"] // step_ms
    g = minutes.groupby(group, sort=True)
    return pd.DataFrame(
        {
            "openTime": g["openTime"].first(),
            "open": g["open"].first(),
            "high": g["high"].max(),
            "low": g["low"].min(),
            "close": g["close"].last(),
            "volume": g["volume"].sum(),
            "quoteVolume": g["quoteVolume"].sum(),
            "trades": g["trades"].sum(),
            "takerBuyVolume": g["takerBuyVolume"].sum(),
        }
    ).reset_index(drop=True)


def build_world(root: Path) -> dict[str, Path]:
    """The five inputs. The hourly, daily and export bars are the aggregate of the full minutes. The 1m pull of BTCUSDT
    and ETHUSDT lacks one minute each (`HOLES`), so one bar of every timeframe of each is not flow-usable."""
    hourly: dict[str, pd.DataFrame] = {}
    files: list[s0.PullFile] = []
    for i, symbol in enumerate(m.SIGNAL_COINS):
        full = world_minutes(37_600 + i, 10.0 * (i + 1))
        hourly[symbol] = aggregate(full, HOUR)
        kept = full.drop(index=[HOLES[symbol][0]]).reset_index(drop=True) if symbol in HOLES else full
        files.append(s0.PullFile(symbol, "2024-12", s0.kline_text(kept, MINUTE)))
    paths = bt.make_world(root, hourly)
    paths["um-1m"] = s0.write_pull(root / "minute-pull", "um-1m", files)
    return paths


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("ab1-study")
    return {"paths": build_world(root), "root": root}


def datasets_of(paths: dict[str, Path]) -> list[dict[str, str]]:
    return [{"id": name, "path": str(paths[name]), "kind": kind} for name, kind in m.DATASET_KINDS.items()]


def config_of(paths: dict[str, Path], declaration_hash: str | None = None, **changes: Any) -> dict[str, Any]:
    datasets = datasets_of(paths)
    if declaration_hash is None:
        _, declaration_hash = m.rebuild_declaration(runner.fingerprint(datasets))
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": ab1_declaration.MODULE_SEED,
        "sign_seed": ab1_declaration.SIGN_SEED,
        "datasets": datasets,
        "declarationHash": declaration_hash,
    }
    config.update(changes)
    return config


def context_of(config: dict[str, Any], run_dir: Path) -> runner.Context:
    return runner.Context(
        config=config,
        study="sandbox.studies.ab1_absorption_retest",
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=tuple(runner.fingerprint(config["datasets"])),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=config["seed"],
        run_dir=run_dir,
    )


@pytest.fixture
def small_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic coins hold 6 days: lower the floor of bars per coin to 4 (one test keeps the real floor)."""
    monkeypatch.setattr(m, "MIN_COIN_BARS", SMALL_FLOOR)
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)


# 2. Panels of bars and profiles in memory


def walk_panel(seed: int, n: int = 500, coins: int = 3) -> dict[str, pd.DataFrame]:
    """Hourly bar frames of the first `coins` signal coins, T1's walk at a scale of its own for each coin."""
    out: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(m.SIGNAL_COINS[:coins]):
        frame = t1_study.walk_frame(seed + i, n)
        scale = 1.0 + 0.5 * i
        for name in ("open", "high", "low", "close"):
            frame[name] = frame[name] * scale
        out[symbol] = frame
    return out


def profile_arrays(seed: int, n: int, usable_share: float = 0.9) -> ab1_profile.Profiles:
    """Random profiles: gamma volume buckets, taker buckets as a uniform share of them, NaN rows where not usable."""
    rng = np.random.default_rng(seed)
    volume = rng.gamma(2.0, 1.0, size=(n, BUCKETS))
    taker = volume * rng.random((n, BUCKETS))
    usable = rng.random(n) < usable_share
    volume[~usable] = np.nan
    taker[~usable] = np.nan
    reason = np.where(usable, -1, 0).astype(np.int8)
    return ab1_profile.Profiles(volume=volume, taker=taker, usable=usable, reason=reason)


def profiles_for(frames: dict[str, pd.DataFrame], seed: int) -> dict[str, ab1_profile.Profiles]:
    return {symbol: profile_arrays(seed + i, len(frame)) for i, (symbol, frame) in enumerate(frames.items())}


def costs_of(frames: dict[str, pd.DataFrame]) -> dict[str, float]:
    return {symbol: m.cost_of(symbol) for symbol in frames}


def assert_same_line(left: m.LineResult, right: m.LineResult, ignore: tuple[str, ...] = ()) -> None:
    """Every field of two results equal, the frames bit for bit, except the fields named in `ignore`."""
    for field in fields(m.LineResult):
        if field.name in ignore:
            continue
        a, b = getattr(left, field.name), getattr(right, field.name)
        if field.name in ("daily", "trades", "settled"):
            assert list(a) == list(b), field.name
            for key in a:
                pd.testing.assert_frame_equal(a[key], b[key], check_exact=True)
        else:
            assert a == b, field.name


# 3. Config


def test_the_config_of_the_fixture_parses(world: dict[str, Any]) -> None:
    settings = m.parse_config(config_of(world["paths"]))

    assert settings.module_seed == ab1_declaration.MODULE_SEED
    assert settings.sign_seed == ab1_declaration.SIGN_SEED
    assert m.CONFIG_KEYS == t1_study.CONFIG_KEYS
    assert m.STUDY_ID == "ab1-absorption-retest"


@pytest.mark.parametrize("key", m.CONFIG_KEYS)
def test_a_missing_config_key_is_refused(world: dict[str, Any], key: str) -> None:
    config = config_of(world["paths"])
    del config[key]

    with pytest.raises(m.ConfigError, match="missing"):
        m.parse_config(config)


@pytest.mark.parametrize("extra", ["workers", "draws", "timeframes", "symbols", "calibration_seed"])
def test_an_unknown_config_key_is_refused_and_workers_come_from_the_environment_only(
    world: dict[str, Any], extra: str
) -> None:
    with pytest.raises(m.ConfigError, match="unknown"):
        m.parse_config(config_of(world["paths"], **{extra: 4}))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("seed", ab1_declaration.SIGN_SEED),
        ("seed", True),
        ("seed", float(ab1_declaration.MODULE_SEED)),
        ("sign_seed", ab1_declaration.MODULE_SEED),
        ("sign_seed", None),
        ("include_holdout_a", False),
        ("include_lockbox", 1),
        ("declarationHash", "A" * 64),
        ("declarationHash", "a" * 63),
        ("declarationHash", 5),
    ],
)
def test_a_wrong_value_is_refused(world: dict[str, Any], key: str, value: Any) -> None:
    with pytest.raises(m.ConfigError):
        m.parse_config(config_of(world["paths"], declaration_hash="a" * 64, **{key: value}))


def test_the_datasets_must_be_the_five_of_the_declaration_each_once(world: dict[str, Any]) -> None:
    good = datasets_of(world["paths"])
    assert [d["id"] for d in good] == list(ab1_declaration.FINGERPRINT_NAMES)
    for bad in (
        good[:-1],
        [*good[:2], *good[3:]],
        [*good, {"id": "spot-1h", "path": "/x", "kind": "sums"}],
        [*good[:-1], {**good[-1], "kind": "sums"}],
        [*good[:-1], {**good[-1], "id": "other"}],
        [*good[:4], good[0]],
        "not a list",
    ):
        with pytest.raises(m.ConfigError, match="datasets"):
            m.parse_config(config_of(world["paths"], declaration_hash="a" * 64, datasets=bad))


def test_the_worker_count_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert m.WORKERS_ENV == "AB1_WORKERS"
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    assert m.worker_count() == 1
    for text, expected in (("1", 1), ("3", 3), ("6", 6)):
        monkeypatch.setenv(m.WORKERS_ENV, text)
        assert m.worker_count() == expected
    for bad in ("0", "7", "03", "-1", "x", "", "2.0", " 2"):
        monkeypatch.setenv(m.WORKERS_ENV, bad)
        with pytest.raises(ValueError, match=m.WORKERS_ENV):
            m.worker_count()


def test_the_cost_of_a_side_is_the_taker_fee_plus_the_coin_slippage() -> None:
    assert set(m.SIGNAL_COINS) == set(COIN_SLIPPAGE_BPS)
    for symbol in m.SIGNAL_COINS:
        assert m.cost_of(symbol) == pytest.approx(BINANCE_FUTURES_TAKER_FEE + COIN_SLIPPAGE_BPS[symbol] / 10_000.0)
    with pytest.raises(ValueError):
        m.cost_of("XYZUSDT")


def test_the_input_of_each_entry_is_price_or_volume_taker_flow() -> None:
    assert list(m.INPUT_OF_ENTRY) == list(ab1_signals.ENTRY_IDS)
    assert m.INPUT_OF_ENTRY == {
        "fp20": "price-ohlcv",
        "fp55": "price-ohlcv",
        "abs20": "volume-taker-flow",
        "abs55": "volume-taker-flow",
        "exh20": "volume-taker-flow",
        "exh55": "volume-taker-flow",
        "rt20": "price-ohlcv",
        "rt55": "price-ohlcv",
    }
    assert m.CONTROL_INPUT == "price-ohlcv"
    assert set(m.INPUT_OF_ENTRY.values()) | {m.CONTROL_INPUT} <= set(runner.INPUTS)
    assert m.TRIAL_LINES == ab1_declaration.trial_lines()


# 4. The declaration


def test_the_declaration_changes_with_the_data_it_names_and_is_the_declarations_own() -> None:
    names = ab1_declaration.FINGERPRINT_NAMES
    datasets = [{"id": name, "sha256": letter * 64} for name, letter in zip(names, "abcde", strict=True)]
    changed = [{**d, "sha256": "f" * 64} if d["id"] == "um-1m" else d for d in datasets]

    declaration, digest = m.rebuild_declaration(datasets)

    assert digest == ab1_declaration.declaration_hash(declaration)
    assert digest == ab1_declaration.declaration_hash(
        ab1_declaration.build_declaration({d["id"]: d["sha256"] for d in datasets}, m.code_digest())
    )
    assert m.rebuild_declaration(changed)[1] != digest
    with pytest.raises(m.ConfigError, match="fingerprint"):
        m.rebuild_declaration(datasets[:-1])
    with pytest.raises(m.ConfigError, match="um-1m"):
        m.rebuild_declaration([d for d in datasets if d["id"] != "um-1m"])


# 5. Market


def test_the_market_holds_the_profiles_that_stage_0_builds_and_the_counts_of_the_minutes(world: dict[str, Any]) -> None:
    paths = world["paths"]
    market = m.load_market(paths)
    minute_pull = pulls.open_pull(paths["um-1m"])

    assert list(market) == list(m.SIGNAL_COINS)
    for symbol, coin in market.items():
        minutes = ab1_profile.load_minutes(minute_pull, symbol)
        assert coin.minute_rows == len(minutes) == MINUTES - (1 if symbol in HOLES else 0)
        assert coin.minute_first == int(minutes["openTime"].iloc[0]) == START_MS
        assert coin.minute_last == int(minutes["openTime"].iloc[-1])
        for timeframe in TIMEFRAMES:
            frame = coin.bars[timeframe].frame
            direct = ab1_stage0.profiles_of(frame, timeframe, minutes)
            got = coin.profiles[timeframe]
            np.testing.assert_array_equal(got.volume, direct.volume)
            np.testing.assert_array_equal(got.taker, direct.taker)
            np.testing.assert_array_equal(got.usable, direct.usable)
            np.testing.assert_array_equal(got.reason, direct.reason)
            assert len(got.usable) == len(frame)
    assert m.profiles_of_market(market, "4h") == {symbol: coin.profiles["4h"] for symbol, coin in market.items()}
    assert list(m.bars_of(market, "1d")) == list(m.SIGNAL_COINS)


def test_a_bar_with_a_missing_minute_is_not_flow_usable_and_every_other_bar_is(world: dict[str, Any]) -> None:
    market = m.load_market(world["paths"])
    counts = {"1h": 144, "4h": 36, "1d": 6}

    for symbol, coin in market.items():
        for index, timeframe in enumerate(TIMEFRAMES):
            profiles = coin.profiles[timeframe]
            assert len(profiles.usable) == counts[timeframe]
            if symbol not in HOLES:
                assert profiles.usable.all()
                assert (profiles.reason == -1).all()
                continue
            hole = HOLES[symbol][1][index]
            assert not profiles.usable[hole]
            assert int(profiles.usable.sum()) == counts[timeframe] - 1
            assert profiles.reason[hole] == ab1_profile.REASONS.index("missing_minutes")
            assert np.isnan(profiles.volume[hole]).all() and np.isnan(profiles.taker[hole]).all()


def test_the_coin_holds_no_minutes(world: dict[str, Any]) -> None:
    coin = m.load_market(world["paths"])[BTC]

    assert {field.name for field in fields(m.Coin)} == {
        "bars",
        "funding",
        "profiles",
        "minute_rows",
        "minute_first",
        "minute_last",
    }
    assert list(coin.funding.columns) == ["time", "rate", "intervalHours"]
    assert coin.minute_rows == MINUTES - 1
    assert all(len(found.frame) < coin.minute_rows for found in coin.bars.values())


@pytest.mark.parametrize("dataset", ["um-1h", "um-1d", "um-1m"])
def test_a_pull_with_a_period_at_or_after_the_end_of_history_is_refused_by_the_loader(
    world: dict[str, Any], tmp_path: Path, dataset: str
) -> None:
    paths = s0.late_tree(world["paths"], tmp_path, dataset, BTC, "2026-11")

    with pytest.raises(ab1_stage0.RefusedInput, match="end of the sandbox's history") as raised:
        m.load_market(paths)

    assert dataset in str(raised.value)
    assert "2026-11" not in str(raised.value)


def test_a_dataset_folder_of_another_dataset_is_refused(world: dict[str, Any]) -> None:
    paths = world["paths"]
    swapped = {**paths, "um-1h": paths["um-1m"], "um-1m": paths["um-1h"]}

    with pytest.raises(ValueError, match="holds the dataset"):
        m.load_market(swapped)


# 6. Plan


def test_the_plan_declares_192_trial_lines_and_3_controls(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    config = config_of(world["paths"])
    context = context_of(config, tmp_path / "run")

    planned = m.plan(context)

    runner.validate_plan(planned)
    ids = [item.record_id for item in planned]
    assert len(planned) == 195
    assert len(set(ids)) == 195
    assert [item.kind for item in planned] == ["trial"] * 192 + ["control"] * 3
    assert ids[:192] == [ab1_declaration.cell_id(line) for line in ab1_declaration.trial_lines()]
    assert ids[192:] == list(ab1_declaration.control_ids()) == ["ab1-baseline-1h", "ab1-baseline-4h", "ab1-baseline-1d"]
    assert sum(item.configurations for item in planned) == 195
    assert all(item.universe == ",".join(sorted(m.SIGNAL_COINS)) for item in planned)
    horizons = {"1h": "1h", "4h": "4h-8h", "1d": "1d"}
    for item in planned:
        parts = item.record_id.split("-")
        if item.kind == "control":
            timeframe, entry = parts[-1], None
            assert item.input == "price-ohlcv"
            assert item.target == "control"
        else:
            timeframe, entry = parts[-3], parts[1]
            assert item.input == m.INPUT_OF_ENTRY[entry]
            assert item.target == "direction"
        assert item.horizon == horizons[timeframe]
        assert item.configurations == 1
    # The flow input is the input of exactly the 96 lines of the absorption and exhaustion entries.
    flow = [item for item in planned if item.input == "volume-taker-flow"]
    assert len(flow) == 96
    assert all(item.kind == "trial" and item.record_id.split("-")[1][:3] in ("abs", "exh") for item in flow)
    # One declaration hash: the config's, which the plan rebuilt and found equal.
    assert config["declarationHash"] == m.rebuild_declaration(context.datasets)[1]


def test_the_span_of_a_record_is_the_treated_bars_of_its_timeframe(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    planned = {item.record_id: item for item in m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))}
    market = m.load_market(world["paths"])

    for timeframe in TIMEFRAMES:
        frames = m.bars_of(market, timeframe)
        first = min(int(frame["openTime"].iloc[0]) for frame in frames.values())
        last = max(int(frame["openTime"].iloc[-1]) + INTERVAL_MS[timeframe] for frame in frames.values())
        assert planned[f"ab1-baseline-{timeframe}"].span == (first, last)
        assert last <= START_MS + DAYS * 24 * HOUR


def test_a_wrong_declaration_hash_is_refused_before_anything_is_read(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    config = config_of(world["paths"], declaration_hash="0" * 64)

    with pytest.raises(m.ConfigError, match="differs from the rebuilt one"):
        m.plan(context_of(config, tmp_path / "run"))


def test_a_bad_worker_count_is_refused_by_the_plan(
    world: dict[str, Any], tmp_path: Path, small_floor: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(m.WORKERS_ENV, "9")

    with pytest.raises(ValueError, match=m.WORKERS_ENV):
        m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))


def test_a_coin_with_too_few_bars_is_refused_at_the_real_floor(
    world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    assert m.MIN_COIN_BARS == 250

    with pytest.raises(ValueError, match="fewer than 250 bars"):
        m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))


def test_a_coin_with_a_bar_the_engine_refuses_is_refused_by_the_plan_before_anything_is_charged(
    world: dict[str, Any], tmp_path: Path, small_floor: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = m.load_market

    def torn(paths: Any) -> dict[str, m.Coin]:
        market = real(paths)
        coin = market[BTC]
        market[BTC] = replace(coin, bars={**coin.bars, "1h": replace(coin.bars["1h"], bad_bars=2)})
        return market

    monkeypatch.setattr(m, "load_market", torn)

    with pytest.raises(m.ConfigError, match="1h") as raised:
        m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))

    assert BTC in str(raised.value)
    assert all(symbol not in str(raised.value) for symbol in m.SIGNAL_COINS if symbol != BTC)
    assert DECIMAL.search(str(raised.value)) is None  # no value of a bar
    assert not (tmp_path / "run").exists()  # nothing was written, so nothing was charged


def test_a_profile_without_one_row_per_bar_is_refused_by_the_plan_naming_the_coin_and_the_timeframe(
    world: dict[str, Any], tmp_path: Path, small_floor: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = m.load_market

    def short(paths: Any) -> dict[str, m.Coin]:
        market = real(paths)
        coin = market[ETH]
        p = coin.profiles["4h"]
        cut = ab1_profile.Profiles(volume=p.volume[:-1], taker=p.taker[:-1], usable=p.usable[:-1], reason=p.reason[:-1])
        market[ETH] = replace(coin, profiles={**coin.profiles, "4h": cut})
        return market

    monkeypatch.setattr(m, "load_market", short)
    # An earlier test's plan of the same config left its market under the same key: start from an empty cache.
    monkeypatch.setattr(m, "_MARKET", {})

    with pytest.raises(m.ConfigError, match="4h") as raised:
        m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))

    assert ETH in str(raised.value)
    assert all(symbol not in str(raised.value) for symbol in m.SIGNAL_COINS if symbol != ETH)
    assert m._MARKET == {}  # a refused plan keeps no market for `run`


# 7. Prepared: profiles, signals and states


def test_prepared_refuses_profiles_that_do_not_match_its_bars_naming_the_coin() -> None:
    frames = walk_panel(37_610, n=120, coins=2)
    costs = costs_of(frames)
    good = profiles_for(frames, 37_612)
    eth = good[ETH]
    bad = {
        "missing coin": {BTC: good[BTC]},
        "extra coin": {**good, "BNBUSDT": good[BTC]},
        "short": {**good, ETH: replace(eth, volume=eth.volume[:-1], taker=eth.taker[:-1], usable=eth.usable[:-1])},
        "buckets": {**good, ETH: replace(eth, volume=eth.volume[:, :-1], taker=eth.taker[:, :-1])},
        "flag type": {**good, ETH: replace(eth, usable=eth.usable.astype(np.int8))},
    }

    assert m.prepare(frames, "1h", costs, profiles_by_symbol=good).profiles is not None
    assert m.prepare(frames, "1h", costs, profiles_by_symbol=None).profiles is None
    for name, profiles in bad.items():
        with pytest.raises(ValueError, match="ETHUSDT|BNBUSDT") as raised:
            m.prepare(frames, "1h", costs, profiles_by_symbol=profiles)  # type: ignore[arg-type]
        assert DECIMAL.search(str(raised.value)) is None, name


def test_prepared_changes_no_frame_and_no_profile_array() -> None:
    frames = walk_panel(37_614, n=200, coins=2)
    profiles = profiles_for(frames, 37_616)
    frame_copies = {symbol: frame.copy(deep=True) for symbol, frame in frames.items()}
    array_copies = {symbol: (p.volume.copy(), p.taker.copy(), p.usable.copy()) for symbol, p in profiles.items()}

    prep = m.prepare(frames, "1h", costs_of(frames), profiles_by_symbol=profiles)
    prep.states("abs20")
    prep.events(20)
    prep.flow(20, "exh")

    for symbol, frame in frames.items():
        pd.testing.assert_frame_equal(frame, frame_copies[symbol], check_exact=True)
        volume, taker, usable = array_copies[symbol]
        np.testing.assert_array_equal(profiles[symbol].volume, volume)
        np.testing.assert_array_equal(profiles[symbol].taker, taker)
        np.testing.assert_array_equal(profiles[symbol].usable, usable)


def test_the_signal_bars_are_the_arrays_of_the_coins_and_are_built_once() -> None:
    frames = walk_panel(37_618, n=150, coins=2)
    profiles = profiles_for(frames, 37_620)
    prep = m.prepare(frames, "1h", costs_of(frames), profiles_by_symbol=profiles)
    price_only = m.prepare(frames, "1h", costs_of(frames), profiles_by_symbol=None)

    bars = prep.signal_bars()

    assert prep.signal_bars() is bars
    assert list(bars) == list(frames)
    for symbol, frame in frames.items():
        np.testing.assert_array_equal(bars[symbol].open_time, frame["openTime"].to_numpy())
        np.testing.assert_array_equal(bars[symbol].high, frame["high"].to_numpy())
        np.testing.assert_array_equal(bars[symbol].unit, t1_signals.unit(frame["high"], frame["low"], frame["close"]))
        assert bars[symbol].volume is profiles[symbol].volume
        assert bars[symbol].usable is profiles[symbol].usable
    assert all(b.volume is None and b.taker is None and b.usable is None for b in price_only.signal_bars().values())
    with pytest.raises(ValueError, match="profile"):
        price_only.flow(20, "abs")
    assert set(price_only.events(20)) == set(frames)


def flat_failed_push_frame() -> pd.DataFrame:
    """60 flat hourly bars (high 101, low 99, close 100) with failed pushes up on the bars 30 and 31: bar 30 reaches
    103 and bar 31 reaches 105, both close back at 100 under the highest high of the 3 bars before them."""
    n = 60
    frame = pd.DataFrame(
        {
            "openTime": 1_577_836_800_000 + np.arange(n, dtype=np.int64) * HOUR,
            "open": np.full(n, 100.0),
            "high": np.full(n, 101.0),
            "low": np.full(n, 99.0),
            "close": np.full(n, 100.0),
        }
    )
    frame.loc[30, "high"] = 103.0
    frame.loc[31, "high"] = 105.0
    return frame


def test_signals_are_the_one_bar_triggers_of_the_state_and_not_t1s_fresh_triggers() -> None:
    frames = {BTC: flat_failed_push_frame()}
    prep = m.prepare(frames, "1h", costs_of(frames), profiles_by_symbol=None)

    state, long, short = prep.signals(BTC, "fp3")

    assert long is state.long
    assert short is state.short
    assert not long.any()
    assert np.flatnonzero(short).tolist() == [30, 31]  # two consecutive events are two triggers
    fresh_long, fresh_short = t1_signals.fresh(state)
    assert np.flatnonzero(fresh_short).tolist() == [30]  # T1's fresh rule would have dropped the second
    assert not fresh_long.any()
    assert prep.signals(BTC, "fp3")[0] is state  # computed once


def test_entry_states_is_called_once_per_entry_id_whatever_the_coins_exits_and_delays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames = walk_panel(37_622, n=300)
    costs = costs_of(frames)
    calls: list[str] = []
    original = ab1_signals.entry_states

    def spy(entry_id: str, coins: Any, step_ms: int) -> Any:
        calls.append(entry_id)
        return original(entry_id, coins, step_ms)

    monkeypatch.setattr(ab1_signals, "entry_states", spy)
    lines = [
        Cell(entry, exit_id, "1h", "f", delay)
        for entry in ("fp20", "rt20")
        for exit_id in ("t10", "s2tp4")
        for delay in (0, 1)
    ]

    m.score_real(frames, "1h", costs, profiles_by_symbol=None, lines=lines, baseline=False)

    assert sorted(calls) == ["fp20", "rt20"]


# 8. The real pass of a line


def test_score_line_runs_the_unchanged_engine_with_flip_false_and_the_delay_of_the_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames = walk_panel(37_626, n=500)
    costs = costs_of(frames)
    prep = m.prepare(frames, "1h", costs, profiles_by_symbol=profiles_for(frames, 37_629))
    original = t1_cells.run_cell
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(t1_cells, "run_cell", spy)
    line = Cell("abs20", "s2tp4", "1h", "f", 1)

    got = m.score_line(prep, line)

    monkeypatch.undo()
    assert len(calls) == len(frames)
    for args, kwargs in calls:
        assert kwargs == {"flip": False}
        assert args[8] == t1_cells.exit_rule("s2tp4")
        assert args[9] == 1  # the delay of the line
    # By hand: the engine per coin on the states of `ab1_signals`, then T1's per bar returns, pooled.
    states = ab1_signals.entry_states("abs20", prep.signal_bars(), prep.step)
    returns = []
    trade_count = 0
    for symbol in prep.symbols:
        a = prep.arrays[symbol]
        state = states[symbol]
        run = original(
            a.open,
            a.high,
            a.low,
            a.close,
            a.unit,
            state,
            state.long,
            state.short,
            t1_cells.exit_rule("s2tp4"),
            1,
            costs[symbol],
            flip=False,
        )
        returns.append(t1_study._engine_returns(run, a.open_time, costs[symbol]))
        trade_count += len(run.trades)
    pooled = atlas.pooled_per_bar(returns)
    assert got.record_id == "ab1-abs20-s2tp4-1h-f-d1"
    assert got.kind == "trial"
    assert got.figure == pooled["net"]
    assert got.gross == pooled["gross"]
    assert got.bars == pooled["bars"] == sum(len(f) for f in frames.values())
    assert got.extras["trades"] == float(trade_count)
    assert trade_count > 0


def test_a_flow_entry_needs_profiles_and_a_price_entry_does_not_read_them() -> None:
    frames = walk_panel(37_630, n=500)
    costs = costs_of(frames)
    profiles = profiles_for(frames, 37_633)
    flow_line = Cell("abs20", "s2tp4", "1h", "f", 0)

    with pytest.raises(ValueError, match="profile"):
        m.score_real(frames, "1h", costs, profiles_by_symbol=None, lines=[flow_line], baseline=False)
    for entry in ("fp20", "rt20"):
        line = Cell(entry, "s2tp4", "1h", "f", 0)
        record = ab1_declaration.cell_id(line)
        without = m.score_real(frames, "1h", costs, profiles_by_symbol=None, lines=[line], baseline=False)[record]
        with_profiles = m.score_real(frames, "1h", costs, profiles_by_symbol=profiles, lines=[line], baseline=False)[
            record
        ]
        assert_same_line(without, with_profiles)
        assert without.extras["trades"] > 0


def test_a_flow_trigger_depends_on_the_reference_events_of_the_other_coins() -> None:
    frames = walk_panel(37_634, n=900)
    costs = costs_of(frames)
    base = profiles_for(frames, 37_637)
    # Every event of the other two coins gets a relative aggression of exactly 0 (the taker buckets equal the volume
    # buckets), so that two thirds of the reference values of the absorption flag are 0.
    variant = {
        symbol: (
            profile
            if symbol == BTC
            else ab1_profile.Profiles(
                volume=profile.volume, taker=profile.volume.copy(), usable=profile.usable, reason=profile.reason
            )
        )
        for symbol, profile in base.items()
    }

    before = m.prepare(frames, "1h", costs, profiles_by_symbol=base).states("abs20")[BTC]
    after = m.prepare(frames, "1h", costs, profiles_by_symbol=variant).states("abs20")[BTC]

    assert int(before.long.sum() + before.short.sum()) > 0
    assert int(after.long.sum() + after.short.sum()) > 0
    assert not (np.array_equal(before.long, after.long) and np.array_equal(before.short, after.short))


def test_changing_another_coins_rows_from_a_bar_on_never_changes_this_coins_triggers_before_it() -> None:
    n, cut = 800, 400
    frames = walk_panel(37_640, n=n)
    base = profiles_for(frames, 37_643)
    later = t1_study.walk_frame(37_646, n)
    later_profile = profile_arrays(37_647, n)
    changed = frames[ETH].copy()
    for name in ("open", "high", "low", "close"):
        changed.loc[cut:, name] = later[name].to_numpy()[cut:] * 1.5
    volume = base[ETH].volume.copy()
    taker = base[ETH].taker.copy()
    usable = base[ETH].usable.copy()
    volume[cut:] = later_profile.volume[cut:]
    taker[cut:] = later_profile.taker[cut:]
    usable[cut:] = later_profile.usable[cut:]
    other_frames = {**frames, ETH: changed}
    other_profiles = {**base, ETH: ab1_profile.Profiles(volume, taker, usable, base[ETH].reason)}

    for entry in ("abs20", "exh20"):
        before = m.prepare(frames, "1h", costs_of(frames), profiles_by_symbol=base).states(entry)
        after = m.prepare(other_frames, "1h", costs_of(frames), profiles_by_symbol=other_profiles).states(entry)
        for symbol in (BTC, "BNBUSDT"):
            # A trigger at the bar `cut` reads the reference events of the bars before it only.
            np.testing.assert_array_equal(before[symbol].long[: cut + 1], after[symbol].long[: cut + 1])
            np.testing.assert_array_equal(before[symbol].short[: cut + 1], after[symbol].short[: cut + 1])
        np.testing.assert_array_equal(before[ETH].long[:cut], after[ETH].long[:cut])
        np.testing.assert_array_equal(before[ETH].short[:cut], after[ETH].short[:cut])
        assert int(before[ETH].long[:cut].sum() + before[ETH].short[:cut].sum()) > 0
        assert not (
            np.array_equal(before[ETH].long, after[ETH].long) and np.array_equal(before[ETH].short, after[ETH].short)
        )


def test_the_extras_of_a_line_add_up() -> None:
    frames = walk_panel(37_648, n=700)
    costs = costs_of(frames)

    result = m.score_real(
        frames, "1h", costs, profiles_by_symbol=None, lines=[Cell("fp20", "s2tp4", "1h", "f", 0)], baseline=False
    )
    line = next(iter(result.values()))

    shares = [line.extras[f"exitShare_{kind}"] for kind in t1_cells.EXIT_KINDS]
    assert sum(shares) == pytest.approx(1.0)
    assert line.extras["openAtEnd"] == line.extras["exitShare_end"] * line.extras["trades"]
    assert line.extras["longNetPerBar"] + line.extras["shortNetPerBar"] == pytest.approx(line.figure)
    nets = []
    for symbol, trades in line.trades.items():
        gross = trades["sign"].to_numpy(dtype=np.int64) * np.log(trades["exitPrice"] / trades["entryPrice"])
        pays = (trades["exitKind"] != "end").to_numpy(dtype=np.float64)
        nets.append(gross - (1.0 + pays) * costs[symbol])
    all_nets = np.concatenate(nets)
    assert line.extras["meanNetPerTrade"] == pytest.approx(float(all_nets.mean()))
    assert float(all_nets.sum()) == pytest.approx(line.figure * line.bars, rel=1e-9)
    assert sum(float(t["bars"].sum()) for t in line.daily.values()) == line.bars
    assert sum(y[1] for y in line.years) == line.bars


def test_the_funding_rows_add_extras_and_leave_the_tested_figure_alone() -> None:
    frames = walk_panel(37_650, n=400, coins=2)
    costs = costs_of(frames)
    start = int(frames[BTC]["openTime"].iloc[0])
    funding = {
        symbol: pd.DataFrame(
            {
                "time": start - 8 * HOUR + np.arange(400 // 8 + 3, dtype=np.int64) * 8 * HOUR + 1,
                "rate": 1e-4 * (1.0 + np.arange(400 // 8 + 3) % 4),
                "intervalHours": 8.0,
            }
        )
        for symbol in frames
    }
    line = Cell("fp20", "t10", "1h", "f", 0)
    record = ab1_declaration.cell_id(line)

    without = m.score_real(frames, "1h", costs, None, profiles_by_symbol=None, lines=[line], baseline=False)[record]
    with_funding = m.score_real(frames, "1h", costs, funding, profiles_by_symbol=None, lines=[line], baseline=False)[
        record
    ]

    assert with_funding.figure == without.figure
    assert "fundingCovered" not in without.extras
    extras = with_funding.extras
    assert extras["fundingCovered"] + extras["fundingUncovered"] == extras["trades"]
    assert set(with_funding.settled) == set(frames)
    assert without.settled == {}


def test_a_line_with_no_trade_has_a_figure_of_zero() -> None:
    n = 120
    flat = pd.DataFrame(
        {
            "openTime": 1_577_836_800_000 + np.arange(n, dtype=np.int64) * HOUR,
            "open": np.full(n, 100.0),
            "high": np.full(n, 101.0),
            "low": np.full(n, 99.0),
            "close": np.full(n, 100.0),
        }
    )
    frames = {BTC: flat, ETH: flat.copy()}
    costs = costs_of(frames)

    result = m.score_real(
        frames, "1h", costs, profiles_by_symbol=None, lines=[Cell("fp20", "t10", "1h", "f", 0)], baseline=False
    )
    line = next(iter(result.values()))

    assert line.figure == 0.0
    assert line.bars == 2 * n
    assert line.extras["trades"] == 0.0
    assert line.extras["meanNetPerTrade"] is None
    assert line.extras["exitShare_stop"] is None


def test_a_frame_that_is_not_a_bar_series_is_refused() -> None:
    frames = walk_panel(37_652, n=100, coins=1)
    costs = costs_of(frames)
    reversed_frames = {s: f.iloc[::-1].reset_index(drop=True) for s, f in frames.items()}

    with pytest.raises(ValueError, match="strictly increasing"):
        m.score_real(reversed_frames, "1h", costs, profiles_by_symbol=None, baseline=False, lines=[])
    with pytest.raises(ValueError, match="costs_by_symbol"):
        m.score_real(frames, "1h", {}, profiles_by_symbol=None, baseline=False, lines=[])
    with pytest.raises(ValueError, match="timeframe"):
        m.score_real(frames, "1w", costs, profiles_by_symbol=None, baseline=False, lines=[])
    with pytest.raises(ValueError, match="missing the columns"):
        m.score_real(
            {BTC: frames[BTC].drop(columns=["high"])}, "1h", costs, profiles_by_symbol=None, baseline=False, lines=[]
        )
    prep = m.prepare(frames, "1h", costs, profiles_by_symbol=None)
    with pytest.raises(ValueError, match="is for 4h"):
        m.score_line(prep, Cell("fp20", "t10", "4h", "f", 0))
    with pytest.raises(ValueError, match="size"):
        m.score_line(prep, Cell("fp20", "t10", "1h", "x", 0))


def test_the_default_lines_are_the_64_of_a_timeframe_and_the_baseline_and_all_are_planned_ids() -> None:
    frames = walk_panel(37_654, n=420, coins=2)
    costs = costs_of(frames)

    result = m.score_real(frames, "4h", costs, profiles_by_symbol=profiles_for(frames, 37_657))

    expected = {ab1_declaration.cell_id(c) for c in ab1_declaration.trial_lines() if c.timeframe == "4h"}
    assert len(expected) == 64
    assert set(result) == expected | {"ab1-baseline-4h"}
    ordered = [ab1_declaration.cell_id(c) for c in ab1_declaration.trial_lines() if c.timeframe == "4h"]
    assert list(result)[:-1] == ordered
    assert result["ab1-baseline-4h"].kind == "control"
    assert all(result[i].kind == "trial" and result[i].timeframe == "4h" for i in expected)
    assert set(result) <= {ab1_declaration.cell_id(c) for c in ab1_declaration.trial_lines()} | set(
        ab1_declaration.control_ids()
    )


def test_score_real_is_pure_and_two_calls_give_equal_results() -> None:
    frames = walk_panel(37_658, n=600)
    profiles = profiles_for(frames, 37_661)
    costs = costs_of(frames)
    frame_copies = {symbol: frame.copy(deep=True) for symbol, frame in frames.items()}
    array_copies = {symbol: (p.volume.copy(), p.taker.copy(), p.usable.copy()) for symbol, p in profiles.items()}
    lines = [
        Cell("abs20", "tr2", "1h", "f", 0),
        Cell("exh20", "s2t40", "1h", "f", 1),
        Cell("rt20", "s2tp4", "1h", "f", 1),
        Cell("fp55", "t10", "1h", "f", 0),
    ]

    first = m.score_real(frames, "1h", costs, profiles_by_symbol=profiles, lines=lines)
    second = m.score_real(frames, "1h", costs, profiles_by_symbol=profiles, lines=lines)

    for symbol, frame in frames.items():
        pd.testing.assert_frame_equal(frame, frame_copies[symbol], check_exact=True)
        volume, taker, usable = array_copies[symbol]
        np.testing.assert_array_equal(profiles[symbol].volume, volume)
        np.testing.assert_array_equal(profiles[symbol].taker, taker)
        np.testing.assert_array_equal(profiles[symbol].usable, usable)
    assert list(first) == list(second) == [*(ab1_declaration.cell_id(line) for line in lines), "ab1-baseline-1h"]
    for key in first:
        assert_same_line(first[key], second[key])


# 9. The baseline control, against T1's


def test_the_baseline_is_t1s_control_on_the_same_bars_with_the_ab1_record_id() -> None:
    frames = walk_panel(37_664, n=300, coins=2)
    costs = costs_of(frames)
    start = int(frames[BTC]["openTime"].iloc[0])
    funding = {
        symbol: pd.DataFrame(
            {
                "time": start - 8 * HOUR + np.arange(300 // 8 + 3, dtype=np.int64) * 8 * HOUR + 1,
                "rate": 1e-4 * (1.0 + np.arange(300 // 8 + 3) % 4),
                "intervalHours": 8.0,
            }
        )
        for symbol in frames
    }
    prep = m.prepare(frames, "1h", costs, funding, profiles_by_symbol=None)

    mine = m.score_baseline(prep)
    theirs = t1_study.score_baseline(prep)

    assert mine.record_id == "ab1-baseline-1h"
    assert theirs.record_id == "t1-baseline-1h"
    assert mine.kind == "control"
    assert_same_line(mine, theirs, ignore=("record_id",))
    assert mine.extras["fundingCovered"] + mine.extras["fundingUncovered"] == mine.extras["trades"]
    assert m.score_real(frames, "1h", costs, funding, profiles_by_symbol=None, lines=[])["ab1-baseline-1h"].figure == (
        mine.figure
    )
    for timeframe in ("4h", "1d"):
        assert m.score_baseline(m.prepare(frames, timeframe, costs, profiles_by_symbol=None)).record_id == (
            f"ab1-baseline-{timeframe}"
        )


# 10. Look-ahead cases


def test_the_panel_frame_follows_the_law_of_t1s_walk_and_holds_no_time_column_but_open_time() -> None:
    frame = m.panel_frame(37_680)

    assert frame.shape == (m.CASE_BARS, 1 + m.CASE_COINS * (5 + 2 * BUCKETS))
    assert [name for name in frame.columns if str(name).endswith(("Time", "_time"))] == ["openTime"]
    assert frame["openTime"].dtype == np.int64
    assert np.diff(frame["openTime"].to_numpy()).tolist() == [HOUR] * (m.CASE_BARS - 1)
    assert all(frame[f"usable{i}"].dtype == bool for i in range(m.CASE_COINS))
    assert 0.8 < float(frame["usable0"].mean()) < 1.0
    pd.testing.assert_frame_equal(frame, m.panel_frame(37_680), check_exact=True)
    assert not frame.equals(m.panel_frame(37_681))
    # Coin 0's prices are T1's walk on the same generator, and a bar holds its own open and close in its range.
    walk = t1_study.walk_frame(0, 10)
    prices = m._walk(np.random.default_rng(37_682), 10)
    reference = t1_study.walk_frame(37_682, 10)
    for array, name in zip(prices, ("open", "high", "low", "close"), strict=True):
        np.testing.assert_array_equal(array, reference[name].to_numpy())
    assert list(walk.columns) == ["openTime", "open", "high", "low", "close"]
    for i in range(m.CASE_COINS):
        assert (frame[f"high{i}"] >= frame[[f"open{i}", f"close{i}"]].max(axis=1)).all()
        assert (frame[f"low{i}"] <= frame[[f"open{i}", f"close{i}"]].min(axis=1)).all()


def test_a_panel_row_is_made_valid_from_its_own_row_only() -> None:
    frame = m.panel_frame(37_683, n=120)
    clean, clean_opens = m._panel_bars(frame)
    broken = frame.copy()
    broken.loc[50, "open0"] = -5.0
    broken.loc[50, "close0"] = np.nan
    broken.loc[50, "usable0"] = True
    broken.loc[50, "v0_03"] = np.nan
    broken.loc[50, "b0_04"] = 1e9
    broken.loc[50, "v0_05"] = -2.0

    bars, opens = m._panel_bars(broken)

    # A clean panel is unchanged by the repair.
    for i in range(m.CASE_COINS):
        np.testing.assert_array_equal(clean[f"c{i}"].high, frame[f"high{i}"].to_numpy())
        np.testing.assert_array_equal(clean[f"c{i}"].low, frame[f"low{i}"].to_numpy())
        np.testing.assert_array_equal(clean[f"c{i}"].close, frame[f"close{i}"].to_numpy())
        np.testing.assert_array_equal(clean_opens[f"c{i}"], frame[f"open{i}"].to_numpy())
        usable = frame[f"usable{i}"].to_numpy()
        volume = frame[[f"v{i}_{k:02d}" for k in range(BUCKETS)]].to_numpy()
        np.testing.assert_array_equal(clean[f"c{i}"].volume[usable], volume[usable])
        assert np.isnan(clean[f"c{i}"].volume[~usable]).all()
        assert (clean[f"c{i}"].taker[usable] <= clean[f"c{i}"].volume[usable]).all()
    # The row that was broken is valid, and no other row of coin 0 moved.
    one = bars["c0"]
    assert np.isfinite([one.high[50], one.low[50], one.close[50], opens["c0"][50]]).all()
    assert one.low[50] > 0.0 and one.high[50] >= one.low[50]
    assert (one.taker[50] <= one.volume[50]).all() and np.isfinite(one.volume[50]).all()
    assert one.volume[50, 3] == 0.0 and one.taker[50, 4] == one.volume[50, 4] and one.volume[50, 5] == 2.0
    for name in ("high", "low", "close", "volume", "taker", "usable"):
        left, right = getattr(clean["c0"], name), getattr(one, name)
        np.testing.assert_array_equal(left[:50], right[:50])
        np.testing.assert_array_equal(left[51:], right[51:])


def test_the_entry_cases_equal_ab1_signals_on_the_same_bars() -> None:
    frame = m.panel_frame(37_684)
    cases = {case.name: case for case in m.cases_for(37_684)}

    for entry_id in m.ENTRY_CASE_IDS:
        case = cases[f"ab1-entry-{entry_id}"]
        out = case.build(case.frame.copy())
        coins = {}
        for i in range(m.CASE_COINS):
            usable = frame[f"usable{i}"].to_numpy()
            volume = frame[[f"v{i}_{k:02d}" for k in range(BUCKETS)]].to_numpy()
            taker = frame[[f"b{i}_{k:02d}" for k in range(BUCKETS)]].to_numpy()
            high, low, close = (frame[f"{name}{i}"].to_numpy() for name in ("high", "low", "close"))
            coins[f"c{i}"] = ab1_signals.SignalBars(
                open_time=frame["openTime"].to_numpy(),
                high=high,
                low=low,
                close=close,
                unit=t1_signals.unit(high, low, close),
                volume=np.where(usable[:, None], volume, np.nan),
                taker=np.where(usable[:, None], taker, np.nan),
                usable=usable,
            )
        states = ab1_signals.entry_states(entry_id, coins, HOUR)
        assert list(out.columns) == [f"{k}{i}" for i in range(m.CASE_COINS) for k in ("defined", "long", "short")]
        for i in range(m.CASE_COINS):
            np.testing.assert_array_equal(out[f"defined{i}"].to_numpy(), states[f"c{i}"].defined)
            np.testing.assert_array_equal(out[f"long{i}"].to_numpy(), states[f"c{i}"].long)
            np.testing.assert_array_equal(out[f"short{i}"].to_numpy(), states[f"c{i}"].short)


def test_the_flow_case_reference_counts_are_the_events_of_all_coins_on_earlier_bars() -> None:
    case = m.cases_for(37_685)[4]
    out = case.build(case.frame.copy())
    coins = range(m.CASE_COINS)

    assert case.name == "ab1-flow-20"
    for measure, column in (("abs", "r"), ("exh", "s")):
        events = [
            ((out[f"up{i}"] | out[f"down{i}"]).to_numpy() & np.isfinite(out[f"{column}{i}"].to_numpy())) for i in coins
        ]
        per_bar = np.sum(events, axis=0)
        before = np.cumsum(per_bar) - per_bar  # the events of all coins on the bars strictly before each bar
        for i in coins:
            ref = out[f"{measure}Ref{i}"].to_numpy()
            np.testing.assert_array_equal(ref[events[i]], before[events[i]])
            assert (ref[~events[i]] == -1).all()
            assert not out[f"{measure}Holds{i}"].to_numpy()[~events[i]].any()


def test_the_profile_case_puts_each_profile_on_the_last_minute_of_its_bar() -> None:
    case = m.cases_for(37_686)[5]
    frame = case.frame
    out = case.build(frame.copy())

    assert case.name == "ab1-profile"
    assert len(frame) == m.CASE_MINUTE_ROWS == 3_637
    last_minutes = np.arange(59, 3_600, 60)
    expected = np.zeros(len(frame), dtype=bool)
    expected[last_minutes] = True
    np.testing.assert_array_equal(out["usable"].to_numpy(), expected)
    v_columns = [f"v_{k:02d}" for k in range(BUCKETS)]
    b_columns = [f"b_{k:02d}" for k in range(BUCKETS)]
    assert (out.loc[~expected, v_columns + b_columns] == 0.0).all().all()
    volumes = frame["volume"].to_numpy().reshape(-1)[:3_600].reshape(60, 60).sum(axis=1)
    np.testing.assert_allclose(out.loc[expected, v_columns].sum(axis=1).to_numpy(), volumes, rtol=1e-9)
    assert (out.loc[expected, b_columns].to_numpy() <= out.loc[expected, v_columns].to_numpy() + 1e-12).all()


def test_the_position_case_has_trades_on_both_sides_and_a_unit_from_bar_19() -> None:
    case = m.cases_for(37_687)[6]

    out = case.build(case.frame.copy())

    assert case.name == "ab1-unit-and-position"
    assert (out["exitCode"] > 0).sum() >= 5
    assert {-1, 1} <= set(out.loc[out["exitCode"] > 0, "tradeSide"])
    assert out["unit"].iloc[:19].isna().all()
    assert set(out["positionAtOpen"]) == {-1, 0, 1}


@pytest.mark.parametrize("seed", [37_688, 37_689, 37_690])
def test_the_seven_cases_pass_the_causal_check_and_each_has_something_to_check(seed: int) -> None:
    cases = m.cases_for(seed)

    assert [case.name for case in cases] == [
        "ab1-entry-fp20",
        "ab1-entry-abs20",
        "ab1-entry-exh20",
        "ab1-entry-rt20",
        "ab1-flow-20",
        "ab1-profile",
        "ab1-unit-and-position",
    ]
    assert check_cases(cases) == 7
    assert len(cases[0].frame) == m.CASE_BARS and len(cases[5].frame) == m.CASE_MINUTE_ROWS
    assert len({id(case.frame) for case in cases}) == 7  # each case holds a copy of its own
    counts = m.case_trigger_counts(cases)
    assert list(counts) == [case.name for case in cases]
    assert all(count > 0 for count in counts.values()), counts
    flow = cases[4]
    out = flow.build(flow.frame.copy())
    half = len(flow.frame) // 2
    coins = range(m.CASE_COINS)
    assert max(int(out[f"absRef{i}"].iloc[:half].max()) for i in coins) >= ab1_signals.M_REFERENCE
    assert max(int(out[f"exhRef{i}"].iloc[:half].max()) for i in coins) >= ab1_signals.M_REFERENCE
    assert any(bool(out[f"absHolds{i}"].iloc[:half].any()) for i in coins)
    assert any(bool(out[f"exhHolds{i}"].iloc[:half].any()) for i in coins)


def test_the_trigger_count_leaves_out_the_warm_up_flags_of_the_entry_cases() -> None:
    case = m.cases_for(37_691)[0]
    base = case.build(case.frame.copy())
    half = len(case.frame) // 2

    counts = m.case_trigger_counts([case])

    triggers = sum(int(base[f"{side}{i}"].iloc[:half].sum()) for i in range(m.CASE_COINS) for side in ("long", "short"))
    assert counts == {case.name: triggers}
    assert int(base["defined0"].iloc[:half].sum()) > triggers


def test_the_registered_case_seed_is_the_declarations_and_causal_cases_passes_it_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[int] = []
    monkeypatch.setattr(m, "cases_for", lambda seed: asked.append(seed) or [])

    assert m.causal_cases() == []
    assert m.causal_cases(None) == []

    assert asked == [ab1_declaration.CASE_SEED, ab1_declaration.CASE_SEED]


# Planted defects: a builder that looks ahead must fail the check.

PEEK_BARS = 24


def test_a_deliberately_look_ahead_entry_builder_fails_the_causal_check(monkeypatch: pytest.MonkeyPatch) -> None:
    original = ab1_signals.entry_states

    # CHOICE: the planted entry builder reads the triggers of the next 24 bars and not of one bar only. A one-bar look
    # is seen only at the row just before a cut and only when a trigger falls on the first removed row, which a panel
    # of three coins shows on most cuts but not on all of them. Twenty-four bars leave no seed to chance.
    def peeking(entry_id: str, coins: Any, step_ms: int) -> Any:
        found = original(entry_id, coins, step_ms)
        out = {}
        for name, state in found.items():
            ahead = state.long.copy()
            for shift in range(1, PEEK_BARS + 1):
                ahead[:-shift] |= state.long[shift:]
            out[name] = t1_signals.EntryState(
                state.defined, ahead, state.short, state.exit_long, state.exit_short, state.first_defined
            )
        return out

    cases = m.cases_for(37_692)
    assert check_cases(cases) == 7

    monkeypatch.setattr(ab1_signals, "entry_states", peeking)

    with pytest.raises(causality.CausalityError, match="ab1-entry-fp20.*look-ahead"):
        check_cases(cases)


def planted_flow_build(shift_steps: int) -> Any:
    """The flow case of the module, except that the open times of coins 1 and 2 are moved `shift_steps` bars earlier
    when the reference set is cut, so that the reference set of an event holds the events of those coins that are that
    many bars later."""

    def build(frame: pd.DataFrame) -> pd.DataFrame:
        coins, _ = m._panel_bars(frame)
        found = {name: ab1_signals.events(bars, m.CASE_LOOKBACK) for name, bars in coins.items()}
        times = {name: bars.open_time - (0 if name == "c0" else shift_steps * HOUR) for name, bars in coins.items()}
        flags = ab1_signals.flow_flags(found, times, HOUR, "abs")
        columns: dict[str, np.ndarray] = {}
        for i in range(m.CASE_COINS):
            columns[f"absHolds{i}"] = flags[f"c{i}"].holds
            columns[f"absRef{i}"] = flags[f"c{i}"].n_ref
        return pd.DataFrame(columns, index=frame.index)

    return build


def test_a_flow_builder_whose_reference_set_takes_events_of_other_coins_that_are_later_fails_the_causal_check() -> None:
    frame = m.panel_frame(37_693)

    # CHOICE: the planted builder moves the other coins by 50 bars. A move by one bar (the events of the same open time
    # on another coin) is not a look-ahead that a cut of the frame can see, since a cut keeps every coin's bar of the
    # same time: the next test shows that the reference count catches it instead.
    assert check_cases([CausalCase("planted-flow", planted_flow_build(0), frame.copy())]) == 1
    with pytest.raises(causality.CausalityError, match="planted-flow"):
        check_cases([CausalCase("planted-flow", planted_flow_build(50), frame.copy())])


def test_events_of_the_same_open_time_on_another_coin_in_the_reference_set_change_the_reference_counts() -> None:
    case = m.cases_for(37_694)[4]
    good = case.build(case.frame.copy())
    planted = planted_flow_build(1)(case.frame.copy())
    names = [f"absRef{i}" for i in range(m.CASE_COINS)]

    assert planted_flow_build(0)(case.frame.copy())[names].equals(good[names])
    assert not planted[names].equals(good[names])


def test_a_profile_builder_that_puts_a_bar_on_its_first_minute_fails_the_causal_check() -> None:
    frame = m.minute_frame(37_695)

    def first_minute(chunk: pd.DataFrame) -> pd.DataFrame:
        base = m._profile_case_build(chunk)
        flag = np.zeros(len(base), dtype=bool)
        values = np.zeros((len(base), 2 * BUCKETS))
        columns = [f"v_{k:02d}" for k in range(BUCKETS)] + [f"b_{k:02d}" for k in range(BUCKETS)]
        for bar in range(len(base) // 60):
            flag[60 * bar] = base["usable"].iloc[60 * bar + 59]
            values[60 * bar] = base[columns].iloc[60 * bar + 59].to_numpy()
        out = pd.DataFrame(values, columns=columns, index=base.index)
        out["usable"] = flag
        return out

    assert check_cases([CausalCase("ab1-profile", m._profile_case_build, frame.copy())]) == 1
    with pytest.raises(causality.CausalityError, match="ab1-profile"):
        check_cases([CausalCase("ab1-profile", first_minute, frame.copy())])


def two_trades_on_one_bar(monkeypatch: pytest.MonkeyPatch, first_price: Any, second_price: float = 101.0) -> None:
    """Make `run_cell` return, for the position case, two completed trades that share the exit bar 10 (the first leaves
    at its open, the second is stopped inside its own bar). `first_price` is a number or a function of the close array
    of the frame given."""

    def fake(open_: Any, high: Any, low: Any, close: Any, *args: Any, **kwargs: Any) -> Any:
        n = len(open_)
        price = first_price(close) if callable(first_price) else first_price
        trades = pd.DataFrame(
            {
                "exitKind": [t1_cells.KIND_SIGNAL, t1_cells.KIND_STOP],
                "exitIdx": [10, 10],
                "exitPrice": [price, second_price],
                "entryIdx": [3, 10],
                "entryPrice": [99.0, 100.0],
                "sign": [1, -1],
            }
        )
        return type("FakeRun", (), {"trades": trades, "position_at_open": np.zeros(n, dtype=np.int8)})()

    monkeypatch.setattr(t1_cells, "run_cell", fake)


def test_two_trades_that_complete_on_one_bar_are_both_in_its_row(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = m.panel_frame(37_696, n=60)
    two_trades_on_one_bar(monkeypatch, 100.0)
    base = m._position_case_build(frame)
    two_trades_on_one_bar(monkeypatch, 100.5)
    first_changed = m._position_case_build(frame)
    two_trades_on_one_bar(monkeypatch, 100.0, 101.5)
    second_changed = m._position_case_build(frame)

    assert base["exitCount"].tolist() == [0] * 10 + [2] + [0] * 49
    assert base["exitCode"].iloc[10] != 0
    assert base["exitPrice"].iloc[:10].isna().all()
    # A change of either trade changes the row: no trade escapes the check.
    assert not first_changed.iloc[10].equals(base.iloc[10])
    assert not second_changed.iloc[10].equals(base.iloc[10])
    pd.testing.assert_frame_equal(first_changed.drop(index=10), base.drop(index=10))


def test_a_look_ahead_that_alters_only_the_first_of_two_trades_on_a_bar_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = m.panel_frame(37_697, n=120)
    case = CausalCase(name="ab1-two-trades", build=m._position_case_build, frame=frame)
    two_trades_on_one_bar(monkeypatch, 100.0)
    assert check_cases([case]) == 1  # a causal first trade passes

    # The first trade's exit price reads the LAST close of the frame given, which a shorter frame does not have.
    two_trades_on_one_bar(monkeypatch, lambda close: float(close[-1]))

    with pytest.raises(causality.CausalityError, match="ab1-two-trades"):
        check_cases([case])


# 11. Preflight


class Preflight:
    """The lines of one preflight run on the world, the exit code, and the seeds that the run asked the cases for."""

    def __init__(self, code: int, lines: list[str], asked: list[int]) -> None:
        self.code = code
        self.lines = lines
        self.asked = asked


def run_preflight_lines(config_path: Path, asked: list[int]) -> Preflight:
    lines: list[str] = []
    code = m.run_preflight(str(config_path), lines.append)
    return Preflight(code, lines, asked)


@pytest.fixture
def asked_seeds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """`cases_for` is replaced by a function that records the seed it was asked for and gives the cases of a test seed:
    no test runs the preflight with the real case seed."""
    asked: list[int] = []
    real = m.cases_for

    def small(seed: int) -> list[CausalCase]:
        asked.append(seed)
        return real(CASE_TEST_SEED)

    monkeypatch.setattr(m, "cases_for", small)
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    return asked


@pytest.fixture(scope="module")
def preflight(world: dict[str, Any], tmp_path_factory: pytest.TempPathFactory) -> Preflight:
    path = tmp_path_factory.mktemp("ab1-preflight") / "config.json"
    path.write_text(json.dumps(config_of(world["paths"])), encoding="utf-8")
    asked: list[int] = []
    with pytest.MonkeyPatch.context() as patch:
        real = m.cases_for

        def small(seed: int) -> list[CausalCase]:
            asked.append(seed)
            return real(CASE_TEST_SEED)

        patch.setattr(m, "cases_for", small)
        return run_preflight_lines(path, asked)


def index_of(lines: list[str], start: str) -> int:
    return next(i for i, line in enumerate(lines) if line.startswith(start))


def indexes_of(lines: list[str], contains: str) -> list[int]:
    return [i for i, line in enumerate(lines) if contains in line]


def test_the_preflight_prints_counts_in_the_order_of_the_brief_and_nothing_else(
    world: dict[str, Any], preflight: Preflight
) -> None:
    lines = preflight.lines
    digest = m.rebuild_declaration(runner.fingerprint(config_of(world["paths"])["datasets"]))[1]

    assert preflight.code == 0
    assert lines[0] == f"declaration hash {digest}"
    assert lines[1] == "config declarationHash matches"
    assert lines[2:7] == ["cells 96", "trial_lines 192", "controls 3", "charged 195", "coins 10"]
    assert len(lines) == 7 + 10 + 90 + 10 + 6 + 7
    minute = indexes_of(lines, " um-1m rows ")
    bars = indexes_of(lines, " bars ")
    flow = indexes_of(lines, " flow_usable ")
    first_defined = indexes_of(lines, " first_defined_bar ")
    funding = indexes_of(lines, " funding_rows ")
    pooled = [i for i, line in enumerate(lines) if re.match(r"(1h|4h|1d) n\d+ events ", line)]
    causal = indexes_of(lines, "causal_case ")
    assert [len(x) for x in (minute, bars, first_defined, funding, pooled, causal)] == [10, 30, 30, 10, 6, 7]
    assert len(flow) == 30 + 6  # the 30 lines of the coins and the 6 pooled lines
    assert minute == list(range(7, 17))
    assert bars == list(range(17, 107, 3))
    assert first_defined == list(range(19, 107, 3))
    assert funding == list(range(107, 117))
    assert pooled == list(range(117, 123))
    assert causal == list(range(123, 130))
    # No number with a decimal point (no price, no return, no figure of a line), no date from 2025-01-01 on, and no word
    # that names a result.
    text = "\n".join(lines)
    assert DECIMAL.search(text) is None
    for year, month, day in re.findall(r"(\d{4})-(\d{2})-(\d{2})", text):
        assert (int(year), int(month), int(day)) < (2025, 1, 1)
    for word in ("figure", "gross", "return", "price", "sharpe", "p-value"):
        assert word not in text.lower().replace("first_defined", "").replace("declaration", "")


def test_the_preflight_prints_the_minute_rows_of_every_coin(preflight: Preflight) -> None:
    lines = preflight.lines

    for i, symbol in enumerate(m.SIGNAL_COINS):
        rows = MINUTES - (1 if symbol in HOLES else 0)
        assert lines[7 + i] == (
            f"{symbol} um-1m rows {rows} first_open 2024-12-10T00:00:00Z last_open 2024-12-15T23:59:00Z"
        )


def test_the_preflight_flow_usable_counts_are_the_flags_of_the_profiles(
    world: dict[str, Any], preflight: Preflight
) -> None:
    market = m.load_market(world["paths"])
    lines = preflight.lines
    reasons = ab1_profile.REASONS

    for i, (symbol, coin) in enumerate(market.items()):
        for j, timeframe in enumerate(TIMEFRAMES):
            profile = coin.profiles[timeframe]
            bar_line = lines[17 + 9 * i + 3 * j]
            assert bar_line.startswith(f"{symbol} {timeframe} bars {len(coin.bars[timeframe].frame)} first_open ")
            counts = " ".join(f"{name} {int((profile.reason == k).sum())}" for k, name in enumerate(reasons))
            assert lines[18 + 9 * i + 3 * j] == (
                f"{symbol} {timeframe} flow_usable {int(profile.usable.sum())} of {len(profile.usable)} {counts}"
            )
    assert lines[18] == (
        "BTCUSDT 1h flow_usable 143 of 144 missing_minutes 1 bad_minute 0 range_unequal 0 volume_unequal 0 flat 0"
    )
    assert lines[17].startswith(
        "BTCUSDT 1h bars 144 first_open 2024-12-10T00:00:00Z last_open 2024-12-15T23:00:00Z "
        "dropped_flat 0 missing_steps 0 missing_days 0 bad_bars 0 "
    )


def test_the_preflight_prints_the_end_of_each_warm_up_as_a_bar_index(preflight: Preflight) -> None:
    ids = list(ab1_signals.ENTRY_IDS)

    def found(index: int) -> dict[str, str]:
        parts = preflight.lines[index].split()
        assert parts[:3] == ["BTCUSDT", ("1h", "4h", "1d")[(index - 17) // 3], "first_defined_bar"]
        return dict(item.split("=") for item in parts[3:])

    assert list(found(19)) == ids
    assert found(19) == {
        "fp20": "20",
        "fp55": "55",
        "abs20": "20",
        "abs55": "55",
        "exh20": "20",
        "exh55": "55",
        "rt20": "20",
        "rt55": "55",
    }
    # 36 four-hour bars never reach a lookback of 55, and 6 daily bars never reach either.
    assert found(22) == {**dict.fromkeys(ids, "none"), "fp20": "20", "abs20": "20", "exh20": "20", "rt20": "20"}
    assert found(25) == dict.fromkeys(ids, "none")


def test_the_pooled_lines_equal_stage_0s_counts_called_directly(world: dict[str, Any], preflight: Preflight) -> None:
    market = m.load_market(world["paths"])
    expected = []
    for timeframe in TIMEFRAMES:
        coins = {
            symbol: ab1_stage0.signal_bars_of(coin.bars[timeframe].frame, coin.profiles[timeframe])
            for symbol, coin in market.items()
        }
        for n in ab1_signals.LOOKBACKS:
            c = ab1_stage0.pooled_event_counts(coins, INTERVAL_MS[timeframe], n)
            t = c["triggers"]
            expected.append(
                f"{timeframe} n{n} events {c['events']} up {c['up']} down {c['down']} flow_usable {c['flowUsable']} "
                f"abs_defined {c['abs']['defined']} abs_under_m {c['abs']['underM']} "
                f"exh_defined {c['exh']['defined']} exh_under_m {c['exh']['underM']} "
                f"triggers fp={t['fp']} abs={t['abs']} exh={t['exh']} rt={t['rt']}"
            )

    assert preflight.lines[117:123] == expected
    assert expected[0].startswith("1h n20 events ")


def test_the_preflight_prints_the_funding_rows_of_every_coin(preflight: Preflight) -> None:
    for i, symbol in enumerate(m.SIGNAL_COINS):
        line = preflight.lines[107 + i]
        assert re.fullmatch(rf"{symbol} funding_rows \d+ off_grid_4h \d+", line)


def test_the_preflight_asks_for_the_registered_case_seed_and_counts_each_case(preflight: Preflight) -> None:
    cases = m.cases_for(CASE_TEST_SEED)
    counts = m.case_trigger_counts(cases)

    assert preflight.asked == [ab1_declaration.CASE_SEED]
    assert preflight.lines[123:130] == [
        f"causal_case {case.name} rows {len(case.frame)} first_half_true {counts[case.name]}" for case in cases
    ]
    assert all(counts[name] > 0 for name in counts)


def test_the_preflight_exits_1_when_the_config_hash_differs_and_prints_everything_first(
    world: dict[str, Any], tmp_path: Path, asked_seeds: list[int]
) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config_of(world["paths"], declaration_hash="0" * 64)), encoding="utf-8")

    result = run_preflight_lines(path, asked_seeds)

    assert result.code == 1
    assert "config declarationHash DIFFERS" in result.lines
    assert len(result.lines) == 130
    assert asked_seeds == [ab1_declaration.CASE_SEED]


def test_the_preflight_writer_refuses_a_date_of_the_sealed_span() -> None:
    seen: list[str] = []
    write = m.guarded_writer(seen.append)

    write("last_open 2024-12-31T23:59:00Z")
    for bad in ("2025-01-01T00:00:00Z", "first 2026-03-04", "x 2025-12-31"):
        with pytest.raises(RuntimeError, match="sealed span"):
            write(bad)

    assert seen == ["last_open 2024-12-31T23:59:00Z"]


def test_a_line_with_a_date_from_2025_is_refused_by_the_preflight_and_never_written(
    world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config_of(world["paths"])), encoding="utf-8")
    monkeypatch.setattr(
        m, "preflight_lines", lambda market, digest, matches: ["ok 2024-12-31", "bad 2025-01-01T00:00:00Z"]
    )
    written: list[str] = []

    with pytest.raises(RuntimeError, match="sealed span"):
        m.run_preflight(str(path), written.append)

    assert written == ["ok 2024-12-31"]


def test_main_runs_the_preflight_and_exits_2_with_one_line_for_any_bad_call(
    world: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str], asked_seeds: list[int]
) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config_of(world["paths"])), encoding="utf-8")

    assert m.main(["--preflight", "--config", str(path)]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("declaration hash ")
    assert asked_seeds == [ab1_declaration.CASE_SEED]

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"seed": 1}), encoding="utf-8")
    for argv in (
        ["--preflight", "--config", str(bad)],
        ["--preflight"],
        [],
        ["--timing"],
        ["--preflight", "--timing", "--out", str(tmp_path / "x")],
        ["--preflight", "--config", str(path), "--nonsense"],
    ):
        assert m.main(argv) == 2, argv
        err = capsys.readouterr().err
        assert err.startswith("bad input: ")
        assert len(err.strip().splitlines()) == 1


def test_main_exits_2_when_a_pull_lists_a_period_after_the_end_of_history(
    world: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str], asked_seeds: list[int]
) -> None:
    paths = s0.late_tree(world["paths"], tmp_path / "late", "um-1m", BTC, "2026-11")
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config_of(paths, declaration_hash="0" * 64)), encoding="utf-8")

    assert m.main(["--preflight", "--config", str(path)]) == 2

    err = capsys.readouterr().err
    assert err.startswith("bad input: um-1m: ")
    assert "end of the sandbox's history" in err
    assert asked_seeds == []


# 12. Seeds and imports


def integer_literals(source: str) -> set[int]:
    return {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }


def test_the_source_of_the_module_holds_no_seed_and_the_tests_draw_on_their_own_seeds_only() -> None:
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)

    assert len(ab1_declaration.OWN_SEEDS) == 7
    assert integer_literals(Path(m.__file__).read_text(encoding="utf-8")).isdisjoint(forbidden)
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    generators = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if name != "default_rng":
            continue
        generators += 1
        used = {sub.value for sub in ast.walk(node) if isinstance(sub, ast.Constant) and type(sub.value) is int}
        assert used.isdisjoint(forbidden)
        assert all(37_600 <= value <= 37_699 for value in used if value >= 1_000)
    assert generators >= 2


def test_the_module_reads_its_seeds_from_the_declaration() -> None:
    settings = m.parse_config(
        {
            "include_holdout_a": True,
            "include_lockbox": True,
            "seed": ab1_declaration.MODULE_SEED,
            "sign_seed": ab1_declaration.SIGN_SEED,
            "datasets": [{"id": name, "path": "/x", "kind": kind} for name, kind in m.DATASET_KINDS.items()],
            "declarationHash": "a" * 64,
        }
    )

    assert (settings.module_seed, settings.sign_seed) == (ab1_declaration.MODULE_SEED, ab1_declaration.SIGN_SEED)


def test_what_is_not_specific_to_the_grid_is_t1s_own_code() -> None:
    assert m.cost_of is t1_study.cost_of
    assert m.LineResult is t1_study.LineResult
    assert m._finish is t1_study._finish
    assert m._engine_returns is t1_study._engine_returns
    assert m.daily_of is t1_study.daily_of
    assert m.guarded_writer is t1_study.guarded_writer
    assert m._repaired is t1_study._repaired
    assert m._open_expected is t1_study._open_expected
    assert m._span is t1_study._span
    assert m._iso is t1_study._iso
    assert m._plain_int is t1_study._plain_int
    assert m.EXIT_CODES is t1_study.EXIT_CODES
    assert m.SIGNAL_COINS is t1_study.SIGNAL_COINS
    assert m.HORIZONS is t1_study.HORIZONS
    assert m.EXPORT_ID == t1_study.EXPORT_ID
    assert m.CASE_BARS == t1_study.CASE_BARS and m.CASE_COST == t1_study.CASE_COST
    assert issubclass(m.Prepared, t1_study.Prepared)
    assert not issubclass(m.ConfigError, t1_study.ConfigError)
    assert issubclass(m.ConfigError, ValueError)
