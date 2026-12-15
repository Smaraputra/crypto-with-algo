"""Tests for sandbox.calibrate_dr2, the synthetic check of study DR2. SANDBOX, exploration, no claim.

Everything is synthetic and small: panels of 20 to 120 days, a handful of panels and 100 to 200 resamples. Every random
draw and every seed argument here is a literal from 44,200 to 44,299. Two automatic fixtures keep the registered values
out of reach. The first sets the study's bootstrap seed to 44,200 and empties the study's cache of index sequences
before and after every test. The second makes any call of the panel maker with the registered seed of the check raise,
and any draw of index sequences while the study's registered seed is still set. No test passes `CHECK_SEED` to
anything: it is read once, in the test of the constants.

A note on days: the number of days of a cell is the length of its daily series, which runs from the first day with a
position to the last day of the panel grid. The grid that a test passes to `build_panel` decides the count, so a panel
of 60 or 120 days has at most 60 or 120 days and is NOT READABLE against the study's minimum of 600.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import math
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import calibrate_dr1, calibrate_dr2, depth, dr2_book
from sandbox.bars import BAR_COLUMNS, INTERVAL_MS
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import dr2_depth_fade_banded as dr2

FIRST = dr1.FIRST_OPEN_MS
BAR_MS = calibrate_dr2.BAR_MS
CELL_IDS = [cell_id for cell_id, _level, _band in dr2.CELLS]
REGISTERED_BOOT_SEED = dr2.BOOT_SEED  # read at import, before any fixture changes it, and never drawn on
REGISTERED_CHECK_SEED = calibrate_dr2.CHECK_SEED  # read at import and never passed
BASE_KEYS = {"outcome", "net", "netFree", "days", "uncoveredShare", "noZShare", "heldCoinBars", "fills"}
SMALL_RUN: dict[str, Any] = {
    "seed": 44210,
    "days": 40,
    "n_null": 3,
    "n_planted": 2,
    "n_fit": 2,
    "n_validate": 2,
    "resamples": 100,
}
PLANTED_BETA = 0.002


# 1. Fixtures and helpers


@pytest.fixture(autouse=True)
def bootstrap_seed(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """The study's bootstrap seed set to a test seed, and its cache of index sequences emptied before and after."""
    monkeypatch.setattr(dr2, "BOOT_SEED", 44200)
    dr2._INDEX_CACHE.clear()
    yield 44200
    dr2._INDEX_CACHE.clear()


