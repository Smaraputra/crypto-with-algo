"""Tests for sandbox.calibrate_pm1, the synthetic check of study PM1. SANDBOX, exploration, no claim.

Everything is synthetic and small: panels of 2 to 60 days and 2 to 20 draws, so each test runs in seconds. Every random
draw and every seed argument here is a literal from 48,200 to 48,399. The registered seeds of the module and the seeds
of the studies PM1 and PZ1 appear only as constants in tests 1, 12 and 13 (the module's two seeds are read and never
drawn on). The automatic fixture `guard_registered_seeds` makes any generator on a list whose first element is one of
them, and any integer seed that is one of them, fail the test, and every test runs under it.

The spawn workers of test 9 are fresh processes, so the guard does not reach them. They run on test literals only.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from r4 import costs as r4_costs
from r4 import stats as r4_stats
from sandbox import calibrate_pm1 as cm
from sandbox import calibrate_pz1 as cpz1
from sandbox import dr2_book, pz1_reading
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import pm1_positioning_module as pm1
from sandbox.studies import pz1_positioning_fade_banded as pz1

FIRST = pz1_reading.FIRST_OPEN_MS
D0 = cm.CHECK_D0
D1 = cm.CHECK_D1
LATENT_NAMES = ("zs0", "etas", "us0", "nus", "z0", "eta", "u0", "nu")
ARRAY_NAMES = (*LATENT_NAMES, "f", "e", "fr")
MODULE_PATH = Path(cm.__file__).resolve()
TEST_PATH = Path(__file__).resolve()
BETA = 0.002


# 1. Fixtures and helpers


@pytest.fixture(autouse=True)
def guard_registered_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail a generator made on a registered seed: a list whose first element is 20270291 to 20270296, 20270271 or
    20270272, or an integer seed that is one of them."""
    reserved = {*range(20270291, 20270297), 20270271, 20270272}
    real = np.random.default_rng

    def guarded(seed: Any = None, *args: Any, **kwargs: Any) -> np.random.Generator:
        first = seed[0] if isinstance(seed, list | tuple) and len(seed) > 0 else seed
        if isinstance(first, int | np.integer) and not isinstance(first, bool) and int(first) in reserved:
            raise AssertionError(f"a test drew on the registered seed {int(first)}")
        return real(seed, *args, **kwargs)

    monkeypatch.setattr(np.random, "default_rng", guarded)


@pytest.fixture(autouse=True)
def workers_variable_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cm.WORKERS_ENV, raising=False)


def plain_panel(seed: int, days: int, index: int = 0) -> cpz1.SynthPanel:
    return cpz1.make_panel(seed, cm.KIND_PLAIN, index, 0.0, days)


def fixed_fit(monkeypatch: pytest.MonkeyPatch, beta: float = BETA) -> None:
    """Replace `fit_beta` by a fit that succeeded at `beta`, without any evaluation."""
    fit = cpz1.FitResult(True, beta, ((0.0, 0.1), (beta, 3.0)))
    monkeypatch.setattr(cpz1, "fit_beta", lambda evaluate: fit)


def fixed_sharpe(monkeypatch: pytest.MonkeyPatch, value: float) -> list[tuple[Any, ...]]:
    """Replace `pooled_sharpe` by a function that returns `value`, and return the list of its calls."""
    calls: list[tuple[Any, ...]] = []

    def fake(
        beta: float,
        stream: int,
        n_panels: int,
        *,
        seed: int,
        days: int = cpz1.DAYS,
        on_panel: Callable[[int], None] | None = None,
    ) -> float:
        calls.append((beta, stream, n_panels, seed, days))
        return value

    monkeypatch.setattr(cpz1, "pooled_sharpe", fake)
    return calls


def calibrated_setup(monkeypatch: pytest.MonkeyPatch, n_null: int, bound: int) -> list[tuple[Any, ...]]:
    """The bound and the size note of a small run, a fit that succeeded and a validation Sharpe of 3.0."""
    monkeypatch.setattr(cm, "MAX_P_COUNT", {n_null: bound})
    monkeypatch.setattr(cm, "SIZE_NOTES", {n_null: "test"})
    fixed_fit(monkeypatch)
    return fixed_sharpe(monkeypatch, 3.0)


def ar1(first: np.ndarray, noise: np.ndarray, phi: float) -> np.ndarray:
    """An AR(1) with unit variance, written again here: row 0 is `first`, then `phi * last + sqrt(1 - phi**2) * e`."""
    out = np.empty_like(noise)
    out[0] = first
    scale = math.sqrt(1.0 - phi**2)
    for k in range(1, noise.shape[0]):
        out[k] = phi * out[k - 1] + scale * noise[k]
    return out


def draw_arrays(rng: np.random.Generator, days: int) -> dict[str, np.ndarray]:
    """The eleven arrays of the coupled kind, drawn in the order the module draws them."""
    n = len(dr1.COINS)
    bars = days * 6  # 6 four-hour bars a day
    n_funding = days * 3 + 1  # 3 settlements a day and one more
    out: dict[str, np.ndarray] = {}
    out["zs0"] = rng.standard_normal(1)
    out["etas"] = rng.standard_normal((bars, 1))
    out["us0"] = rng.standard_normal(1)
    out["nus"] = rng.standard_normal((bars, 1))
    out["z0"] = rng.standard_normal(n)
    out["eta"] = rng.standard_normal((bars, n))
    out["u0"] = rng.standard_normal(n)
    out["nu"] = rng.standard_normal((bars, n))
    out["f"] = rng.standard_normal(bars)
    out["e"] = rng.standard_normal((bars, n))
    out["fr"] = rng.standard_normal((n_funding, n))
    return out


def assert_same_panel(a: cpz1.SynthPanel, b: cpz1.SynthPanel) -> None:
    """Field by field, because `SynthPanel` is `eq=False`: scalars by `==`, arrays by `array_equal`, frames exactly."""
    for name in ("seed", "stream", "panel", "beta", "days", "symbols"):
        assert getattr(a, name) == getattr(b, name), name
    for name in ("eps", "latent", "signal", "reading"):
        assert np.array_equal(getattr(a, name), getattr(b, name)), name
    for name in ("frames_4h", "funding", "metrics"):
        left, right = getattr(a, name), getattr(b, name)
        assert list(left) == list(right), name
        for symbol in left:
            pd.testing.assert_frame_equal(left[symbol], right[symbol], check_exact=True)


# 2. The tests


