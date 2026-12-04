"""Tests for sandbox.studies.t1_time_series, part 2: the nulls, the results, the artifacts, the report and the timing.

Synthetic data only: ten coins of seeded hourly bars in fake pull folders in `tmp_path`. The registered study draws 200
block-shuffle and 200 sign-flip surrogates for every one of its 672 lines. Here a module-level fixture cuts the grid to
12 lines and the draws to 4 of each null through the module constants `TRIAL_LINES`, `DRAWS` and `SIGN_DRAWS` (the
registered run never changes them: no config key reaches them, which a test pins), so that a whole run takes seconds.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import signal
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_t1_bars as bt
import test_sandbox_t1_study as st

from r4 import stats as r4_stats
from sandbox import runner, t1_bars, t1_cells, t1_declaration, t1_signals
from sandbox.bars import INTERVAL_MS
from sandbox.studies import t1_time_series as m
from sandbox.surrogates import BLOCK_BARS, joint_sign_surrogates, joint_surrogates
from sandbox.t1_declaration import Cell

# The registered values, read before any fixture replaces them.
REGISTERED = {"draws": m.DRAWS, "sign_draws": m.SIGN_DRAWS, "lines": len(m.TRIAL_LINES)}
TIMEFRAMES = ("1h", "4h", "1d")
DAY = 86_400_000
SMALL_DRAWS = 4
# Four lines on each timeframe: an intrabar exit, a signal exit that flips, a time stop and a trail, both delay arms,
# and at 1d a line that cannot make a trade (`ma10-50` needs 50 bars and the fixture holds 44 days).
LINES = tuple(
    line
    for tf in TIMEFRAMES
    for line in (
        Cell("don20", "s2tp4", tf, "f", 0),
        Cell("ma10-50", "sig", tf, "f", 1) if tf == "1d" else Cell("zs20-2", "s2sig", tf, "f", 1),
        Cell("tsm30", "t10", tf, "f", 0),
        Cell("rsi14-30", "tr2", tf, "f", 1),
    )
)
LINE_IDS = [t1_declaration.cell_id(line) for line in LINES]
CONTROL_IDS = list(t1_declaration.control_ids())


# 1. A world of ten coins, cut to 12 lines and 4 draws


@pytest.fixture(scope="module")
def cut() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(m, "MIN_COIN_BARS", 20)
        mp.setattr(m, "TRIAL_LINES", LINES)
        mp.setattr(m, "DRAWS", SMALL_DRAWS)
        mp.setattr(m, "SIGN_DRAWS", SMALL_DRAWS)
        mp.setattr(runner, "MIN_NULL_DRAWS", SMALL_DRAWS)
        mp.delenv(m.WORKERS_ENV, raising=False)
        yield


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory, cut: None) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("t1-draws")
    perp = {s: bt.hourly(30 + i, 10.0 * (i + 1), bt.COUNT) for i, s in enumerate(m.SIGNAL_COINS)}
    return {"paths": bt.make_world(root, perp), "root": root}


def make_context(world: dict[str, Any], name: str) -> runner.Context:
    return st.context_of(st.config_of(world["paths"]), world["root"] / name)


def run_once(world: dict[str, Any], name: str) -> tuple[runner.Context, list[runner.Planned], runner.StudyOutput]:
    context = make_context(world, name)
    planned = m.plan(context)
    return context, planned, m.run(context, planned)


@pytest.fixture(scope="module")
def done(world: dict[str, Any]) -> dict[str, Any]:
    """The whole study once, with one worker: its context, plan, output and the run folder."""
    context, planned, output = run_once(world, "run-one")
    return {"context": context, "planned": planned, "output": output, "dir": context.run_dir}


@pytest.fixture(scope="module")
def basis(world: dict[str, Any]) -> m.Basis:
    market = m.load_market(world["paths"])
    return m.Basis(
        frames={tf: m.bars_of(market, tf) for tf in TIMEFRAMES},
        funding={symbol: coin.funding for symbol, coin in market.items()},
        costs={symbol: m.cost_of(symbol) for symbol in market},
    )


def results_by_id(output: runner.StudyOutput) -> dict[str, runner.Result]:
    return {result.record_id: result for result in output.results}


# 2. The constants and the grid


def test_the_registered_grid_and_draw_counts_are_the_declared_ones() -> None:
    assert REGISTERED == {"draws": 200, "sign_draws": 200, "lines": 672}
    assert m.NULL_NAME == "joint-block-shuffle"
    assert m.SIGN_NULL_NAME == "joint-sign-flip"
    assert m.TIMEFRAME_CODES == {"1h": 0, "4h": 1, "1d": 2}
    assert m.ERA_CODE_PERP == 0
    assert m.SKIPPED_BLOCKS_FLAG == 0.25
    assert (m.CONSISTENCY_REL_TOL, m.CONSISTENCY_ABS_TOL) == (1e-9, 1e-15)


def test_no_config_key_reaches_the_grid_the_draws_or_the_workers() -> None:
    assert m.CONFIG_KEYS == ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
    for key in ("draws", "sign_draws", "lines", "workers", "trial_lines"):
        assert key not in m.CONFIG_KEYS


def test_the_plan_of_the_cut_grid_is_its_lines_then_the_three_controls(world: dict[str, Any]) -> None:
    planned = m.plan(make_context(world, "plan-only"))

    assert [p.record_id for p in planned] == [*LINE_IDS, *CONTROL_IDS]
    assert [p.kind for p in planned] == ["trial"] * 12 + ["control"] * 3


def test_the_run_refuses_a_plan_that_is_not_the_declared_lines(world: dict[str, Any]) -> None:
    context = make_context(world, "bad-plan")
    planned = m.plan(context)

    with pytest.raises(ValueError, match="not the lines of the declaration"):
        m.run(context, planned[::-1])
    assert not any(context.run_dir.glob("*")) if context.run_dir.exists() else True


# 3. The draws


@pytest.mark.parametrize("timeframe", TIMEFRAMES)
@pytest.mark.parametrize("draw", [0, 3])
def test_the_draws_use_the_named_seed_streams(basis: m.Basis, timeframe: str, draw: int) -> None:
    code = {"1h": 0, "4h": 1, "1d": 2}[timeframe]
    block_len = {"1h": 24, "4h": 6, "1d": 5}[timeframe]
    step = INTERVAL_MS[timeframe]
    bars = basis.frames[timeframe]

    block, skipped = m.surrogate_frames(bars, m.DrawTask(timeframe, m.NULL_NAME, draw), 20261220, 20261221)
    sign, none = m.surrogate_frames(bars, m.DrawTask(timeframe, m.SIGN_NULL_NAME, draw), 20261220, 20261221)

    # Re-derived with the literal numbers of the brief's "Seeds" bullet: [seed, era 0, timeframe code, draw].
    again, usage = joint_surrogates(dict(bars), step, block_len, np.random.default_rng([20261220, 0, code, draw]))
    signed = joint_sign_surrogates(dict(bars), step, np.random.default_rng([20261221, 0, code, draw]))
    assert BLOCK_BARS[timeframe] == block_len
    assert set(block) == set(again) == set(m.SIGNAL_COINS)
    for symbol in again:
        pd.testing.assert_frame_equal(block[symbol], again[symbol])
        pd.testing.assert_frame_equal(sign[symbol], signed[symbol])
        assert skipped[symbol] == 1.0 - usage[symbol].blocks_used / usage[symbol].blocks_total
    assert none == {}
    assert m.draw_stream(20261220, timeframe, draw) == [20261220, 0, code, draw]
    # Another draw number, another null and another seed each give other bars.
    other = m.surrogate_frames(bars, m.DrawTask(timeframe, m.NULL_NAME, draw + 1), 20261220, 20261221)[0]
    assert not block["BTCUSDT"]["close"].equals(other["BTCUSDT"]["close"])
    assert not block["BTCUSDT"]["close"].equals(sign["BTCUSDT"]["close"])


def test_a_draw_re_runs_the_indicators_the_unit_the_entries_and_the_exits_on_the_surrogate_bars(basis: m.Basis) -> None:
    timeframe = "4h"
    task = m.DrawTask(timeframe, m.NULL_NAME, 1)
    inputs = m.draw_inputs(basis.frames, basis.costs, LINES)
    drawn = m.surrogate_draw(inputs, 20261220, 20261221, task)
    frames, _ = m.surrogate_frames(basis.frames[timeframe], task, 20261220, 20261221)

    assert set(drawn.figures) == {t1_declaration.cell_id(line) for line in LINES if line.timeframe == timeframe}
    for line in (line for line in LINES if line.timeframe == timeframe):
        net_sum = 0.0
        bars = 0
        for symbol, frame in frames.items():
            # From the lowest level, on the surrogate frame alone, without the study's helpers.
            o, h, low, c = (frame[k].to_numpy(dtype=np.float64) for k in ("open", "high", "low", "close"))
            unit = t1_signals.unit(h, low, c)
            state = t1_signals.with_unit(t1_signals.entry_state(line.entry, h, low, c), unit)
            fresh_long, fresh_short = t1_signals.fresh(state)
            run = t1_cells.run_cell(
                o,
                h,
                low,
                c,
                unit,
                state,
                fresh_long,
                fresh_short,
                t1_cells.exit_rule(line.exit),
                line.delay,
                basis.costs[symbol],
                flip=t1_cells.flips(line.entry),
            )
            net_sum += float((t1_cells.log_returns(run) - run.cost).sum())
            bars += len(frame)
        assert drawn.figures[t1_declaration.cell_id(line)] == pytest.approx(net_sum / bars, rel=1e-9, abs=1e-15)
    # The surrogate is not the real series: the real pass gives other figures for the same lines.
    real = m.score_real(
        basis.frames[timeframe],
        timeframe,
        basis.costs,
        None,
        lines=[line for line in LINES if line.timeframe == timeframe],
        baseline=False,
    )
    assert {k: v.figure for k, v in real.items()} != drawn.figures


def test_the_worker_count_changes_no_draw_and_no_figure(
    world: dict[str, Any], basis: m.Basis, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = m.draw_inputs(basis.frames, basis.costs, LINES)

    one = m.run_draws(inputs, 20261220, 20261221, 1)
    two = m.run_draws(inputs, 20261220, 20261221, 2)

    assert one.keys() == two.keys() == {(tf, null) for tf in TIMEFRAMES for null in (m.NULL_NAME, m.SIGN_NULL_NAME)}
    for key in one:
        assert len(one[key]) == len(two[key]) == SMALL_DRAWS
        for a, b in zip(one[key], two[key], strict=True):
            assert a.figures == b.figures  # bit for bit: dict equality compares floats exactly
            assert a.skipped == b.skipped
    # The whole study: one and two workers give the same null draws, p and pSign for every line.
    context_one, planned_one, out_one = run_once(world, "workers-1")
    monkeypatch.setenv(m.WORKERS_ENV, "2")
    context_two, planned_two, out_two = run_once(world, "workers-2")
    a, b = results_by_id(out_one), results_by_id(out_two)
    assert a.keys() == b.keys()
    for record_id in a:
        for seg_a, seg_b in zip(a[record_id].segments, b[record_id].segments, strict=True):
            assert seg_a.observed == seg_b.observed
            assert seg_a.extra == seg_b.extra
            if seg_a.null_draws is not None:
                assert np.array_equal(seg_a.null_draws, seg_b.null_draws)
    for name in m.ARTIFACT_FILES:
        assert (context_one.run_dir / name).read_bytes() == (context_two.run_dir / name).read_bytes()


@pytest.mark.parametrize("null", [m.NULL_NAME, m.SIGN_NULL_NAME])
@pytest.mark.parametrize("timeframe", TIMEFRAMES)
def test_a_draw_scores_the_coins_in_the_order_of_the_real_pass_bit_for_bit(
    basis: m.Basis, monkeypatch: pytest.MonkeyPatch, timeframe: str, null: str
) -> None:
    task = m.DrawTask(timeframe, null, 2)
    inputs = m.draw_inputs(basis.frames, basis.costs, LINES)
    assert list(basis.frames[timeframe]) == list(m.SIGNAL_COINS) != sorted(m.SIGNAL_COINS)
    frames, _ = m.surrogate_frames(basis.frames[timeframe], task, 20261220, 20261221)
    assert list(frames) == sorted(m.SIGNAL_COINS)
    seen: list[list[str]] = []
    original = m.score_real

    def spy(bars: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(list(bars))
        return original(bars, *args, **kwargs)

    monkeypatch.setattr(m, "score_real", spy)
    drawn = m.surrogate_draw(inputs, 20261220, 20261221, task)

    # The coins reach the scoring in the order of the bars, as in the real pass.
    assert seen == [list(m.SIGNAL_COINS)]
    in_real_order = {symbol: frames[symbol] for symbol in basis.frames[timeframe]}
    expected = original(
        in_real_order,
        timeframe,
        basis.costs,
        None,
        lines=[line for line in LINES if line.timeframe == timeframe],
        baseline=False,
    )
    assert drawn.figures == {record_id: float(result.figure) for record_id, result in expected.items()}


def test_draw_tasks_cover_every_timeframe_and_null_in_draw_order() -> None:
    tasks = m.draw_tasks()

    assert len(tasks) == 3 * 2 * SMALL_DRAWS
    assert tasks[0] == m.DrawTask("1h", m.NULL_NAME, 0)
    assert tasks[SMALL_DRAWS] == m.DrawTask("1h", m.SIGN_NULL_NAME, 0)
    assert tasks[-1] == m.DrawTask("1d", m.SIGN_NULL_NAME, SMALL_DRAWS - 1)


def test_an_unknown_null_is_refused(basis: m.Basis) -> None:
    with pytest.raises(ValueError, match="unknown null"):
        m.surrogate_frames(basis.frames["1h"], m.DrawTask("1h", "other", 0), 1, 2)


def test_a_draw_whose_figure_is_not_finite_is_an_error_and_not_a_missing_value(
    basis: m.Basis, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = m.score_real

    def broken(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        first = next(iter(out.values()))
        object.__setattr__(first, "figure", float("nan"))
        return out

    monkeypatch.setattr(m, "score_real", broken)
    inputs = m.draw_inputs(basis.frames, basis.costs, LINES)

    with pytest.raises(ValueError, match="not finite"):
        m.surrogate_draw(inputs, 1, 2, m.DrawTask("1h", m.NULL_NAME, 0))


def test_a_coin_with_a_gap_skips_blocks_and_only_it(basis: m.Basis) -> None:
    frames = dict(basis.frames["1h"])
    gapped = frames["BTCUSDT"]
    frames["BTCUSDT"] = pd.concat([gapped.iloc[:300], gapped.iloc[400:]], ignore_index=True)

    _, skipped = m.surrogate_frames(frames, m.DrawTask("1h", m.NULL_NAME, 0), 20261220, 20261221)

    assert skipped["BTCUSDT"] > 0.0
    assert all(skipped[s] == 0.0 for s in skipped if s != "BTCUSDT")


def test_the_skipped_share_is_flagged_only_above_a_quarter() -> None:
    def draw(a: float, b: float) -> m.DrawResult:
        return m.DrawResult(figures={}, skipped={"AAA": a, "BBB": b})

    outcomes = {
        ("1h", m.NULL_NAME): [draw(0.30, 0.25), draw(0.30, 0.25)],
        ("4h", m.NULL_NAME): [draw(0.0, 0.26), draw(0.0, 0.27)],
        ("1d", m.NULL_NAME): [draw(0.0, 0.0)],
    }

    usage = m.skipped_shares(outcomes)

    flagged = {(r.timeframe, r.symbol): bool(r.flagged) for r in usage.itertuples()}
    assert flagged == {
        ("1h", "AAA"): True,
        ("1h", "BBB"): False,
        ("4h", "AAA"): False,
        ("4h", "BBB"): True,
        ("1d", "AAA"): False,
        ("1d", "BBB"): False,
    }
    text = m._usage_section(usage)
    assert "Flagged: AAA at 1h, BBB at 4h." in text


# 4. The results for the runner


def test_every_planned_line_has_a_result_that_the_runner_accepts(done: dict[str, Any]) -> None:
    runner.validate_results(done["planned"], done["output"].results)

    results = results_by_id(done["output"])
    assert list(results) == [*LINE_IDS, *CONTROL_IDS]
    for record_id in LINE_IDS:
        (segment,) = results[record_id].segments
        assert segment.label == "perp"
        assert segment.null_name == "joint-block-shuffle"
        assert segment.observed == segment.net
        assert len(segment.null_draws) == SMALL_DRAWS
    for record_id in CONTROL_IDS:
        (segment,) = results[record_id].segments
        assert segment.observed is None and segment.null_draws is None and segment.null_name is None
        assert segment.net is not None and segment.gross is not None
        assert "pSign" not in segment.extra


def test_the_p_of_a_line_is_the_runners_p_and_the_engines_p(done: dict[str, Any]) -> None:
    for result in results_by_id(done["output"]).values():
        (segment,) = result.segments
        if segment.observed is None:
            continue
        draws = np.asarray(segment.null_draws, dtype=np.float64)
        expected = (1 + int((draws >= segment.observed).sum())) / (1 + len(draws))
        assert runner._segment_to_figure(segment)["p"] == expected == r4_stats.p_value(segment.observed, draws)


def test_every_trial_line_has_a_finite_p_sign_from_the_sign_draws_and_not_the_tested_null(
    done: dict[str, Any], basis: m.Basis
) -> None:
    seeds = (20261220, 20261221)
    inputs = m.draw_inputs(basis.frames, basis.costs, LINES)
    sign_by_line: dict[str, list[float]] = {record_id: [] for record_id in LINE_IDS}
    block_by_line: dict[str, list[float]] = {record_id: [] for record_id in LINE_IDS}
    for timeframe in TIMEFRAMES:
        for draw in range(SMALL_DRAWS):
            for null, store in ((m.SIGN_NULL_NAME, sign_by_line), (m.NULL_NAME, block_by_line)):
                drawn = m.surrogate_draw(inputs, *seeds, m.DrawTask(timeframe, null, draw))
                for record_id, value in drawn.figures.items():
                    store[record_id].append(value)

    for record_id, result in results_by_id(done["output"]).items():
        (segment,) = result.segments
        if record_id in CONTROL_IDS:
            continue
        p_sign = segment.extra["pSign"]
        assert p_sign is not None and math.isfinite(p_sign) and 0.0 < p_sign <= 1.0
        assert p_sign == r4_stats.p_value(segment.observed, sign_by_line[record_id])
        assert list(segment.null_draws) == block_by_line[record_id]


def test_the_extras_hold_the_exit_mix_and_the_views_of_the_brief(done: dict[str, Any]) -> None:
    results = results_by_id(done["output"])
    for record_id in LINE_IDS:
        extra = results[record_id].segments[0].extra
        for key in (
            "trades",
            "openAtEndShare",
            "meanNetPerTrade",
            "longNetPerBar",
            "shortNetPerBar",
            "meanHoldBars",
            "stopPenaltyNetPerBar",
            "netWithCoveredFundingPerBar",
            "pSign",
            *(f"exitShare_{kind}" for kind in t1_cells.EXIT_KINDS),
        ):
            assert key in extra, (record_id, key)
        assert all(v is None or math.isfinite(v) for v in extra.values())
        assert ("exitBarSettlements" in extra) == record_id.endswith("-1d-f-d0") or record_id.endswith("-1d-f-d1")


def test_the_flat_line_has_a_zero_figure_no_trade_and_a_p_from_its_flat_draws(done: dict[str, Any]) -> None:
    flat_id = t1_declaration.cell_id(Cell("ma10-50", "sig", "1d", "f", 1))
    (segment,) = results_by_id(done["output"])[flat_id].segments

    assert segment.observed == 0.0
    assert segment.extra["trades"] == 0.0
    assert list(segment.null_draws) == [0.0] * SMALL_DRAWS
    assert segment.extra["pSign"] == 1.0


def test_a_trial_line_that_ends_open_pays_one_side_and_the_baseline_pays_both(done: dict[str, Any]) -> None:
    trades = pq.read_table(done["dir"] / m.TRADES_FILE).to_pandas()
    cost = {s: m.cost_of(s) for s in m.SIGNAL_COINS}

    for record_id in (*LINE_IDS, *CONTROL_IDS):
        of_line = trades[(trades["recordId"] == record_id) & (trades["exitKind"] == "end")]
        paid = 2.0 if record_id in CONTROL_IDS else 1.0
        for row in of_line.itertuples():
            assert row.net == pytest.approx(row.gross - paid * cost[row.symbol], abs=1e-15)
    assert (trades[trades["recordId"].isin(CONTROL_IDS)]["exitKind"] == "end").any()
    assert (trades[trades["recordId"].isin(LINE_IDS)]["exitKind"] == "end").any()


# 5. The artifacts


def test_the_artifacts_are_the_two_files_one_row_group_per_line_and_no_partial_file(done: dict[str, Any]) -> None:
    assert sorted(p.name for p in done["dir"].iterdir()) == sorted(m.ARTIFACT_FILES)
    assert done["output"].artifacts == list(m.ARTIFACT_FILES)

    daily = pq.ParquetFile(done["dir"] / m.DAILY_FILE)
    trades = pq.ParquetFile(done["dir"] / m.TRADES_FILE)
    assert daily.schema_arrow.names == m.DAILY_SCHEMA.names
    assert trades.schema_arrow.names == m.TRADES_SCHEMA.names
    assert m._group_ids(daily) == [*LINE_IDS, *CONTROL_IDS]
    ids_with_trades = m._group_ids(trades)
    assert ids_with_trades == [r for r in [*LINE_IDS, *CONTROL_IDS] if r in set(ids_with_trades)]
    flat_id = t1_declaration.cell_id(Cell("ma10-50", "sig", "1d", "f", 1))
    assert flat_id not in ids_with_trades  # a line with no trade has no row group of trades
    assert flat_id in m._group_ids(daily)  # and still has its flat days
    assert daily.metadata.metadata[b"mark"] == b"SANDBOX, exploration, no claim"


def test_the_trades_table_has_the_columns_of_m1_and_the_additions_and_no_weight(done: dict[str, Any]) -> None:
    names = pq.read_schema(done["dir"] / m.TRADES_FILE).names
    m1 = [
        "recordId", "era", "timeframe", "symbol", "sign", "signalIdx", "exitSignalIdx", "entryIdx", "exitIdx",
        "entryTime", "exitTime", "entryPrice", "exitPrice", "gross", "markedOpen", "year", "net", "fundingPaid",
        "covered", "atIntervalChange",
    ]  # fmt: skip
    additions = ["unit", "exitKind", "intrabar", "stopLevel", "targetLevel"]
    assert names == [*m1, *additions]
    assert not any("weight" in name.lower() for name in names)
    assert pq.read_schema(done["dir"] / m.DAILY_FILE).names == [
        "recordId", "era", "timeframe", "symbol", "day", "bars", "gross", "cost", "net", "longNet", "shortNet",
    ]  # fmt: skip


def test_the_exit_columns_follow_the_brief(done: dict[str, Any]) -> None:
    trades = pq.read_table(done["dir"] / m.TRADES_FILE).to_pandas()
    delay = trades["recordId"].map(lambda r: m.traits_of(r).delay)

    signal_exit = trades["exitKind"] == "signal"
    assert signal_exit.any()
    assert (
        trades.loc[signal_exit, "exitSignalIdx"] == trades.loc[signal_exit, "exitIdx"] - 1 - delay[signal_exit]
    ).all()
    assert (trades.loc[~signal_exit, "exitSignalIdx"] == -1).all()
    assert set(trades["exitKind"]) <= set(t1_cells.EXIT_KINDS)
    assert (trades["intrabar"] == trades["exitKind"].isin(["stop", "target", "trail"])).all()
    # A stop and a target exist only on the exits that have them: the others hold a null, not a number.
    time_stop = trades["recordId"].str.contains("-t10-")
    assert time_stop.any() and trades.loc[time_stop, "stopLevel"].isna().all()
    assert trades.loc[time_stop, "targetLevel"].isna().all()
    with_target = trades["recordId"].str.contains("-s2tp4-")
    assert with_target.any() and trades.loc[with_target, "targetLevel"].notna().all()
    assert trades.loc[with_target, "stopLevel"].notna().all()
    assert (trades["era"] == "perp").all()
    assert trades["unit"].notna().sum() == (~trades["recordId"].isin(CONTROL_IDS)).sum() > 0


def test_the_daily_table_holds_every_coin_and_day_with_a_bar_flat_days_included(
    done: dict[str, Any], basis: m.Basis
) -> None:
    daily = pq.read_table(done["dir"] / m.DAILY_FILE).to_pandas()

    for record_id in [*LINE_IDS, *CONTROL_IDS]:
        timeframe = m.traits_of(record_id).timeframe
        of_line = daily[daily["recordId"] == record_id]
        expected = sum(
            len(np.unique(frame["openTime"].to_numpy() // DAY)) for frame in basis.frames[timeframe].values()
        )
        assert len(of_line) == expected
        assert sorted(of_line["symbol"].unique()) == sorted(m.SIGNAL_COINS)
        assert (of_line["era"] == "perp").all() and (of_line["timeframe"] == timeframe).all()
    flat = daily[daily["recordId"] == t1_declaration.cell_id(Cell("ma10-50", "sig", "1d", "f", 1))]
    assert (flat["gross"] == 0.0).all() and (flat["net"] == 0.0).all() and (flat["bars"] == 1).all()
    assert (daily["bars"] >= 1).all()


def test_the_files_are_consistent_with_the_bars_and_the_funding_of_the_pull(
    done: dict[str, Any], basis: m.Basis
) -> None:
    checked = m.check_files(
        basis,
        [*LINE_IDS, *CONTROL_IDS],
        done["dir"] / m.TRADES_FILE,
        done["dir"] / m.DAILY_FILE,
    )

    assert checked == 15


def test_the_daily_rows_are_the_per_bar_figures_of_the_line_summed_by_day(done: dict[str, Any], basis: m.Basis) -> None:
    daily = pq.read_table(done["dir"] / m.DAILY_FILE).to_pandas()
    results = results_by_id(done["output"])

    for record_id in [*LINE_IDS, *CONTROL_IDS]:
        (segment,) = results[record_id].segments
        of_line = daily[daily["recordId"] == record_id]
        assert of_line["net"].sum() / of_line["bars"].sum() == pytest.approx(segment.net, rel=1e-9, abs=1e-15)
        assert int(of_line["bars"].sum()) == segment.extra["bars"]


def write_by_record(table: pa.Table, path: Path) -> None:
    """A table written as the study writes it: one row group per record id, in the order of first appearance."""
    ids = list(dict.fromkeys(table.column("recordId").to_pylist()))
    with pq.ParquetWriter(path, table.schema) as writer:
        for record_id in ids:
            writer.write_table(table.filter(pa.compute.equal(table.column("recordId"), record_id)))


def broken_files(done: dict[str, Any], tmp_path: Path, change: Any) -> tuple[Path, Path]:
    table = pq.read_table(done["dir"] / m.TRADES_FILE)
    frame = change(table.to_pandas())
    broken = tmp_path / "trades.parquet"
    write_by_record(pa.Table.from_pandas(frame, schema=m.TRADES_SCHEMA, preserve_index=False), broken)
    return broken, done["dir"] / m.DAILY_FILE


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
        ("an entry time", set_cell("entryTime", "-4h-", lambda v: v + 3_600_000)),
    ],
)
def test_a_deliberately_broken_trades_file_fails_the_check(
    done: dict[str, Any], basis: m.Basis, tmp_path: Path, name: str, change: Any
) -> None:
    trades_path, daily_path = broken_files(done, tmp_path, change)

    with pytest.raises(m.ArtifactError):
        m.check_files(basis, [*LINE_IDS, *CONTROL_IDS], trades_path, daily_path)


def test_a_broken_daily_file_and_a_wrong_order_of_lines_fail_the_check(
    done: dict[str, Any], basis: m.Basis, tmp_path: Path
) -> None:
    daily = pq.read_table(done["dir"] / m.DAILY_FILE).to_pandas()
    row = first_row_of_line(daily, "-1h-")
    daily.loc[row, "net"] += 1e-6
    broken = tmp_path / "daily.parquet"
    write_by_record(pa.Table.from_pandas(daily, schema=m.DAILY_SCHEMA, preserve_index=False), broken)

    with pytest.raises(m.ArtifactError, match="net"):
        m.check_files(basis, [*LINE_IDS, *CONTROL_IDS], done["dir"] / m.TRADES_FILE, broken)
    with pytest.raises(m.ArtifactError, match="order planned"):
        m.check_files(basis, [*CONTROL_IDS, *LINE_IDS], done["dir"] / m.TRADES_FILE, done["dir"] / m.DAILY_FILE)


def test_the_artifacts_are_written_once(done: dict[str, Any], basis: m.Basis, tmp_path: Path) -> None:
    before = {name: hashlib.sha256((done["dir"] / name).read_bytes()).hexdigest() for name in m.ARTIFACT_FILES}
    scored = m.score_timeframe(basis, "1d", [line for line in LINES if line.timeframe == "1d"])

    with pytest.raises(m.ArtifactError, match="written once"):
        m.write_artifacts(scored, basis, done["dir"])

    after = {name: hashlib.sha256((done["dir"] / name).read_bytes()).hexdigest() for name in m.ARTIFACT_FILES}
    assert before == after
    assert sorted(p.name for p in done["dir"].iterdir()) == sorted(m.ARTIFACT_FILES)


def test_a_failure_while_writing_or_checking_leaves_no_artifact(
    done: dict[str, Any], basis: m.Basis, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scored = m.score_timeframe(basis, "1d", [line for line in LINES if line.timeframe == "1d"])

    def refuse(*args: Any, **kwargs: Any) -> int:
        raise m.ArtifactError("refused")

    monkeypatch.setattr(m, "check_files", refuse)
    with pytest.raises(m.ArtifactError, match="refused"):
        m.write_artifacts(scored, basis, tmp_path / "failed")

    assert list((tmp_path / "failed").iterdir()) == []


def test_a_sigterm_while_the_artifacts_are_checked_unwinds_and_leaves_no_artifact(
    world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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


@pytest.mark.parametrize("where", ["score_real", "surrogate_draw", "validate_results"])
def test_a_failure_in_the_real_work_leaves_no_file(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    context = make_context(world, f"fail-{where}")
    planned = m.plan(context)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"failed in {where}")

    target = runner if where == "validate_results" else m
    monkeypatch.setattr(target, where, boom)

    with pytest.raises(RuntimeError, match=f"failed in {where}"):
        m.run(context, planned)

    assert not context.run_dir.exists() or not any(context.run_dir.glob("*"))


def test_a_failure_in_the_second_timeframe_or_the_draws_after_the_first_leaves_no_file(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    context = make_context(world, "fail-second")
    planned = m.plan(context)
    real = m.score_real
    calls: list[str] = []

    def second_fails(frames: Any, timeframe: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(timeframe)
        if timeframe == "4h":
            raise RuntimeError("the second timeframe failed")
        return real(frames, timeframe, *args, **kwargs)

    monkeypatch.setattr(m, "score_real", second_fails)

    with pytest.raises(RuntimeError, match="second timeframe"):
        m.run(context, planned)

    assert calls == ["1h", "4h"]
    assert not context.run_dir.exists() or not any(context.run_dir.glob("*"))


def test_no_real_data_work_happens_after_the_first_file_is_written(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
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
        "score_real",
        "score_timeframe",
        "surrogate_draw",
        "run_draws",
        "to_result",
        "_cell_table",
        "_year_table",
        "_rolling_table",
        "_usage_section",
        "_daily_view_section",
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
    assert {"score_real", "surrogate_draw", "to_result", "validate_results", "load_market", "run_draws"}.isdisjoint(
        after
    )
    assert not {"_cell_table", "_year_table", "_rolling_table", "_declaration_section"} & set(after)
    assert events.count("FILE") == 2
    assert events.index("validate_results") < first
    assert "run_draws" in events[:first] and "score_timeframe" in events[:first]
    # The line check ran before the first file (on the in-memory tables) and again after it (on the files read back).
    assert "check_line" in events[:first] and "check_line" in after


# 6. The report


def report_text(output: runner.StudyOutput) -> str:
    return "\n\n".join([*output.header, *output.sections])


def test_the_header_carries_the_label_the_cost_model_the_fingerprints_and_the_end_of_history(
    done: dict[str, Any],
) -> None:
    header = "\n".join(done["output"].header)

    assert "SANDBOX, exploration, no claim" in header
    assert "History ends 2025-01-01" in header
    assert "No figure here is a sealed read" in header
    assert "Cost model" in header and "taker fee 5 bps" in header
    for fingerprint in done["context"].datasets:
        assert fingerprint["sha256"] in header
    assert m.rebuild_declaration(done["context"].datasets)[1] in header


def test_the_report_lists_lines_in_the_order_of_the_declaration_and_ranks_nothing(done: dict[str, Any]) -> None:
    text = report_text(done["output"])
    cells = next(s for s in done["output"].sections if s.startswith("## Cells"))

    rows = [line.split("|")[1].strip() for line in cells.splitlines() if line.startswith("| t1-")]
    assert rows == LINE_IDS
    assert not re.search(r"\b(rank|ranks|ranked|ranking|best|top|winner|leaderboard)\b", text, re.IGNORECASE)
    assert "not built here" in text and "T1-B" in text and "held run" in text.lower()


def test_the_report_has_every_section_of_the_brief(done: dict[str, Any]) -> None:
    titles = [s.splitlines()[0] for s in done["output"].sections]

    assert titles == [
        "## Declaration",
        "## Preflight",
        "## Cells",
        "## Controls",
        "## Per calendar year",
        "## Rolling 365-day windows",
        "## Skipped surrogate blocks (block shuffle only)",
        "## 1d funding view",
        "## Notes",
        "## Artifacts",
    ]
    preflight = next(s for s in done["output"].sections if s.startswith("## Preflight"))
    assert "off_grid_4h" in preflight and "first_defined_bar" in preflight and "dropped_flat" in preflight
    declaration = done["output"].sections[0]
    for needle in ("20261220", "20261221", "20261222", "675 charged", "336 cells", "672 trial lines"):
        assert needle in declaration
    assert "Draws: 4 of the block shuffle" in declaration


def test_the_cell_table_has_the_figures_of_the_brief_and_the_baseline_beside_every_line(done: dict[str, Any]) -> None:
    cells = next(s for s in done["output"].sections if s.startswith("## Cells"))
    header = next(line for line in cells.splitlines() if line.startswith("| line"))

    for column in (
        "observed",
        "p",
        "pSign",
        "meanNetPerTrade",
        "longNetPerBar",
        "shortNetPerBar",
        "trades",
        "openAtEndShare",
        "meanHoldBars",
        "exitMix",
        "netWithFundingPerBar",
        "extra5bpsOnIntrabarExitsPerBar",
        "baselinePerBar",
    ):
        assert f" {column} " in header
    results = results_by_id(done["output"])
    for line in cells.splitlines():
        if not line.startswith("| t1-"):
            continue
        cells_of_row = [c.strip() for c in line.strip("|").split("|")]
        record_id = cells_of_row[0]
        timeframe = m.traits_of(record_id).timeframe
        baseline = results[f"t1-baseline-{timeframe}"].segments[0].net
        assert float(cells_of_row[-1]) == pytest.approx(baseline, rel=1e-5)
        assert float(cells_of_row[1]) == pytest.approx(results[record_id].segments[0].observed, rel=1e-5)


def test_the_controls_the_years_and_the_rolling_view_cover_every_line(done: dict[str, Any]) -> None:
    sections = {s.splitlines()[0]: s for s in done["output"].sections}

    controls = sections["## Controls"]
    assert all(control in controls for control in CONTROL_IDS)
    assert "one side's cost per coin" in controls
    years = sections["## Per calendar year"]
    assert all(line_id in years for line_id in [*LINE_IDS, *CONTROL_IDS]) and "| 2024 |" in years
    rolling = sections["## Rolling 365-day windows"]
    assert all(line_id in rolling for line_id in [*LINE_IDS, *CONTROL_IDS])


def test_the_rolling_sums_are_window_sums_and_empty_below_a_window() -> None:
    x = np.arange(1.0, 11.0)

    assert m.rolling_sums(x, 3).tolist() == [6.0, 9.0, 12.0, 15.0, 18.0, 21.0, 24.0, 27.0]
    assert len(m.rolling_sums(x, 11)) == 0
    assert len(m.rolling_sums(x, 10)) == 1 and m.rolling_sums(x, 10)[0] == 55.0


def test_the_rolling_view_of_a_long_series_gives_its_window_statistics() -> None:
    net = np.concatenate([np.full(400, 0.001), np.full(400, -0.002)])
    scored = fake_scored(net)

    text = m._rolling_table([m.Row(scored, 0.5, 0.5)])

    row = next(line for line in text.splitlines() if line.startswith("| fake"))
    windows = m.rolling_sums(net)
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert int(cells[1]) == len(windows) == 436
    assert float(cells[2]) == pytest.approx(windows.min(), rel=1e-5)
    assert float(cells[4]) == pytest.approx(windows.max(), rel=1e-5)
    assert float(cells[5]) == pytest.approx(float((windows > 0).mean()), rel=1e-5)


def fake_scored(
    net: np.ndarray, daily: pa.Table | None = None, years: tuple[tuple[int, int, float, float], ...] = ()
) -> m.Scored:
    return m.Scored(
        record_id="fake",
        kind="trial",
        timeframe="1d",
        delay=0,
        bars=len(net),
        figure=0.0,
        gross=0.0,
        years=years,
        extras={},
        first_day=0,
        net_by_day=net,
        trades_table=m.TRADES_SCHEMA.empty_table(),
        daily_table=m.DAILY_SCHEMA.empty_table() if daily is None else daily,
    )


def fake_daily(seed: int, starts: dict[str, int], days: int, first_day_ms: int) -> pa.Table:
    """A daily table of coins, each from its own day offset (`starts`) to the last of `days` days, with random bars and
    long and short nets. Nothing here is a market."""
    rng = np.random.default_rng(seed)
    rows: list[dict[str, Any]] = []
    for symbol, start in starts.items():
        for offset in range(start, days):
            long_net = float(rng.normal(0.0, 0.01))
            short_net = float(rng.normal(0.0, 0.01))
            rows.append(
                {
                    "recordId": "fake",
                    "era": m.ERA,
                    "timeframe": "1d",
                    "symbol": symbol,
                    "day": first_day_ms + offset * DAY,
                    "bars": int(rng.integers(1, 25)),
                    "gross": 0.0,
                    "cost": 0.0,
                    "net": long_net + short_net,
                    "longNet": long_net,
                    "shortNet": short_net,
                }
            )
    return pa.Table.from_pylist(rows, schema=m.DAILY_SCHEMA)


def tables_of(text: str) -> list[dict[str, list[str]]]:
    """Every markdown table of `text` as {first cell: the other cells}, in order."""
    lines = text.splitlines()
    tables: list[dict[str, list[str]]] = []
    for at, line in enumerate(lines):
        if not line.startswith("| line"):
            continue
        body: dict[str, list[str]] = {}
        for row in lines[at + 2 :]:
            if not row.startswith("|"):
                break
            cells = [c.strip() for c in row.strip("|").split("|")]
            body[cells[0]] = cells[1:]
        tables.append(body)
    return tables


def test_the_year_view_shows_the_long_and_the_short_net_apart_per_year() -> None:
    first = 1_672_531_200_000 + 150 * DAY  # 2023-05-31: the run spans 2023, 2024 and 2025
    daily = fake_daily(7, {"AAA": 0, "BBB": 100}, 700, first)
    frame = daily.to_pandas()
    frame["year"] = pd.to_datetime(frame["day"], unit="ms").dt.year
    assert sorted(frame["year"].unique().tolist()) == [2023, 2024, 2025]
    years = tuple((int(y), 1, 0.0, 0.0) for y in sorted(frame["year"].unique()))

    text = m._year_table([m.Row(fake_scored(np.zeros(3), daily, years), None, None)])

    net_table, long_table, short_table = tables_of(text)
    assert list(net_table) == list(long_table) == list(short_table) == ["fake"]
    for table, column in ((long_table, "longNet"), (short_table, "shortNet")):
        assert len(table["fake"]) == 3
        for cell, year in zip(table["fake"], (2023, 2024, 2025), strict=True):
            # Brute force: the column summed over the coin days of the year, over their bars.
            total = 0.0
            bars = 0
            for rec in frame.itertuples():
                if rec.year == year:
                    total += getattr(rec, column)
                    bars += rec.bars
            assert float(cell) == pytest.approx(total / bars, rel=1e-5)


def test_the_year_view_of_a_run_adds_up_to_the_net_of_the_year(done: dict[str, Any]) -> None:
    section = next(s for s in done["output"].sections if s.startswith("## Per calendar year"))
    net_table, long_table, short_table = tables_of(section)
    daily = pq.read_table(done["dir"] / m.DAILY_FILE).to_pandas()
    daily["year"] = pd.to_datetime(daily["day"], unit="ms").dt.year
    header = next(line for line in section.splitlines() if line.startswith("| line"))
    years = [int(c) for c in header.strip("|").split("|")[1:]]

    assert set(net_table) == set(long_table) == set(short_table) == {*LINE_IDS, *CONTROL_IDS}
    checked = 0
    for record_id in net_table:
        of_line = daily[daily["recordId"] == record_id]
        for position, year in enumerate(years):
            inside = of_line[of_line["year"] == year]
            if inside.empty:
                assert long_table[record_id][position] == short_table[record_id][position] == "n/a"
                continue
            bars = inside["bars"].sum()
            long_cell = float(long_table[record_id][position])
            short_cell = float(short_table[record_id][position])
            assert long_cell == pytest.approx(inside["longNet"].sum() / bars, rel=1e-5)
            assert short_cell == pytest.approx(inside["shortNet"].sum() / bars, rel=1e-5)
            assert long_cell + short_cell == pytest.approx(float(net_table[record_id][position]), rel=1e-4, abs=1e-9)
            checked += 1
    assert checked >= len(LINE_IDS)


def test_the_rolling_view_shows_the_long_and_the_short_net_apart_per_window() -> None:
    first = 1_672_531_200_000
    days = 420
    daily = fake_daily(11, {"AAA": 0, "BBB": 0, "CCC": 60}, days, first)
    rows = daily.to_pylist()

    text = m._rolling_table([m.Row(fake_scored(np.zeros(days), daily), None, None)])

    _, long_table, short_table = tables_of(text)
    for table, column in ((long_table, "longNet"), (short_table, "shortNet")):
        # Brute force: the mean over the three coins of each day (a coin with no bar counts zero), then every window.
        daily_mean = [sum(r[column] for r in rows if r["day"] == first + d * DAY) / 3.0 for d in range(days)]
        windows = [sum(daily_mean[w : w + m.ROLLING_DAYS]) for w in range(days - m.ROLLING_DAYS + 1)]
        cells = table["fake"]
        assert int(cells[0]) == len(windows) == 56
        assert float(cells[1]) == pytest.approx(min(windows), rel=1e-5)
        assert float(cells[2]) == pytest.approx(float(np.median(windows)), rel=1e-5)
        assert float(cells[3]) == pytest.approx(max(windows), rel=1e-5)
        assert float(cells[4]) == pytest.approx(sum(w > 0 for w in windows) / len(windows), rel=1e-5)


def test_the_side_views_of_a_line_with_no_daily_rows_are_n_a() -> None:
    text = m._rolling_table([m.Row(fake_scored(np.zeros(10)), None, None)])

    _, long_table, short_table = tables_of(text)
    assert long_table == short_table == {"fake": ["0", "n/a", "n/a", "n/a", "n/a"]}


def test_the_1d_view_counts_the_settlements_inside_the_exit_bars_that_are_not_charged(
    done: dict[str, Any], basis: m.Basis
) -> None:
    lines = [
        Cell("don20", "s2tp4", "1d", "f", 0),
        Cell("tsm30", "t10", "1d", "f", 0),
        Cell("rsi14-30", "tr2", "1d", "f", 1),
    ]
    results = m.score_real(basis.frames["1d"], "1d", basis.costs, basis.funding, lines=lines, baseline=False)
    extras = {r: results_by_id(done["output"])[r].segments[0].extra for r in results}

    saw_some = False
    for record_id, result in results.items():
        count, paid = m.exit_bar_funding(result, basis)
        brute_count = 0
        brute_paid = 0.0
        for symbol, trades in result.trades.items():
            funding = basis.funding[symbol]
            hours = ((funding["time"].to_numpy() + 1_800_000) // 3_600_000) * 3_600_000
            rates = funding["rate"].to_numpy()
            settled = result.settled[symbol]
            for i, trade in enumerate(trades.itertuples()):
                if not trade.intrabar:
                    continue
                opened = int(basis.frames["1d"][symbol]["openTime"].iloc[trade.exitIdx])
                inside = (hours > opened) & (hours < opened + DAY)
                brute_count += int(inside.sum())
                if settled["covered"].iloc[i]:
                    brute_paid += float(trade.sign * rates[inside].sum())
        assert (count, paid) == (brute_count, pytest.approx(brute_paid, abs=1e-15))
        saw_some = saw_some or count > 0
        # The extras of the run hold the same count and the funding-net figure with all of them charged.
        assert extras[record_id]["exitBarSettlements"] == count
        assert extras[record_id]["netWithAllExitBarFundingPerBar"] == pytest.approx(
            result.extras["netWithCoveredFundingPerBar"] - paid / result.bars, abs=1e-15
        )
    assert saw_some


def test_a_report_without_a_1d_trial_line_has_an_empty_view_table() -> None:
    text = m._daily_view_section([])

    assert text.startswith("## 1d funding view")


# 7. Timing and size


def test_the_size_projection_scales_each_timeframe_by_its_real_bars() -> None:
    total, lines = m.project_artifact_bytes(
        {"1h": 1_000, "4h": 500, "1d": 100},
        {"1h": 41_350, "4h": 10_340, "1d": 1_720},
    )

    assert total == 10_000 + 5_000 + 1_000
    assert lines[0] == "1h: 1000 bytes on 41350 bars x 413500 / 41350 = 0.000 GB"
    assert lines[-1] == "total: 0.000 GB (limit 20 GB)"
    bigger, text = m.project_artifact_bytes({"1h": 2 * 10**9, "4h": 0, "1d": 0}, {"1h": 413_500, "4h": 1, "1d": 1})
    assert bigger == 2 * 10**9
    assert text[-1] == "total: 2.000 GB (limit 20 GB)"
    with pytest.raises(ValueError, match="no bars"):
        m.project_artifact_bytes({"1h": 1, "4h": 1, "1d": 1}, {"1h": 0, "4h": 1, "1d": 1})


def test_the_timing_panel_has_the_shape_of_the_real_panel() -> None:
    frames, funding = m.timing_frames(1_827)

    for timeframe in TIMEFRAMES:
        bars = sum(len(f) for f in frames[timeframe].values())
        assert bars == pytest.approx(m.REAL_BARS[timeframe], rel=0.01)
    assert list(frames["1h"]) == list(m.SIGNAL_COINS)
    assert len(frames["1h"]["BTCUSDT"]) == len(frames["1h"]["ETHUSDT"]) == 1_827 * 24
    assert len(frames["1h"]["LINKUSDT"]) < 1_827 * 24
    for coin in m.SIGNAL_COINS:
        hourly = frames["1h"][coin]
        assert hourly["openTime"].iloc[-1] + INTERVAL_MS["1h"] <= 1_735_689_600_000
        assert (np.diff(hourly["openTime"]) == INTERVAL_MS["1h"]).all()
        assert list(funding[coin].columns) == list(t1_bars.FUNDING_COLUMNS)
    # An hour-of-day pattern: the volatility of the hour of day is not flat.
    returns = np.log(frames["1h"]["BTCUSDT"]["close"] / frames["1h"]["BTCUSDT"]["open"]).to_numpy()
    hour = (frames["1h"]["BTCUSDT"]["openTime"].to_numpy() // 3_600_000) % 24
    by_hour = np.array([returns[hour == h].std() for h in range(24)])
    assert by_hour.max() / by_hour.min() > 1.3


def test_timing_on_a_tiny_panel_prints_seconds_memory_and_projections_and_deletes_its_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(m.WORKERS_ENV, "4")
    out = tmp_path / "timing"

    code = m.main(["--timing", "--out", str(out), "--days", "40"])

    printed = capsys.readouterr().out
    assert code == 0
    assert list(out.iterdir()) == []
    assert "1 worker" in printed
    assert f"{m.TIMING_SEED}" in printed and "none of the registered seeds" in printed
    for timeframe in TIMEFRAMES:
        assert f"real pass {timeframe}" in printed and f"one draw {timeframe}" in printed
    for needle in (
        "line pass",
        "joint-block-shuffle",
        "joint-sign-flip",
        "peak memory",
        "projection of 4 + 4 draws",
        "hours on 6 workers",
        "artifact size projection",
        "total:",
        "read-back check",
    ):
        assert needle in printed, needle
    # No figure of a line, no p and no record id of a line reaches the output.
    assert "t1-" not in printed and "observed" not in printed and not re.search(r"\bp\s*=", printed)
    assert "STOP" not in printed


def test_timing_over_twelve_hours_or_over_the_size_limit_stops_and_says_the_lead_decides(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "HOURS_LIMIT", 0.0)
    assert m.main(["--timing", "--out", str(tmp_path / "a"), "--days", "30"]) == 1
    printed = capsys.readouterr().out
    assert "exceeds 0 hours on 6 cores" in printed and "Nothing starts until the research lead decides" in printed
    monkeypatch.setattr(m, "HOURS_LIMIT", 1e9)
    monkeypatch.setattr(m, "SIZE_LIMIT_BYTES", 1)
    assert m.main(["--timing", "--out", str(tmp_path / "b"), "--days", "30"]) == 1
    printed = capsys.readouterr().out
    assert "exceeds 0 GB" in printed and "Nothing starts until the research lead decides" in printed


@pytest.mark.parametrize(
    "arguments",
    [
        ["--timing"],
        ["--preflight"],
        ["--timing", "--out", "x", "--days", "10"],
        ["--timing", "--out", "x", "--days", "2000"],
    ],
)
def test_bad_timing_arguments_are_refused_with_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    arguments = [str(tmp_path / "x") if a == "x" else a for a in arguments]

    assert m.main(arguments) == 2
    assert "bad input" in capsys.readouterr().err


def test_timing_refuses_a_folder_that_is_not_empty(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "keep").write_text("x")

    assert m.main(["--timing", "--out", str(tmp_path), "--days", "30"]) == 2
    assert "empty folder" in capsys.readouterr().err
    assert (tmp_path / "keep").read_text() == "x"


@pytest.mark.parametrize("arguments", [["--preflight", "--config", "x"], ["--timing", "--out", "x"]])
def test_an_artifact_consistency_failure_has_its_own_message_without_a_value_and_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    def fail(*args: Any, **kwargs: Any) -> int:
        raise m.ArtifactError("the net of t1-x is 0.123456 and not 0.654321")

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


def test_the_preflight_report_lines_are_the_ones_the_study_prints(world: dict[str, Any]) -> None:
    config = st.config_of(world["paths"])
    config_path = world["root"] / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    printed: list[str] = []

    code = m.run_preflight(str(config_path), printed.append)

    market = m.load_market(world["paths"])
    digest = m.rebuild_declaration(runner.fingerprint(config["datasets"]))[1]
    assert code == 0
    assert printed == m.preflight_lines(market, digest, True)
