"""Tests for sandbox.calibrate_dr1, the synthetic check of study DR1. SANDBOX, exploration, no claim.

Everything is synthetic and small: panels of 20 to 40 days, a handful of panels and 200 resamples. Every random draw
and every seed argument here is a literal from 41,300 to 41,399. An autouse fixture makes any call of the panel maker
with the registered seed of the check raise, so that no test can make a registered panel.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sandbox import calibrate_dr1, depth, dr1_book, scan
from sandbox.bars import BAR_COLUMNS, INTERVAL_MS
from sandbox.calibrate_dr1 import make_panel
from sandbox.studies import dr1_depth_rank

HOUR_MS = 3_600_000
FIRST = dr1_depth_rank.FIRST_OPEN_MS
CELL_IDS = [cell_id for cell_id, _band, _timeframe in dr1_depth_rank.CELLS]


@pytest.fixture(autouse=True)
def _no_registered_panel(monkeypatch):
    real = calibrate_dr1.make_panel

    def guarded(seed, stream, panel, beta, days=calibrate_dr1.DAYS):
        if seed == calibrate_dr1.CHECK_SEED:
            raise AssertionError("a test made a panel with the registered seed")
        return real(seed, stream, panel, beta, days)

    monkeypatch.setattr(calibrate_dr1, "make_panel", guarded)


def _panel_1h(synth: calibrate_dr1.SynthPanel) -> dr1_depth_rank.Panel:
    return dr1_depth_rank.build_panel(synth.frames_1h, INTERVAL_MS["1h"], FIRST, synth.end_ms)


# 1. The panel maker is a pure function


def test_make_panel_is_a_pure_function_of_its_arguments():
    a = make_panel(41306, 0, 0, 0.0, 20)
    b = make_panel(41306, 0, 0, 0.0, 20)
    assert np.array_equal(a.x1, b.x1)
    assert np.array_equal(a.x5, b.x5)
    assert np.array_equal(a.eps, b.eps)
    for symbol in a.symbols:
        pd.testing.assert_frame_equal(a.frames_1h[symbol], b.frames_1h[symbol])
        pd.testing.assert_frame_equal(a.funding[symbol], b.funding[symbol])

    other_panel = make_panel(41306, 0, 1, 0.0, 20)
    other_stream = make_panel(41306, 1, 0, 0.0, 20)
    assert not np.array_equal(a.x1, other_panel.x1)
    assert not np.array_equal(a.eps, other_panel.eps)
    assert not np.array_equal(a.x1, other_stream.x1)
    assert not np.array_equal(a.eps, other_stream.eps)


def test_draws_do_not_depend_on_beta():
    a = make_panel(41306, 0, 0, 0.0, 20)
    b = make_panel(41306, 0, 0, 0.001, 20)
    assert np.array_equal(a.x1, b.x1)
    assert np.array_equal(a.x5, b.x5)
    assert np.array_equal(a.eps, b.eps)
    for symbol in a.symbols:
        pd.testing.assert_frame_equal(a.funding[symbol], b.funding[symbol])
        assert np.array_equal(a.slots[symbol].value[1], b.slots[symbol].value[1])
        assert np.array_equal(a.slots[symbol].value[5], b.slots[symbol].value[5])
        # The planted term first touches the return of hour 1, so the open of hour 2 is the first price that moves.
        assert np.array_equal(a.frames_1h[symbol]["open"].to_numpy()[:2], b.frames_1h[symbol]["open"].to_numpy()[:2])
        assert not np.array_equal(a.frames_1h[symbol]["close"].to_numpy(), b.frames_1h[symbol]["close"].to_numpy())


# 2. The price recursion


def test_price_recursion_follows_the_brief():
    beta = 0.002
    synth = make_panel(41307, 0, 0, beta, 25)
    plain = make_panel(41307, 0, 0, 0.0, 25)
    signal = (synth.x1 + synth.x5) / 2.0
    for i, symbol in enumerate(synth.symbols):
        frame = synth.frames_1h[symbol]
        opens = frame["open"].to_numpy()
        closes = frame["close"].to_numpy()
        realised = np.log(closes / opens)
        expected = calibrate_dr1.SIGMA * synth.eps[:, i] - calibrate_dr1.SIGMA**2 / 2.0
        expected[1:] = expected[1:] - beta * signal[:-1, i]
        assert np.max(np.abs(realised - expected)) < 1e-12
        # Hour 0 has no planted term: it is the same at beta 0.
        first_plain = np.log(plain.frames_1h[symbol]["close"].iloc[0] / plain.frames_1h[symbol]["open"].iloc[0])
        assert abs(realised[0] - first_plain) < 1e-15
        assert opens[0] == calibrate_dr1.START_PRICE
        assert np.array_equal(closes[:-1], opens[1:])


# 3. The readings


def test_readings_lie_inside_one_and_have_the_stated_persistence():
    synth = make_panel(41301, 0, 0, 0.0, 400)
    assert np.all(np.abs(synth.x1) < 1.0)
    assert np.all(np.abs(synth.x5) < 1.0)
    z1 = np.arctanh(synth.x1)
    z5 = np.arctanh(synth.x5)
    autocorrelation = float(np.corrcoef(z1[1:].ravel(), z1[:-1].ravel())[0, 1])
    assert abs(autocorrelation - calibrate_dr1.PHI_1) < 0.03
    correlation = float(np.corrcoef(z1.ravel(), z5.ravel())[0, 1])
    assert abs(correlation - calibrate_dr1.MIX_1) < 0.05


# 4. Slots and alignment


def test_depth_readings_give_the_own_hour_and_the_fourth_hour():
    synth = make_panel(41308, 0, 0, 0.0, 20)
    hours = 20 * 24
    open_1h = FIRST + np.arange(hours, dtype=np.int64) * HOUR_MS
    open_4h = FIRST + np.arange(hours // 4, dtype=np.int64) * 4 * HOUR_MS
    for i, symbol in enumerate(synth.symbols):
        slots = synth.slots[symbol]
        assert np.array_equal(slots.start, open_1h + 3_300_000)
        assert np.all(slots.snapshots == 1)
        assert np.all(slots.kept[1] == 1)
        assert np.all(slots.kept[5] == 1)
        for band, column in ((1, synth.x1), (5, synth.x5)):
            hourly = depth.readings(slots, band, open_1h, HOUR_MS)
            assert np.array_equal(hourly, column[:, i])
            four_hourly = depth.readings(slots, band, open_4h, 4 * HOUR_MS)
            assert np.array_equal(four_hourly, column[3::4, i])


# 5. Frames


def test_frames_have_the_bar_columns_and_the_four_hour_bars_resample():
    days = 12
    synth = make_panel(41309, 0, 0, 0.0, days)
    frames_4h = calibrate_dr1.panel_frames(synth, "4h")
    assert calibrate_dr1.panel_frames(synth, "1h") is synth.frames_1h
    for symbol in synth.symbols:
        hourly = synth.frames_1h[symbol]
        assert tuple(hourly.columns) == BAR_COLUMNS
        assert len(hourly) == days * 24
        assert hourly["openTime"].iloc[0] == FIRST
        assert np.all(np.diff(hourly["openTime"].to_numpy()) == HOUR_MS)
        assert np.all(hourly["high"] >= np.maximum(hourly["open"], hourly["close"]))
        assert np.all(hourly["low"] <= np.minimum(hourly["open"], hourly["close"]))
        assert np.all(hourly[["volume", "quoteVolume", "trades", "takerBuyVolume"]].to_numpy() == 1.0)

        four = frames_4h[symbol]
        assert tuple(four.columns) == BAR_COLUMNS
        assert len(four) == days * 6
        assert np.array_equal(four["open"].to_numpy(), hourly["open"].to_numpy()[0::4])
        assert np.array_equal(four["close"].to_numpy(), hourly["close"].to_numpy()[3::4])
    with pytest.raises(ValueError):
        calibrate_dr1.panel_frames(synth, "1d")


# 6. Funding rows


def test_funding_rows_are_eight_hours_apart_and_leave_no_gap():
    for days in (15, 730):
        synth = make_panel(41310, 0, 0, 0.0, days)
        for symbol in synth.symbols:
            rows = synth.funding[symbol]
            assert len(rows) == days * 3 + 1
            times = rows["time"].to_numpy()
            assert times[0] == FIRST
            assert np.all(np.diff(times) == 28_800_000)
            assert np.all(rows["intervalHours"].to_numpy() == 8.0)
            assert scan.funding_gaps(rows, FIRST, synth.end_ms) == []
    assert times[-1] == dr1_depth_rank.END_MS


# 7. RULING 1: the zero-cost series is the gross series of the costed run


@pytest.mark.parametrize("seed", [41302, 41303])
def test_zero_cost_run_has_the_same_weights_and_its_net_is_the_costed_gross(seed):
    synth = make_panel(seed, 0, 0, 0.003, 30)
    for cell_id, band, timeframe in dr1_depth_rank.CELLS:
        length = INTERVAL_MS[timeframe]
        panel = dr1_depth_rank.build_panel(calibrate_dr1.panel_frames(synth, timeframe), length, FIRST, synth.end_ms)
        costed = dr1_depth_rank.cell_series(band, panel, synth.slots, synth.funding, length)
        free_of_cost = dr1_book.run_book(
            panel.open_ms,
            panel.opens,
            panel.closes,
            costed.readings,
            panel.symbols,
            [0.0] * len(panel.symbols),
            {},
            length,
            fee_bps=0.0,
        )
        daily = dr1_book.daily_series(panel.open_ms, free_of_cost)
        assert np.array_equal(free_of_cost.weights, costed.book.weights), cell_id
        assert float(np.sum(costed.daily.cost)) > 0.0, cell_id
        assert np.all(daily.cost == 0.0) and np.all(daily.funding == 0.0), cell_id
        assert np.array_equal(daily.net, costed.daily.gross), cell_id
        assert np.array_equal(daily.net_free, costed.daily.free), cell_id


# 8. fit_beta


def test_fit_beta_finds_a_linear_relation_within_three_evaluations():
    fit = calibrate_dr1.fit_beta(lambda beta: -1.0 + 8000.0 * beta)
    assert fit.fitted
    assert len(fit.evaluations) <= 3
    assert fit.beta is not None and abs(fit.beta - 0.0005) < 1e-6
    assert fit.evaluations[0] == (0.0, -1.0)

    steep = calibrate_dr1.fit_beta(lambda beta: -1.0 + 4000.0 * beta)
    assert steep.fitted and len(steep.evaluations) == 3
    assert steep.beta is not None and abs(steep.beta - 0.001) < 1e-6


def test_fit_beta_gives_up_on_a_flat_or_falling_evaluator():
    flat = calibrate_dr1.fit_beta(lambda beta: 1.0)
    assert not flat.fitted and flat.beta is None
    assert len(flat.evaluations) == 2

    falling = calibrate_dr1.fit_beta(lambda beta: -1.0 - 8000.0 * beta)
    assert not falling.fitted and falling.beta is None
    assert len(falling.evaluations) == 2

    not_finite = calibrate_dr1.fit_beta(lambda beta: float("nan"))
    assert not not_finite.fitted and len(not_finite.evaluations) == 1


def test_fit_beta_stops_after_the_evaluation_cap():
    # A curve whose secant steps never land within the tolerance: the evaluator stays far below the target.
    fit = calibrate_dr1.fit_beta(lambda beta: 0.5 * (1.0 - 1.0 / (1.0 + 1000.0 * beta)))
    assert not fit.fitted
    assert len(fit.evaluations) <= calibrate_dr1.MAX_EVALUATIONS


def test_generator_is_calibrated_only_inside_the_band():
    fitted = calibrate_dr1.FitResult(True, 0.0005, ((0.0, -1.0), (0.0005, 3.0)))
    unfitted = calibrate_dr1.FitResult(False, None, ((0.0, -1.0),))
    assert calibrate_dr1.generator_calibrated(fitted, 2.7)
    assert calibrate_dr1.generator_calibrated(fitted, 3.3)
    assert not calibrate_dr1.generator_calibrated(fitted, 2.69)
    assert not calibrate_dr1.generator_calibrated(fitted, 3.31)
    assert not calibrate_dr1.generator_calibrated(fitted, None)
    assert not calibrate_dr1.generator_calibrated(fitted, float("nan"))
    assert not calibrate_dr1.generator_calibrated(unfitted, 3.0)


# 9. The verdict


def test_verdict_thresholds():
    verdict = calibrate_dr1.verdict
    assert calibrate_dr1.max_null_pass(200) == 10
    assert calibrate_dr1.min_planted_pass(20) == 16
    assert calibrate_dr1.max_null_pass(40) == 2
    assert calibrate_dr1.min_planted_pass(5) == 4

    assert verdict(10, 10, True, 20, 200, 20) == "PASS"
    assert verdict(11, 0, True, 20, 200, 20) == "FAIL"
    assert verdict(0, 11, True, 20, 200, 20) == "FAIL"

    assert verdict(0, 0, False, None, 200, 20) == "GENERATOR NOT CALIBRATED"
    assert verdict(10, 10, False, None, 200, 20) == "GENERATOR NOT CALIBRATED"
    assert verdict(11, 0, False, None, 200, 20) == "FAIL"
    assert verdict(0, 11, False, None, 200, 20) == "FAIL"

    assert verdict(0, 0, True, 16, 200, 20) == "PASS"
    assert verdict(0, 0, True, 15, 200, 20) == "FAIL"
    assert verdict(2, 2, True, 4, 40, 5) == "PASS"
    assert verdict(3, 0, True, 5, 40, 5) == "FAIL"
    assert verdict(0, 0, True, 3, 40, 5) == "FAIL"
    with pytest.raises(ValueError):
        verdict(0, 0, True, None, 200, 20)


def test_exit_codes():
    assert calibrate_dr1.exit_code("PASS") == 0
    assert calibrate_dr1.exit_code("FAIL") == 1
    assert calibrate_dr1.exit_code("GENERATOR NOT CALIBRATED") == 3


# 10. A planted relation pays


def test_planted_relation_gives_a_positive_mean_net_in_the_planted_cell():
    def mean_net(beta: float) -> float:
        synth = make_panel(41304, 0, 0, beta, 40)
        length = INTERVAL_MS["1h"]
        built = dr1_depth_rank.cell_series(1, _panel_1h(synth), synth.slots, synth.funding, length)
        return float(np.mean(built.daily.net))

    planted = mean_net(0.01)
    plain = mean_net(0.0)
    assert planted > 0.0
    assert planted > plain


def test_pooled_sharpe_rises_with_beta():
    low = calibrate_dr1.pooled_sharpe(0.0, 0, 2, seed=41311, days=30)
    high = calibrate_dr1.pooled_sharpe(0.01, 0, 2, seed=41311, days=30)
    seen: list[int] = []
    again = calibrate_dr1.pooled_sharpe(0.01, 0, 2, seed=41311, days=30, on_panel=seen.append)
    assert np.isfinite(low) and np.isfinite(high)
    assert high > low
    assert again == high
    assert seen == [1, 2]
    assert np.isnan(calibrate_dr1.sharpe_of(np.zeros(5)))
    assert np.isnan(calibrate_dr1.sharpe_of(np.ones(1)))


# Reading a panel


def test_read_panel_returns_the_four_cells_and_the_zero_cost_reading():
    synth = make_panel(41312, 0, 0, 0.0, 30)
    cells = calibrate_dr1.read_panel(synth, zero_cost=True, resamples=200)
    assert list(cells) == CELL_IDS
    for entry in cells.values():
        # Thirty days are fewer than the minimum of the study, so every cell is NOT READABLE here.
        assert entry["outcome"] == dr1_depth_rank.OUTCOME_NOT_READABLE
        assert entry["zeroCost"]["outcome"] == dr1_depth_rank.OUTCOME_NOT_READABLE
        for scored in (entry["net"], entry["netFree"], entry["zeroCost"]["net"], entry["zeroCost"]["netFree"]):
            assert set(scored) == {"point", "low", "high"}
            assert all(isinstance(value, float) for value in scored.values())
    plain = calibrate_dr1.read_panel(synth, resamples=200)
    assert all("zeroCost" not in entry for entry in plain.values())
    assert {cell_id: entry["net"] for cell_id, entry in plain.items()} == {
        cell_id: entry["net"] for cell_id, entry in cells.items()
    }


# 11. The run end to end


def test_run_check_writes_a_parsable_record_and_the_command_line_refuses_a_used_folder(tmp_path):
    out = tmp_path / "check"
    result = calibrate_dr1.run_check(
        out, seed=41305, days=30, n_null=3, n_planted=2, n_fit=2, n_validate=2, resamples=200
    )
    assert sorted(path.name for path in out.iterdir()) == ["dr1-check.json"]
    text = (out / "dr1-check.json").read_text(encoding="utf-8")
    assert "NaN" not in text and "Infinity" not in text
    data = json.loads(text)
    assert set(calibrate_dr1.RESULT_KEYS) <= set(data)
    assert data == json.loads(json.dumps(result))
    assert data["mark"].startswith("SANDBOX, exploration, no claim.")
    assert data["verdict"] in calibrate_dr1.EXIT_CODES
    assert data["maxNullPass"] == 0 and data["minPlantedPass"] == 2
    assert len(data["nullPanels"]) == 3
    assert data["evaluations"][0]["beta"] == 0.0
    assert data["notReadable"] >= 12
    assert data["constants"]["N_NULL"] == 200
    assert data["fitted"] in (True, False)
    if not data["calibrated"]:
        assert data["plantedPass"] is None and data["plantedPanels"] == []
    for panel in data["nullPanels"]:
        assert list(panel["cells"]) == CELL_IDS
        assert all("zeroCost" in entry for entry in panel["cells"].values())

    with pytest.raises(calibrate_dr1.CheckError):
        calibrate_dr1.run_check(out, seed=41305, days=30)
    assert calibrate_dr1.main(["--out", str(out)]) == calibrate_dr1.EXIT_REFUSED
    assert calibrate_dr1.main(["--probe", "--out", str(out)]) == calibrate_dr1.EXIT_REFUSED


def test_progress_lines_hold_a_count_and_seconds_only(capsys):
    started = time.monotonic()
    calibrate_dr1._progress("null panels", 19, 200, started)
    assert capsys.readouterr().err == ""
    calibrate_dr1._progress("null panels", 20, 200, started)
    line = capsys.readouterr().err
    assert re.fullmatch(r"null panels: 20 of 200 panels, \d+ s\n", line)


# 12. The probe


def test_probe_writes_seconds_only(tmp_path):
    out = tmp_path / "probe"
    result = calibrate_dr1.run_probe(out, days=30, resamples=200)
    text = (out / "dr1-probe.json").read_text(encoding="utf-8")
    data = json.loads(text)
    assert data == json.loads(json.dumps(result))
    for key in ("outcome", "point", "low", "high", "mean"):
        assert key not in text
    assert data["mark"].startswith("SANDBOX, exploration, no claim.")
    assert list(data["cells"]) == CELL_IDS
    assert data["makePanelSeconds"] >= 0.0
    for entry in data["cells"].values():
        assert set(entry) == {"cellSeriesSeconds", "scoreNetSeconds", "scoreNetFreeSeconds"}
        assert all(isinstance(value, float) and value >= 0.0 for value in entry.values())


# 13. The source holds no other seed


def test_source_holds_no_other_seed_and_reads_no_environment():
    text = Path(calibrate_dr1.__file__).read_text(encoding="utf-8")
    eight_digits = set(re.findall(r"(?<![\w.])\d{8,}(?![\w.])", text))
    five_digits = set(re.findall(r"(?<![\w.])\d{5}(?![\w.])", text))
    assert eight_digits == {str(calibrate_dr1.CHECK_SEED)}
    assert five_digits == {str(calibrate_dr1.PROBE_SEED)}
    assert "environ" not in text
    assert "getenv" not in text
    # The study's own bootstrap seed is never named here, in code or in a comment.
    assert str(dr1_depth_rank.BOOT_SEED) not in text