def test_01_constants_the_two_lines_and_the_two_registered_seeds_read_and_never_drawn_on() -> None:
    assert cm.CHECK_SEED == 20270294
    assert cm.TIMING_SEED == 20270295
    # 2021-12-01 to 2024-12-31 is 365 + 365 + 366 + 30 = 1,126 days (2024 is a leap year).
    assert cm.DAYS == cpz1.DAYS == 1126
    assert cm.DRAWS == pm1.DRAWS == 200
    assert (cm.CHECK_D0, cm.CHECK_D1) == ("pm1-acct-w360-b25-4h-d0", "pm1-acct-w360-b25-4h-d1")
    assert (cm.KIND_PLAIN, cm.KIND_COUPLED, cm.KIND_PLANTED, cm.KIND_FIT, cm.KIND_VALIDATE) == (1, 2, 3, 4, 5)
    assert cm.DRAW_CODE == 7
    # Six distinct codes, none of them 0, so no stream is the stream of a bare integer seed.
    assert len({1, 2, 3, 4, 5, 7}) == 6 and min(cm.KIND_PLAIN, cm.DRAW_CODE) >= 1
    assert cm.MAX_P_COUNT == {100: 4, 50: 3}
    assert cm.SIZE_NOTES == {
        100: "100 null panels per kind, bound 4",
        50: "50 null panels per kind, bound 3: the timing run projected more than 24 hours for 100 on six cores",
    }
    assert (cm.N_PLANTED, cm.MIN_PLANTED, cm.P_LEVEL) == (20, 16, 0.01)
    assert cm.N_FIT == cpz1.N_FIT == 60 and cm.N_VALIDATE == cpz1.N_VALIDATE == 100
    assert (cm.TIMING_DRAWS, cm.WORKERS_ENV, cm.MAX_WORKERS) == (5, "PM1_CHECK_WORKERS", 6)
    assert (cm.CHECK_FILE, cm.TIMING_FILE) == ("pm1-check.json", "pm1-timing.json")
    assert (
        cm.MARK
        == "SANDBOX, exploration, no claim. PM1 synthetic check of item 1, read first and alone by the research lead."
    )
    assert cm.TIMING_MARK == "SANDBOX, exploration, no claim. PM1 synthetic check, timing run, seconds only."
    assert (cm.VERDICT_PASS, cm.VERDICT_FAIL) == ("PASS", "FAIL")
    assert (cm.VERDICT_NOT_CALIBRATED, cm.VERDICT_EMPTY_BOOK) == ("GENERATOR NOT CALIBRATED", "EMPTY BOOK")
    assert cm.EXIT_CODES == {"PASS": 0, "FAIL": 1, "GENERATOR NOT CALIBRATED": 3, "EMPTY BOOK": 4}
    assert cm.EXIT_REFUSED == 2
    # The bounds of the module brief: 4 is the 99.66 percent point of Binomial(100, 0.01) and 3 the 99.84 percent
    # point of Binomial(50, 0.01). P(X <= 4) = 0.366032 + 0.369730 + 0.184864 + 0.060999 + 0.014941 = 0.996566 and
    # P(X <= 3) = 0.605006 + 0.305559 + 0.075617 + 0.012221 = 0.998403.
    assert sum(math.comb(100, j) * 0.01**j * 0.99 ** (100 - j) for j in range(5)) == pytest.approx(0.9966, abs=5e-4)
    assert sum(math.comb(50, j) * 0.01**j * 0.99 ** (50 - j) for j in range(4)) == pytest.approx(0.9984, abs=5e-4)
    # The two lines are looked up by id in the study: window 360, band 0.25, delay 0 and 1.
    d0, d1 = cm.check_lines()
    assert (d0.line_id, d0.window, d0.band, d0.delay) == (D0, 360, 0.25, 0)
    assert (d1.line_id, d1.window, d1.band, d1.delay) == (D1, 360, 0.25, 1)
    # The fit reads PZ1's cell, which is the same window and band as the check's delay-0 line.
    rows = [(window, band) for cell_id, window, band in pz1.CELLS if cell_id == cpz1.PLANTED_CELL]
    assert rows == [(d0.window, d0.band)]


def test_02_the_coupled_generator_on_two_days() -> None:
    seed, panel, days = 48210, 3, 2
    bars, n, n_funding = 12, 10, 7  # 2 days * 6 bars, ten coins, 2 days * 3 settlements + 1
    synth = cm.make_coupled_panel(seed, panel, days)
    assert isinstance(synth, cpz1.SynthPanel)
    rng = np.random.default_rng([seed, 2, panel])  # the stream of R4: [seed, KIND_COUPLED, panel]
    arrays = draw_arrays(rng, days)
    expected, parts = cm.coupled_from_draws(seed, panel, days, **arrays)
    assert_same_panel(synth, expected)
    assert (synth.seed, synth.stream, synth.panel, synth.beta, synth.days) == (seed, 2, panel, 0.0, days)
    assert synth.symbols == dr1.COINS
    assert synth.end_ms == FIRST + days * cpz1.DAY_MS
    assert np.array_equal(synth.eps, arrays["e"]) and np.array_equal(parts.f, arrays["f"])

    # The latent: shared (bars, 1) = 0.6 * AR(1, 0.9**4) + 0.8 * AR(1, 0.97**4), own the same per coin, and
    # latent = sqrt(0.5) * shared + sqrt(0.5) * own.
    shared = 0.6 * ar1(arrays["zs0"], arrays["etas"], 0.9**4) + 0.8 * ar1(arrays["us0"], arrays["nus"], 0.97**4)
    own = 0.6 * ar1(arrays["z0"], arrays["eta"], 0.9**4) + 0.8 * ar1(arrays["u0"], arrays["nu"], 0.97**4)
    assert parts.shared.shape == (bars, 1)
    np.testing.assert_allclose(parts.shared, shared, rtol=0, atol=1e-12)
    np.testing.assert_allclose(synth.latent, math.sqrt(0.5) * shared + math.sqrt(0.5) * own, rtol=0, atol=1e-12)
    # Row 0 of an AR(1) is its first value: shared[0] = 0.6 * zs0 + 0.8 * us0.
    assert parts.shared[0, 0] == pytest.approx(0.6 * arrays["zs0"][0] + 0.8 * arrays["us0"][0], abs=1e-15)
    np.testing.assert_allclose(synth.signal, np.tanh(synth.latent), rtol=0, atol=1e-15)
    np.testing.assert_allclose(synth.reading, 1.5 + 0.5 * synth.signal, rtol=0, atol=1e-15)
    assert synth.reading.shape == (bars, n)
    assert (synth.reading > 1.0).all() and (synth.reading < 2.0).all()

    # The scale: raw[k] = 0.5 + abs(signal[k - 2]) for k >= 2, and bars 0 and 1 use bar 0.
    raw = np.empty_like(synth.signal)
    raw[2:] = 0.5 + np.abs(synth.signal[:-2])
    raw[0] = raw[1] = 0.5 + np.abs(synth.signal[0])
    c = 1.0 / math.sqrt(float(np.mean(raw**2)))
    assert parts.c == pytest.approx(c, rel=1e-12)
    np.testing.assert_allclose(parts.scale, c * 0.016 * raw, rtol=1e-12, atol=0)
    assert abs(float(np.mean(parts.scale**2)) - 0.016**2) <= 1e-12  # the mean of s**2 is SIGMA**2
    assert np.array_equal(parts.scale[0], parts.scale[1])  # bars 0 and 1 are scaled from bar 0

    # A log return rebuilt from s, f and e, and the prices rebuilt from the returns (start price 100).
    log_return = (
        parts.scale * (math.sqrt(0.5) * arrays["f"][:, None] + math.sqrt(0.5) * arrays["e"]) - parts.scale**2 / 2
    )
    closes = 100.0 * np.exp(np.cumsum(log_return, axis=0))
    opens = np.vstack([np.full((1, n), 100.0), closes[:-1]])
    open_time = FIRST + np.arange(bars, dtype=np.int64) * cpz1.BAR_MS
    for i, symbol in enumerate(dr1.COINS):
        frame = synth.frames_4h[symbol]
        np.testing.assert_allclose(frame["close"].to_numpy(), closes[:, i], rtol=1e-12, atol=0)
        np.testing.assert_allclose(frame["open"].to_numpy(), opens[:, i], rtol=1e-12, atol=0)
        assert np.array_equal(frame["openTime"].to_numpy(), open_time)
        assert np.array_equal(frame["high"].to_numpy(), np.maximum(frame["open"], frame["close"]).to_numpy())
        # The metrics row of a bar is stamped at the bar's close, the funding rows every 8 hours.
        metrics = synth.metrics[symbol]
        assert np.array_equal(metrics["time"].to_numpy(), open_time + cpz1.BAR_MS)
        assert np.array_equal(metrics[pz1_reading.COLUMN].to_numpy(), synth.reading[:, i])
        funding = synth.funding[symbol]
        assert len(funding) == n_funding
        assert np.array_equal(
            funding["time"].to_numpy(), FIRST + np.arange(n_funding, dtype=np.int64) * cpz1.FUNDING_STEP_MS
        )
        np.testing.assert_allclose(funding["rate"].to_numpy(), 0.0001 + 0.0002 * arrays["fr"][:, i], rtol=1e-12, atol=0)
        assert (funding["intervalHours"] == 8.0).all()

    # Refusals: days that is not a positive integer, and an array of the wrong shape.
    for bad in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            cm.make_coupled_panel(seed, 0, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="f has shape"):
        cm.coupled_from_draws(seed, panel, days, **{**arrays, "f": arrays["f"][:-1]})


