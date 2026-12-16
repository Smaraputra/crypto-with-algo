"""Tests for sandbox.studies.ab1_absorption_retest, part 2: the two nulls with carried profiles, the results, the
artifacts, the two views, the report, `run` and the timing command (build brief 37g2, draft 2).

SANDBOX, exploration, no claim. Synthetic data only: small markets drawn in memory with the module's own `timing_market`
and ten coins of seeded minutes in fake pull folders in `tmp_path`. The registered study draws 200 block-shuffle and 200
sign-flip surrogates for each of its 192 trial lines. Here the module constants `DRAWS` and `SIGN_DRAWS` are replaced by
3 for the tests that run the study (the registered run never changes them: no config key reaches them, and a test pins
that), and the module and sign seeds of the declaration are replaced by seeds of this file before a config is built, so
that no test draws on a registered seed.

Seeds: 37,700 to 37,799 only, and every generator that a test builds is given one of them (or one of them plus a small
index). The map:

    37,700 and 37,701  the module and sign seeds of the tests that run the study (put into the declaration)
    37,702 to 37,709   the profiles, the permutation and the flip mask of the `carry_profiles` tests
    37,710 to 37,719   the markets of the draw tests (37,710), of the artifact tests (37,712) and the view panels
    37,720 to 37,729   the flow view panel (37,720), its profiles (37,724) and the market with a gap (37,726)
    37,730 and 37,731  the module and sign seeds that the draw tests pass to the draws directly
    37,740 to 37,749   the seeds of the timing runs (37,740, 37,744 and 37,746, both nulls on the one seed)
    37,750             the case seed that the preflight lines of the run tests are given
    37,760 to 37,769   the ten coins of the world of pulled folders
    37,790             the generator of the look-ahead checker (not used here)
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import math
import os
import re
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_ab1_study as part1
import test_sandbox_checks_ab1_stage0 as s0
import test_sandbox_t1_bars as bt

from sandbox import (
    ab1_declaration,
    ab1_profile,
    ab1_signals,
    runner,
    t1_bars,
    t1_cells,
    t1_signals,
    t1_synth,
)
from sandbox.bars import INTERVAL_MS
from sandbox.causality import CausalCase
from sandbox.checks import ab1_stage0
from sandbox.studies import ab1_absorption_retest as m
from sandbox.studies import t1_time_series as t1_study
from sandbox.surrogates import BLOCK_BARS, BarSource, joint_sign_surrogates, joint_surrogates

# The registered values, read before any fixture replaces them.
REGISTERED = {"draws": m.DRAWS, "sign_draws": m.SIGN_DRAWS, "lines": len(m.TRIAL_LINES)}
TIMEFRAMES = ("1h", "4h", "1d")
TIMEFRAME_CODE = {"1h": 0, "4h": 1, "1d": 2}
Cell = ab1_declaration.Cell
SMALL_DRAWS = 3
RUN_MODULE_SEED = 37_700
RUN_SIGN_SEED = 37_701
MARKET_SEED = 37_710
ARTIFACT_SEED = 37_712
VIEW_SEED = 37_714
FLOW_SEED = 37_720
FLOW_PROFILE_SEED = 37_724
GAP_SEED = 37_726
DRAW_SEED = 37_730
DRAW_SIGN_SEED = 37_731
TIMING_SEED = 37_740
TIMING_SEED_B = 37_744
TIMING_SEED_C = 37_746
CASE_TEST_SEED = 37_750
WORLD_SEED = 37_760
RUN_DAYS = 14
RUN_MINUTES = RUN_DAYS * 24 * 60
# Eight lines of each timeframe for the draw tests: a price entry and a flow entry, a time exit and a stop-target exit,
# both delay arms.
DRAW_LINES = tuple(
    Cell(entry, exit_id, timeframe, "f", delay)
    for timeframe in TIMEFRAMES
    for entry in ("fp20", "abs20")
    for exit_id in ("t10", "s2tp4")
    for delay in (0, 1)
)
# The 72 delay-0 lines of the price and flow entries: all that the two views read, for the timing tests that need a
# shorter run than the registered 192 lines.
VIEW_LINES = tuple(
    line for line in ab1_declaration.trial_lines() if line.delay == 0 and not line.entry.startswith("rt")
)
LINE_IDS = [ab1_declaration.cell_id(line) for line in ab1_declaration.trial_lines()]
CONTROL_IDS = list(ab1_declaration.control_ids())


# 1. A small market in memory, and a world of ten coins in pulled folders


@dataclass(frozen=True)
class Market:
    """Three coins on the three timeframes: the bars with their funding and costs, and the profile of every bar."""

    basis: m.Basis
    profiles: dict[str, dict[str, ab1_profile.Profiles]]


def small_market(seed: int, days: int = 40, coins: int = 3) -> Market:
    frames, profiles, funding = m.timing_market(days, seed)
    names = list(m.SIGNAL_COINS[:coins])
    basis = m.Basis(
        frames={tf: {s: frames[tf][s] for s in names} for tf in TIMEFRAMES},
        funding={s: funding[s] for s in names},
        costs={s: m.cost_of(s) for s in names},
    )
    return Market(basis, {tf: {s: profiles[tf][s] for s in names} for tf in TIMEFRAMES})


@pytest.fixture(scope="module")
def market() -> Market:
    return small_market(MARKET_SEED)


def inputs_of(mk: Market, lines: tuple[Any, ...] = DRAW_LINES) -> dict[str, m.DrawInput]:
    return m.draw_inputs(mk.basis.frames, mk.profiles, mk.basis.costs, lines)


def run_minutes(seed: int, price: float) -> pd.DataFrame:
    """Seeded minute bars of one coin over `RUN_DAYS` days (part 1's `world_minutes` makes six days of them)."""
    rng = np.random.default_rng(seed)
    close = price * np.exp(np.cumsum(rng.normal(0.0, 0.0008, RUN_MINUTES)))
    opens = np.concatenate(([price], close[:-1]))
    high = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.0004, RUN_MINUTES)))
    low = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.0004, RUN_MINUTES)))
    volume = rng.uniform(0.5, 1.5, RUN_MINUTES)
    taker = volume * rng.uniform(0.2, 0.8, RUN_MINUTES)
    return pd.DataFrame(
        {
            "openTime": part1.START_MS + np.arange(RUN_MINUTES, dtype=np.int64) * part1.MINUTE,
            "open": opens,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(RUN_MINUTES, 100.0),
            "takerBuyVolume": taker,
        }
    )


def build_world(root: Path) -> dict[str, Path]:
    """The five inputs of the study for ten coins and `RUN_DAYS` days. The bars are the aggregate of the full minutes,
    and the 1m pull of BTCUSDT and ETHUSDT lacks one minute each (part 1's `HOLES`)."""
    hourly: dict[str, pd.DataFrame] = {}
    files: list[s0.PullFile] = []
    for i, symbol in enumerate(m.SIGNAL_COINS):
        full = run_minutes(WORLD_SEED + i, 10.0 * (i + 1))
        hourly[symbol] = part1.aggregate(full, part1.HOUR)
        hole = part1.HOLES.get(symbol)
        kept = full.drop(index=[hole[0]]).reset_index(drop=True) if hole else full
        files.append(s0.PullFile(symbol, "2024-12", s0.kline_text(kept, part1.MINUTE)))
    paths = bt.make_world(root, hourly)
    paths["um-1m"] = s0.write_pull(root / "minute-pull", "um-1m", files)
    return paths


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("ab1-draws")
    return {"paths": build_world(root), "root": root}


def apply_test_settings(mp: pytest.MonkeyPatch) -> list[int]:
    """Cut the study to a few draws, put the seeds of this file into the declaration, lower the floor of bars per coin
    to 4 and replace `cases_for` by a recorder that gives the cases of a test seed. Returns the list of the seeds that
    `cases_for` is asked for. Every config and declaration hash of a test is built AFTER this call."""
    mp.setattr(m, "MIN_COIN_BARS", part1.SMALL_FLOOR)
    mp.setattr(m, "DRAWS", SMALL_DRAWS)
    mp.setattr(m, "SIGN_DRAWS", SMALL_DRAWS)
    mp.setattr(runner, "MIN_NULL_DRAWS", SMALL_DRAWS)
    mp.setattr(ab1_declaration, "MODULE_SEED", RUN_MODULE_SEED)
    mp.setattr(ab1_declaration, "SIGN_SEED", RUN_SIGN_SEED)
    mp.delenv(m.WORKERS_ENV, raising=False)
    asked: list[int] = []
    real = m.cases_for

    def small(seed: int) -> list[CausalCase]:
        asked.append(seed)
        return real(CASE_TEST_SEED)

    mp.setattr(m, "cases_for", small)
    return asked


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    return apply_test_settings(monkeypatch)


def make_context(world: dict[str, Any], name: str) -> runner.Context:
    return part1.context_of(part1.config_of(world["paths"]), world["root"] / name)


@pytest.fixture(scope="module")
def done(world: dict[str, Any]) -> dict[str, Any]:
    """The whole study once, with one worker and 3 draws of each null: its context, plan, output, run folder, the
    outcomes of the draws and the seeds that `run` passed to them."""
    with pytest.MonkeyPatch.context() as mp:
        asked = apply_test_settings(mp)
        captured: dict[str, Any] = {}
        real_draws = m.run_draws

        def spy(inputs: Any, seed: int, sign_seed: int, workers: int) -> Any:
            out = real_draws(inputs, seed, sign_seed, workers)
            captured.update(seed=seed, sign_seed=sign_seed, workers=workers, outcomes=out)
            return out

        mp.setattr(m, "run_draws", spy)
        context = make_context(world, "run-one")
        planned = m.plan(context)
        output = m.run(context, planned)
        parsed = m.parse_config(context.config)
    return {
        "context": context,
        "planned": planned,
        "output": output,
        "dir": context.run_dir,
        "asked": asked,
        "captured": captured,
        "settings": parsed,
    }


