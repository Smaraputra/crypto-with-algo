"""Tests for sandbox.synth, the synthetic panels of the calibration of study X1.

Everything is synthetic. The statistics below run over many panels drawn here from fixed test seeds (not the seed of
the registered calibration), so a run is deterministic.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
import pytest

from r4.costs import COIN_SLIPPAGE_BPS
from sandbox import book, synth

TEST_SEED = 7_654_321


def _rng(*key: int) -> np.random.Generator:
    return np.random.default_rng([TEST_SEED, *key])


def _digest(sp: synth.SynthPanel) -> str:
    """sha256 of a panel's arrays, floats rounded to float32 so that a last-bit difference of exp or log on another
    machine does not move the pin."""
    h = hashlib.sha256()
    p = sp.panel
    for arr in (p.open, p.high, p.low, p.close, p.volume, p.quote_volume, sp.mean):
        h.update(np.nan_to_num(arr, nan=-1.0).astype(np.float32).tobytes())
    for arr in (p.days, sp.start, sp.end, sp.life):
        h.update(np.asarray(arr, dtype=np.int64).tobytes())
    for arr in (sp.delisted, sp.jumps):
        h.update(np.asarray(arr, dtype=np.uint8).tobytes())
    for arr in (sp.jump_term, sp.drift):
        h.update(arr.astype(np.float32).tobytes())
    h.update(str(sp.judge_from).encode())
    h.update(",".join(p.symbols).encode())
    return h.hexdigest()


PINNED = {
    ("independent", "explore"): "ed1c706e2372a24ca9bcf88f9a2b16dabb67b9ea050d292fa94b12345c592ed2",
    ("independent", "sealed"): "1a9022a397d75865c3868186bd77b393c6c5e8ccc598eb76896a38241eb3acd3",
    ("stressed", "explore"): "69e1173f9cb8a96a715fa3858b316482e0e4f970aaa50a5f3e27cad9d2cabd57",
    ("stressed", "sealed"): "0d5e267f732c51450e8a9cc67ae587e7f0495e68b3ef2363fdce2ad82bd733b8",
    ("drifting", "explore"): "95b984561eea7641c337f5a224ef0361ee997cabd9571f9c0004128941792d6d",
    ("drifting", "sealed"): "1f955d8897174af782282a07d6293cc0c959e0aef6d534aa00e9ce7f6975c636",
}


def _panel(kind: str, shape: str, *key: int) -> synth.SynthPanel:
    return synth.make_panel(_rng(*key), kind, shape)


ALL_COMBOS = [(k, s) for k in synth.ALL_KINDS for s in synth.SHAPES]


@pytest.mark.parametrize(("kind", "shape"), ALL_COMBOS)
def test_a_panel_is_a_pure_function_of_its_seed(kind: str, shape: str) -> None:
    first = synth.make_panel(np.random.default_rng([99, 1, 2, 3]), kind, shape)
    again = synth.make_panel(np.random.default_rng([99, 1, 2, 3]), kind, shape)
    other = synth.make_panel(np.random.default_rng([99, 1, 2, 4]), kind, shape)
    assert _digest(first) == _digest(again)
    assert _digest(first) != _digest(other)
    assert _digest(first) == PINNED[(kind, shape)]
    exact = (first.panel.open, first.panel.close, first.panel.volume)
    assert all(
        np.array_equal(a, b, equal_nan=True)
        for a, b in zip(exact, (again.panel.open, again.panel.close, again.panel.volume), strict=True)
    )


def test_the_design_is_one_hashed_dictionary() -> None:
    d = synth.design()
    assert d["shapeTable"]["explore"]["days"] == 1_500
    assert d["shapeTable"]["sealed"]["days"] == 1_189
    assert d["shapeTable"]["sealed"]["judge_from"] == 520
    assert d["shapeTable"]["sealed"]["late_lo"] == 520
    assert synth.design_hash() == hashlib.sha256(synth.canonical_json(d).encode("ascii")).hexdigest()
    assert len(synth.design_hash()) == 64
    assert d["kinds"] == ["independent", "stressed"]
    assert d["viewKinds"] == ["drifting"]
    assert d["drawOrder"][-2:] == ["jump uniforms (stressed only)", "drift innovations (drifting only)"]
    assert d["leverage"]["gamma"] == 0.10 and d["jumpPCap"] == 0.05
    assert d["drift"]["sd"] == 0.002 and d["drift"]["phi"] == pytest.approx(1.0 - 1.0 / 365.0)


@pytest.mark.parametrize("name", ["LEVERAGE", "JUMP_P_CAP", "DRIFT_PHI", "DRIFT_SD", "JUMP_PROB", "SIZE_SD"])
def test_every_constant_of_the_new_panels_moves_the_design_hash(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    before = synth.design_hash()
    monkeypatch.setattr(synth, name, getattr(synth, name) * 1.5)
    assert synth.design_hash() != before


def test_the_drifting_kind_is_a_view_and_not_a_registered_kind() -> None:
    assert synth.KINDS == ("independent", "stressed")
    assert synth.VIEW_KINDS == ("drifting",)
    assert synth.ALL_KINDS == ("independent", "stressed", "drifting")


def test_invalid_kind_or_shape_is_refused() -> None:
    with pytest.raises(ValueError, match="kind"):
        synth.make_panel(_rng(0), "bad", "explore")
    with pytest.raises(ValueError, match="shape"):
        synth.make_panel(_rng(0), "independent", "bad")


@pytest.mark.parametrize("kind", synth.ALL_KINDS)
def test_explore_shape(kind: str) -> None:
    sp = _panel(kind, "explore", 1)
    p = sp.panel
    t_len, n = p.open.shape
    assert (t_len, n) == (1_500, 250)
    assert sp.judge_from == 0
    assert p.symbols[0] == "BTCUSDT"
    assert p.symbols[1:3] == ("S0001USDT", "S0002USDT")
    assert list(p.symbols) == sorted(p.symbols)
    assert not (set(p.symbols[1:]) & set(COIN_SLIPPAGE_BPS))
    assert (sp.start[:25] == 0).all()
    assert sp.start[25:].min() >= 0
    assert sp.start[25:].max() <= 1_500 - 151
    assert (p.days == (synth.PANEL_START_DAY + np.arange(1_500)) * book.DAY_MS).all()
    _check_lives(sp)


@pytest.mark.parametrize("kind", synth.ALL_KINDS)
def test_sealed_shape(kind: str) -> None:
    sp = _panel(kind, "sealed", 2)
    p = sp.panel
    assert p.open.shape == (1_189, 370)
    assert sp.judge_from == 520
    assert sp.start[0] == 0
    assert sp.start[:120].min() >= 0
    assert sp.start[:120].max() <= 10
    assert sp.start[120:].min() >= 520
    assert sp.start[120:].max() <= 1_189 - 31
    _check_lives(sp)


def _check_lives(sp: synth.SynthPanel) -> None:
    t_len = sp.panel.open.shape[0]
    bar = book.has_bar(sp.panel)
    assert bar[:, 0].all(), "BTC has a bar on every day"
    assert sp.end[0] == t_len
    assert not sp.delisted[0]
    for i in range(len(sp.start)):
        days = np.nonzero(bar[:, i])[0]
        assert days[0] == sp.start[i]
        assert days[-1] == sp.end[i] - 1
        assert len(days) == sp.end[i] - sp.start[i], "no missing bar inside a life"
        assert 150 <= sp.life[i] <= 1_800 or i == 0
        cut_by_end = sp.start[i] + sp.life[i] >= t_len
        if not sp.delisted[i] and i > 0:
            assert sp.end[i] - sp.start[i] == min(sp.life[i], t_len - sp.start[i])
            assert cut_by_end or sp.end[i] - sp.start[i] >= 150
        if sp.delisted[i]:
            assert sp.end[i] - sp.start[i] <= sp.life[i]


@pytest.mark.parametrize(("kind", "shape"), ALL_COMBOS)
def test_prices_and_volume(kind: str, shape: str) -> None:
    sp = _panel(kind, shape, 3)
    p = sp.panel
    bar = book.has_bar(p)
    for name in ("open", "high", "low", "close", "volume", "quote_volume"):
        field = getattr(p, name)
        assert np.isnan(field[~bar]).all(), f"{name} holds a value outside a life"
        assert np.isfinite(field[bar]).all()
    o, h, lo, c, v = (getattr(p, n)[bar] for n in ("open", "high", "low", "close", "volume"))
    assert (h >= np.maximum(o, c)).all()
    assert (lo <= np.minimum(o, c)).all()
    assert (lo > 0.0).all()
    assert (v > 0.0).all()
    assert (p.quote_volume[bar] > 0.0).all()
    flat = (o == h) & (h == lo) & (lo == c)
    assert not flat.any()
    assert np.allclose(v * c, p.quote_volume[bar])
    # O(d + 1) = C(d) inside a life, and the listing open is 1.
    inside = bar[:-1] & bar[1:]
    assert (p.open[1:][inside] == p.close[:-1][inside]).all()
    for i in range(len(sp.start)):
        assert p.open[sp.start[i], i] == 1.0
    # R stays inside the clip range.
    ret = p.close[bar] / p.open[bar] - 1.0
    assert ret.min() >= -0.9 - 1e-12
    assert ret.max() <= 3.0 + 1e-12


@dataclass(frozen=True)
class _Stats:
    life: np.ndarray
    mu: np.ndarray
    realised: np.ndarray
    lag1: np.ndarray


def _per_panel_stats(sp: synth.SynthPanel) -> _Stats:
    p = sp.panel
    bar = book.has_bar(p)
    ret = np.where(bar, p.close / p.open - 1.0, np.nan)
    realised = np.nanmean(ret, axis=0)
    dev = ret - realised[None, :]
    num = np.nansum(dev[1:] * dev[:-1], axis=0)
    den = np.nansum(dev * dev, axis=0)
    return _Stats(life=(sp.end - sp.start).astype(np.float64), mu=sp.mean.copy(), realised=realised, lag1=num / den)


@pytest.fixture(scope="module")
def independent_stats() -> list[_Stats]:
    return [_per_panel_stats(_panel("independent", "explore", 10, i)) for i in range(300)]


def test_independent_lives_do_not_depend_on_returns(independent_stats: list[_Stats]) -> None:
    first = independent_stats[:200]
    life = np.concatenate([s.life[1:] for s in first])
    mu = np.concatenate([s.mu[1:] for s in first])
    realised = np.concatenate([s.realised[1:] for s in first])
    assert abs(float(np.corrcoef(life, mu)[0, 1])) < 0.05
    assert abs(float(np.corrcoef(life, realised)[0, 1])) < 0.05
    assert abs(mu.mean()) < 0.0005
    assert mu.std() == pytest.approx(0.002, rel=0.05)


def test_no_serial_dependence_in_mean(independent_stats: list[_Stats]) -> None:
    pooled = np.concatenate([s.lag1 for s in independent_stats])
    assert abs(float(pooled.mean())) < 0.01
    per_panel = np.array([s.lag1.mean() for s in independent_stats])
    assert abs(float(per_panel.mean())) < 0.01


@pytest.fixture(scope="module")
def stressed_panels() -> Iterator[list[dict[str, object]]]:
    rows: list[dict[str, object]] = []
    for i in range(200):
        sp = _panel("stressed", "sealed", 20, i)
        p = sp.panel
        bar = book.has_bar(p)
        late = sp.start >= 1_189 // 3
        last_close = np.array([p.close[sp.end[j] - 1, j] for j in range(len(sp.start))])
        rows.append(
            {
                "late_mean": float(sp.mean[late].mean()),
                "early_mean": float(sp.mean[~late & (np.arange(len(sp.start)) > 0)].mean()),
                "jump_days": int(sp.jumps[:, 1:].sum()),
                "coin_days": int(bar[:, 1:].sum()),
                "btc_jumps": int(sp.jumps[:, 0].sum()),
                "delisted": sp.delisted.copy(),
                "last_close": last_close,
                "end": sp.end.copy(),
                "bars": bar.copy() if i < 5 else None,
                "jump_on_no_bar": int((sp.jumps & ~bar).sum()),
            }
        )
    yield rows


def test_stressed_late_coins_have_a_lower_mean(stressed_panels: list[dict[str, object]]) -> None:
    late = np.array([r["late_mean"] for r in stressed_panels], dtype=np.float64)
    early = np.array([r["early_mean"] for r in stressed_panels], dtype=np.float64)
    assert (late - early).mean() == pytest.approx(-0.0015, abs=0.0004)
    assert late.mean() < early.mean()


def test_stressed_delisting(stressed_panels: list[dict[str, object]]) -> None:
    seen = 0
    for r in stressed_panels:
        delisted = np.asarray(r["delisted"])
        last_close = np.asarray(r["last_close"])
        assert (last_close[delisted] <= 0.2).all()
        assert not delisted[0]
        seen += int(delisted.sum())
    assert seen > 100
    for r in stressed_panels[:5]:
        bar = np.asarray(r["bars"])
        end = np.asarray(r["end"])
        delisted = np.asarray(r["delisted"])
        for j in np.nonzero(delisted)[0]:
            assert not bar[end[j] :, j].any(), "a coin trades after its delisting day"


def test_stressed_jumps(stressed_panels: list[dict[str, object]]) -> None:
    jumps = sum(int(r["jump_days"]) for r in stressed_panels)  # type: ignore[arg-type]
    days = sum(int(r["coin_days"]) for r in stressed_panels)  # type: ignore[arg-type]
    assert 0.0015 < jumps / days < 0.0025
    assert all(r["btc_jumps"] == 0 for r in stressed_panels)
    assert all(r["jump_on_no_bar"] == 0 for r in stressed_panels)


def test_stressed_differs_from_independent_by_the_late_shift_only_in_the_constant_means() -> None:
    a = _panel("stressed", "explore", 30)
    b = _panel("independent", "explore", 30)
    # Same draws up to the jumps. The jumps are compensated each day, so the constant means differ by the late shift
    # alone (the old design moved every mean by the jump rate).
    late = a.start >= 1_500 // 3
    assert np.allclose(a.mean - b.mean, np.where(late, -0.0015, 0.0))
    assert a.mean[0] == b.mean[0]
    assert not b.jump_term.any() and not b.drift.any()


def test_the_jump_term_has_mean_zero_and_the_jump_probability_follows_the_variance() -> None:
    total = 0.0
    squares = 0.0
    count = 0
    for i in range(100):
        sp = _panel("stressed", "sealed", 61, i)
        bar = book.has_bar(sp.panel)
        assert not sp.jump_term[:, 0].any(), "BTC has no jump and no compensation"
        assert not sp.jump_term[~bar].any(), "no jump term outside a coin's life"
        term = sp.jump_term[:, 1:][bar[:, 1:]]
        total += float(term.sum())
        squares += float((term * term).sum())
        count += len(term)
    mean = total / count
    standard_error = math.sqrt(squares / count) / math.sqrt(count)
    # Each term is a jump (+1) minus its probability, so its conditional mean is zero given the past.
    assert count > 5_000_000
    assert abs(mean) < 3.0 * standard_error


def test_the_jump_probability_rises_with_the_conditional_variance() -> None:
    # A jump day shows a term of 1 - p, a quiet day -p, so p is recoverable from the term of a quiet day. A stressed
    # coin's quiet-day compensation is larger after a large shock than in a calm spell.
    calm: list[float] = []
    wild: list[float] = []
    for i in range(20):
        sp = _panel("stressed", "sealed", 62, i)
        bar = book.has_bar(sp.panel)
        ret = np.where(bar, sp.panel.close / sp.panel.open - 1.0, np.nan)
        quiet = bar & (sp.jump_term < 0.0)
        previous = np.vstack([np.full((1, ret.shape[1]), np.nan), np.abs(ret[:-1])])
        big = quiet & (previous > 0.15)
        small = quiet & (previous < 0.02)
        big[:, 0] = small[:, 0] = False
        wild.append(float((-sp.jump_term[big]).mean()))
        calm.append(float((-sp.jump_term[small]).mean()))
    assert float(np.mean(wild)) > 1.5 * float(np.mean(calm))
    assert float(np.mean(wild)) <= synth.JUMP_P_CAP


def test_quote_volume_follows_the_price_but_quote_volume_over_close_does_not() -> None:
    pooled_units: list[np.ndarray] = []
    pooled_quote: list[np.ndarray] = []
    pooled_past: list[np.ndarray] = []
    for i in range(40):
        p = _panel("independent", "explore", 60, i).panel
        lc = np.log(p.close)
        past = lc[30:-1] - lc[:-31]  # day t reads days t - 31 and t - 1
        units = (np.log(p.quote_volume) - lc)[31:]
        quote = np.log(p.quote_volume)[31:]
        ok = np.isfinite(past) & np.isfinite(units)
        for arr, store in ((units, pooled_units), (quote, pooled_quote), (past, pooled_past)):
            held = np.where(ok, arr, np.nan)
            store.append((held - np.nanmean(held, axis=0))[ok])
    units_all = np.concatenate(pooled_units)
    quote_all = np.concatenate(pooled_quote)
    past_all = np.concatenate(pooled_past)
    assert len(past_all) > 5_000_000
    assert abs(float(np.corrcoef(units_all, past_all)[0, 1])) < 0.005
    assert float(np.corrcoef(quote_all, past_all)[0, 1]) > 0.05


def test_stressed_returns_have_no_serial_dependence_in_mean() -> None:
    per_panel = []
    for i in range(60):
        per_panel.append(float(np.nanmean(_per_panel_stats(_panel("stressed", "explore", 63, i)).lag1)))
    assert abs(float(np.mean(per_panel))) < 0.01


def test_the_drifting_kind_moves_the_coin_mean_slowly() -> None:
    numerator = 0.0
    denominator = 0.0
    spreads = []
    for i in range(30):
        sp = _panel("drifting", "explore", 70, i)
        bar = book.has_bar(sp.panel)
        assert not sp.drift[:, 0].any(), "BTC has no drift"
        assert not sp.drift[~bar].any()
        both = bar[30:] & bar[:-30]
        numerator += float((sp.drift[30:] * sp.drift[:-30])[both].sum())
        denominator += float((sp.drift[:-30] ** 2)[both].sum())
        spreads.append(float(sp.drift[bar].std()))
    assert numerator / denominator > 0.8
    assert float(np.mean(spreads)) == pytest.approx(0.002, rel=0.15)
    plain = _panel("independent", "explore", 70, 0)
    drifting = _panel("drifting", "explore", 70, 0)
    assert np.array_equal(plain.mean, drifting.mean)
    assert not np.array_equal(plain.panel.close, drifting.panel.close, equal_nan=True)


@pytest.fixture(scope="module")
def placebo_batch() -> dict[str, float]:
    ar180: list[float] = []
    ar1: list[float] = []
    corr_same: list[float] = []
    corr_next: list[float] = []
    first_values: list[np.ndarray] = []
    for i in range(100):
        rng = _rng(40, i)
        sp = synth.make_panel(rng, "independent", "explore")
        s180 = synth.placebo_scores(rng, sp, 180)
        s1 = synth.placebo_scores(rng, sp, 1)
        p = sp.panel
        bar = book.has_bar(p)
        ret = np.where(bar, p.close / p.open - 1.0, np.nan)
        # No-intercept AR(1) coefficient of the long coin, BTC.
        x = s180[:, 0]
        ok = np.isfinite(x[1:]) & np.isfinite(x[:-1])
        ar180.append(float((x[1:][ok] * x[:-1][ok]).sum() / (x[:-1][ok] ** 2).sum()))
        x1 = s1[:, 0]
        ar1.append(float((x1[1:] * x1[:-1]).sum() / (x1[:-1] ** 2).sum()))
        both = np.isfinite(s180[:-1]) & np.isfinite(ret[:-1]) & np.isfinite(ret[1:])
        corr_same.append(float(np.corrcoef(s180[:-1][both], ret[:-1][both])[0, 1]))
        corr_next.append(float(np.corrcoef(s180[:-1][both], ret[1:][both])[0, 1]))
        first_values.append(np.array([s1[sp.start[j], j] for j in range(1, 250)]))
    return {
        "ar180": float(np.mean(ar180)),
        "ar1": float(np.mean(ar1)),
        "corr_same": float(np.mean(corr_same)),
        "corr_next": float(np.mean(corr_next)),
        "first_var": float(np.concatenate(first_values).var()),
    }


def test_placebo_autocorrelation(placebo_batch: dict[str, float]) -> None:
    assert placebo_batch["ar180"] == pytest.approx(1.0 - 1.0 / 180.0, abs=0.005)
    assert abs(placebo_batch["ar1"]) < 0.01


def test_placebo_is_uncorrelated_with_returns(placebo_batch: dict[str, float]) -> None:
    assert abs(placebo_batch["corr_same"]) < 0.02
    assert abs(placebo_batch["corr_next"]) < 0.02


def test_placebo_starts_from_the_stationary_distribution(placebo_batch: dict[str, float]) -> None:
    # L = 1 is white noise with unit variance at its first day.
    assert placebo_batch["first_var"] == pytest.approx(1.0, rel=0.05)
    rng = _rng(41)
    sp = synth.make_panel(rng, "independent", "explore")
    s30 = synth.placebo_scores(rng, sp, 30)
    firsts = np.array([s30[sp.start[j] + 29, j] for j in range(1, 250) if sp.start[j] + 29 < 1_500])
    phi = 1.0 - 1.0 / 30.0
    # The first finite value is 29 steps after the start, so it has variance close to the stationary 1 / (1 - phi^2).
    assert firsts.var() == pytest.approx(1.0 / (1.0 - phi * phi), rel=0.45)


@pytest.mark.parametrize("L", [1, 7, 30, 180])
def test_placebo_nan_pattern_is_the_ret_signal_pattern(L: int) -> None:
    rng = _rng(42, L)
    sp = synth.make_panel(rng, "stressed", "sealed")
    scores = synth.placebo_scores(rng, sp, L)
    bar = book.has_bar(sp.panel)
    t_len, n = bar.shape
    expected = np.zeros((t_len, n), dtype=bool)
    for t in range(L - 1, t_len):
        expected[t] = bar[t - L + 1 : t + 1].all(axis=0)
    assert np.array_equal(np.isfinite(scores), expected)
    assert expected.any()


def test_placebo_is_independent_of_the_panel_draws() -> None:
    sp = _panel("independent", "explore", 50)
    a = synth.placebo_scores(np.random.default_rng(1), sp, 30)
    b = synth.placebo_scores(np.random.default_rng(1), sp, 30)
    c = synth.placebo_scores(np.random.default_rng(2), sp, 30)
    assert np.array_equal(a, b, equal_nan=True)
    assert not np.array_equal(a, c, equal_nan=True)
    with pytest.raises(ValueError, match="L must be"):
        synth.placebo_scores(np.random.default_rng(1), sp, 0)
    assert math.isfinite(float(np.nanmean(a)))