def test_03_the_coupled_kind_is_symmetric_under_a_sign_flip_of_every_latent() -> None:
    days = 30
    arrays = draw_arrays(np.random.default_rng([48220, 1]), days)
    first, parts = cm.coupled_from_draws(48221, 0, days, **arrays)
    mirror_arrays = {**arrays, **{name: -arrays[name] for name in LATENT_NAMES}}
    mirror, mirror_parts = cm.coupled_from_draws(48221, 0, days, **mirror_arrays)
    # Exact: the latent is negated (each AR(1) step is odd in its inputs), tanh is odd, abs is even, so the scale, the
    # constant c and the prices are equal, and the signal is negated.
    assert np.array_equal(mirror.latent, -first.latent)
    assert np.array_equal(mirror_parts.scale, parts.scale)
    assert mirror_parts.c == parts.c
    for symbol in dr1.COINS:
        pd.testing.assert_frame_equal(mirror.frames_4h[symbol], first.frames_4h[symbol], check_exact=True)
    # The reading x becomes 3 - x within 1e-15: 1.5 + 0.5 * (-s) against 3 - (1.5 + 0.5 * s) differ by at most two
    # roundings of 1.1e-16 each.
    np.testing.assert_allclose(mirror.reading, 3.0 - first.reading, rtol=0, atol=1e-15)

    # The delay-0 book of the real pass: the same fills, and the weights are the mirror of each other. Exact negation
    # is not expected, because the window means are float sums and a sum of 3 - x does not round as the mirror of a
    # sum of x.
    lines = cm.check_lines()[:1]
    book = cm.real_book(cm.prepare_panel(first, lines), D0)
    book_mirror = cm.real_book(cm.prepare_panel(mirror, lines), D0)
    assert int(book.fills.sum()) > 0  # the comparison is not between two empty books
    assert np.array_equal(book_mirror.fills, book.fills)
    np.testing.assert_allclose(book_mirror.weights, -book.weights, rtol=1e-9, atol=1e-15)


def test_04_check_draw_is_the_study_draw_on_a_stream_the_study_can_take() -> None:
    synth = plain_panel(48230, 30)
    lines = cm.check_lines()
    prepared = cm.prepare_panel(synth, lines)
    panel = prepared.panel
    inputs = pm1.DrawInputs(
        frames=prepared.frames, z_by_line=prepared.z_by_line, bands=prepared.bands, slippage=prepared.slippage
    )
    seen: list[dict[str, float]] = []
    for d in (0, 1):
        # The study draws on [seed, d]: the test gives the check's copy the same generator.
        got = cm.check_draw(
            prepared.frames,
            prepared.z_by_line,
            prepared.bands,
            prepared.slippage,
            first_open_ms=FIRST,
            end_ms=synth.end_ms,
            real_open_ms=panel.open_ms,
            symbols=panel.symbols,
            rng=np.random.default_rng([48231, d]),
        )
        want = pm1.surrogate_draw(
            inputs,
            pm1.DrawTask(pm1.NULL_NAME, True, d),
            seed=48231,
            sign_seed=48232,
            first_open_ms=FIRST,
            end_ms=synth.end_ms,
            length_ms=pm1.LENGTH_MS,
            block_len=pm1.BLOCK_LEN,
            real_open_ms=panel.open_ms,
            symbols=panel.symbols,
        )
        assert list(got) == [D0, D1] and got == want.figures
        seen.append(got)
    assert seen[0][D0] != seen[1][D0]  # two draws are two shuffles
    # A real grid that is not the draw's grid is refused.
    with pytest.raises(RuntimeError, match="not the real grid"):
        cm.check_draw(
            prepared.frames,
            prepared.z_by_line,
            prepared.bands,
            prepared.slippage,
            first_open_ms=FIRST,
            end_ms=synth.end_ms,
            real_open_ms=panel.open_ms + 1,
            symbols=panel.symbols,
            rng=np.random.default_rng([48233, 0]),
        )