@pytest.fixture(autouse=True)
def registered_values_out_of_reach(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail a panel made with the registered seed of the check and a draw made on the study's registered seed."""
    real_make = calibrate_dr2.make_panel
    real_indices = dr2._indices

    def guarded_make(
        seed: int, stream: int, panel: int, beta: float, days: int = calibrate_dr2.DAYS
    ) -> calibrate_dr2.SynthPanel:
        if seed == REGISTERED_CHECK_SEED:
            raise AssertionError("a test made a panel with the registered seed of the check")
        return real_make(seed, stream, panel, beta, days)

    def guarded_indices(n: int, resamples: int) -> np.ndarray:
        if dr2.BOOT_SEED == REGISTERED_BOOT_SEED:
            raise AssertionError("a test drew on the registered bootstrap seed of the study")
        return real_indices(n, resamples)

    monkeypatch.setattr(calibrate_dr2, "make_panel", guarded_make)
    monkeypatch.setattr(dr2, "_indices", guarded_indices)


def make(seed: int, stream: int, panel: int, beta: float, days: int) -> calibrate_dr2.SynthPanel:
    return calibrate_dr2.make_panel(seed, stream, panel, beta, days)


def panel_4h(synth: calibrate_dr2.SynthPanel) -> dr1.Panel:
    return dr1.build_panel(synth.frames_4h, BAR_MS, FIRST, synth.end_ms)


def constant_readings(synth: calibrate_dr2.SynthPanel) -> calibrate_dr2.SynthPanel:
    """The same panel with every reading of both levels replaced by 0.5, so that no coin-bar has a z."""
    slots = {}
    for symbol, coin in synth.slots.items():
        constant = {level: np.full(coin.start.size, 0.5) for level in coin.value}
        slots[symbol] = depth.CoinSlots(start=coin.start, snapshots=coin.snapshots, value=constant, kept=coin.kept)
    return dataclasses.replace(synth, slots=slots)


def ar1(first: np.ndarray, noise: np.ndarray, phi: float) -> np.ndarray:
    out = np.empty_like(noise)
    out[0] = first
    scale = math.sqrt(1.0 - phi**2)
    for k in range(1, noise.shape[0]):
        out[k] = phi * out[k - 1] + scale * noise[k]
    return out


def fixed_fit(monkeypatch: pytest.MonkeyPatch, beta: float = PLANTED_BETA) -> None:
    """Replace `fit_beta` by a fit that succeeded at `beta`, without any evaluation."""
    fit = calibrate_dr2.FitResult(True, beta, ((0.0, 0.1), (beta, 3.0)))
    monkeypatch.setattr(calibrate_dr2, "fit_beta", lambda evaluate: fit)


def fixed_sharpe(monkeypatch: pytest.MonkeyPatch, value: float) -> list[tuple[Any, ...]]:
    """Replace `pooled_sharpe` by a function that returns `value`, and return the list of its calls."""
    calls: list[tuple[Any, ...]] = []

    def fake(
        beta: float,
        stream: int,
        n_panels: int,
        *,
        seed: int,
        days: int = calibrate_dr2.DAYS,
        on_panel: Callable[[int], None] | None = None,
    ) -> float:
        calls.append((beta, stream, n_panels, seed, days))
        return value

    monkeypatch.setattr(calibrate_dr2, "pooled_sharpe", fake)
    return calls


def edit_readings(monkeypatch: pytest.MonkeyPatch, edit: Callable[[calibrate_dr2.SynthPanel, dict], None]) -> None:
    """Replace `read_panel` by the real one followed by `edit(synth, cells)` on its result."""
    real = calibrate_dr2.read_panel

    def wrapped(
        synth: calibrate_dr2.SynthPanel, *, zero_cost: bool = False, resamples: int = dr2.RESAMPLES
    ) -> dict[str, dict[str, Any]]:
        cells = real(synth, zero_cost=zero_cost, resamples=resamples)
        edit(synth, cells)
        return cells

    monkeypatch.setattr(calibrate_dr2, "read_panel", wrapped)


# 2. The constants


def test_constants_are_the_ones_of_the_brief():
    c = calibrate_dr2
    assert c.CHECK_SEED == 20270252
    assert c.PROBE_SEED == 44950
    assert c.CHECK_SEED != REGISTERED_BOOT_SEED
    assert not 44200 <= c.PROBE_SEED <= 44299
    assert (c.DAYS, c.BARS_PER_DAY) == (730, 6)
    assert c.SIGMA == 0.016
    assert c.PHI_1 == 0.90**4
    assert c.PHI_U == 0.97**4
    assert (c.MIX_1, c.MIX_U) == (0.6, 0.8)
    assert (c.FUNDING_MEAN, c.FUNDING_SD) == (0.0001, 0.0002)
    assert c.START_PRICE == 100.0
    assert (c.STREAM_NULL, c.STREAM_PLANTED, c.STREAM_FIT, c.STREAM_VALIDATE) == (0, 1, 2, 3)
    assert (c.N_NULL, c.N_PLANTED, c.N_FIT, c.N_VALIDATE) == (200, 20, 60, 100)
    assert c.TARGET_SHARPE == 3.0
    assert c.FIT_TOLERANCE == 0.02
    assert (c.VALIDATE_LOW, c.VALIDATE_HIGH) == (2.7, 3.3)
    assert c.BETA_FIRST == 0.001
    assert c.MAX_EVALUATIONS == 8
    assert c.PLANT_LAG_BARS == 2
    assert c.BAR_MS == 14_400_000 == INTERVAL_MS["4h"] == dr2.LENGTH_MS
    assert c.DAY_MS == 86_400_000 == dr1.DAY_MS
    assert c.BAR_MS * c.BARS_PER_DAY == c.DAY_MS
    assert c.FUNDING_STEP_MS == 28_800_000
    assert c.SLOT_OFFSET_MS == c.BAR_MS - 300_000
    assert (c.PLANTED_CELL, c.PLANTED_LEVEL, c.PLANTED_BAND) == ("dr2-l1-b25", 1, 0.25)
    assert (c.PLANTED_CELL, c.PLANTED_LEVEL, c.PLANTED_BAND) in dr2.CELLS
    assert c.PROGRESS_EVERY == 20
    assert c.EXIT_CODES == {"PASS": 0, "FAIL": 1, "GENERATOR NOT CALIBRATED": 3, "EMPTY BOOK": 4}
    assert c.EXIT_REFUSED == 2
    assert c.CHECK_FILE == "dr2-check.json"
    assert c.PROBE_FILE == "dr2-probe.json"
    assert c.MARK == "SANDBOX, exploration, no claim. DR2 synthetic check, read first and alone by the research lead."
    assert c.PROBE_MARK == "SANDBOX, exploration, no claim. DR2 synthetic check, timing run, seconds only."
    assert c.RESULT_KEYS == (
        "mark",
        "constants",
        "seed",
        "days",
        "nNull",
        "nPlanted",
        "nFit",
        "nValidate",
        "resamples",
        "nullPassA",
        "nullPassB",
        "plantedPass",
        "maxNullPass",
        "minPlantedPass",
        "notReadable",
        "emptyCells",
        "evaluations",
        "fitted",
        "fittedBeta",
        "validationSharpe",
        "calibrated",
        "verdict",
        "nullPanels",
        "plantedPanels",
    )
    recorded = c.constants()
    assert recorded["CHECK_SEED"] == c.CHECK_SEED
    assert recorded["PLANT_LAG_BARS"] == 2
    assert recorded["PLANTED_CELL"] == "dr2-l1-b25"
    assert json.loads(json.dumps(recorded)) == recorded


def test_bootstrap_seed_fixture_replaces_the_study_seed_and_empties_its_cache():
    assert dr2.BOOT_SEED == 44200
    assert dr2.BOOT_SEED != REGISTERED_BOOT_SEED
    assert dr2._INDEX_CACHE == {}


# 3. The panel maker


def test_make_panel_shapes_and_draw_order():
    days = 30
    synth = make(44201, 0, 0, 0.0, days)
    bars = days * 6
    n = len(dr1.COINS)
    assert synth.symbols == tuple(dr1.COINS)
    assert list(synth.frames_4h) == list(dr1.COINS)
    assert list(synth.funding) == list(dr1.COINS)
    assert list(synth.slots) == list(dr1.COINS)
    for array in (synth.eps, synth.x1, synth.x5):
        assert array.shape == (bars, n)
    assert synth.end_ms == FIRST + days * 86_400_000
    assert (synth.seed, synth.stream, synth.panel, synth.beta, synth.days) == (44201, 0, 0, 0.0, days)

    rng = np.random.default_rng([44201, 0, 0])
    z0 = rng.standard_normal(n)
    eta = rng.standard_normal((bars, n))
    u0 = rng.standard_normal(n)
    nu = rng.standard_normal((bars, n))
    eps = rng.standard_normal((bars, n))
    fr = rng.standard_normal((days * 3 + 1, n))
    z = ar1(z0, eta, calibrate_dr2.PHI_1)
    u = ar1(u0, nu, calibrate_dr2.PHI_U)
    assert np.array_equal(synth.x1, np.tanh(z))
    assert np.array_equal(synth.x5, np.tanh(calibrate_dr2.MIX_1 * z + calibrate_dr2.MIX_U * u))
    assert np.array_equal(synth.eps, eps)
    for i, symbol in enumerate(synth.symbols):
        rows = synth.funding[symbol]
        assert np.array_equal(rows["rate"].to_numpy(), calibrate_dr2.FUNDING_MEAN + calibrate_dr2.FUNDING_SD * fr[:, i])
        assert np.array_equal(synth.slots[symbol].value[1], synth.x1[:, i])
        assert np.array_equal(synth.slots[symbol].value[5], synth.x5[:, i])

    assert np.all(np.abs(synth.x1) < 1.0)
    assert np.all(np.abs(synth.x5) < 1.0)


def test_make_panel_is_a_pure_function_of_its_arguments():
    a = make(44202, 0, 0, 0.0, 20)
    b = make(44202, 0, 0, 0.0, 20)
    assert np.array_equal(a.x1, b.x1)
    assert np.array_equal(a.x5, b.x5)
    assert np.array_equal(a.eps, b.eps)
    for symbol in a.symbols:
        pd.testing.assert_frame_equal(a.frames_4h[symbol], b.frames_4h[symbol])
        pd.testing.assert_frame_equal(a.funding[symbol], b.funding[symbol])
    other_panel = make(44202, 0, 1, 0.0, 20)
    other_stream = make(44202, 1, 0, 0.0, 20)
    other_seed = make(44203, 0, 0, 0.0, 20)
    for other in (other_panel, other_stream, other_seed):
        assert not np.array_equal(a.x1, other.x1)
        assert not np.array_equal(a.eps, other.eps)


def test_draws_do_not_depend_on_beta():
    a = make(44204, 0, 0, 0.0, 20)
    b = make(44204, 0, 0, PLANTED_BETA, 20)
    assert a.beta == 0.0 and b.beta == PLANTED_BETA
    assert np.array_equal(a.x1, b.x1)
    assert np.array_equal(a.x5, b.x5)
    assert np.array_equal(a.eps, b.eps)
    for symbol in a.symbols:
        pd.testing.assert_frame_equal(a.funding[symbol], b.funding[symbol])
        assert np.array_equal(a.slots[symbol].start, b.slots[symbol].start)
        assert np.array_equal(a.slots[symbol].value[1], b.slots[symbol].value[1])
        assert np.array_equal(a.slots[symbol].value[5], b.slots[symbol].value[5])
        open_a = a.frames_4h[symbol]["open"].to_numpy()
        open_b = b.frames_4h[symbol]["open"].to_numpy()
        # The first planted term sits in the return of bar 2, so the opens of bars 0 to 2 are the same.
        assert np.array_equal(open_a[:3], open_b[:3])
        assert not np.array_equal(open_a[3:], open_b[3:])


def test_make_panel_refuses_bad_arguments():
    with pytest.raises(ValueError):
        make(44205, 0, 0, 0.0, 0)
    with pytest.raises(ValueError):
        make(44205, 0, 0, 0.0, True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        make(44205, 0, 0, float("nan"), 5)
    with pytest.raises(ValueError):
        make(44205, 0, 0, float("inf"), 5)


def test_prices_are_rebuilt_from_noise_readings_and_beta():
    beta = PLANTED_BETA
    synth = make(44206, 0, 0, beta, 25)
    signal = (synth.x1 + synth.x5) / 2.0
    log_return = calibrate_dr2.SIGMA * synth.eps - calibrate_dr2.SIGMA**2 / 2.0
    log_return[2:] = log_return[2:] - beta * signal[:-2]
    path = calibrate_dr2.START_PRICE * np.exp(
        np.vstack([np.zeros((1, signal.shape[1])), np.cumsum(log_return, axis=0)])
    )
    for i, symbol in enumerate(synth.symbols):
        frame = synth.frames_4h[symbol]
        assert np.max(np.abs(frame["open"].to_numpy() / path[:-1, i] - 1.0)) < 1e-12
        assert np.max(np.abs(frame["close"].to_numpy() / path[1:, i] - 1.0)) < 1e-12
        assert frame["open"].iloc[0] == calibrate_dr2.START_PRICE
        assert np.array_equal(frame["close"].to_numpy()[:-1], frame["open"].to_numpy()[1:])


def test_the_planted_lag_is_two_bars_in_the_array_and_lag_one_in_dr2_terms():
    """Errata build note 3: the return of the bar that opens at c uses the reading of the bar that closed at c - 4h."""
    beta = PLANTED_BETA
    synth = make(44207, 0, 0, beta, 30)
    signal = (synth.x1 + synth.x5) / 2.0
    for i, symbol in enumerate(synth.symbols):
        frame = synth.frames_4h[symbol]
        realised = np.log(frame["close"].to_numpy() / frame["open"].to_numpy())
        planted = realised - (calibrate_dr2.SIGMA * synth.eps[:, i] - calibrate_dr2.SIGMA**2 / 2.0)
        assert np.max(np.abs(planted[:2])) < 1e-12
        assert np.max(np.abs(planted[2:] + beta * signal[:-2, i])) < 1e-12
        # Neither lag 1 nor lag 0 of the array fits.
        assert np.max(np.abs(planted[2:] + beta * signal[1:-1, i])) > 1e-5
        assert np.max(np.abs(planted[2:] + beta * signal[2:, i])) > 1e-5
        # Bar k opens at c, and bar k - 2 is the bar that closed at c - 4h.
        open_time = frame["openTime"].to_numpy()
        close_time = open_time + BAR_MS
        assert np.array_equal(close_time[:-2], open_time[2:] - BAR_MS)


def test_a_planted_relation_pays_the_fade_and_none_pays_nothing():
    def mean_net(beta: float) -> float:
        synth = make(44208, 0, 0, beta, 40)
        panel = panel_4h(synth)
        _readings, z = dr2.level_z(1, panel, synth.slots)
        built = dr2.cell_series(z, 0.25, panel, synth.funding)
        return float(np.mean(built.daily.net))

    planted = mean_net(0.02)
    plain = mean_net(0.0)
    assert planted > 0.0
    assert planted > plain


# 4. Frames, slots, funding, coverage


def test_frames_have_the_bar_columns_and_the_four_hour_grid():
    days = 12
    synth = make(44209, 0, 0, 0.0, days)
    for symbol in synth.symbols:
        frame = synth.frames_4h[symbol]
        assert tuple(frame.columns) == BAR_COLUMNS
        assert len(frame) == days * 6
        assert frame["openTime"].iloc[0] == FIRST
        assert np.all(np.diff(frame["openTime"].to_numpy()) == BAR_MS)
        assert np.all(frame["high"] >= np.maximum(frame["open"], frame["close"]))
        assert np.all(frame["low"] <= np.minimum(frame["open"], frame["close"]))
        assert np.all(frame[["volume", "quoteVolume", "trades", "takerBuyVolume"]].to_numpy() == 1.0)


def test_funding_rows_are_eight_hours_apart_from_the_first_open_to_the_end():
    for days in (15, 730):
        synth = make(44211, 0, 0, 0.0, days)
        for symbol in synth.symbols:
            rows = synth.funding[symbol]
            assert len(rows) == days * 3 + 1
            times = rows["time"].to_numpy()
            assert times[0] == FIRST
            assert times[-1] == synth.end_ms
            assert np.all(np.diff(times) == 28_800_000)
            assert np.all(rows["intervalHours"].to_numpy() == 8.0)


def test_the_slot_of_a_bar_is_the_one_the_study_picks_for_that_bar():
    synth = make(44212, 0, 0, 0.0, 20)
    panel = panel_4h(synth)
    for symbol in synth.symbols:
        slots = synth.slots[symbol]
        assert np.array_equal(slots.start, panel.open_ms + calibrate_dr2.SLOT_OFFSET_MS)
        assert np.all(slots.snapshots == 1)
        assert np.all(slots.kept[1] == 1) and np.all(slots.kept[5] == 1)
    for level, column in ((1, synth.x1), (5, synth.x5)):
        readings, z = dr2.level_z(level, panel, synth.slots)
        assert readings.shape == column.shape
        assert np.array_equal(readings, column)
        assert z.shape == column.shape


def test_a_panel_has_no_bad_and_no_missing_bar_and_every_coin_day_is_covered():
    days = 30
    synth = make(44213, 0, 0, PLANTED_BETA, days)
    panel = panel_4h(synth)
    assert panel.opens.shape == (days * 6, len(dr1.COINS))
    assert panel.symbols == tuple(dr1.COINS)
    assert all(count == 0 for count in panel.bad_bars.values())
    assert all(count == 0 for count in panel.missing.values())
    assert np.all(np.isfinite(panel.opens)) and np.all(np.isfinite(panel.closes))
    covered = dr1.coverage(panel, np.ones(panel.opens.shape), synth.funding)
    assert covered.uncovered_count == 0
    assert covered.share == 0.0
    assert covered.held_count == len(dr1.COINS) * days
    assert covered.held_count > 0
    assert all(gaps == [] for gaps in covered.gaps.values())


# 5. Helpers copied from DR1


def test_copied_helpers_equal_those_of_dr1():
    rng = np.random.default_rng(44214)
    first = rng.standard_normal(10)
    noise = rng.standard_normal((50, 10))
    for phi in (0.9**4, 0.97**4, 0.3):
        assert np.array_equal(
            calibrate_dr2._latent(first, noise, phi),
            calibrate_dr1._latent(first, noise, phi),
        )

    series = [
        rng.standard_normal(40),
        np.zeros(5),
        np.ones(1),
        np.array([]),
        np.array([1.0, 1.0, 1.0]),
        np.array([0.5, float("nan"), 1.0]),
    ]
    for values in series:
        a = calibrate_dr2.sharpe_of(values)
        b = calibrate_dr1.sharpe_of(values)
        assert (math.isnan(a) and math.isnan(b)) or a == b

    for n in range(0, 301):
        assert calibrate_dr2.max_null_pass(n) == calibrate_dr1.max_null_pass(n)
        assert calibrate_dr2.min_planted_pass(n) == calibrate_dr1.min_planted_pass(n)
    assert calibrate_dr2.max_null_pass(200) == 10
    assert calibrate_dr2.min_planted_pass(20) == 16

    for fitted in (True, False):
        for sharpe in (None, float("nan"), 2.0, 2.7, 3.0, 3.3, 3.31):
            fit2 = calibrate_dr2.FitResult(fitted, 0.001 if fitted else None, ())
            fit1 = calibrate_dr1.FitResult(fitted, 0.001 if fitted else None, ())
            assert calibrate_dr2.generator_calibrated(fit2, sharpe) == calibrate_dr1.generator_calibrated(fit1, sharpe)

    for value in (None, 1.5, float("nan"), float("inf"), np.float64(2.5), 3):
        assert calibrate_dr2._finite_or_none(value) == calibrate_dr1._finite_or_none(value)

    sample = {
        "a": np.float64(1.5),
        "b": [np.int64(3), float("nan"), (np.bool_(True), float("inf"))],
        "c": np.array([1.0, float("nan")]),
        "d": "text",
        "e": None,
    }
    assert calibrate_dr2._clean(sample) == calibrate_dr1._clean(sample)
    assert calibrate_dr2._clean(sample)["b"] == [3, None, [True, None]]

    times = np.arange(4, dtype=np.int64) * BAR_MS
    opens = np.array([1.0, 2.0, 3.0, 4.0])
    closes = np.array([2.0, 1.0, 4.0, 3.0])
    pd.testing.assert_frame_equal(
        calibrate_dr2._bar_frame(times, opens, closes), calibrate_dr1._bar_frame(times, opens, closes)
    )


def test_check_out_dir_refuses_a_used_folder(tmp_path):
    fresh = tmp_path / "fresh"
    assert calibrate_dr2._check_out_dir(fresh) == fresh
    fresh.mkdir()
    assert calibrate_dr2._check_out_dir(fresh) == fresh
    (fresh / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(calibrate_dr2.CheckError):
        calibrate_dr2._check_out_dir(fresh)
    with pytest.raises(calibrate_dr2.CheckError):
        calibrate_dr2._check_out_dir(fresh / "x.txt")


def test_progress_lines_hold_a_count_and_seconds_only(capsys):
    started = time.monotonic()
    calibrate_dr2._progress("null panels", 19, 200, started)
    assert capsys.readouterr().err == ""
    calibrate_dr2._progress("null panels", 20, 200, started)
    line = capsys.readouterr().err
    assert re.fullmatch(r"null panels: 20 of 200 panels, \d+ s\n", line)


# 6. fit_beta and the calibration band


def test_fit_beta_finds_a_linear_relation_in_three_evaluations():
    fit = calibrate_dr2.fit_beta(lambda beta: -1.0 + 8000.0 * beta)
    assert fit.fitted
    assert len(fit.evaluations) == 3
    assert fit.beta is not None and abs(fit.beta - 0.0005) < 1e-6
    assert fit.evaluations[0] == (0.0, -1.0)
    assert fit.evaluations[1][0] == calibrate_dr2.BETA_FIRST

    slow = calibrate_dr2.fit_beta(lambda beta: -1.0 + 2000.0 * beta)
    assert slow.fitted and len(slow.evaluations) == 3
    assert slow.beta is not None and abs(slow.beta - 0.002) < 1e-6


def test_fit_beta_stops_at_the_first_evaluation_within_the_tolerance():
    exact = calibrate_dr2.fit_beta(lambda beta: 3.0)
    assert exact.fitted and exact.beta == 0.0 and len(exact.evaluations) == 1

    edge = calibrate_dr2.fit_beta(lambda beta: 3.0 - calibrate_dr2.FIT_TOLERANCE / 2.0)
    assert edge.fitted and len(edge.evaluations) == 1

    # A mildly concave relation needs a fourth evaluation, and the search stops on the first one within 0.02 of 3.
    curved = calibrate_dr2.fit_beta(lambda beta: -1.0 + 3000.0 * beta + 1.0e5 * beta**2)
    assert curved.fitted
    assert len(curved.evaluations) in (3, 4)
    assert curved.beta == curved.evaluations[-1][0]
    assert abs(curved.evaluations[-1][1] - 3.0) <= calibrate_dr2.FIT_TOLERANCE
    assert all(abs(sharpe - 3.0) > calibrate_dr2.FIT_TOLERANCE for _beta, sharpe in curved.evaluations[:-1])


def test_fit_beta_gives_up_on_equal_sharpes_on_a_falling_relation_and_on_a_value_that_is_not_finite():
    flat = calibrate_dr2.fit_beta(lambda beta: 1.0)
    assert not flat.fitted and flat.beta is None
    assert len(flat.evaluations) == 2

    falling = calibrate_dr2.fit_beta(lambda beta: -1.0 - 8000.0 * beta)
    assert not falling.fitted and falling.beta is None
    assert len(falling.evaluations) == 2

    not_finite_first = calibrate_dr2.fit_beta(lambda beta: float("nan"))
    assert not not_finite_first.fitted and len(not_finite_first.evaluations) == 1

    not_finite_second = calibrate_dr2.fit_beta(lambda beta: 1.0 if beta == 0.0 else float("inf"))
    assert not not_finite_second.fitted and not_finite_second.beta is None
    assert len(not_finite_second.evaluations) == 2


def test_fit_beta_gives_up_after_the_evaluation_cap():
    calls = {"n": 0}

    def creeping(beta: float) -> float:
        # Every secant step is positive and finite, and no value comes near the target.
        value = 1.0 + 0.1 * calls["n"]
        calls["n"] += 1
        return value

    fit = calibrate_dr2.fit_beta(creeping)
    assert not fit.fitted and fit.beta is None
    assert len(fit.evaluations) == calibrate_dr2.MAX_EVALUATIONS == 8
    assert calls["n"] == 8


def test_generator_is_calibrated_only_inside_the_band():
    fitted = calibrate_dr2.FitResult(True, 0.002, ((0.0, -1.0), (0.002, 3.0)))
    unfitted = calibrate_dr2.FitResult(False, None, ((0.0, -1.0),))
    assert calibrate_dr2.generator_calibrated(fitted, 2.7)
    assert calibrate_dr2.generator_calibrated(fitted, 3.3)
    assert not calibrate_dr2.generator_calibrated(fitted, 2.69)
    assert not calibrate_dr2.generator_calibrated(fitted, 3.31)
    assert not calibrate_dr2.generator_calibrated(fitted, None)
    assert not calibrate_dr2.generator_calibrated(fitted, float("nan"))
    assert not calibrate_dr2.generator_calibrated(unfitted, 3.0)


def test_pooled_sharpe_pools_all_days_and_rises_with_beta():
    low = calibrate_dr2.pooled_sharpe(0.0, 0, 2, seed=44215, days=40)
    high = calibrate_dr2.pooled_sharpe(0.02, 0, 2, seed=44215, days=40)
    seen: list[int] = []
    again = calibrate_dr2.pooled_sharpe(0.02, 0, 2, seed=44215, days=40, on_panel=seen.append)
    assert np.isfinite(low) and np.isfinite(high)
    assert high > low
    assert again == high
    assert seen == [1, 2]

    parts = []
    for index in range(2):
        synth = make(44215, 0, index, 0.02, 40)
        panel = panel_4h(synth)
        _readings, z = dr2.level_z(1, panel, synth.slots)
        parts.append(dr2.cell_series(z, 0.25, panel, synth.funding).daily.net)
    assert high == calibrate_dr2.sharpe_of(np.concatenate(parts))
    assert math.isnan(calibrate_dr2.pooled_sharpe(0.0, 0, 0, seed=44215, days=40))


# 7. The verdict


def test_verdict_follows_the_order_of_the_brief():
    verdict = calibrate_dr2.verdict
    # Arguments: null pass A, null pass B, null empty cells, calibrated, planted pass, planted empty cells, then the
    # number of null panels and of planted panels.
    assert verdict(0, 0, 0, True, 20, 0, 200, 20) == "PASS"
    assert verdict(10, 10, 0, True, 16, 0, 200, 20) == "PASS"
    assert verdict(2, 2, 0, True, 4, 0, 40, 5) == "PASS"

    # 1. A loose null reading, in either reading, is a FAIL, ahead of everything else.
    assert verdict(11, 0, 0, True, 20, 0, 200, 20) == "FAIL"
    assert verdict(0, 11, 0, True, 20, 0, 200, 20) == "FAIL"
    assert verdict(11, 0, 0, False, None, 0, 200, 20) == "FAIL"
    assert verdict(11, 0, 5, False, None, 0, 200, 20) == "FAIL"
    assert verdict(0, 11, 5, True, 20, 3, 200, 20) == "FAIL"

    # 2. An empty cell of a null panel comes after a loose null and before the calibration line.
    assert verdict(0, 0, 1, True, 20, 0, 200, 20) == "EMPTY BOOK"
    assert verdict(0, 0, 1, False, None, 0, 200, 20) == "EMPTY BOOK"
    assert verdict(10, 10, 4, False, None, 0, 200, 20) == "EMPTY BOOK"

    # 3. A generator that is not calibrated, with no planted count.
    assert verdict(0, 0, 0, False, None, 0, 200, 20) == "GENERATOR NOT CALIBRATED"
    assert verdict(10, 10, 0, False, None, 0, 200, 20) == "GENERATOR NOT CALIBRATED"
    assert verdict(0, 0, 0, False, None, 3, 200, 20) == "GENERATOR NOT CALIBRATED"

    # 4. An empty cell of a planted panel, ahead of a weak planted reading.
    assert verdict(0, 0, 0, True, 20, 1, 200, 20) == "EMPTY BOOK"
    assert verdict(0, 0, 0, True, 3, 1, 200, 20) == "EMPTY BOOK"

    # 5. A weak planted reading.
    assert verdict(0, 0, 0, True, 15, 0, 200, 20) == "FAIL"
    assert verdict(0, 0, 0, True, 0, 0, 200, 20) == "FAIL"
    assert verdict(0, 0, 0, True, 4, 0, 40, 5) == "PASS"
    assert verdict(0, 0, 0, True, 3, 0, 40, 5) == "FAIL"
    assert verdict(3, 0, 0, True, 5, 0, 40, 5) == "FAIL"

    # A calibrated generator needs its planted count.
    with pytest.raises(ValueError):
        verdict(0, 0, 0, True, None, 0, 200, 20)


def test_exit_codes():
    assert calibrate_dr2.exit_code("PASS") == 0
    assert calibrate_dr2.exit_code("FAIL") == 1
    assert calibrate_dr2.exit_code("GENERATOR NOT CALIBRATED") == 3
    assert calibrate_dr2.exit_code("EMPTY BOOK") == 4
    assert calibrate_dr2.EXIT_REFUSED == 2
    with pytest.raises(KeyError):
        calibrate_dr2.exit_code("MAYBE")
    assert set(calibrate_dr2.EXIT_CODES.values()) | {calibrate_dr2.EXIT_REFUSED} == {0, 1, 2, 3, 4}


# 8. Reading a panel


def test_read_panel_gives_the_four_cells_and_the_zero_cost_reading_is_the_gross_of_the_costed_run():
    synth = make(44216, 0, 0, 0.003, 60)
    panel = panel_4h(synth)
    cells = calibrate_dr2.read_panel(synth, zero_cost=True, resamples=200)
    assert list(cells) == CELL_IDS
    for cell_id, level, band in dr2.CELLS:
        entry = cells[cell_id]
        assert set(entry) == BASE_KEYS | {"zeroCost"}
        # A panel of 60 days has at most 60 days, fewer than the minimum of the study, so every cell is NOT READABLE.
        assert entry["outcome"] == dr1.OUTCOME_NOT_READABLE
        assert 0 < entry["days"] <= 60
        assert entry["uncoveredShare"] == 0.0
        assert 0.0 <= entry["noZShare"] <= 1.0
        assert entry["heldCoinBars"] > 0 and entry["fills"] > 0
        assert set(entry["zeroCost"]) == {"outcome", "net", "netFree"}
        assert entry["zeroCost"]["outcome"] == dr1.OUTCOME_NOT_READABLE
        for scored in (entry["net"], entry["netFree"], entry["zeroCost"]["net"], entry["zeroCost"]["netFree"]):
            assert set(scored) == {"point", "low", "high"}
            assert all(isinstance(value, float) for value in scored.values())

        # The identity of the brief: with every cost off the positions are the same, the daily net is the gross of the
        # costed run and the daily net free is its free.
        _readings, z = dr2.level_z(level, panel, synth.slots)
        costed = dr2.cell_series(z, band, panel, synth.funding)
        free_of_cost = dr2_book.run_book(
            panel.open_ms,
            panel.opens,
            panel.closes,
            z,
            panel.symbols,
            [0.0] * len(panel.symbols),
            {},
            BAR_MS,
            band,
            fee_bps=0.0,
        )
        daily = dr2_book.daily_series(panel.open_ms, free_of_cost)
        assert np.array_equal(free_of_cost.weights, costed.book.weights), cell_id
        assert float(np.sum(costed.daily.cost)) > 0.0, cell_id
        assert float(np.sum(np.abs(costed.daily.funding))) > 0.0, cell_id
        assert np.all(daily.cost == 0.0) and np.all(daily.funding == 0.0), cell_id
        assert daily.days.shape == costed.daily.days.shape
        assert np.max(np.abs(daily.net - costed.daily.gross)) < 1e-12, cell_id
        assert np.max(np.abs(daily.net_free - costed.daily.free)) < 1e-12, cell_id
        # The zero-cost reading scores exactly those two series.
        assert entry["zeroCost"]["net"]["point"] == float(np.mean(costed.daily.gross))
        assert entry["zeroCost"]["netFree"]["point"] == float(np.mean(costed.daily.free))
        assert entry["net"]["point"] == float(np.mean(costed.daily.net))
        assert entry["heldCoinBars"] == int(np.count_nonzero(costed.book.weights))
        assert entry["fills"] == int(np.count_nonzero(costed.book.fills))
        assert entry["days"] == int(costed.daily.days.size)

    plain = calibrate_dr2.read_panel(synth, resamples=200)
    assert all(set(entry) == BASE_KEYS for entry in plain.values())
    assert {cell_id: entry["net"] for cell_id, entry in plain.items()} == {
        cell_id: entry["net"] for cell_id, entry in cells.items()
    }


def test_the_wider_band_trades_less_than_the_narrower_one():
    synth = make(44217, 0, 0, PLANTED_BETA, 60)
    cells = calibrate_dr2.read_panel(synth, resamples=100)
    # The wider band holds fewer fills than the narrower one at the same level.
    assert cells["dr2-l1-b50"]["fills"] < cells["dr2-l1-b25"]["fills"]
    assert cells["dr2-l5-b50"]["fills"] < cells["dr2-l5-b25"]["fills"]


# 9. Build note 5: an empty book cannot pass silently


def test_a_planted_panel_holds_coin_bars_and_fills_in_every_cell():
    synth = make(44218, 1, 0, PLANTED_BETA, 120)
    cells = calibrate_dr2.read_panel(synth, resamples=100)
    assert list(cells) == CELL_IDS
    for cell_id, entry in cells.items():
        assert entry["heldCoinBars"] > 0, cell_id
        assert entry["fills"] > 0, cell_id
        assert entry["days"] > 0, cell_id


def test_a_panel_with_constant_readings_holds_nothing_in_any_cell():
    synth = constant_readings(make(44219, 0, 0, PLANTED_BETA, 60))
    cells = calibrate_dr2.read_panel(synth, zero_cost=True, resamples=100)
    for cell_id, entry in cells.items():
        assert entry["heldCoinBars"] == 0, cell_id
        assert entry["fills"] == 0, cell_id
        assert entry["days"] == 0, cell_id
        assert entry["outcome"] == dr1.OUTCOME_NOT_READABLE, cell_id
        assert entry["zeroCost"]["outcome"] == dr1.OUTCOME_NOT_READABLE, cell_id
        assert entry["net"] == {"point": None, "low": None, "high": None}


def test_a_run_that_contains_an_empty_null_panel_ends_with_empty_book(monkeypatch, tmp_path):
    fixed_fit(monkeypatch)
    fixed_sharpe(monkeypatch, 3.0)
    real_make = calibrate_dr2.make_panel

    def with_empty_panel(seed: int, stream: int, panel: int, beta: float, days: int = calibrate_dr2.DAYS):
        synth = real_make(seed, stream, panel, beta, days)
        if stream == calibrate_dr2.STREAM_NULL and panel == 1:
            return constant_readings(synth)
        return synth

    monkeypatch.setattr(calibrate_dr2, "make_panel", with_empty_panel)
    result = calibrate_dr2.run_check(tmp_path / "empty-null", **SMALL_RUN)
    assert result["verdict"] == "EMPTY BOOK"
    assert result["nullPassA"] == 0 and result["nullPassB"] == 0
    assert result["emptyCells"] >= len(CELL_IDS)
    cells = result["nullPanels"][1]["cells"]
    assert all(entry["heldCoinBars"] == 0 for entry in cells.values())
    assert calibrate_dr2.exit_code(result["verdict"]) == 4


# 10. The run end to end


def check_json(out: Path) -> dict[str, Any]:
    text = (out / "dr2-check.json").read_text(encoding="utf-8")
    assert "NaN" not in text and "Infinity" not in text
    assert text.endswith("\n")
    return json.loads(text)


def test_run_check_with_a_calibrated_generator_runs_the_planted_branch_and_writes_once(monkeypatch, tmp_path):
    fixed_fit(monkeypatch)
    calls = fixed_sharpe(monkeypatch, 3.0)
    original = Path.write_text
    writes: list[str] = []

    def counting(self: Path, *args: Any, **kwargs: Any) -> int:
        writes.append(self.name)
        return original(self, *args, **kwargs)

    out = tmp_path / "check"
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "write_text", counting)
        result = calibrate_dr2.run_check(out, **SMALL_RUN)

    assert writes == ["dr2-check.json"]
    assert sorted(path.name for path in out.iterdir()) == ["dr2-check.json"]
    data = check_json(out)
    assert list(data) == list(calibrate_dr2.RESULT_KEYS)
    assert data == json.loads(json.dumps(result))
    assert data["mark"] == calibrate_dr2.MARK
    assert data["constants"]["CHECK_SEED"] == REGISTERED_CHECK_SEED
    assert (data["seed"], data["days"]) == (44210, 40)
    assert (data["nNull"], data["nPlanted"], data["nFit"], data["nValidate"], data["resamples"]) == (3, 2, 2, 2, 100)
    assert data["maxNullPass"] == 0 and data["minPlantedPass"] == 2
    assert data["fitted"] is True and data["fittedBeta"] == PLANTED_BETA
    assert data["validationSharpe"] == 3.0
    assert data["calibrated"] is True
    assert data["evaluations"] == [{"beta": 0.0, "sharpe": 0.1}, {"beta": PLANTED_BETA, "sharpe": 3.0}]
    # The validation read the stream 3 at the fitted beta with the test's own seed, and nothing else was drawn.
    assert calls == [(PLANTED_BETA, calibrate_dr2.STREAM_VALIDATE, 2, 44210, 40)]

    assert [panel["panel"] for panel in data["nullPanels"]] == [0, 1, 2]
    assert [panel["panel"] for panel in data["plantedPanels"]] == [0, 1]
    for panel in data["nullPanels"]:
        assert list(panel["cells"]) == CELL_IDS
        assert all("zeroCost" in entry for entry in panel["cells"].values())
    for panel in data["plantedPanels"]:
        assert list(panel["cells"]) == CELL_IDS
        assert all("zeroCost" not in entry for entry in panel["cells"].values())

    # Forty days are fewer than the minimum of the study: every cell of the five panels is NOT READABLE, none passes,
    # and the weak planted reading is a FAIL.
    assert data["nullPassA"] == 0 and data["nullPassB"] == 0
    assert data["plantedPass"] == 0
    assert data["notReadable"] == 5 * len(CELL_IDS)
    assert data["emptyCells"] == 0
    assert data["verdict"] == "FAIL"


def test_run_check_with_every_planted_cell_passing_ends_with_pass(monkeypatch, tmp_path):
    fixed_fit(monkeypatch)
    fixed_sharpe(monkeypatch, 3.0)

    def make_pass(synth: calibrate_dr2.SynthPanel, cells: dict) -> None:
        if synth.stream == calibrate_dr2.STREAM_PLANTED:
            cells[calibrate_dr2.PLANTED_CELL]["outcome"] = dr1.OUTCOME_PASS

    edit_readings(monkeypatch, make_pass)
    result = calibrate_dr2.run_check(tmp_path / "pass", **SMALL_RUN)
    assert result["plantedPass"] == 2
    assert result["verdict"] == "PASS"
    assert calibrate_dr2.exit_code(result["verdict"]) == 0


def test_run_check_with_an_empty_planted_cell_ends_with_empty_book(monkeypatch, tmp_path):
    fixed_fit(monkeypatch)
    fixed_sharpe(monkeypatch, 3.0)

    def empty_one(synth: calibrate_dr2.SynthPanel, cells: dict) -> None:
        if synth.stream == calibrate_dr2.STREAM_PLANTED and synth.panel == 0:
            cells["dr2-l5-b50"]["heldCoinBars"] = 0
        if synth.stream == calibrate_dr2.STREAM_PLANTED:
            cells[calibrate_dr2.PLANTED_CELL]["outcome"] = dr1.OUTCOME_PASS

    edit_readings(monkeypatch, empty_one)
    result = calibrate_dr2.run_check(tmp_path / "empty-planted", **SMALL_RUN)
    # The planted cell passes in both panels, yet the empty cell of another one stops the study.
    assert result["plantedPass"] == 2
    assert result["emptyCells"] == 1
    assert result["verdict"] == "EMPTY BOOK"
    assert calibrate_dr2.exit_code(result["verdict"]) == 4


def test_run_check_with_a_planted_cell_that_never_passes_ends_with_fail(monkeypatch, tmp_path):
    fixed_fit(monkeypatch)
    fixed_sharpe(monkeypatch, 3.0)

    def never(synth: calibrate_dr2.SynthPanel, cells: dict) -> None:
        if synth.stream == calibrate_dr2.STREAM_PLANTED:
            cells[calibrate_dr2.PLANTED_CELL]["outcome"] = dr1.OUTCOME_UNRESOLVED
            # A PASS of another cell does not count.
            cells["dr2-l5-b25"]["outcome"] = dr1.OUTCOME_PASS

    edit_readings(monkeypatch, never)
    result = calibrate_dr2.run_check(tmp_path / "fail", **SMALL_RUN)
    assert result["plantedPass"] == 0
    assert result["emptyCells"] == 0
    assert result["verdict"] == "FAIL"
    assert calibrate_dr2.exit_code(result["verdict"]) == 1


def test_run_check_with_a_loose_null_ends_with_fail_even_beside_an_empty_panel(monkeypatch, tmp_path):
    fixed_fit(monkeypatch)
    fixed_sharpe(monkeypatch, 3.0)
    real_make = calibrate_dr2.make_panel

    def with_empty_panel(seed: int, stream: int, panel: int, beta: float, days: int = calibrate_dr2.DAYS):
        synth = real_make(seed, stream, panel, beta, days)
        return constant_readings(synth) if stream == calibrate_dr2.STREAM_NULL and panel == 1 else synth

    monkeypatch.setattr(calibrate_dr2, "make_panel", with_empty_panel)

    def loose(synth: calibrate_dr2.SynthPanel, cells: dict) -> None:
        if synth.stream == calibrate_dr2.STREAM_NULL and synth.panel == 0:
            cells["dr2-l1-b50"]["zeroCost"]["outcome"] = dr1.OUTCOME_PASS

    edit_readings(monkeypatch, loose)
    result = calibrate_dr2.run_check(tmp_path / "loose", **SMALL_RUN)
    assert result["nullPassA"] == 0 and result["nullPassB"] == 1
    assert result["emptyCells"] >= len(CELL_IDS)
    assert result["verdict"] == "FAIL"


def test_run_check_with_a_generator_that_is_not_calibrated_reads_no_planted_panel(monkeypatch, tmp_path):
    fixed_fit(monkeypatch)
    calls = fixed_sharpe(monkeypatch, 1.0)
    streams: list[int] = []
    real_make = calibrate_dr2.make_panel

    def recording(seed: int, stream: int, panel: int, beta: float, days: int = calibrate_dr2.DAYS):
        streams.append(stream)
        return real_make(seed, stream, panel, beta, days)

    monkeypatch.setattr(calibrate_dr2, "make_panel", recording)
    result = calibrate_dr2.run_check(tmp_path / "not-calibrated", **SMALL_RUN)
    assert result["verdict"] == "GENERATOR NOT CALIBRATED"
    assert result["calibrated"] is False and result["fitted"] is True
    assert result["validationSharpe"] == 1.0
    assert result["plantedPass"] is None and result["plantedPanels"] == []
    assert calibrate_dr2.STREAM_PLANTED not in streams
    assert set(streams) == {calibrate_dr2.STREAM_NULL}
    assert len(calls) == 1
    assert calibrate_dr2.exit_code(result["verdict"]) == 3


def test_run_check_with_a_fit_that_failed_reads_neither_validation_nor_planted_panels(monkeypatch, tmp_path):
    monkeypatch.setattr(
        calibrate_dr2, "fit_beta", lambda evaluate: calibrate_dr2.FitResult(False, None, ((0.0, 1.0), (0.001, 1.0)))
    )
    calls = fixed_sharpe(monkeypatch, 3.0)
    result = calibrate_dr2.run_check(tmp_path / "unfitted", **SMALL_RUN)
    assert calls == []
    assert result["fitted"] is False and result["fittedBeta"] is None
    assert result["validationSharpe"] is None
    assert result["calibrated"] is False
    assert result["verdict"] == "GENERATOR NOT CALIBRATED"
    assert result["plantedPass"] is None and result["plantedPanels"] == []


def test_run_check_end_to_end_with_the_real_fit_writes_a_parsable_record(tmp_path):
    out = tmp_path / "real"
    result = calibrate_dr2.run_check(
        out, seed=44211, days=30, n_null=2, n_planted=1, n_fit=2, n_validate=2, resamples=100
    )
    data = check_json(out)
    assert list(data) == list(calibrate_dr2.RESULT_KEYS)
    assert data == json.loads(json.dumps(result))
    assert data["verdict"] in calibrate_dr2.EXIT_CODES
    assert data["evaluations"][0]["beta"] == 0.0
    if len(data["evaluations"]) > 1:
        assert data["evaluations"][1]["beta"] == calibrate_dr2.BETA_FIRST
    assert data["fitted"] in (True, False)
    assert data["constants"]["N_NULL"] == 200
    assert len(data["nullPanels"]) == 2
    if not data["calibrated"]:
        assert data["plantedPass"] is None and data["plantedPanels"] == []
    else:
        assert len(data["plantedPanels"]) == 1


def test_the_output_folder_rule_holds_for_the_run_and_the_command_line(monkeypatch, tmp_path):
    fixed_fit(monkeypatch)
    fixed_sharpe(monkeypatch, 3.0)
    small = dict(SMALL_RUN, n_null=1, n_planted=1, days=20)
    empty = tmp_path / "empty"
    empty.mkdir()
    calibrate_dr2.run_check(empty, **small)
    assert [path.name for path in empty.iterdir()] == ["dr2-check.json"]
    with pytest.raises(calibrate_dr2.CheckError):
        calibrate_dr2.run_check(empty, **small)
    assert calibrate_dr2.main(["--out", str(empty)]) == calibrate_dr2.EXIT_REFUSED
    assert calibrate_dr2.main(["--probe", "--out", str(empty)]) == calibrate_dr2.EXIT_REFUSED
    a_file = tmp_path / "a-file"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(calibrate_dr2.CheckError):
        calibrate_dr2.run_check(a_file, **small)
    # A refused folder is refused before any panel is made.
    assert [path.name for path in empty.iterdir()] == ["dr2-check.json"]


# 11. The command line


@pytest.mark.parametrize(
    ("text", "code"), [("PASS", 0), ("FAIL", 1), ("GENERATOR NOT CALIBRATED", 3), ("EMPTY BOOK", 4)]
)
def test_main_returns_the_exit_code_of_the_verdict_and_prints_nothing(monkeypatch, tmp_path, capsys, text, code):
    seen: list[str] = []

    def fake(out_dir: str | Path) -> dict[str, str]:
        seen.append(str(out_dir))
        return {"verdict": text}

    monkeypatch.setattr(calibrate_dr2, "run_check", fake)
    target = str(tmp_path / "x")
    assert calibrate_dr2.main(["--out", target]) == code
    assert seen == [target]
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_main_probe_runs_the_probe_and_exits_zero(monkeypatch, tmp_path):
    seen: list[str] = []
    monkeypatch.setattr(calibrate_dr2, "run_probe", lambda out_dir: seen.append(str(out_dir)) or {})

    def refuse(out_dir: str | Path) -> dict[str, str]:
        raise AssertionError("the check must not run in probe mode")

    monkeypatch.setattr(calibrate_dr2, "run_check", refuse)
    target = str(tmp_path / "probe")
    assert calibrate_dr2.main(["--probe", "--out", target]) == 0
    assert seen == [target]
    with pytest.raises(SystemExit):
        calibrate_dr2.main([])


# 12. The probe


def test_probe_writes_seconds_only(tmp_path):
    out = tmp_path / "probe"
    result = calibrate_dr2.run_probe(out, days=20, resamples=200)
    text = (out / "dr2-probe.json").read_text(encoding="utf-8")
    data = json.loads(text)
    assert data == json.loads(json.dumps(result))
    assert sorted(path.name for path in out.iterdir()) == ["dr2-probe.json"]
    for key in ("outcome", "point", "low", "high", "mean"):
        assert key not in text
    assert data["mark"] == calibrate_dr2.PROBE_MARK
    assert list(data["cells"]) == CELL_IDS
    assert set(data["zSeconds"]) == {"level1", "level5"}

    def leaves(value: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
        if isinstance(value, dict):
            for key, item in value.items():
                yield from leaves(item, (*path, key))
        else:
            yield path, value

    named = {
        ("mark",): calibrate_dr2.PROBE_MARK,
        ("probeSeed",): calibrate_dr2.PROBE_SEED,
        ("days",): 20,
        ("resamples",): 200,
    }
    seen = 0
    for path, value in leaves(data):
        seen += 1
        if path in named:
            assert value == named[path]
        else:
            assert isinstance(value, float) and value >= 0.0, path
    # The four named leaves, three scalar seconds (panel, build, total), two z levels and three seconds per cell.
    assert seen == len(named) + 3 + 2 + 4 * 3
    assert data["makePanelSeconds"] >= 0.0
    for entry in data["cells"].values():
        assert set(entry) == {"cellSeriesSeconds", "scoreNetSeconds", "scoreNetFreeSeconds"}


# 13. The imports and the seeds of the source


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module is not None
            if node.module in ("sandbox", "sandbox.studies"):
                modules.update(f"{node.module}.{alias.name}" for alias in node.names)
            else:
                modules.add(node.module)
    return modules


def test_the_module_imports_only_what_the_brief_allows():
    path = Path(calibrate_dr2.__file__)
    modules = _imported_modules(path)
    allowed = {
        "__future__",
        "argparse",
        "json",
        "math",
        "sys",
        "time",
        "collections.abc",
        "dataclasses",
        "pathlib",
        "typing",
        "numpy",
        "pandas",
        "sandbox.depth",
        "sandbox.bars",
        "sandbox.dr2_book",
        "sandbox.studies.dr1_depth_rank",
        "sandbox.studies.dr2_depth_fade_banded",
    }
    assert modules <= allowed
    forbidden = (
        "sandbox.calibrate_dr1",
        "sandbox.measures",
        "sandbox.studies.m1_atlas",
        "sandbox.c1m_single",
        "sandbox.book",
        "sandbox.scan",
    )
    assert not any(module == name or module.startswith(f"{name}.") for module in modules for name in forbidden)

    # From the DR1 study the module names only the six things the brief lists.
    tree = ast.parse(path.read_text(encoding="utf-8"))
    used = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "dr1"
    }
    assert used <= {"COINS", "FIRST_OPEN_MS", "build_panel", "cell_outcome", "OUTCOME_PASS", "OUTCOME_NOT_READABLE"}
    assert {"COINS", "FIRST_OPEN_MS", "build_panel", "OUTCOME_PASS"} <= used


def test_source_holds_no_other_seed_and_reads_no_environment():
    text = Path(calibrate_dr2.__file__).read_text(encoding="utf-8")
    eight_digits = set(re.findall(r"(?<![\w.])\d{8,}(?![\w.])", text))
    five_digits = set(re.findall(r"(?<![\w.])\d{5}(?![\w.])", text))
    assert eight_digits == {str(REGISTERED_CHECK_SEED)}
    assert five_digits == {str(calibrate_dr2.PROBE_SEED)}
    assert "environ" not in text
    assert "getenv" not in text
    # The study's own bootstrap seed is never named here, in code or in a comment.
    assert str(REGISTERED_BOOT_SEED) not in text
    # Every generator is built from a list of three whole numbers.
    generators = re.findall(r"default_rng\(([^)]*)\)", text)
    assert generators and set(generators) == {"[seed, stream, panel]"}


def test_this_file_holds_no_seed_outside_the_test_range():
    text = Path(__file__).read_text(encoding="utf-8")
    five_digits = {int(number) for number in re.findall(r"(?<![\w.,])\d{5}(?![\w.,])", text)}
    assert five_digits - {44950} <= set(range(44200, 44200 + 100))
    eight_digits = set(re.findall(r"(?<![\w.,])\d{8,}(?![\w.,])", text))
    assert eight_digits == {str(REGISTERED_CHECK_SEED)}
    assert str(REGISTERED_BOOT_SEED) not in text