@pytest.fixture(scope="module")
def basis(world: dict[str, Any]) -> m.Basis:
    market_of_files = m.load_market(world["paths"])
    return m.Basis(
        frames={tf: m.bars_of(market_of_files, tf) for tf in TIMEFRAMES},
        funding={symbol: coin.funding for symbol, coin in market_of_files.items()},
        costs={symbol: m.cost_of(symbol) for symbol in market_of_files},
    )


def cached_draws(monkeypatch: pytest.MonkeyPatch, done: dict[str, Any]) -> None:
    """Replace `run_draws` by the outcomes that the module-level run already drew, to save the time of a second draw."""
    outcomes = done["captured"]["outcomes"]
    monkeypatch.setattr(m, "run_draws", lambda inputs, seed, sign_seed, workers: outcomes)


def results_by_id(output: runner.StudyOutput) -> dict[str, runner.Result]:
    return {result.record_id: result for result in output.results}


def report_text(output: runner.StudyOutput) -> str:
    return "\n\n".join([*output.header, *output.sections])


def table_rows(section: str) -> list[list[str]]:
    """The body rows of the markdown table of a section, each as its cells."""
    lines = [line for line in section.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


def table_header(section: str) -> list[str]:
    line = next(line for line in section.splitlines() if line.startswith("|"))
    return [cell.strip() for cell in line.strip("|").split("|")]


def same_array(a: np.ndarray, b: np.ndarray) -> bool:
    """Equal in shape and in every element, a NaN equal to a NaN."""
    return a.shape == b.shape and bool(np.array_equal(a, b, equal_nan=True))


# 2. The constants and the grid


def test_the_registered_draw_counts_and_grid_are_the_declared_ones() -> None:
    assert REGISTERED == {"draws": 200, "sign_draws": 200, "lines": 192}
    assert m.NULL_NAME == "joint-block-shuffle"
    assert m.SIGN_NULL_NAME == "joint-sign-flip"
    assert m.TIMEFRAME_CODES == {"1h": 0, "4h": 1, "1d": 2}
    assert m.ERA_CODE_PERP == 0
    assert m.SKIPPED_BLOCKS_FLAG == 0.25
    assert (m.CONSISTENCY_REL_TOL, m.CONSISTENCY_ABS_TOL) == (1e-9, 1e-15)


def test_no_config_key_reaches_the_grid_the_draws_or_the_workers() -> None:
    for key in ("draws", "sign_draws", "lines", "workers", "trial_lines"):
        assert key not in m.CONFIG_KEYS


def test_what_part_2_takes_from_t1_is_t1s_own_object_and_the_four_copies_are_copies() -> None:
    for name in (
        "TRADES_SCHEMA",
        "DAILY_SCHEMA",
        "ARTIFACT_FILES",
        "Basis",
        "Scored",
        "ArtifactReport",
        "ArtifactError",
        "LineTraits",
        "DrawTask",
        "DrawResult",
        "Row",
        "Terminated",
        "skipped_shares",
        "to_result",
        "draw_stream",
        "guarded_writer",
        "trades_table",
        "daily_table",
        "rebuild_returns",
        "bytes_by_record",
        "project_artifact_bytes",
        "pooled_daily_net",
        "exit_bar_funding",
        "_md_table",
        "_cell_table",
        "_year_table",
        "_rolling_table",
        "_usage_section",
        "_daily_view_section",
        "_artifact_section",
        "_sigterm_raises",
    ):
        assert getattr(m, name) is getattr(t1_study, name), name
    for name in ("check_line", "check_files", "write_artifacts", "scored_from_results"):
        assert getattr(m, name) is not getattr(t1_study, name), name
    # DrawInput is AB1's own: it carries the profiles.
    assert m.DrawInput is not t1_study.DrawInput
    assert "profiles" in {field.name for field in m.DrawInput.__dataclass_fields__.values()}


@pytest.mark.parametrize("name", ["check_line", "check_files", "write_artifacts", "scored_from_results"])
def test_the_four_copied_functions_have_the_text_of_t1s(name: str) -> None:
    assert inspect.getsource(getattr(m, name)) == inspect.getsource(getattr(t1_study, name))


# 3. carry_profiles


def source_of(index: Any, flipped: Any) -> BarSource:
    return BarSource(index=np.asarray(index, dtype=np.int64), flipped=np.asarray(flipped, dtype=np.bool_))


def test_carry_profiles_with_an_identity_source_returns_equal_arrays_that_are_new_objects() -> None:
    profile = part1.profile_arrays(37_702, 50)

    out = m.carry_profiles(profile, source_of(np.arange(50), np.zeros(50, dtype=bool)))

    for name in ("volume", "taker", "usable", "reason"):
        assert same_array(getattr(out, name), getattr(profile, name)), name
        assert getattr(out, name) is not getattr(profile, name)
        assert not np.shares_memory(getattr(out, name), getattr(profile, name))
    assert (~profile.usable).any()


def test_carry_profiles_takes_every_field_at_the_index_and_changes_no_input() -> None:
    profile = part1.profile_arrays(37_702, 50)
    before = {name: getattr(profile, name).copy() for name in ("volume", "taker", "usable", "reason")}
    index = np.random.default_rng(37_703).permutation(50)
    flipped = np.random.default_rng(37_704).random(50) < 0.4
    source = source_of(index, flipped)
    index_before, flipped_before = source.index.copy(), source.flipped.copy()

    out = m.carry_profiles(profile, source)

    assert same_array(out.usable, profile.usable[index])
    assert same_array(out.reason, profile.reason[index])
    keep = ~flipped
    assert same_array(out.volume[keep], profile.volume[index][keep])
    assert same_array(out.taker[keep], profile.taker[index][keep])
    mirrored_volume, mirrored_taker = ab1_profile.mirror(profile.volume[index][flipped], profile.taker[index][flipped])
    assert same_array(out.volume[flipped], mirrored_volume)
    assert same_array(out.taker[flipped], mirrored_taker)
    for name, value in before.items():
        assert same_array(getattr(profile, name), value), name
    assert same_array(source.index, index_before) and same_array(source.flipped, flipped_before)
    assert flipped.any() and (~flipped).any()


def test_a_flipped_row_is_the_reversed_volume_and_the_reversed_volume_less_taker() -> None:
    profile = part1.profile_arrays(37_705, 20, usable_share=1.0)
    source = source_of([3, 7], [True, False])

    out = m.carry_profiles(profile, source)

    assert same_array(out.volume[0], profile.volume[3][::-1])
    assert np.allclose(out.taker[0], (profile.volume[3] - profile.taker[3])[::-1], rtol=0.0, atol=1e-12)
    assert same_array(out.volume[1], profile.volume[7])
    assert same_array(out.taker[1], profile.taker[7])


def test_a_nan_row_stays_a_nan_row_flipped_or_not() -> None:
    profile = part1.profile_arrays(37_706, 30, usable_share=0.5)
    gone = np.flatnonzero(~profile.usable)
    assert gone.size > 0

    for flipped in (False, True):
        out = m.carry_profiles(profile, source_of(gone, np.full(gone.size, flipped)))
        assert np.isnan(out.volume).all() and np.isnan(out.taker).all()
        assert not out.usable.any()
        assert same_array(out.reason, profile.reason[gone])


def test_carry_profiles_refuses_a_bad_source_without_quoting_a_value() -> None:
    profile = part1.profile_arrays(37_707, 10)
    bad = {
        "length": source_of(np.arange(10), np.zeros(9, dtype=bool)),
        "high": source_of([0, 1, 10], [False, False, False]),
        "low": source_of([0, -1, 2], [False, False, False]),
        "two dimensional": BarSource(index=np.zeros((2, 2), dtype=np.int64), flipped=np.zeros((2, 2), dtype=bool)),
        "float index": BarSource(index=np.array([0.0, 1.0]), flipped=np.zeros(2, dtype=bool)),
        "int mask": BarSource(index=np.array([0, 1]), flipped=np.array([0, 1])),
    }

    for name, source in bad.items():
        with pytest.raises(ValueError) as caught:
            m.carry_profiles(profile, source)
        assert re.search(r"\d", str(caught.value).replace("1-D", "")) is None, name


# 4. The surrogate bars and the profiles they carry


def test_the_surrogate_bars_are_t1s_bars_for_both_nulls_in_the_order_of_the_bars_of_the_study(market: Market) -> None:
    for timeframe in TIMEFRAMES:
        bars = market.basis.frames[timeframe]
        for null in (m.NULL_NAME, m.SIGN_NULL_NAME):
            task = m.DrawTask(timeframe, null, 2)

            frames, carried, skipped = m.surrogate_frames(
                bars, market.profiles[timeframe], task, DRAW_SEED, DRAW_SIGN_SEED
            )
            t1_frames, t1_skipped = t1_study.surrogate_frames(bars, task, DRAW_SEED, DRAW_SIGN_SEED)

            assert list(frames) == list(carried) == list(bars) != sorted(bars)
            assert skipped == t1_skipped
            for symbol in bars:
                pd.testing.assert_frame_equal(frames[symbol], t1_frames[symbol])
                assert len(carried[symbol].volume) == len(frames[symbol])


@pytest.mark.parametrize("draw", [0, 3])
@pytest.mark.parametrize("timeframe", TIMEFRAMES)
def test_the_carried_profiles_are_those_of_the_sources_that_surrogates_returns_for_the_same_stream(
    market: Market, timeframe: str, draw: int
) -> None:
    bars = dict(market.basis.frames[timeframe])
    profiles = market.profiles[timeframe]
    step = INTERVAL_MS[timeframe]
    code = TIMEFRAME_CODE[timeframe]

    _, carried, _ = m.surrogate_frames(
        bars, profiles, m.DrawTask(timeframe, m.NULL_NAME, draw), DRAW_SEED, DRAW_SIGN_SEED
    )
    _, _, block_sources = joint_surrogates(
        bars, step, BLOCK_BARS[timeframe], np.random.default_rng([DRAW_SEED, 0, code, draw]), with_source=True
    )
    _, sign_carried, _ = m.surrogate_frames(
        bars, profiles, m.DrawTask(timeframe, m.SIGN_NULL_NAME, draw), DRAW_SEED, DRAW_SIGN_SEED
    )
    _, sign_sources = joint_sign_surrogates(
        bars, step, np.random.default_rng([DRAW_SIGN_SEED, 0, code, draw]), with_source=True
    )

    for symbol in bars:
        expected = m.carry_profiles(profiles[symbol], block_sources[symbol])
        expected_sign = m.carry_profiles(profiles[symbol], sign_sources[symbol])
        for name in ("volume", "taker", "usable", "reason"):
            assert same_array(getattr(carried[symbol], name), getattr(expected, name)), (symbol, name)
            assert same_array(getattr(sign_carried[symbol], name), getattr(expected_sign, name)), (symbol, name)
    assert m.draw_stream(DRAW_SEED, timeframe, draw) == [DRAW_SEED, 0, code, draw]


def test_the_sign_null_mirrors_the_profile_exactly_where_it_flips_the_return(market: Market) -> None:
    timeframe = "1h"
    bars = dict(market.basis.frames[timeframe])
    profiles = market.profiles[timeframe]
    task = m.DrawTask(timeframe, m.SIGN_NULL_NAME, 1)

    frames, carried, _ = m.surrogate_frames(bars, profiles, task, DRAW_SEED, DRAW_SIGN_SEED)
    _, sources = joint_sign_surrogates(
        bars, INTERVAL_MS[timeframe], np.random.default_rng([DRAW_SIGN_SEED, 0, 0, 1]), with_source=True
    )

    flipped_total = 0
    for symbol in bars:
        source = sources[symbol]
        index, flipped = source.index, source.flipped
        real_close = bars[symbol]["close"].to_numpy(dtype=np.float64)
        real_return = np.log(real_close[1:] / real_close[:-1])
        surrogate_close = frames[symbol]["close"].to_numpy(dtype=np.float64)
        surrogate_return = np.log(surrogate_close[1:] / surrogate_close[:-1])
        # The flag, taken from `surrogates` and not re-derived from prices, agrees with the signs of the two returns.
        moved = real_return[index[1:] - 1] != 0.0
        opposite = np.sign(surrogate_return) != np.sign(real_return[index[1:] - 1])
        assert (opposite[moved] == flipped[1:][moved]).all()
        # The profile is the mirror of the real bar's exactly where the flag is set, and the real one elsewhere.
        real = profiles[symbol]
        assert same_array(carried[symbol].volume[flipped], real.volume[index][flipped][:, ::-1])
        assert same_array(carried[symbol].volume[~flipped], real.volume[index][~flipped])
        assert same_array(carried[symbol].taker[~flipped], real.taker[index][~flipped])
        assert np.allclose(
            carried[symbol].taker[flipped],
            (real.volume[index][flipped] - real.taker[index][flipped])[:, ::-1],
            rtol=0.0,
            atol=1e-12,
            equal_nan=True,
        )
        flipped_total += int(flipped.sum())
    assert 0 < flipped_total < sum(len(frame) for frame in bars.values())


def test_the_block_null_flips_nothing_and_a_draw_number_or_a_seed_changes_the_bars(market: Market) -> None:
    timeframe = "4h"
    bars = market.basis.frames[timeframe]
    profiles = market.profiles[timeframe]
    first, carried, _ = m.surrogate_frames(
        bars, profiles, m.DrawTask(timeframe, m.NULL_NAME, 0), DRAW_SEED, DRAW_SIGN_SEED
    )
    again, _, _ = m.surrogate_frames(bars, profiles, m.DrawTask(timeframe, m.NULL_NAME, 0), DRAW_SEED, DRAW_SIGN_SEED)
    other, _, _ = m.surrogate_frames(bars, profiles, m.DrawTask(timeframe, m.NULL_NAME, 1), DRAW_SEED, DRAW_SIGN_SEED)
    seeded, _, _ = m.surrogate_frames(
        bars, profiles, m.DrawTask(timeframe, m.NULL_NAME, 0), DRAW_SEED + 2, DRAW_SIGN_SEED
    )
    sign, _, none = m.surrogate_frames(
        bars, profiles, m.DrawTask(timeframe, m.SIGN_NULL_NAME, 0), DRAW_SEED, DRAW_SIGN_SEED
    )

    symbol = next(iter(bars))
    pd.testing.assert_frame_equal(first[symbol], again[symbol])
    assert not first[symbol]["close"].equals(other[symbol]["close"])
    assert not first[symbol]["close"].equals(seeded[symbol]["close"])
    assert not first[symbol]["close"].equals(sign[symbol]["close"])
    assert none == {}
    # With no flip, every carried volume row is a row of the real volume (NaN rows included).
    real_rows = {row.tobytes() for row in profiles[symbol].volume}
    assert all(row.tobytes() in real_rows for row in carried[symbol].volume)


def test_an_unknown_null_is_refused(market: Market) -> None:
    with pytest.raises(ValueError, match="unknown null"):
        m.surrogate_frames(market.basis.frames["1h"], market.profiles["1h"], m.DrawTask("1h", "other", 0), 1, 2)


def test_a_coin_with_a_gap_skips_blocks_and_only_it_and_its_profiles_follow_its_bars() -> None:
    mk = small_market(GAP_SEED)
    bars = dict(mk.basis.frames["1h"])
    profiles = dict(mk.profiles["1h"])
    gapped = "BTCUSDT"
    keep = np.r_[0:300, 400 : len(bars[gapped])]
    bars[gapped] = bars[gapped].iloc[keep].reset_index(drop=True)
    old = profiles[gapped]
    profiles[gapped] = ab1_profile.Profiles(old.volume[keep], old.taker[keep], old.usable[keep], old.reason[keep])

    frames, carried, skipped = m.surrogate_frames(
        bars, profiles, m.DrawTask("1h", m.NULL_NAME, 0), DRAW_SEED, DRAW_SIGN_SEED
    )

    assert skipped[gapped] > 0.0
    assert all(skipped[s] == 0.0 for s in skipped if s != gapped)
    for symbol in bars:
        assert len(carried[symbol].volume) == len(carried[symbol].usable) == len(frames[symbol])


# 5. A draw


def test_a_draw_recomputes_the_signals_from_the_surrogate_bars_and_the_carried_profiles(
    market: Market, monkeypatch: pytest.MonkeyPatch
) -> None:
    timeframe = "4h"
    task = m.DrawTask(timeframe, m.NULL_NAME, 1)
    lines = [line for line in DRAW_LINES if line.timeframe == timeframe]
    frames, carried, _ = m.surrogate_frames(
        market.basis.frames[timeframe], market.profiles[timeframe], task, DRAW_SEED, DRAW_SIGN_SEED
    )
    real = ab1_signals.entry_states
    seen: list[tuple[str, dict[str, tuple[np.ndarray, np.ndarray | None]]]] = []

    def spy(entry_id: str, coins: Any, step_ms: int) -> Any:
        seen.append(
            (entry_id, {s: (b.close.copy(), None if b.volume is None else b.volume.copy()) for s, b in coins.items()})
        )
        return real(entry_id, coins, step_ms)

    monkeypatch.setattr(ab1_signals, "entry_states", spy)

    m.surrogate_draw(inputs_of(market), DRAW_SEED, DRAW_SIGN_SEED, task)

    assert sorted(entry for entry, _ in seen) == sorted({line.entry for line in lines})
    for _, by_coin in seen:
        assert list(by_coin) == list(market.basis.frames[timeframe])
        for symbol, (close, volume) in by_coin.items():
            assert same_array(close, frames[symbol]["close"].to_numpy(dtype=np.float64))
            assert not same_array(close, market.basis.frames[timeframe][symbol]["close"].to_numpy(dtype=np.float64))
            assert volume is not None
            assert same_array(volume, carried[symbol].volume)


@pytest.mark.parametrize("null", [m.NULL_NAME, m.SIGN_NULL_NAME])
@pytest.mark.parametrize("timeframe", TIMEFRAMES)
def test_a_draw_equals_the_real_pass_on_the_surrogate_bars_and_their_profiles_and_a_hand_computation(
    market: Market, timeframe: str, null: str
) -> None:
    task = m.DrawTask(timeframe, null, 2)
    costs = market.basis.costs
    lines = [line for line in DRAW_LINES if line.timeframe == timeframe]

    drawn = m.surrogate_draw(inputs_of(market), DRAW_SEED, DRAW_SIGN_SEED, task)
    frames, carried, _ = m.surrogate_frames(
        market.basis.frames[timeframe], market.profiles[timeframe], task, DRAW_SEED, DRAW_SIGN_SEED
    )
    expected = m.score_real(frames, timeframe, costs, None, profiles_by_symbol=carried, lines=lines, baseline=False)

    assert set(drawn.figures) == {ab1_declaration.cell_id(line) for line in lines}
    assert drawn.figures == {record_id: float(result.figure) for record_id, result in expected.items()}
    # From the lowest level: the signals of `ab1_signals` on the surrogate bars with their carried profiles, then the
    # unchanged engine per coin, then the per bar net of every coin added up and divided by the bars.
    signal_bars = {
        symbol: ab1_signals.SignalBars(
            open_time=frame["openTime"].to_numpy(dtype=np.int64),
            high=frame["high"].to_numpy(dtype=np.float64),
            low=frame["low"].to_numpy(dtype=np.float64),
            close=frame["close"].to_numpy(dtype=np.float64),
            unit=t1_signals.unit(
                frame["high"].to_numpy(dtype=np.float64),
                frame["low"].to_numpy(dtype=np.float64),
                frame["close"].to_numpy(dtype=np.float64),
            ),
            volume=carried[symbol].volume,
            taker=carried[symbol].taker,
            usable=carried[symbol].usable,
        )
        for symbol, frame in frames.items()
    }
    states = {
        entry: ab1_signals.entry_states(entry, signal_bars, INTERVAL_MS[timeframe])
        for entry in {line.entry for line in lines}
    }
    for line in lines:
        net_sum = 0.0
        bars = 0
        for symbol, frame in frames.items():
            sb = signal_bars[symbol]
            state = states[line.entry][symbol]
            run = t1_cells.run_cell(
                frame["open"].to_numpy(dtype=np.float64),
                sb.high,
                sb.low,
                sb.close,
                sb.unit,
                state,
                state.long,
                state.short,
                t1_cells.exit_rule(line.exit),
                line.delay,
                costs[symbol],
                flip=False,
            )
            net_sum += float((t1_cells.log_returns(run) - run.cost).sum())
            bars += len(frame)
        assert drawn.figures[ab1_declaration.cell_id(line)] == pytest.approx(net_sum / bars, rel=1e-9, abs=1e-15)
    # The surrogate is not the real series: the real pass gives other figures for the same lines.
    real = m.score_real(
        market.basis.frames[timeframe],
        timeframe,
        costs,
        None,
        profiles_by_symbol=market.profiles[timeframe],
        lines=lines,
        baseline=False,
    )
    assert {k: v.figure for k, v in real.items()} != drawn.figures


def test_a_draw_whose_figure_is_not_finite_is_an_error_and_not_a_missing_value(
    market: Market, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = m.score_real

    def broken(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        first = next(iter(out.values()))
        object.__setattr__(first, "figure", float("nan"))
        return out

    monkeypatch.setattr(m, "score_real", broken)

    with pytest.raises(ValueError, match="not finite"):
        m.surrogate_draw(inputs_of(market), DRAW_SEED, DRAW_SIGN_SEED, m.DrawTask("1h", m.NULL_NAME, 0))


def test_a_draw_scores_the_coins_in_the_order_of_the_real_pass(market: Market, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    original = m.score_real

    def spy(bars: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(list(bars))
        return original(bars, *args, **kwargs)

    monkeypatch.setattr(m, "score_real", spy)

    m.surrogate_draw(inputs_of(market), DRAW_SEED, DRAW_SIGN_SEED, m.DrawTask("1h", m.SIGN_NULL_NAME, 0))

    assert seen == [list(market.basis.frames["1h"])]
    assert list(market.basis.frames["1h"]) != sorted(market.basis.frames["1h"])


def test_draw_tasks_cover_every_timeframe_and_null_in_draw_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "DRAWS", 4)
    monkeypatch.setattr(m, "SIGN_DRAWS", 4)

    tasks = m.draw_tasks()

    assert len(tasks) == 3 * 2 * 4
    assert tasks[0] == m.DrawTask("1h", m.NULL_NAME, 0)
    assert tasks[4] == m.DrawTask("1h", m.SIGN_NULL_NAME, 0)
    assert tasks[8] == m.DrawTask("4h", m.NULL_NAME, 0)
    assert tasks[-1] == m.DrawTask("1d", m.SIGN_NULL_NAME, 3)


def test_the_draw_inputs_split_the_lines_by_timeframe_and_hold_the_profiles(market: Market) -> None:
    inputs = inputs_of(market)

    assert list(inputs) == list(TIMEFRAMES)
    for timeframe in TIMEFRAMES:
        segment = inputs[timeframe]
        assert segment.lines == tuple(line for line in DRAW_LINES if line.timeframe == timeframe)
        assert list(segment.bars) == list(segment.profiles) == list(market.basis.frames[timeframe])
        assert segment.costs == market.basis.costs
        assert segment.profiles["BTCUSDT"] is market.profiles[timeframe]["BTCUSDT"]


@pytest.mark.slow
def test_the_worker_count_changes_no_draw_and_no_figure(market: Market, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "DRAWS", 2)
    monkeypatch.setattr(m, "SIGN_DRAWS", 2)
    inputs = inputs_of(market)

    one = m.run_draws(inputs, DRAW_SEED, DRAW_SIGN_SEED, 1)
    two = m.run_draws(inputs, DRAW_SEED, DRAW_SIGN_SEED, 2)

    assert one.keys() == two.keys() == {(tf, null) for tf in TIMEFRAMES for null in (m.NULL_NAME, m.SIGN_NULL_NAME)}
    for key in one:
        assert len(one[key]) == len(two[key]) == 2
        for a, b in zip(one[key], two[key], strict=True):
            assert a.figures == b.figures  # bit for bit: dict equality compares floats exactly
            assert a.skipped == b.skipped


# 6. The ids of the lines


def test_traits_of_reads_every_trial_id_and_every_control_and_refuses_another_study(market: Market) -> None:
    for line in ab1_declaration.trial_lines():
        assert m.traits_of(ab1_declaration.cell_id(line)) == m.LineTraits(line.timeframe, line.delay, False)
    for timeframe, control_id in zip(TIMEFRAMES, CONTROL_IDS, strict=True):
        assert m.traits_of(control_id) == m.LineTraits(timeframe, 0, True)
    for other in ("t1-don20-s2tp4-1h-f-d0", "t1-baseline-1h", "ab1-baseline-1w", "ab1-fp20-t10-1w-f-d0", "x"):
        with pytest.raises(ValueError):
            m.traits_of(other)


# 7. Scoring a timeframe and the trade arithmetic


def test_score_timeframe_returns_the_scored_lines_the_baseline_last_and_the_prepared_bars_and_results(
    market: Market, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [line for line in DRAW_LINES if line.timeframe == "1h"]
    checked: list[str] = []
    real = m.check_line

    def spy(basis: Any, record_id: str, trades: Any, daily: Any) -> None:
        checked.append(record_id)
        real(basis, record_id, trades, daily)

    monkeypatch.setattr(m, "check_line", spy)

    scored, prep, results = m.score_timeframe(market.basis, market.profiles["1h"], "1h", lines)

    expected_ids = [*(ab1_declaration.cell_id(line) for line in lines), "ab1-baseline-1h"]
    assert [s.record_id for s in scored] == expected_ids == list(results) == checked
    assert isinstance(prep, m.Prepared) and prep.timeframe == "1h"
    assert prep.profiles is not None and list(prep.profiles) == list(market.basis.frames["1h"])
    assert [s.kind for s in scored] == ["trial"] * len(lines) + ["control"]
    checked.clear()
    m.score_timeframe(market.basis, market.profiles["1h"], "1h", lines, check=False)
    assert checked == []


def test_trade_net_summed_over_a_whole_line_is_its_tested_figure_for_every_exit_and_both_delays(market: Market) -> None:
    frames = market.basis.frames["1h"]
    costs = market.basis.costs
    prep = m.prepare(frames, "1h", costs, None, profiles_by_symbol=market.profiles["1h"])
    lines = [Cell("fp20", exit_id, "1h", "f", delay) for exit_id in ab1_declaration.EXITS for delay in (0, 1)]
    assert len(lines) == 8

    results = m.score_prepared(prep, lines=lines, baseline=False)

    kinds: set[str] = set()
    for line in lines:
        result = results[ab1_declaration.cell_id(line)]
        nets: list[float] = []
        for symbol, trades in result.trades.items():
            nets.extend(m.trade_net(trades, costs[symbol]).tolist())
            kinds.update(trades["exitKind"].tolist())
        assert len(nets) > 0
        assert math.fsum(nets) / result.bars == pytest.approx(result.figure, rel=1e-12, abs=1e-15), line
    assert len(kinds) >= 2


def test_trade_net_pays_the_cost_of_a_side_twice_and_once_for_a_trade_marked_open() -> None:
    trades = pd.DataFrame(
        {
            "sign": [1.0, -1.0, 1.0],
            "entryPrice": [100.0, 100.0, 100.0],
            "exitPrice": [110.0, 90.0, 110.0],
            "exitKind": [t1_cells.KIND_TIME, t1_cells.KIND_STOP, t1_cells.KIND_END],
        }
    )

    out = m.trade_net(trades, 0.001)

    assert out == pytest.approx(
        [math.log(1.1) - 0.002, -math.log(0.9) - 0.002, math.log(1.1) - 0.001], rel=1e-12, abs=1e-15
    )


# 8. The artifacts


def art_lines() -> tuple[Any, ...]:
    return tuple(line for line in DRAW_LINES if line.exit == "s2tp4" or line.delay == 0)


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    mk = small_market(ARTIFACT_SEED)
    scored: list[m.Scored] = []
    for timeframe in TIMEFRAMES:
        lines = [line for line in art_lines() if line.timeframe == timeframe]
        found, _, _ = m.score_timeframe(mk.basis, mk.profiles[timeframe], timeframe, lines)
        scored.extend(found)
    run_dir = tmp_path_factory.mktemp("ab1-artifacts") / "run"
    report = m.write_artifacts(scored, mk.basis, run_dir)
    return {"market": mk, "scored": scored, "dir": run_dir, "report": report, "ids": [s.record_id for s in scored]}


def test_the_artifacts_round_trip_the_row_groups_are_in_the_planned_order_and_the_schemas_are_t1s(
    written: dict[str, Any],
) -> None:
    directory = written["dir"]

    assert sorted(p.name for p in directory.iterdir()) == sorted(m.ARTIFACT_FILES)
    assert m.TRADES_SCHEMA is t1_study.TRADES_SCHEMA and m.DAILY_SCHEMA is t1_study.DAILY_SCHEMA
    assert m._group_ids(pq.ParquetFile(directory / m.DAILY_FILE)) == written["ids"]
    ids_with_trades = m._group_ids(pq.ParquetFile(directory / m.TRADES_FILE))
    assert ids_with_trades == [r for r in written["ids"] if r in set(ids_with_trades)]
    assert written["report"].lines_checked == len(written["ids"])
    checked = m.check_files(
        written["market"].basis, written["ids"], directory / m.TRADES_FILE, directory / m.DAILY_FILE
    )
    assert checked == len(written["ids"])
    daily = pq.ParquetFile(directory / m.DAILY_FILE)
    assert daily.metadata.metadata[b"mark"] == b"SANDBOX, exploration, no claim"


def write_by_record(table: pa.Table, path: Path) -> None:
    """A table written as the study writes it: one row group per record id, in the order of first appearance."""
    ids = list(dict.fromkeys(table.column("recordId").to_pylist()))
    with pq.ParquetWriter(path, table.schema) as writer:
        for record_id in ids:
            writer.write_table(table.filter(pa.compute.equal(table.column("recordId"), record_id)))


def broken_files(written: dict[str, Any], tmp_path: Path, change: Any) -> tuple[Path, Path]:
    table = pq.read_table(written["dir"] / m.TRADES_FILE)
    frame = change(table.to_pandas())
    broken = tmp_path / "trades.parquet"
    write_by_record(pa.Table.from_pandas(frame, schema=m.TRADES_SCHEMA, preserve_index=False), broken)
    return broken, written["dir"] / m.DAILY_FILE


def first_row_of_line(frame: pd.DataFrame, fragment: str) -> int:
    return int(frame.index[frame["recordId"].str.contains(fragment)][0])


def set_cell(column: str, fragment: str, change: Any) -> Any:
    def apply(frame: pd.DataFrame) -> pd.DataFrame:
        row = first_row_of_line(frame, fragment)
        frame.loc[row, column] = change(frame.loc[row, column])
        return frame

    return apply


def drop_row(fragment: str) -> Any:
    def apply(frame: pd.DataFrame) -> pd.DataFrame:
        return frame.drop(index=first_row_of_line(frame, fragment)).reset_index(drop=True)

    return apply


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("an exit price", set_cell("exitPrice", "-4h-", lambda v: v * 1.01)),
        ("an entry price", set_cell("entryPrice", "-1h-", lambda v: v * 0.99)),
        ("a side", set_cell("sign", "-4h-", lambda v: -v)),
        ("an exit bar", set_cell("exitIdx", "-4h-", lambda v: v + 1)),
        ("a dropped trade", drop_row("-1h-")),
        ("a funding amount", set_cell("fundingPaid", "-1h-", lambda v: v + 0.001)),
        ("an entry time", set_cell("entryTime", "-4h-", lambda v: v + INTERVAL_MS["1h"])),
    ],
)
def test_a_deliberately_broken_trades_file_fails_the_check(
    written: dict[str, Any], tmp_path: Path, name: str, change: Any
) -> None:
    trades_path, daily_path = broken_files(written, tmp_path, change)

    with pytest.raises(m.ArtifactError):
        m.check_files(written["market"].basis, written["ids"], trades_path, daily_path)


def test_a_broken_daily_file_and_a_wrong_order_of_lines_fail_the_check(written: dict[str, Any], tmp_path: Path) -> None:
    daily = pq.read_table(written["dir"] / m.DAILY_FILE).to_pandas()
    row = first_row_of_line(daily, "-1h-")
    daily.loc[row, "net"] += 1e-6
    broken = tmp_path / "daily.parquet"
    write_by_record(pa.Table.from_pandas(daily, schema=m.DAILY_SCHEMA, preserve_index=False), broken)
    basis_of_market = written["market"].basis

    with pytest.raises(m.ArtifactError, match="net"):
        m.check_files(basis_of_market, written["ids"], written["dir"] / m.TRADES_FILE, broken)
    with pytest.raises(m.ArtifactError, match="order planned"):
        m.check_files(
            basis_of_market,
            written["ids"][::-1],
            written["dir"] / m.TRADES_FILE,
            written["dir"] / m.DAILY_FILE,
        )


def test_the_artifacts_are_written_once(written: dict[str, Any]) -> None:
    before = {name: hashlib.sha256((written["dir"] / name).read_bytes()).hexdigest() for name in m.ARTIFACT_FILES}

    with pytest.raises(m.ArtifactError, match="written once"):
        m.write_artifacts(written["scored"], written["market"].basis, written["dir"])

    after = {name: hashlib.sha256((written["dir"] / name).read_bytes()).hexdigest() for name in m.ARTIFACT_FILES}
    assert before == after
    assert sorted(p.name for p in written["dir"].iterdir()) == sorted(m.ARTIFACT_FILES)


def test_a_failure_while_writing_or_checking_leaves_no_artifact(
    written: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> int:
        raise m.ArtifactError("refused")

    monkeypatch.setattr(m, "check_files", refuse)

    with pytest.raises(m.ArtifactError, match="refused"):
        m.write_artifacts(written["scored"], written["market"].basis, tmp_path / "failed")

    assert list((tmp_path / "failed").iterdir()) == []


def test_the_trades_and_daily_tables_hold_the_columns_of_t1_and_the_signal_bar(written: dict[str, Any]) -> None:
    names = pq.read_schema(written["dir"] / m.TRADES_FILE).names

    assert names == t1_study.TRADES_SCHEMA.names
    assert "signalIdx" in names and not any("weight" in name.lower() for name in names)
    assert pq.read_schema(written["dir"] / m.DAILY_FILE).names == t1_study.DAILY_SCHEMA.names


# 9. The two views


def view_prep(seed: int, usable_share: float = 0.9) -> m.Prepared:
    frames = part1.walk_panel(seed, n=600)
    profiles = {
        symbol: part1.profile_arrays(seed + 3 + i, len(frame), usable_share)
        for i, (symbol, frame) in enumerate(frames.items())
    }
    return m.prepare(frames, "1h", part1.costs_of(frames), None, profiles_by_symbol=profiles)


def test_the_event_view_counts_are_the_counts_of_stage_0_for_the_same_bars() -> None:
    prep = view_prep(VIEW_SEED)

    rows = m.event_view(prep)

    assert [(row[0], row[1]) for row in rows] == [("1h", n) for n in ab1_signals.LOOKBACKS]
    for row in rows:
        n = row[1]
        pooled = ab1_stage0.pooled_event_counts(prep.signal_bars(), prep.step, n)
        assert row[2] == pooled["events"] > 0
        assert row[3] == pooled["flowUsable"]
        assert row[4] == pytest.approx(pooled["flowUsable"] / pooled["events"])
        assert row[5] == ("under 90%" if pooled["flowUsable"] * 100 < 90 * pooled["events"] else "")
        assert (row[6], row[8], row[10], row[12]) == (
            pooled["triggers"]["fp"],
            pooled["triggers"]["abs"],
            pooled["triggers"]["exh"],
            pooled["triggers"]["rt"],
        )
        # The mean poke share, by hand: the events of each coin at n, the bars of the entry's trigger, the finite g.
        events = {symbol: ab1_signals.events(bars, n) for symbol, bars in prep.signal_bars().items()}
        for kind, at in (("fp", 7), ("abs", 9), ("exh", 11)):
            states = ab1_signals.entry_states(f"{kind}{n}", prep.signal_bars(), prep.step)
            values = np.concatenate([events[s].g[st.long | st.short] for s, st in states.items()])
            values = values[np.isfinite(values)]
            if values.size:
                assert row[at] == pytest.approx(float(values.mean()), rel=1e-12)
            else:
                assert row[at] is None


def test_the_event_view_flags_a_flow_coverage_under_90_percent_and_leaves_a_covered_panel_unflagged() -> None:
    poor = m.event_view(view_prep(VIEW_SEED, usable_share=0.5))
    full = m.event_view(view_prep(VIEW_SEED, usable_share=1.0))

    assert all(row[5] == "under 90%" and 0.0 < row[4] < 0.9 for row in poor)
    assert all(row[5] == "" and row[4] == 1.0 for row in full)


def test_an_event_view_with_no_event_has_no_share_and_n_a_in_the_table() -> None:
    n = 120
    close = 100.0 * 1.001 ** np.arange(n)
    opens = np.concatenate(([100.0], close[:-1]))
    frame = pd.DataFrame(
        {
            "openTime": t1_synth.PANEL_START_MS + np.arange(n, dtype=np.int64) * INTERVAL_MS["1h"],
            "open": opens,
            "high": close * 1.0005,
            "low": opens * 0.9995,
            "close": close,
        }
    )
    frames = {"BTCUSDT": frame}
    prep = m.prepare(
        frames, "1h", part1.costs_of(frames), None, profiles_by_symbol={"BTCUSDT": part1.profile_arrays(37_716, n)}
    )

    rows = m.event_view(prep)

    assert all(row[2] == 0 and row[3] == 0 and row[4] is None and row[5] == "" for row in rows)
    assert all(row[7] is None and row[9] is None and row[11] is None for row in rows)
    text = m._event_view_section(rows)
    assert "n/a" in text


def test_the_event_view_needs_profiles_and_the_flow_view_needs_every_line_of_its_rows() -> None:
    frames = part1.walk_panel(VIEW_SEED, n=300)
    prep = m.prepare(frames, "1h", part1.costs_of(frames), None, profiles_by_symbol=None)

    with pytest.raises(ValueError, match="needs the profiles"):
        m.event_view(prep)
    with pytest.raises(ValueError, match="needs the line"):
        m.flow_view(prep, {})


def flow_case() -> tuple[m.Prepared, dict[str, Any]]:
    frames = part1.walk_panel(FLOW_SEED, n=600)
    profiles = part1.profiles_for(frames, FLOW_PROFILE_SEED)
    prep = m.prepare(frames, "1h", part1.costs_of(frames), None, profiles_by_symbol=profiles)
    lines = [
        Cell(f"{kind}10", exit_id, "1h", "f", 0) for kind in ("fp", "abs", "exh") for exit_id in ab1_declaration.EXITS
    ]
    return prep, m.score_prepared(prep, lines=lines, baseline=False)


def brute_n_ref(prep: m.Prepared, n: int, measure: str) -> dict[str, np.ndarray]:
    """The count of reference values at every event with the measure defined, -1 elsewhere, by brute force: the events
    of all the coins with the measure defined whose bar closed (open time plus a step) by the open of this bar."""
    events = {symbol: ab1_signals.events(bars, n) for symbol, bars in prep.signal_bars().items()}
    times = {symbol: bars.open_time for symbol, bars in prep.signal_bars().items()}
    defined = {}
    for symbol, ev in events.items():
        values = ev.r if measure == "abs" else ev.s
        defined[symbol] = (ev.up | ev.down) & np.isfinite(values)
    pool = np.concatenate([times[s][defined[s]] for s in events])
    out = {}
    for symbol in events:
        counts = np.full(len(times[symbol]), -1, dtype=np.int64)
        for t in np.flatnonzero(defined[symbol]):
            counts[t] = int((pool + prep.step <= times[symbol][t]).sum())
        out[symbol] = counts
    return out


def test_the_flow_view_subset_is_the_failed_push_trades_on_signal_bars_with_enough_reference_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ab1_signals, "LOOKBACKS", (10,))
    monkeypatch.setattr(ab1_signals, "M_REFERENCE", 60)
    prep, results = flow_case()

    rows = m.flow_view(prep, results)

    assert [(row[0], row[1], row[2]) for row in rows] == [("1h", 10, exit_id) for exit_id in ab1_declaration.EXITS]
    columns = {name: i for i, name in enumerate(m._FLOW_VIEW_HEADERS)}
    assert len(rows[0]) == len(m._FLOW_VIEW_HEADERS)
    all_subset = all_failed = 0
    for row in rows:
        exit_id = row[columns["exit"]]
        f = results[ab1_declaration.cell_id(Cell("fp10", exit_id, "1h", "f", 0))]
        a = results[ab1_declaration.cell_id(Cell("abs10", exit_id, "1h", "f", 0))]
        e = results[ab1_declaration.cell_id(Cell("exh10", exit_id, "1h", "f", 0))]
        counts = {
            kind: sum(len(trades) for trades in line.trades.values()) for kind, line in (("f", f), ("a", a), ("e", e))
        }
        assert (row[columns["fpTrades"]], row[columns["absTrades"]], row[columns["exhTrades"]]) == (
            counts["f"],
            counts["a"],
            counts["e"],
        )
        assert row[columns["fpFigure"]] == f.figure and row[columns["absFigure"]] == a.figure
        assert row[columns["absLessFpFigure"]] == a.figure - f.figure
        assert row[columns["exhLessFpTrades"]] == counts["e"] - counts["f"]
        for measure, kind, line, prefix in (("abs", "abs", a, "abs"), ("exh", "exh", e, "exh")):
            n_ref = brute_n_ref(prep, 10, measure)
            kept = 0
            nets: list[float] = []
            for symbol, trades in f.trades.items():
                if len(trades) == 0:
                    continue
                keep = n_ref[symbol][trades["signalIdx"].to_numpy(dtype=np.int64)] >= 60
                kept += int(keep.sum())
                nets.extend(m.trade_net(trades, prep.costs[symbol])[keep].tolist())
            assert row[columns[f"{prefix}SubsetTrades"]] == kept
            assert row[columns[f"{prefix}SubsetFigure"]] == pytest.approx(
                math.fsum(nets) / f.bars, rel=1e-12, abs=1e-15
            )
            assert row[columns[f"{prefix}LessSubsetFigure"]] == pytest.approx(
                line.figure - math.fsum(nets) / f.bars, rel=1e-12, abs=1e-15
            )
            assert row[columns[f"{prefix}LessSubsetTrades"]] == counts[kind[0]] - kept
            # The trades of the flow line sit on signal bars that have enough reference values.
            for symbol, trades in line.trades.items():
                if len(trades):
                    assert (n_ref[symbol][trades["signalIdx"].to_numpy(dtype=np.int64)] >= 60).all()
            if measure == "abs":
                all_subset += kept
        all_failed += counts["f"]
    # The cut is exercised: some trades of the failed push are left out of the subset and some are kept.
    assert 0 < all_subset < all_failed


def test_the_view_sections_say_what_they_are_and_that_nothing_in_them_decides() -> None:
    events = m._event_view_section([("1h", 20, 5, 4, 0.8, "under 90%", 3, 0.25, 2, None, 1, 0.5, 4)])
    flow = m._flow_view_section([("1h", 20, "t10", *([0.0001] * 18))])

    assert events.startswith("## Events and flow coverage")
    assert flow.startswith("## Flow entries against the price-only failed push")
    for text in (events, flow):
        assert "no view here decides anything" in text
        assert "not a cell" in text
        assert not re.search(r"\b(rank|ranks|ranked|ranking|best|top|winner|leaderboard)\b", text, re.IGNORECASE)
    assert "n/a" in events
    assert "subset" in flow and "`fp`'s own trades" in flow
    assert table_header(events) == list(m._EVENT_VIEW_HEADERS)
    assert table_header(flow) == list(m._FLOW_VIEW_HEADERS)


# 10. The run


def test_the_plan_is_the_192_lines_then_the_three_controls(done: dict[str, Any]) -> None:
    planned = done["planned"]

    assert [p.record_id for p in planned] == [*LINE_IDS, *CONTROL_IDS]
    assert [p.kind for p in planned] == ["trial"] * 192 + ["control"] * 3


def test_the_run_refuses_a_plan_that_is_not_the_declared_lines(
    world: dict[str, Any], done: dict[str, Any], settings: list[int]
) -> None:
    context = make_context(world, "bad-plan")

    with pytest.raises(ValueError, match="not the lines of the declaration"):
        m.run(context, done["planned"][::-1])

    assert not context.run_dir.exists() or not any(context.run_dir.glob("*"))


def test_every_planned_line_has_a_result_that_the_runner_accepts(
    done: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The run of the fixture drew 3 of each null under a lowered floor that ended with the fixture: lower it again for
    # this second validation, and show that the runner's real floor refuses a result with so few draws.
    with pytest.raises(runner.RunnerError, match="at least"):
        runner.validate_results(done["planned"], done["output"].results)
    monkeypatch.setattr(runner, "MIN_NULL_DRAWS", SMALL_DRAWS)
    runner.validate_results(done["planned"], done["output"].results)

    results = results_by_id(done["output"])
    assert list(results) == [*LINE_IDS, *CONTROL_IDS]
    assert len(results) == 195
    for record_id in LINE_IDS:
        (segment,) = results[record_id].segments
        assert segment.label == "perp"
        assert segment.null_name == "joint-block-shuffle"
        assert segment.observed == segment.net
        assert len(segment.null_draws) == SMALL_DRAWS
        assert segment.extra["pSign"] is not None and 0.0 < segment.extra["pSign"] <= 1.0
    for record_id in CONTROL_IDS:
        (segment,) = results[record_id].segments
        assert segment.observed is None and segment.null_draws is None and segment.null_name is None
        assert "pSign" not in segment.extra


def test_the_run_passes_exactly_the_seeds_of_its_settings_to_the_draws(done: dict[str, Any]) -> None:
    captured = done["captured"]

    assert done["settings"].module_seed == captured["seed"] == RUN_MODULE_SEED
    assert done["settings"].sign_seed == captured["sign_seed"] == RUN_SIGN_SEED
    assert captured["workers"] == 1
    assert done["asked"] == [ab1_declaration.CASE_SEED]
    assert set(captured["outcomes"]) == {(tf, null) for tf in TIMEFRAMES for null in (m.NULL_NAME, m.SIGN_NULL_NAME)}
    assert all(len(draws) == SMALL_DRAWS for draws in captured["outcomes"].values())


def test_the_artifacts_of_the_run_are_the_two_files_and_pass_the_check_on_the_files_of_the_world(
    done: dict[str, Any], basis: m.Basis
) -> None:
    assert sorted(p.name for p in done["dir"].iterdir()) == sorted(m.ARTIFACT_FILES)
    assert done["output"].artifacts == list(m.ARTIFACT_FILES)

    checked = m.check_files(basis, [*LINE_IDS, *CONTROL_IDS], done["dir"] / m.TRADES_FILE, done["dir"] / m.DAILY_FILE)

    assert checked == 195
    assert m._group_ids(pq.ParquetFile(done["dir"] / m.DAILY_FILE)) == [*LINE_IDS, *CONTROL_IDS]


def test_the_report_has_every_section_in_order_and_the_two_views_have_their_rows(done: dict[str, Any]) -> None:
    sections = done["output"].sections
    titles = [s.splitlines()[0] for s in sections]

    assert titles == [
        "## Declaration",
        "## Preflight",
        "## Cells",
        "## Controls",
        "## Per calendar year",
        "## Rolling 365-day windows",
        "## Skipped surrogate blocks (block shuffle only)",
        "## 1d funding view",
        "## Events and flow coverage",
        "## Flow entries against the price-only failed push",
        "## Notes",
        "## Artifacts",
    ]
    by_title = dict(zip(titles, sections, strict=True))
    event_rows = table_rows(by_title["## Events and flow coverage"])
    flow_rows = table_rows(by_title["## Flow entries against the price-only failed push"])
    assert [(r[0], r[1]) for r in event_rows] == [(tf, str(n)) for tf in TIMEFRAMES for n in ab1_signals.LOOKBACKS]
    assert [(r[0], r[1], r[2]) for r in flow_rows] == [
        (tf, str(n), exit_id) for tf in TIMEFRAMES for n in ab1_signals.LOOKBACKS for exit_id in ab1_declaration.EXITS
    ]
    assert all(len(row) == len(m._FLOW_VIEW_HEADERS) for row in flow_rows)
    assert all(len(row) == len(m._EVENT_VIEW_HEADERS) for row in event_rows)


def test_the_cell_table_lists_the_lines_in_the_order_of_the_declaration_and_ranks_nothing(done: dict[str, Any]) -> None:
    text = report_text(done["output"])
    cells = next(s for s in done["output"].sections if s.startswith("## Cells"))

    rows = [line.split("|")[1].strip() for line in cells.splitlines() if line.startswith("| ab1-")]
    assert rows == LINE_IDS
    assert not re.search(r"\b(rank|ranks|ranked|ranking|best|top|winner|leaderboard)\b", text, re.IGNORECASE)


def test_no_section_names_a_date_of_2025_or_later_outside_the_one_sentence_about_the_end_of_history(
    done: dict[str, Any],
) -> None:
    text = "\n".join(done["output"].sections).replace("on history before 2025-01-01", "")

    assert re.search(r"\b(202[5-9]|20[3-9]\d)-\d{2}-\d{2}\b", text) is None
    assert re.search(r"\b(202[5-9]|20[3-9]\d)-\d{2}-\d{2}\b", "\n".join(done["output"].sections)) is not None


def test_the_declaration_names_the_counts_the_seven_seeds_the_draws_and_the_stream_form(done: dict[str, Any]) -> None:
    declaration, digest = m.rebuild_declaration(done["context"].datasets)
    text = m._declaration_section(declaration, digest)

    for needle in (
        "96 cells",
        "192 trial lines",
        "3 controls",
        "195 charged",
        f"Declaration hash {digest}",
        str(declaration.module_seed),
        str(declaration.sign_seed),
        str(declaration.calibration_seed),
        str(declaration.case_seed),
        str(declaration.study_timing_seed),
        str(declaration.calibration_timing_seed),
        str(declaration.calibration_smoke_seed),
        f"Draws: {m.DRAWS} of the block shuffle",
        "[seed, 0, timeframe code, draw]",
        "Stage 0 removed no entry",
        ab1_declaration.BRIEF_SHA256,
        ab1_declaration.STAGE0_SHA256,
        ab1_declaration.STAGE0_VERDICT_SHA256,
    ):
        assert needle in text, needle
    assert "Draws: 200 of the block shuffle" in text and "200 of the sign flip" in text


def test_the_notes_hold_t1s_bullets_and_the_bullets_of_ab1() -> None:
    text = m._notes_section()

    for needle in (
        "none is a sealed read",
        "No table is ordered by a figure",
        "The surrogates rebuild open, high and low",
        "The profile travels with its bar",
        "mirrored",
        "market order at the next open after the bounce close",
        "selection and not a better price",
        "aggressive volume that did not move price",
        "not an order book",
        "A low beyond share is partly a small poke",
        "Nothing here is a claim.",
    ):
        assert needle in text, needle


def test_the_header_carries_the_label_the_cost_model_the_fingerprints_and_the_end_of_history(
    done: dict[str, Any],
) -> None:
    header = "\n".join(done["output"].header)

    assert "SANDBOX, exploration, no claim" in header
    assert "History ends 2025-01-01" in header
    assert "Cost model" in header
    for fingerprint in done["context"].datasets:
        assert fingerprint["sha256"] in header
    assert f"{SMALL_DRAWS} and {SMALL_DRAWS} draws for every trial line" in header
    declaration, digest = m.rebuild_declaration(done["context"].datasets)
    assert f"{m.DRAWS} and {m.SIGN_DRAWS} draws" in "\n".join(m._header(declaration, digest))


def test_a_second_run_in_the_same_folder_is_refused_and_leaves_the_artifacts_as_they_were(
    done: dict[str, Any], settings: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    cached_draws(monkeypatch, done)
    before = {name: hashlib.sha256((done["dir"] / name).read_bytes()).hexdigest() for name in m.ARTIFACT_FILES}

    with pytest.raises(m.ArtifactError, match="written once"):
        m.run(done["context"], done["planned"])

    after = {name: hashlib.sha256((done["dir"] / name).read_bytes()).hexdigest() for name in m.ARTIFACT_FILES}
    assert before == after
    assert sorted(p.name for p in done["dir"].iterdir()) == sorted(m.ARTIFACT_FILES)


def test_a_sigterm_while_the_artifacts_are_checked_unwinds_and_leaves_no_artifact(
    world: dict[str, Any], done: dict[str, Any], settings: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    cached_draws(monkeypatch, done)
    context = make_context(world, "terminated")
    planned = m.plan(context)

    def terminate(*args: Any, **kwargs: Any) -> int:
        os.kill(os.getpid(), signal.SIGTERM)
        raise AssertionError("the handler should have raised")

    monkeypatch.setattr(m, "check_files", terminate)
    previous = signal.getsignal(signal.SIGTERM)

    with pytest.raises(m.Terminated) as caught:
        m.run(context, planned)

    assert caught.value.code == 143
    assert signal.getsignal(signal.SIGTERM) == previous
    assert not any(context.run_dir.glob("*"))


@pytest.mark.parametrize("where", ["score_timeframe", "run_draws", "validate_results", "event_view", "flow_view"])
def test_a_failure_in_the_real_work_leaves_no_file(
    world: dict[str, Any], done: dict[str, Any], settings: list[int], monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    cached_draws(monkeypatch, done)
    context = make_context(world, f"fail-{where}")
    planned = m.plan(context)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"failed in {where}")

    monkeypatch.setattr(runner if where == "validate_results" else m, where, boom)

    with pytest.raises(RuntimeError, match=f"failed in {where}"):
        m.run(context, planned)

    assert not context.run_dir.exists() or not any(context.run_dir.glob("*"))


def test_a_failure_in_the_second_timeframe_leaves_no_file_and_stops_there(
    world: dict[str, Any], settings: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    context = make_context(world, "fail-second")
    planned = m.plan(context)
    real = m.score_timeframe
    calls: list[str] = []

    def second_fails(basis: Any, profiles: Any, timeframe: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(timeframe)
        if timeframe == "4h":
            raise RuntimeError("the second timeframe failed")
        return real(basis, profiles, timeframe, *args, **kwargs)

    monkeypatch.setattr(m, "score_timeframe", second_fails)

    with pytest.raises(RuntimeError, match="second timeframe"):
        m.run(context, planned)

    assert calls == ["1h", "4h"]
    assert not context.run_dir.exists() or not any(context.run_dir.glob("*"))


def test_no_real_data_work_happens_after_the_first_file_is_written(
    world: dict[str, Any], done: dict[str, Any], settings: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    cached_draws(monkeypatch, done)
    context = make_context(world, "order")
    planned = m.plan(context)
    events: list[str] = []

    def spy(owner: Any, name: str) -> None:
        original = getattr(owner, name)

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            events.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapped)

    for name in (
        "load_market",
        "score_timeframe",
        "event_view",
        "flow_view",
        "run_draws",
        "to_result",
        "_cell_table",
        "_year_table",
        "_rolling_table",
        "_usage_section",
        "_daily_view_section",
        "_event_view_section",
        "_flow_view_section",
        "_preflight_section",
        "_declaration_section",
        "check_line",
    ):
        spy(m, name)
    spy(runner, "validate_results")
    writer = pq.ParquetWriter

    class Spy(writer):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            events.append("FILE")
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(m.pq, "ParquetWriter", Spy)

    m.run(context, planned)

    first = events.index("FILE")
    after = events[first:]
    assert {"score_timeframe", "event_view", "flow_view", "to_result", "validate_results", "load_market"}.isdisjoint(
        after
    )
    assert "run_draws" not in after
    assert not {"_cell_table", "_year_table", "_rolling_table", "_declaration_section", "_event_view_section"} & set(
        after
    )
    assert events.count("FILE") == 2
    assert events.index("validate_results") < first
    assert "run_draws" in events[:first] and "score_timeframe" in events[:first]
    assert events.count("event_view") == events.count("flow_view") == 3
    # The line check ran before the first file (on the in-memory tables) and again after it (on the files read back).
    assert "check_line" in events[:first] and "check_line" in after


# 11. Timing and size


def test_the_size_projection_scales_each_timeframe_by_its_real_bars() -> None:
    total, lines = m.project_artifact_bytes(
        {"1h": 1_000, "4h": 500, "1d": 100}, {"1h": 41_350, "4h": 10_340, "1d": 1_720}
    )

    assert total == 10_000 + 5_000 + 1_000
    assert lines[-1] == "total: 0.000 GB (limit 20 GB)"
    with pytest.raises(ValueError, match="no bars"):
        m.project_artifact_bytes({"1h": 1, "4h": 1, "1d": 1}, {"1h": 0, "4h": 1, "1d": 1})


def test_the_timing_market_is_deterministic_in_its_seed_and_holds_one_profile_row_per_bar() -> None:
    first = m.timing_market(m.TIMING_MIN_DAYS, TIMING_SEED_C)
    again = m.timing_market(m.TIMING_MIN_DAYS, TIMING_SEED_C)
    other = m.timing_market(m.TIMING_MIN_DAYS, TIMING_SEED_B)

    frames, profiles, funding = first
    assert list(frames) == list(profiles) == list(TIMEFRAMES)
    for timeframe in TIMEFRAMES:
        assert list(frames[timeframe]) == list(m.SIGNAL_COINS) == list(profiles[timeframe])
        for symbol in m.SIGNAL_COINS:
            frame, profile = frames[timeframe][symbol], profiles[timeframe][symbol]
            assert profile.volume.shape == profile.taker.shape == (len(frame), ab1_profile.K)
            assert profile.usable.shape == profile.reason.shape == (len(frame),)
            assert (np.isnan(profile.volume).all(axis=1) == ~profile.usable).all()
            pd.testing.assert_frame_equal(frame, again[0][timeframe][symbol])
            assert same_array(profile.volume, again[1][timeframe][symbol].volume)
            assert same_array(profile.usable, again[1][timeframe][symbol].usable)
    assert not frames["1h"]["BTCUSDT"]["close"].equals(other[0]["1h"]["BTCUSDT"]["close"])
    assert len(frames["1h"]["BTCUSDT"]) == m.TIMING_MIN_DAYS * 24
    for symbol, rows in funding.items():
        assert list(rows.columns) == list(t1_bars.FUNDING_COLUMNS)
        assert len(rows) == 3 * m.TIMING_MIN_DAYS
        pd.testing.assert_frame_equal(rows, again[2][symbol])
        assert (rows["intervalHours"] == 8.0).all()
    assert not funding["BTCUSDT"]["rate"].equals(other[2]["BTCUSDT"]["rate"])
    # Every bar opens before the end of exploration.
    assert frames["1h"]["BTCUSDT"]["openTime"].iloc[-1] < m.EXPLORE_END_MS


def test_the_timing_market_refuses_a_panel_that_would_open_a_bar_at_or_after_the_end_of_exploration() -> None:
    days = (m.EXPLORE_END_MS - t1_synth.PANEL_START_MS) // (24 * INTERVAL_MS["1h"]) + 1

    with pytest.raises(ValueError, match="at or after"):
        m.timing_market(days, TIMING_SEED_C)


@pytest.fixture
def timing_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    """`main --timing` calls `run_timing` with a seed of this file and never with the registered default."""
    real = m.run_timing
    monkeypatch.setattr(m, "run_timing", lambda out, days, write: real(out, days, write, seed=TIMING_SEED))
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)


def test_timing_on_a_short_panel_prints_seconds_memory_and_projections_and_deletes_its_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], timing_seed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "timing"
    drawn_on: list[tuple[int, int]] = []
    real_draw = m.surrogate_draw

    def recording(inputs: Any, seed: int, sign_seed: int, task: Any) -> Any:
        drawn_on.append((seed, sign_seed))
        return real_draw(inputs, seed, sign_seed, task)

    monkeypatch.setattr(m, "surrogate_draw", recording)

    code = m.main(["--timing", "--out", str(out), "--days", str(m.TIMING_MIN_DAYS)])

    printed = capsys.readouterr().out
    assert code == 0
    assert list(out.iterdir()) == []
    assert "1 worker" in printed
    assert f"Draws use the seed {TIMING_SEED}, none of the registered seeds" in printed
    # Both nulls of every timeframe draw on the seed given. The next number is the calibration's timing seed in the
    # declaration (the two are neighbours there), so the timing never draws on `seed + 1`.
    assert drawn_on == [(TIMING_SEED, TIMING_SEED)] * 6
    assert ab1_declaration.CALIBRATION_TIMING_SEED == ab1_declaration.STUDY_TIMING_SEED + 1
    assert f"registered seeds {ab1_declaration.MODULE_SEED}, {ab1_declaration.SIGN_SEED}" in printed
    for timeframe in TIMEFRAMES:
        assert f"real pass {timeframe}" in printed and f"one draw {timeframe}" in printed
    for needle in (
        "line pass",
        "joint-block-shuffle",
        "joint-sign-flip",
        "profile arrays held per timeframe",
        "peak memory",
        "projection of 200 + 200 draws",
        "hours on 6 workers",
        "artifact size projection (trades.parquet and daily.parquet, 195 records)",
        "total:",
        "read-back check",
    ):
        assert needle in printed, needle
    # No figure of a line, no p and no record id of a line reaches the output.
    assert "ab1-" not in printed and "observed" not in printed and not re.search(r"\bp\s*=", printed)
    assert "STOP" not in printed


def test_timing_over_twelve_hours_or_over_the_size_limit_stops_and_says_the_lead_decides(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = m.run_timing
    monkeypatch.setattr(m, "TRIAL_LINES", VIEW_LINES)
    monkeypatch.setattr(m, "run_timing", lambda out, days, write: real(out, days, write, seed=TIMING_SEED_B))
    monkeypatch.setattr(m, "HOURS_LIMIT", 0.0)

    assert m.main(["--timing", "--out", str(tmp_path / "a"), "--days", str(m.TIMING_MIN_DAYS)]) == 1

    printed = capsys.readouterr().out
    assert "exceeds 0 hours on 6 cores" in printed and "Nothing starts until the research lead decides" in printed
    monkeypatch.setattr(m, "HOURS_LIMIT", 1e9)
    monkeypatch.setattr(m, "SIZE_LIMIT_BYTES", 1)

    assert m.main(["--timing", "--out", str(tmp_path / "b"), "--days", str(m.TIMING_MIN_DAYS)]) == 1

    printed = capsys.readouterr().out
    assert "exceeds 0 GB" in printed and "Nothing starts until the research lead decides" in printed


@pytest.mark.parametrize(
    "arguments",
    [
        ["--timing"],
        ["--preflight"],
        [],
        ["--preflight", "--timing", "--out", "x"],
        ["--preflight", "--config", "x", "--out", "x"],
        ["--timing", "--out", "x", "--config", "x"],
        ["--timing", "--out", "x", "--days", "10"],
        ["--timing", "--out", "x", "--days", "many"],
    ],
)
def test_bad_arguments_are_refused_with_exit_2_and_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], timing_seed: None, arguments: list[str]
) -> None:
    arguments = [str(tmp_path / "x") if a == "x" else a for a in arguments]

    assert m.main(arguments) == 2

    err = capsys.readouterr().err
    assert err.startswith("bad input: ") and len(err.strip().splitlines()) == 1


def test_timing_refuses_a_panel_that_ends_after_the_history(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], timing_seed: None
) -> None:
    assert m.main(["--timing", "--out", str(tmp_path / "x"), "--days", "2000"]) == 2

    err = capsys.readouterr().err
    assert "bad input" in err and "the panel ends before" in err


def test_timing_refuses_a_folder_that_is_not_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], timing_seed: None
) -> None:
    (tmp_path / "keep").write_text("x")

    assert m.main(["--timing", "--out", str(tmp_path), "--days", str(m.TIMING_MIN_DAYS)]) == 2

    assert "empty folder" in capsys.readouterr().err
    assert (tmp_path / "keep").read_text() == "x"


@pytest.mark.parametrize("arguments", [["--preflight", "--config", "x"], ["--timing", "--out", "x"]])
def test_an_artifact_consistency_failure_has_its_own_message_without_a_value_and_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    def fail(*args: Any, **kwargs: Any) -> int:
        raise m.ArtifactError("the net of ab1-x is 0.123456 and not 0.654321")

    monkeypatch.setattr(m, "run_preflight", fail)
    monkeypatch.setattr(m, "run_timing", fail)
    arguments = [str(tmp_path / "x") if a == "x" else a for a in arguments]

    assert m.main(arguments) == 2

    err = capsys.readouterr().err
    assert err.strip() == "artifact consistency check failed"
    assert "0.123456" not in err and "bad input" not in err


def test_a_config_error_is_still_a_bad_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> int:
        raise m.ConfigError("config keys: missing")

    monkeypatch.setattr(m, "run_preflight", fail)

    assert m.main(["--preflight", "--config", str(tmp_path / "x")]) == 2
    assert "bad input: config keys: missing" in capsys.readouterr().err


# 12. Seeds


FORBIDDEN_NAMES = frozenset(
    {
        "MODULE_SEED",
        "SIGN_SEED",
        "CALIBRATION_SEED",
        "CASE_SEED",
        "STUDY_TIMING_SEED",
        "CALIBRATION_TIMING_SEED",
        "CALIBRATION_SMOKE_SEED",
    }
)
# The calls whose arguments are seeds: the generators and the draws, and the helpers of this file that seed a generator.
DRAWING_CALLS = frozenset(
    {
        "default_rng",
        "draw_stream",
        "surrogate_draw",
        "run_draws",
        "surrogate_frames",
        "run_timing",
        "timing_market",
        "small_market",
        "view_prep",
        "run_minutes",
        "walk_panel",
        "walk_frame",
        "profile_arrays",
        "profiles_for",
    }
)


def seed_problems(source: str, low: int | None, high: int | None) -> list[str]:
    """What the source names inside a call that draws: a registered seed name or an integer of 1,000 or more. When
    `low` and `high` are given, an integer of 1,000 or more must lie between them. A module-level integer constant that
    is used as an argument is resolved to its value."""
    tree = ast.parse(source)
    constants = {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
        and type(node.value.value) is int
    }
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    problems: list[str] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "attr", getattr(call.func, "id", ""))
        if name not in DRAWING_CALLS:
            continue
        for node in [*call.args, *(keyword.value for keyword in call.keywords)]:
            for sub in ast.walk(node):
                value: int | None = None
                if isinstance(sub, ast.Attribute) and sub.attr in FORBIDDEN_NAMES:
                    problems.append(f"line {sub.lineno}: {sub.attr} in a call of {name}")
                if isinstance(sub, ast.Name):
                    if sub.id in FORBIDDEN_NAMES:
                        problems.append(f"line {sub.lineno}: {sub.id} in a call of {name}")
                    value = constants.get(sub.id)
                if isinstance(sub, ast.Constant) and type(sub.value) is int:
                    value = sub.value
                if value is None or value < 1_000:
                    continue
                if value in forbidden:
                    problems.append(f"line {sub.lineno}: a registered seed in a call of {name}")
                elif low is not None and high is not None and not low <= value <= high:
                    problems.append(f"line {sub.lineno}: {value} is outside the seeds of the file, in a call of {name}")
    return problems


def test_the_module_names_no_registered_seed_inside_a_call_that_draws_and_holds_no_seed_literal() -> None:
    source = Path(m.__file__).read_text(encoding="utf-8")
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)

    assert seed_problems(source, None, None) == []
    literals = {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }
    assert literals.isdisjoint(forbidden)
    # The one default that names a seed is the study timing seed of the declaration, in the signature of run_timing.
    assert inspect.signature(m.run_timing).parameters["seed"].default == ab1_declaration.STUDY_TIMING_SEED


def test_this_file_draws_on_its_own_seeds_only() -> None:
    source = Path(__file__).read_text(encoding="utf-8")
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)

    assert seed_problems(source, 37_700, 37_799) == []
    literals = {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }
    assert literals.isdisjoint(forbidden)
    # The scan itself sees a planted breach.
    assert seed_problems("np.random.default_rng(ab1_declaration.MODULE_SEED)", 37_700, 37_799) != []
    assert seed_problems("m.run_timing(out, 30, print, seed=515181)", 37_700, 37_799) != []
    assert seed_problems("m.run_draws(inputs, 38_000, 37_701, 1)", 37_700, 37_799) != []
    assert seed_problems("SEED = 37_701\nnp.random.default_rng([SEED, 0])", 37_700, 37_799) == []


def test_the_run_takes_the_seeds_of_the_draws_from_its_settings_and_names_no_seed_constant() -> None:
    run_source = inspect.getsource(m._run)

    assert "settings.module_seed, settings.sign_seed" in run_source
    assert "MODULE_SEED" not in run_source and "SIGN_SEED" not in run_source