def test_05_read_panel_reads_each_line_with_its_own_z_and_its_own_stream() -> None:
    seed, kind, index, draws = 48240, cm.KIND_PLAIN, 0, 4
    synth = plain_panel(seed, 30, index)
    lines = cm.check_lines()
    read = cm.read_panel(synth, lines, seed=seed, kind=kind, panel_index=index, draws=draws)
    prepared = cm.prepare_panel(synth, lines)
    panel = prepared.panel
    has = np.isfinite(panel.opens)
    assert (read.kind, read.panel) == (kind, index) and [entry.line_id for entry in read.lines] == [D0, D1]

    # The z of the line at delay 0 is the study's z of window 360, and the delay-1 z is `delay_z` of it.
    readings = np.column_stack(
        [pz1_reading.frame_readings(synth.metrics[s], panel.open_ms, panel.length_ms) for s in panel.symbols]
    )
    z_d0 = pz1.window_z(360, panel, readings)
    assert np.array_equal(prepared.z_by_line[D0], z_d0, equal_nan=True)
    assert np.array_equal(prepared.z_by_line[D1], pm1.delay_z(z_d0, has), equal_nan=True)
    assert not np.array_equal(prepared.z_by_line[D1], prepared.z_by_line[D0], equal_nan=True)
    assert prepared.slippage == tuple(r4_costs.coin_slippage_bps(s) for s in dr1.COINS)
    assert prepared.bands == {D0: 0.25, D1: 0.25}

    for entry in read.lines:
        # The real figure is the study's `real_line` figure (with funding in the series, none in the figure).
        real = pm1.real_line(
            entry.line_id, prepared.z_by_line[entry.line_id], 0.25, panel, synth.funding, prepared.slippage
        )
        assert entry.figure == real.figure.figure
        assert (entry.fills, entry.coin_bars) == (real.figure.fills, real.figure.coin_bars)
        assert entry.fills > 0
        # Draw d of the line is `check_draw` on [seed, 7, kind, panel, d] with that line's own z.
        assert len(entry.draw_figures) == draws
        for d in range(draws):
            alone = cm.check_draw(
                prepared.frames,
                {entry.line_id: prepared.z_by_line[entry.line_id]},
                prepared.bands,
                prepared.slippage,
                first_open_ms=FIRST,
                end_ms=synth.end_ms,
                real_open_ms=panel.open_ms,
                symbols=panel.symbols,
                rng=np.random.default_rng([seed, 7, kind, index, d]),
            )
            assert alone[entry.line_id] == entry.draw_figures[d]
        # The p is the registered `p_value` of the stored draws: (1 + count(draws >= figure)) / (1 + draws).
        assert entry.p == r4_stats.p_value(entry.figure, list(entry.draw_figures))
        assert entry.p == (1 + sum(1 for x in entry.draw_figures if x >= entry.figure)) / (1 + draws)

    # A swap of the two z fails: the delay-0 line scored with the delay-1 z gives other draw figures.
    swapped = [
        cm.check_draw(
            prepared.frames,
            {D0: prepared.z_by_line[D1]},
            prepared.bands,
            prepared.slippage,
            first_open_ms=FIRST,
            end_ms=synth.end_ms,
            real_open_ms=panel.open_ms,
            symbols=panel.symbols,
            rng=np.random.default_rng([seed, 7, kind, index, d]),
        )[D0]
        for d in range(draws)
    ]
    assert swapped != list(read.line(D0).draw_figures)
    with pytest.raises(ValueError):
        cm.read_panel(synth, lines, seed=seed, kind=kind, panel_index=index, draws=0)

    # The frames to shuffle are the bars the real pass scores: a bad bar and a bar past the span are cut from them.
    frames = dict(synth.frames_4h)
    bad = frames["ADAUSDT"].copy()
    bad.loc[5, "high"] = bad.loc[5, "low"] * 0.5  # a high below the low: `bad_range_mask` marks it
    frames["ADAUSDT"] = bad
    past = frames["BNBUSDT"].iloc[[-1]].copy()
    past["openTime"] = synth.end_ms  # a bar that opens at the end of the span
    frames["BNBUSDT"] = pd.concat([frames["BNBUSDT"], past], ignore_index=True)
    cut = cm.prepare_panel(dataclasses.replace(synth, frames_4h=frames), lines)
    assert len(cut.frames["ADAUSDT"]) == len(synth.frames_4h["ADAUSDT"]) - 1
    assert len(cut.frames["BNBUSDT"]) == len(synth.frames_4h["BNBUSDT"])
    assert np.isnan(cut.panel.opens[5, 0]) and list(cut.frames) == list(dr1.COINS)


def test_06_every_stream_is_the_stream_of_the_brief_and_no_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seed, n_null, n_planted, n_fit, n_validate, draws = 48250, 2, 2, 2, 2, 2
    monkeypatch.setattr(cm, "MAX_P_COUNT", {n_null: 1})
    monkeypatch.setattr(cm, "SIZE_NOTES", {n_null: "test"})

    def stand_in(evaluate: Callable[[float], float]) -> cpz1.FitResult:
        evaluate(0.002)  # one evaluation at beta 0.002
        return cpz1.FitResult(True, 0.002, ((0.0, 0.1), (0.002, 3.0)))

    monkeypatch.setattr(cpz1, "fit_beta", stand_in)
    monkeypatch.setattr(cpz1, "generator_calibrated", lambda fit, validation: True)
    recorded: list[Any] = []
    wrapped = np.random.default_rng  # the guard of this file

    def recorder(seed_arg: Any = None, *args: Any, **kwargs: Any) -> np.random.Generator:
        recorded.append(list(seed_arg) if isinstance(seed_arg, list | tuple) else seed_arg)
        return wrapped(seed_arg, *args, **kwargs)

    monkeypatch.setattr(np.random, "default_rng", recorder)
    cm.run_check(
        tmp_path / "out",
        seed=seed,
        n_null=n_null,
        days=30,
        draws=draws,
        n_planted=n_planted,
        n_fit=n_fit,
        n_validate=n_validate,
        workers=1,
    )
    expected: list[Any] = []
    for k in range(n_null):  # R9 (a): plain panel k and its draws, then coupled panel k and its draws
        expected.append([seed, 1, k])
        expected += [[seed, 7, 1, k, d] for d in range(draws)]
        expected.append([seed, 2, k])
        expected += [[seed, 7, 2, k, d] for d in range(draws)]
    expected += [[seed, 4, k] for k in range(n_fit)]  # R9 (b): the fit evaluation, then the validation
    expected += [[seed, 5, k] for k in range(n_validate)]
    for k in range(n_planted):  # R9 (c): planted panel k and its draws
        expected.append([seed, 3, k])
        expected += [[seed, 7, 3, k, d] for d in range(draws)]
    assert recorded == expected

    def strip(values: list[int]) -> tuple[int, ...]:
        trimmed = list(values)
        while trimmed and trimmed[-1] == 0:
            trimmed.pop()
        return tuple(trimmed)

    # No two lists give one stream: they differ after trailing zeros are removed, and none is a bare integer.
    assert len({strip(values) for values in recorded}) == len(recorded)
    assert all(isinstance(values, list) and len(values) >= 3 and values[0] == seed for values in recorded)


def pairs(a: int, b: int, c: int, d: int) -> dict[tuple[str, str], int]:
    return {("plain", D0): a, ("plain", D1): b, ("coupled", D0): c, ("coupled", D1): d}


def test_07_the_verdict_by_hand(monkeypatch: pytest.MonkeyPatch) -> None:
    verdict = cm.verdict
    ok = pairs(0, 0, 0, 0)
    # Line 6: PASS, at the bound of 4 of 100 and with 16 of 20 planted panels.
    assert verdict(ok, 0, True, 20, 0, 100) == "PASS"
    assert verdict(pairs(4, 4, 4, 4), 0, True, 16, 0, 100) == "PASS"
    # Line 1: FAIL for each of the four pairs over its bound (5 of 100, 4 of 50), and PASS at 3 of 50.
    for position in range(4):
        counts = [0, 0, 0, 0]
        counts[position] = 5
        assert verdict(pairs(*counts), 0, True, 20, 0, 100) == "FAIL"
        counts[position] = 4
        assert verdict(pairs(*counts), 0, True, 20, 0, 50) == "FAIL"
        counts[position] = 3
        assert verdict(pairs(*counts), 0, True, 20, 0, 50) == "PASS"
    # The order: a pair over its bound beats an empty book and a missing calibration.
    assert verdict(pairs(5, 0, 0, 0), 1, False, None, 0, 100) == "FAIL"
    assert verdict(pairs(0, 0, 0, 5), 1, True, 20, 1, 100) == "FAIL"
    # Line 2: an empty book on a null panel beats a missing calibration.
    assert verdict(ok, 1, True, 20, 0, 100) == "EMPTY BOOK"
    assert verdict(ok, 1, False, None, 0, 100) == "EMPTY BOOK"
    # Line 3.
    assert verdict(ok, 0, False, None, 0, 100) == "GENERATOR NOT CALIBRATED"
    # Line 4 comes before line 5: an empty planted book beats a weak planted count.
    assert verdict(ok, 0, True, 20, 1, 100) == "EMPTY BOOK"
    assert verdict(ok, 0, True, 15, 1, 100) == "EMPTY BOOK"
    # Line 5: 15 of 20 is fewer than 16.
    assert verdict(ok, 0, True, 15, 0, 100) == "FAIL"
    assert verdict(ok, 0, True, 16, 0, 100) == "PASS"
    # A calibrated generator without a planted count is a ValueError once lines 1 and 2 do not apply (checked after line
    # 3 and before line 4), and not when they do or when the generator is not calibrated.
    with pytest.raises(ValueError, match="planted count"):
        verdict(ok, 0, True, None, 0, 100)
    assert verdict(pairs(5, 0, 0, 0), 0, True, None, 0, 100) == "FAIL"
    assert verdict(ok, 1, True, None, 0, 100) == "EMPTY BOOK"
    assert verdict(ok, 0, False, None, 0, 100) == "GENERATOR NOT CALIBRATED"
    # The bound and the planted minimum are read at call time.
    monkeypatch.setattr(cm, "MAX_P_COUNT", {2: 1})
    monkeypatch.setattr(cm, "MIN_PLANTED", 2)
    assert verdict(pairs(1, 1, 1, 1), 0, True, 2, 0, 2) == "PASS"
    assert verdict(pairs(1, 2, 1, 1), 0, True, 2, 0, 2) == "FAIL"
    assert verdict(pairs(1, 1, 1, 1), 0, True, 1, 0, 2) == "FAIL"
    for text, code in {"PASS": 0, "FAIL": 1, "GENERATOR NOT CALIBRATED": 3, "EMPTY BOOK": 4}.items():
        assert cm.exit_code(text) == code


def read_json(path: Path) -> Any:
    def refuse(token: str) -> Any:
        raise AssertionError(f"the file holds {token}")

    return json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse)


def all_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return {str(key) for key in value} | set().union(*(all_keys(item) for item in value.values()), set())
    if isinstance(value, list):
        return set().union(*(all_keys(item) for item in value), set())
    return set()


def test_08_run_check_end_to_end(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seed = 48260
    # A count that is not a key of MAX_P_COUNT is refused before anything is made.
    with pytest.raises(ValueError, match="n_null"):
        cm.run_check(tmp_path / "refused", seed=seed, n_null=70)
    assert not (tmp_path / "refused").exists()

    calls = calibrated_setup(monkeypatch, 3, 1)
    kwargs: dict[str, Any] = {
        "seed": seed,
        "n_null": 3,
        "days": 40,
        "draws": 10,
        "n_planted": 3,
        "n_fit": 2,
        "n_validate": 2,
    }
    first = cm.run_check(tmp_path / "one", workers=1, **kwargs)
    assert calls == [(BETA, cm.KIND_VALIDATE, 2, seed, 40)]  # the fit is stood in for, the validation is read once
    path = tmp_path / "one" / cm.CHECK_FILE
    parsed = read_json(path)  # no NaN and no infinity in the file
    assert parsed == first
    assert set(parsed) == set(cm.RESULT_KEYS)
    assert parsed["mark"] == cm.MARK and parsed["seed"] == seed and parsed["sizeNote"] == "test"
    assert (parsed["nNull"], parsed["draws"], parsed["days"]) == (3, 10, 40)
    assert parsed["calibrated"] is True and parsed["fitted"] is True and parsed["fittedBeta"] == BETA
    assert parsed["validationSharpe"] == 3.0 and parsed["constants"]["MAX_P_COUNT"] == {"3": 1}
    # Null panels: plain k then coupled k, each with both lines. Planted panels 0 to 2 with the delay-0 line only.
    assert [(p["kind"], p["panel"]) for p in parsed["nullPanels"]] == [
        (kind, k) for k in range(3) for kind in ("plain", "coupled")
    ]
    assert all(list(p["lines"]) == [D0, D1] for p in parsed["nullPanels"])
    assert [(p["kind"], p["panel"]) for p in parsed["plantedPanels"]] == [("planted", k) for k in range(3)]
    assert all(list(p["lines"]) == [D0] for p in parsed["plantedPanels"])
    # No draw figure: each line holds four keys, and no list of the file has the length of the draws.
    for panel in (*parsed["nullPanels"], *parsed["plantedPanels"]):
        for line in panel["lines"].values():
            assert set(line) == {"figure", "fills", "coinBars", "p"}
    assert "drawFigures" not in all_keys(parsed)
    assert [len(parsed[key]) for key in ("pairs", "nullPanels", "plantedPanels", "evaluations")] == [4, 6, 3, 2]
    # With 10 draws the smallest p is 1 / 11, above 0.01, so no panel counts: the null pairs pass and the planted part
    # fails (0 of 3 against a minimum of 16, no empty book).
    assert [pair["count"] for pair in parsed["pairs"]] == [0, 0, 0, 0]
    assert all(pair["bound"] == 1 and pair["pass"] is True for pair in parsed["pairs"])
    assert (parsed["nullEmpty"], parsed["plantedEmpty"], parsed["plantedCount"]) == (0, 0, 0)
    assert parsed["plantedPass"] is False and parsed["verdict"] == "FAIL"
    assert cm.exit_code(parsed["verdict"]) == 1

    # A second run keeps every patch of the first. With every p counted, no planted minimum and a bound of 3 of 3 it
    # ends PASS with exit 0, and every real book of the run has at least one fill.
    monkeypatch.setattr(cm, "P_LEVEL", 1.0)
    monkeypatch.setattr(cm, "MIN_PLANTED", 0)
    monkeypatch.setattr(cm, "MAX_P_COUNT", {3: 3})
    second = cm.run_check(tmp_path / "two", workers=1, **kwargs)
    assert second["verdict"] == "PASS" and cm.exit_code(second["verdict"]) == 0
    assert [pair["count"] for pair in second["pairs"]] == [3, 3, 3, 3]
    assert all(pair["bound"] == 3 and pair["pass"] is True for pair in second["pairs"])
    assert second["plantedCount"] == 3 and second["plantedPass"] is True and second["nullEmpty"] == 0
    assert read_json(tmp_path / "two" / cm.CHECK_FILE) == second
    every_line = [
        line for panel in (*second["nullPanels"], *second["plantedPanels"]) for line in panel["lines"].values()
    ]
    assert len(every_line) == 3 * 2 * 2 + 3  # 3 panels, 2 kinds, 2 lines, and 3 planted panels with one line
    assert all(line["fills"] >= 1 and line["coinBars"] > 0 for line in every_line)
    # The folder of a finished run is refused as not empty.
    with pytest.raises(cpz1.CheckError):
        cm.run_check(tmp_path / "two", workers=1, **kwargs)


def test_08b_run_check_counts_empty_books_and_runs_the_uncalibrated_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The note of the rule A hunt of 61b: run_check's own counts of empty books, its pair counts and its path without a
    # calibrated generator, on stand-in panel reads, so that the counting is tested apart from the panels.
    seed = 48262
    stand_in: dict[tuple[int, int], tuple[float, int]] = {}  # (kind code, panel) to (p, fills) of each of its lines
    batches: list[str] = []
    planted_betas: list[float] = []

    def fake_tasks(tasks: Any, workers: int, label: str, started: float) -> list[cm.PanelRead]:
        batches.append(label)
        reads = []
        for task in tasks:
            if task.kind == cm.KIND_PLANTED:
                planted_betas.append(task.beta)
            p, fills = stand_in.get((task.kind, task.panel_index), (0.5, 1))
            lines = tuple(
                cm.LineRead(line_id=spec.line_id, figure=0.0, fills=fills, coin_bars=100, p=p, draw_figures=())
                for spec in task.lines
            )
            reads.append(cm.PanelRead(kind=task.kind, panel=task.panel_index, lines=lines))
        return reads

    monkeypatch.setattr(cm, "_run_tasks", fake_tasks)
    kwargs: dict[str, Any] = {
        "seed": seed,
        "n_null": 2,
        "days": 30,
        "draws": 2,
        "n_planted": 2,
        "n_fit": 2,
        "n_validate": 2,
    }
    calibrated_setup(monkeypatch, 2, 1)

    # 1. A null panel whose books never fill stops the check: coupled panel 1, both lines, so 2 entries.
    stand_in[(cm.KIND_COUPLED, 1)] = (0.5, 0)
    empty = cm.run_check(tmp_path / "null-empty", workers=1, **kwargs)
    assert empty["nullEmpty"] == 2 and empty["plantedEmpty"] == 0
    assert empty["verdict"] == cm.VERDICT_EMPTY_BOOK and cm.exit_code(empty["verdict"]) == 4
    # Gate 145 note N2: the planted tasks carry the fitted beta, one per planted panel.
    assert planted_betas == [BETA, BETA]

    # 2. A null pair over its bound is a FAIL even beside that empty book: plain panels 0 and 1 count on both lines,
    # 2 against a bound of 1, and the coupled pairs count 0.
    stand_in[(cm.KIND_PLAIN, 0)] = (0.0, 1)
    stand_in[(cm.KIND_PLAIN, 1)] = (0.0, 1)
    over = cm.run_check(tmp_path / "null-over", workers=1, **kwargs)
    assert [(pair["kind"], pair["line"]) for pair in over["pairs"]] == [
        ("plain", D0),
        ("plain", D1),
        ("coupled", D0),
        ("coupled", D1),
    ]
    assert [pair["count"] for pair in over["pairs"]] == [2, 2, 0, 0]
    assert [pair["pass"] for pair in over["pairs"]] == [False, False, True, True]
    assert over["nullEmpty"] == 2 and over["verdict"] == cm.VERDICT_FAIL and cm.exit_code(over["verdict"]) == 1

    # 3. A planted panel whose book never fills stops the check after the null part passed. Planted panel 1 has p 0.0,
    # so it counts, and the empty book still decides.
    stand_in.clear()
    stand_in[(cm.KIND_PLANTED, 1)] = (0.0, 0)
    planted = cm.run_check(tmp_path / "planted-empty", workers=1, **kwargs)
    assert planted["nullEmpty"] == 0 and planted["plantedEmpty"] == 1 and planted["plantedCount"] == 1
    assert planted["verdict"] == cm.VERDICT_EMPTY_BOOK and cm.exit_code(planted["verdict"]) == 4

    # 4. A fit that failed: no validation, no planted batch, GENERATOR NOT CALIBRATED with exit 3.
    stand_in.clear()
    batches.clear()
    monkeypatch.setattr(cpz1, "fit_beta", lambda evaluate: cpz1.FitResult(False, None, ((0.0, 0.1),)))
    calls = fixed_sharpe(monkeypatch, 3.0)
    uncalibrated = cm.run_check(tmp_path / "uncalibrated", workers=1, **kwargs)
    assert calls == [] and batches == ["null panels"]
    assert uncalibrated["fitted"] is False and uncalibrated["calibrated"] is False
    assert uncalibrated["validationSharpe"] is None and uncalibrated["fittedBeta"] is None
    assert uncalibrated["plantedCount"] is None and uncalibrated["plantedPass"] is None
    assert uncalibrated["plantedPanels"] == [] and uncalibrated["plantedEmpty"] == 0 and uncalibrated["nullEmpty"] == 0
    assert uncalibrated["verdict"] == cm.VERDICT_NOT_CALIBRATED and cm.exit_code(uncalibrated["verdict"]) == 3
    assert read_json(tmp_path / "uncalibrated" / cm.CHECK_FILE) == uncalibrated


def test_08c_each_task_makes_the_panel_of_its_kind() -> None:
    # Gate 145 note N1: a coupled task makes the coupled panel, not PZ1's plain panel on the coupled stream, and the
    # plain and planted tasks make PZ1's panels on their own streams.
    lines = cm.check_lines()
    coupled = cm._make_synth(cm.PanelTask(cm.KIND_COUPLED, 1, 48300, 3, 2, lines, 0.0))
    assert_same_panel(coupled, cm.make_coupled_panel(48300, 1, 3))
    plain_on_2 = cpz1.make_panel(48300, cm.KIND_COUPLED, 1, 0.0, 3)
    assert not np.array_equal(coupled.frames_4h["ADAUSDT"]["close"], plain_on_2.frames_4h["ADAUSDT"]["close"])
    plain = cm._make_synth(cm.PanelTask(cm.KIND_PLAIN, 1, 48300, 3, 2, lines, 0.0))
    assert_same_panel(plain, cpz1.make_panel(48300, cm.KIND_PLAIN, 1, 0.0, 3))
    planted = cm._make_synth(cm.PanelTask(cm.KIND_PLANTED, 1, 48300, 3, 2, lines[:1], 0.004))
    assert_same_panel(planted, cpz1.make_panel(48300, cm.KIND_PLANTED, 1, 0.004, 3))


def test_09_one_worker_and_two_workers_give_the_same_result(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The spawn workers are fresh processes: test 12's patch of `default_rng` does not reach them. They run on test
    # literals only (the panels and the draws of seed 48280).
    calibrated_setup(monkeypatch, 2, 1)
    kwargs: dict[str, Any] = {
        "seed": 48280,
        "n_null": 2,
        "days": 30,
        "draws": 3,
        "n_planted": 2,
        "n_fit": 2,
        "n_validate": 2,
    }
    monkeypatch.setenv(cm.WORKERS_ENV, "1")
    one = cm.run_check(tmp_path / "one", workers=cm.worker_count(), **kwargs)
    monkeypatch.setenv(cm.WORKERS_ENV, "2")
    two = cm.run_check(tmp_path / "two", workers=cm.worker_count(), **kwargs)
    monkeypatch.delenv(cm.WORKERS_ENV)
    assert one["calibrated"] is True and len(one["nullPanels"]) == 4 and len(one["plantedPanels"]) == 2
    assert one == two
    assert read_json(tmp_path / "one" / cm.CHECK_FILE) == read_json(tmp_path / "two" / cm.CHECK_FILE)
    with pytest.raises(ValueError, match="workers"):
        cm.run_check(tmp_path / "bad", workers=0, **kwargs)

    # The variable is read at call time: unset 1, a positive integer to 6, anything else refused.
    assert cm.worker_count() == 1
    for text, count in (("1", 1), ("3", 3), ("6", 6)):
        monkeypatch.setenv(cm.WORKERS_ENV, text)
        assert cm.worker_count() == count
    for text in ("0", "7", "01", "+2", "-1", " 2", "2.0", "", "two"):
        monkeypatch.setenv(cm.WORKERS_ENV, text)
        with pytest.raises(ValueError):
            cm.worker_count()


def test_10_the_timing_run_writes_seconds_and_projections_only(tmp_path: Path) -> None:
    result = cm.run_timing(tmp_path / "t", seed=48270, days=20, draws=2)
    parsed = read_json(tmp_path / "t" / cm.TIMING_FILE)
    assert parsed == result
    assert parsed["mark"] == cm.TIMING_MARK
    assert (parsed["days"], parsed["draws"], parsed["timingSeed"]) == (20, 2, 48270)
    seconds = parsed["seconds"]
    assert set(seconds) == {"tp_plain", "tp_coupled", "tb", "t_real", "t_draw2", "t_draw1", "t_pooled"}
    assert all(isinstance(value, float) and value >= 0.0 for value in seconds.values())
    assert set(parsed["projectedHours"]) == {"100", "50"}
    # hours = ((n * (tp_plain + tb + 2 * t_real + 200 * t_draw2) + n * (tp_coupled + tb + 2 * t_real + 200 * t_draw2)
    #           + 20 * (tp_plain + tb + t_real + 200 * t_draw1)) / 6 + (8 * 60 + 100) * t_pooled) / 3600
    t = seconds
    for n in (100, 50):
        plain = n * (t["tp_plain"] + t["tb"] + 2 * t["t_real"] + 200 * t["t_draw2"])
        coupled = n * (t["tp_coupled"] + t["tb"] + 2 * t["t_real"] + 200 * t["t_draw2"])
        planted = 20 * (t["tp_plain"] + t["tb"] + t["t_real"] + 200 * t["t_draw1"])
        hours = ((plain + coupled + planted) / 6 + (8 * 60 + 100) * t["t_pooled"]) / 3600
        assert parsed["projectedHours"][str(n)] == pytest.approx(hours, rel=1e-9)
    # No key named like a figure, a p or a Sharpe, and nothing else at the top.
    assert set(parsed) == {"mark", "timingSeed", "days", "draws", "seconds", "projectedHours"}
    for key in all_keys(parsed):
        assert "figure" not in key.lower() and "sharpe" not in key.lower(), key
        assert key.lower() not in {"p", "pvalue", "psign", "pblock"}, key
    # The folder of a finished run is refused as not empty, and a count of draws below 1 is refused.
    with pytest.raises(cpz1.CheckError):
        cm.run_timing(tmp_path / "t", seed=48271, days=20, draws=2)
    with pytest.raises(ValueError):
        cm.run_timing(tmp_path / "t2", seed=48271, days=20, draws=0)


def test_10b_the_projection_by_hand() -> None:
    ones = {name: 1.0 for name in cm.TIMING_NAMES}
    # n = 100: plain 100 * (1 + 1 + 2 + 200) = 20,400, coupled 20,400, planted 20 * (1 + 1 + 1 + 200) = 4,060, a sum of
    # 2 * 20,400 + 4,060 = 44,860, over 6 cores 7,476.67, plus (8 * 60 + 100) * 1 = 580 serial seconds, over 3,600.
    assert cm.projected_hours(ones, 100) == pytest.approx(((2 * 20400 + 4060) / 6 + 580) / 3600, rel=1e-12)
    # n = 50: plain 50 * 204 = 10,200, coupled 10,200, planted 4,060, a sum of 2 * 10,200 + 4,060 = 24,460.
    assert cm.projected_hours(ones, 50) == pytest.approx(((2 * 10200 + 4060) / 6 + 580) / 3600, rel=1e-12)


def test_11_the_command_line_refuses_before_any_panel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a refused command reached a run")

    monkeypatch.setattr(cm, "run_check", never)
    monkeypatch.setattr(cm, "run_timing", never)
    full = tmp_path / "full"
    full.mkdir()
    (full / "x.txt").write_text("x", encoding="utf-8")
    assert cm.main(["--out", str(full), "--null-panels", "100"]) == 2
    assert cm.main(["--timing", "--out", str(full)]) == 2
    assert [p.name for p in full.iterdir()] == ["x.txt"]
    empty = tmp_path / "empty"
    empty.mkdir()
    # `--null-panels` is required for the check, refused with `--timing`, and 70 (or text) is refused.
    assert cm.main(["--out", str(empty)]) == 2
    assert cm.main(["--timing", "--out", str(empty), "--null-panels", "100"]) == 2
    assert cm.main(["--out", str(empty), "--null-panels", "70"]) == 2
    assert cm.main(["--out", str(empty), "--null-panels", "many"]) == 2
    assert cm.main(["--out", str(empty), "--null-panels", "100", "--bogus"]) == 2
    assert cm.main(["--null-panels", "100"]) == 2  # `--out` is required
    # A bad `PM1_CHECK_WORKERS` is refused with exit 2 and leaves `--out` empty.
    for text in ("7", "0"):
        monkeypatch.setenv(cm.WORKERS_ENV, text)
        assert cm.main(["--out", str(empty), "--null-panels", "100"]) == 2
        assert list(empty.iterdir()) == []


def test_12_the_guard_fails_a_registered_seed_in_every_test() -> None:
    for seed in (*range(20270291, 20270297), 20270271, 20270272):
        with pytest.raises(AssertionError, match="registered seed"):
            np.random.default_rng([seed, 1, 0])
        with pytest.raises(AssertionError, match="registered seed"):
            np.random.default_rng(seed)
    np.random.default_rng([48200, 1])  # a test literal passes
    np.random.default_rng(48201)
    # The module's own functions are stopped by it too, before any draw.
    with pytest.raises(AssertionError):
        cm.make_coupled_panel(cm.CHECK_SEED, 0, 2)
    with pytest.raises(AssertionError):
        cpz1.make_panel(cm.TIMING_SEED, cm.KIND_PLAIN, 0, 0.0, 2)


def test_13_the_sources_follow_the_rules_of_the_brief() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    text = MODULE_PATH.read_text(encoding="utf-8")
    big = 10**7

    def int_constants(root: ast.AST) -> list[int]:
        return [
            node.value
            for node in ast.walk(root)
            if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool)
        ]

    # Exactly two integer literals of eight digits or more, each written once: the check's seed and the timing seed.
    literals = [value for value in int_constants(tree) if value >= big]
    assert sorted(literals) == sorted([cm.CHECK_SEED, cm.TIMING_SEED])
    # No file is read, no data reader, none of the held volatility inputs, and the marking is on one line.
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not names & {"read_csv", "ZipFile", "read_bytes", "read_text"}
    assert not [
        node for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "open"
    ]
    assert not [
        node for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "open"
    ]
    assert not re.search(r"\b(avol|ats|vret)\b", text)
    docstring = ast.get_docstring(tree) or ""
    assert any("SANDBOX, exploration, no claim" in line for line in docstring.splitlines())
    # No generator, seed sequence or global seed is made except by `default_rng`, and `random` is not imported. The
    # annotation `np.random.Generator` is an attribute and not a call, so it is allowed.
    banned_calls = {"SeedSequence", "PCG64", "Generator", "RandomState", "seed"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            assert called not in banned_calls, called
        if isinstance(node, ast.Import):
            assert "random" not in {alias.name for alias in node.names}
        if isinstance(node, ast.ImportFrom):
            assert node.module != "random"
    # No attribute on `cpz1`, `pm1` or `pz1` that R1 forbids, and no other import of those three modules.
    forbidden = {
        "cpz1": {"read_panel", "run_check", "run_probe"},
        "pz1": {"score_series", "run_cell", "causal_cases"},
        "pm1": {"run", "run_draws", "draw_tasks", "causal_cases", "_case_frame", "surrogate_panel", "surrogate_draw"},
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in forbidden:
            assert node.attr not in forbidden[node.value.id], (node.value.id, node.attr)
    three = ("calibrate_pz1", "pm1_positioning_module", "pz1_positioning_fade_banded")
    found: list[tuple[str | None, str, str | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not any(part in (node.module or "") for part in three), node.module
            found += [(node.module, a.name, a.asname) for a in node.names if a.name in three]
        if isinstance(node, ast.Import):
            assert not any(part in a.name for a in node.names for part in three)
    assert sorted(found, key=str) == sorted(
        [
            ("sandbox", "calibrate_pz1", "cpz1"),
            ("sandbox.studies", "pm1_positioning_module", "pm1"),
            ("sandbox.studies", "pz1_positioning_fade_banded", "pz1"),
        ],
        key=str,
    )

    # The test file: every `default_rng` seed literal (a list's first element) is 48,200 to 48,399, every other integer
    # of 40,000 or more is too, and the registered values stand only in tests 1, 12 and 13 and in the guard.
    test_tree = ast.parse(TEST_PATH.read_text(encoding="utf-8"))
    allowed = {"guard_registered_seeds"} | {
        node.name
        for node in test_tree.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith(("test_01_", "test_12_", "test_13_"))
    }
    assert len(allowed) == 4
    for node in ast.walk(test_tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if called == "default_rng" and node.args:
                first = node.args[0]
                if isinstance(first, ast.List | ast.Tuple) and first.elts:
                    first = first.elts[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, int):
                    assert 48200 <= first.value <= 48399, first.value
    for top in test_tree.body:
        if not isinstance(top, ast.FunctionDef | ast.ClassDef):
            assert not [v for v in int_constants(top) if v >= 4 * 10**4], "a seed literal outside a function"
            continue
        for value in int_constants(top):
            if value >= big:
                assert top.name in allowed, (top.name, value)
            elif value >= 4 * 10**4:
                assert 48200 <= value <= 48399, (top.name, value)
    guard = next(n for n in test_tree.body if isinstance(n, ast.FunctionDef) and n.name == "guard_registered_seeds")
    assert any(
        isinstance(d, ast.Call)
        and any(k.arg == "autouse" and isinstance(k.value, ast.Constant) and k.value.value is True for k in d.keywords)
        for d in guard.decorator_list
    )


def test_14_no_funding_enters_a_figure_or_a_p() -> None:
    seed, other = 48290, 48291
    synth = cpz1.make_panel(seed, cm.KIND_PLANTED, 0, BETA, 30)
    lines = cm.check_lines()[:1]
    base = cm.read_panel(synth, lines, seed=other, kind=cm.KIND_PLANTED, panel_index=0, draws=4)
    changed_rates = {sym: frame.assign(rate=frame["rate"] * 50.0 + 0.001) for sym, frame in synth.funding.items()}
    changed = dataclasses.replace(synth, funding=changed_rates)
    none = dataclasses.replace(synth, funding={})
    assert cm.read_panel(changed, lines, seed=other, kind=cm.KIND_PLANTED, panel_index=0, draws=4) == base
    assert cm.read_panel(none, lines, seed=other, kind=cm.KIND_PLANTED, panel_index=0, draws=4) == base
    # The funding is not null: through the study's own path (the series with funding) the funding view moves and the
    # figure does not.
    prepared = cm.prepare_panel(synth, lines)
    args = (D0, prepared.z_by_line[D0], 0.25, prepared.panel)
    with_funding = pm1.real_line(*args, synth.funding, prepared.slippage)
    other_funding = pm1.real_line(*args, changed_rates, prepared.slippage)
    assert with_funding.funding != other_funding.funding
    assert with_funding.figure.figure == other_funding.figure.figure == base.line(D0).figure
    # The check's own book is run with no funding at all.
    assert cm.real_book(prepared, D0).funding == ()
    direct = dr2_book.run_book(
        prepared.panel.open_ms,
        prepared.panel.opens,
        prepared.panel.closes,
        prepared.z_by_line[D0],
        prepared.panel.symbols,
        prepared.slippage,
        {},
        pm1.LENGTH_MS,
        0.25,
    )
    assert np.array_equal(direct.weights, cm.real_book(prepared, D0).weights)


def test_15_main_hands_the_registered_values_to_the_runs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []
    verdict = {"text": "PASS"}

    def fake_check(out_dir: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(("check", out_dir, kwargs))
        return {"verdict": verdict["text"]}

    def fake_timing(out_dir: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(("timing", out_dir, kwargs))
        return {}

    monkeypatch.setattr(cm, "run_check", fake_check)
    monkeypatch.setattr(cm, "run_timing", fake_timing)
    out = tmp_path / "a"
    out.mkdir()
    for size in (100, 50):
        assert cm.main(["--out", str(out), "--null-panels", str(size)]) == 0
        kind, folder, kwargs = calls[-1]
        assert (kind, folder) == ("check", str(out))
        assert kwargs["seed"] == cm.CHECK_SEED and kwargs["n_null"] == size and kwargs["workers"] == 1
    monkeypatch.setenv(cm.WORKERS_ENV, "2")
    assert cm.main(["--out", str(out), "--null-panels", "100"]) == 0
    assert calls[-1][2]["workers"] == 2 and calls[-1][2]["seed"] == cm.CHECK_SEED
    # The exit code is the verdict's.
    for text, code in {"FAIL": 1, "GENERATOR NOT CALIBRATED": 3, "EMPTY BOOK": 4}.items():
        verdict["text"] = text
        assert cm.main(["--out", str(out), "--null-panels", "100"]) == code
    # The timing run takes the timing seed, whatever the workers variable says, and exits 0.
    monkeypatch.setenv(cm.WORKERS_ENV, "7")
    count = len(calls)
    assert cm.main(["--timing", "--out", str(out)]) == 0
    assert len(calls) == count + 1
    kind, folder, kwargs = calls[-1]
    assert (kind, folder) == ("timing", str(out)) and kwargs == {"seed": cm.TIMING_SEED}
