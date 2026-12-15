"""Tests for sandbox.dr2_book, the z and the position rule of study DR2. SANDBOX, exploration, no claim.

The three reference functions below are the research lead's own reading of signal step 2, the seven rules of the
position rule and the two series of the study brief DR2 (draft 4), pasted verbatim from build brief 49a. If a test that
compares the module with them fails, the lead decides which side is wrong. Every seed in this file is a literal from
44,000 to 44,099.
"""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sandbox import dr2_book
from sandbox.dr2_book import DAY_MS, BookResult, daily_series, run_book, trailing_z

H = 3_600_000
H4 = 4 * H
H8 = 8 * H
DAY0 = 1_672_531_200_000  # 2023-01-01 00:00 UTC, epoch day 19358
NAN = float("nan")


def reference_z(readings: np.ndarray, has: np.ndarray, window: int = 540, min_samples: int = 30) -> np.ndarray:
    """The lead's reading of signal step 2: one coin at a time, every window from its own values."""
    n_bars, n_coins = readings.shape
    out = np.full((n_bars, n_coins), np.nan, dtype=np.float64)
    for i in range(n_coins):
        own = [t for t in range(n_bars) if has[t, i]]
        for j, t in enumerate(own):
            value = float(readings[t, i])
            if not math.isfinite(value):
                continue
            bars = own[max(0, j - window + 1) : j + 1]
            sample = [float(readings[s, i]) for s in bars if math.isfinite(readings[s, i])]
            n = len(sample)
            if n < min_samples:
                continue
            mean = math.fsum(sample) / n
            variance = math.fsum((x - mean) ** 2 for x in sample) / (n - 1)
            floor = 1e-12 * max(math.fsum(x * x for x in sample) / n, mean * mean)
            if not variance > floor:
                continue
            out[t, i] = (value - mean) / math.sqrt(variance)
    return out


def reference_book(
    open_ms: np.ndarray,
    opens: np.ndarray,
    closes: np.ndarray,
    z: np.ndarray,
    slippage_bps: list[float],
    funding: list[list[tuple[int, float]]],
    length_ms: int,
    band: float,
    fee_bps: float = 5.0,
    scale: float = 3.0,
    sleeve: float = 0.1,
) -> dict[str, Any]:
    """The lead's reading of the seven rules, one coin at a time. `funding[i]` is sorted by instant."""
    n_bars, n_coins = opens.shape
    out: dict[str, Any] = {
        "gross": np.zeros(n_bars),
        "free": np.zeros(n_bars),
        "cost": np.zeros(n_bars),
        "traded": np.zeros(n_bars),
        "long": np.zeros(n_bars),
        "short": np.zeros(n_bars),
        "weights": np.zeros((n_bars, n_coins)),
        "fills": np.zeros((n_bars, n_coins), dtype=bool),
        "targets": np.full((n_bars, n_coins), np.nan),
        "no_z": np.zeros((n_bars, n_coins), dtype=bool),
        "m": np.zeros(n_coins),
        "charges": [],
        "decided_while_pending": 0,
    }
    first_ms = int(open_ms[0])
    end_ms = int(open_ms[-1]) + int(length_ms)
    for i in range(n_coins):
        own = [t for t in range(n_bars) if not math.isnan(opens[t, i])]
        if not own:
            continue
        ret: dict[int, float] = {}
        span: dict[int, int] = {}
        for a, b in zip(own[:-1], own[1:], strict=True):
            ret[a] = float(opens[b, i]) / float(opens[a, i]) - 1.0
            span[a] = b - a
        ret[own[-1]] = float(closes[own[-1], i]) / float(opens[own[-1], i]) - 1.0
        span[own[-1]] = 1
        m = math.fsum(ret.values()) / sum(span.values())
        out["m"][i] = m
        events = funding[i]
        e = 0
        q = 0.0
        pending: float | None = None
        last_open = math.nan
        for t in range(n_bars):
            f = int(open_ms[t])
            exists = t in ret
            while e < len(events) and events[e][0] <= f:
                s, rate = events[e]
                if s >= first_ms and q != 0.0:
                    price = float(opens[t, i]) if (s == f and exists) else last_open
                    out["charges"].append((int(s), i, rate * q * price))
                e += 1
            if t >= 2 and (t - 1) in ret and (t - 2) in ret and math.isfinite(z[t - 2, i]):
                if pending is not None:
                    out["decided_while_pending"] += 1
                target = -math.tanh(float(z[t - 2, i]) / scale)
                out["targets"][t, i] = target
                held = q * float(closes[t - 1, i]) / sleeve
                if abs(target - held) > band:
                    pending = target * sleeve
            if not exists:
                continue
            out["no_z"][t, i] = not (t >= 1 and (t - 1) in ret and math.isfinite(z[t - 1, i]))
            price = float(opens[t, i])
            if pending is not None:
                moved = abs(pending - q * price)
                out["traded"][t] += moved
                out["cost"][t] += moved * (fee_bps + slippage_bps[i]) / 1e4
                q = pending / price
                pending = None
                out["fills"][t, i] = True
            last_open = price
            w = q * price
            out["weights"][t, i] = w
            out["gross"][t] += w * ret[t]
            out["free"][t] += w * (ret[t] - span[t] * m)
            if w > 0.0:
                out["long"][t] += w * ret[t]
            elif w < 0.0:
                out["short"][t] += w * ret[t]
        while e < len(events) and events[e][0] < end_ms:
            s, rate = events[e]
            if q != 0.0:
                out["charges"].append((int(s), i, rate * q * last_open))
            e += 1
    return out


def reference_daily(open_ms: np.ndarray, book: dict[str, Any]) -> dict[str, list[float]] | None:
    """The lead's reading of the two series: days from the first held day to the day of the last bar."""
    day = [int(ms) // 86_400_000 for ms in open_ms]
    held = [t for t in range(len(day)) if np.any(book["weights"][t] != 0.0)]
    if not held:
        return None
    first = day[held[0]]
    n_days = day[-1] - first + 1
    gross = [0.0] * n_days
    free = [0.0] * n_days
    cost = [0.0] * n_days
    funding = [0.0] * n_days
    for t, d in enumerate(day):
        if d >= first:
            gross[d - first] += float(book["gross"][t])
            free[d - first] += float(book["free"][t])
            cost[d - first] += float(book["cost"][t])
    for s, _coin, charge in book["charges"]:
        d = s // 86_400_000 - first
        if 0 <= d < n_days:
            funding[d] += charge
    return {
        "days": [float(first + k) for k in range(n_days)],
        "gross": gross,
        "free": free,
        "cost": cost,
        "funding": funding,
        "net": [g - c - f for g, c, f in zip(gross, cost, funding, strict=True)],
        "net_free": [x - c - f for x, c, f in zip(free, cost, funding, strict=True)],
    }


# Panels and small helpers


@dataclass
class Panel:
    open_ms: np.ndarray
    opens: np.ndarray
    closes: np.ndarray
    z: np.ndarray
    symbols: list[str]
    slippage: list[float]
    funding: dict[str, tuple[list[int], list[float]]]
    funding_list: list[list[tuple[int, float]]]


def random_panel(seed: int, n_bars: int, n_coins: int, missing_share: float, no_z_share: float) -> Panel:
    """A regular 4h grid from a UTC midnight, with missing bars, missing z, and funding that is mostly off the bars."""
    assert n_coins >= 3
    assert n_bars >= 40
    rng = np.random.default_rng(seed)
    open_ms = DAY0 + H4 * np.arange(n_bars, dtype=np.int64)
    base = rng.uniform(5.0, 200.0, size=n_coins)
    walk = np.exp(np.cumsum(rng.normal(0.0, 0.01, size=(n_bars, n_coins)), axis=0))
    opens = base * walk
    closes = opens * (1.0 + rng.uniform(-0.01, 0.01, size=(n_bars, n_coins)))
    z = rng.normal(0.0, 1.0, size=(n_bars, n_coins)) * 1.5
    z[rng.random((n_bars, n_coins)) < no_z_share] = np.nan
    gone = rng.random((n_bars, n_coins)) < missing_share
    gone[10:12, 0] = True  # a run of two
    gone[30:33, 0] = True  # a run of three
    gone[:4, 1] = True  # a coin whose first bars are missing
    gone[-1, n_coins - 1] = True  # a coin that has no last bar
    opens[gone] = np.nan
    closes[gone] = np.nan
    symbols = [f"S{i:02d}" for i in range(n_coins)]
    slippage = [float(x) for x in rng.uniform(1.0, 5.0, size=n_coins)]
    count = (n_bars * H4) // H8 + 6
    funding: dict[str, tuple[list[int], list[float]]] = {}
    funding_list: list[list[tuple[int, float]]] = []
    for i, name in enumerate(symbols):
        offset = H if i % 2 == 1 else 0  # odd coins settle one hour inside a bar
        instants = [int(DAY0 - 3 * H8 + offset + k * H8) for k in range(count)]
        rates = [float(x) for x in 0.0001 + 0.0001 * rng.normal(size=count)]
        funding[name] = (instants, rates)
        funding_list.append(list(zip(instants, rates, strict=True)))
    return Panel(open_ms, opens, closes, z, symbols, slippage, funding, funding_list)


def random_readings(
    seed: int, n_bars: int, n_coins: int, missing_share: float, no_reading_share: float
) -> tuple[np.ndarray, np.ndarray]:
    """Readings and the bar mask. Readings are also set where the coin has no bar, and the last coin is constant."""
    rng = np.random.default_rng(seed)
    scale = rng.uniform(0.5, 3.0, size=n_coins)
    shift = rng.uniform(-2.0, 2.0, size=n_coins)
    readings = rng.normal(size=(n_bars, n_coins)) * scale + shift
    readings[rng.random((n_bars, n_coins)) < no_reading_share] = np.nan
    readings[:, n_coins - 1] = np.where(np.isnan(readings[:, n_coins - 1]), np.nan, 0.1)
    has = rng.random((n_bars, n_coins)) >= missing_share
    has[:3, 0] = False
    has[10:13, 1] = False
    return readings, has


def flat_inputs(n_bars: int, n_coins: int = 10) -> dict[str, Any]:
    """Flat prices at 100 on every bar of every coin, no z and no funding. The keys are the arguments of run_book."""
    return {
        "open_ms": DAY0 + H4 * np.arange(n_bars, dtype=np.int64),
        "opens": np.full((n_bars, n_coins), 100.0),
        "closes": np.full((n_bars, n_coins), 100.0),
        "z": np.full((n_bars, n_coins), np.nan),
        "symbols": [f"C{i}" for i in range(n_coins)],
        "slippage_bps": [2.0] * n_coins,
        "funding": {},
        "length_ms": H4,
    }


def run(inputs: dict[str, Any], band: float = 0.25, **extra: Any) -> BookResult:
    return run_book(band=band, **inputs, **extra)


def z_for(target: float) -> float:
    """The z whose target exposure -tanh(z / 3) is `target`."""
    return -3.0 * math.atanh(target)


def run_panel(p: Panel, band: float) -> BookResult:
    return run_book(p.open_ms, p.opens, p.closes, p.z, p.symbols, p.slippage, p.funding, H4, band)


def reference_of(p: Panel, band: float) -> dict[str, Any]:
    return reference_book(p.open_ms, p.opens, p.closes, p.z, p.slippage, p.funding_list, H4, band)


def assert_books_equal(res: BookResult, ref: dict[str, Any]) -> None:
    for name in ("gross", "free", "cost", "traded", "long", "short", "weights"):
        np.testing.assert_allclose(getattr(res, name), ref[name], rtol=0, atol=1e-12, err_msg=name)
    np.testing.assert_array_equal(res.fills, ref["fills"])
    np.testing.assert_array_equal(res.no_z, ref["no_z"])
    np.testing.assert_array_equal(np.isnan(res.targets), np.isnan(ref["targets"]))
    both = np.isfinite(res.targets)
    np.testing.assert_allclose(res.targets[both], ref["targets"][both], rtol=0, atol=1e-15)
    np.testing.assert_allclose(res.m, ref["m"], rtol=0, atol=1e-15)
    got = sorted(res.funding, key=lambda x: (x[0], x[1]))
    want = sorted(ref["charges"], key=lambda x: (x[0], x[1]))
    assert len(got) == len(want)
    for (s1, i1, c1), (s2, i2, c2) in zip(got, want, strict=True):
        assert (s1, i1) == (s2, i2)
        assert c1 == pytest.approx(c2, rel=0, abs=1e-15)


BOOK_PANELS = [(44001, 600, 10), (44002, 600, 10), (44003, 600, 10), (44004, 600, 10), (44005, 60, 3)]
BANDS_UNDER_TEST = [0.25, 0.5, 0.0]


# 1. The z against the reference


@pytest.mark.parametrize(
    ("seed", "n_bars", "window", "min_samples"),
    [(44011, 1300, 540, 30), (44012, 1300, 540, 30), (44013, 200, 12, 4)],
)
def test_01_trailing_z_equals_reference(seed, n_bars, window, min_samples):
    readings, has = random_readings(seed, n_bars, 4, 0.06, 0.1)
    got = trailing_z(readings, has, window, min_samples)
    want = reference_z(readings, has, window, min_samples)
    assert got.shape == readings.shape
    np.testing.assert_array_equal(np.isnan(got), np.isnan(want))
    both = np.isfinite(want)
    np.testing.assert_allclose(got[both], want[both], rtol=0, atol=1e-10)
    # The panel is not trivial: many z, and no z at every bar without a bar and at the constant coin.
    assert both.sum() > 300
    assert not np.isfinite(got[~has]).any()
    assert not np.isfinite(got[:, 3]).any()


# 2. Hand cases of the z


def _z1(readings, has=None, window=5, min_samples=3):
    r = np.array(readings, dtype=np.float64)[:, None]
    h = np.ones(r.shape, dtype=bool) if has is None else np.array(has, dtype=bool)[:, None]
    return trailing_z(r, h, window, min_samples)[:, 0]


def test_02_z_hand_cases():
    # The exact value of one bar: window of five, mean 4, variance 2.5.
    z = _z1([1, 2, 3, 4, 5, 6])
    assert np.isnan(z[0]) and np.isnan(z[1])
    assert z[2] == pytest.approx(1.0, rel=1e-12)  # sample [1, 2, 3], clipped at the first bar
    assert z[3] == pytest.approx(1.5 / math.sqrt(5.0 / 3.0), rel=1e-12)  # sample [1, 2, 3, 4]
    assert z[5] == pytest.approx(2.0 / math.sqrt(2.5), rel=1e-12)  # sample [2, 3, 4, 5, 6]

    # A missing bar is not a slot: the window reaches one bar further back.
    readings = [1, 2, 3, 100, 5, 6, 7]
    has = [True, True, True, False, True, True, True]
    z = _z1(readings, has)
    assert np.isnan(z[3])
    assert z[5] == pytest.approx(2.6 / math.sqrt(4.3), rel=1e-12)  # sample [1, 2, 3, 5, 6]
    assert z[6] == pytest.approx(2.4 / math.sqrt(4.3), rel=1e-12)  # sample [2, 3, 5, 6, 7]

    # A reading placed at an index where the coin has no bar changes nothing.
    other = [1, 2, 3, -50, 5, 6, 7]
    np.testing.assert_array_equal(_z1(other, has), z)

    # A bar without a reading is a slot: the window does not reach further back.
    z = _z1([1, 2, NAN, 4, 5, 6, 7])
    assert np.isnan(z[2])  # a bar whose own reading is NaN has no z
    assert z[5] == pytest.approx(1.75 / math.sqrt(8.75 / 3.0), rel=1e-12)  # sample [2, 4, 5, 6]
    assert z[6] == pytest.approx(1.5 / math.sqrt(5.0 / 3.0), rel=1e-12)  # sample [4, 5, 6, 7]

    # Fewer than min_samples readings give no z.
    z = _z1([NAN, NAN, 3, 4, 5, 6])
    assert np.isnan(z[2]) and np.isnan(z[3])  # one and two readings
    assert z[4] == pytest.approx(1.0, rel=1e-12)  # sample [3, 4, 5]

    # A constant sample gives no z.
    z = _z1([2, 2, 2, 2, 2, 3])
    assert np.isnan(z[2]) and np.isnan(z[3]) and np.isnan(z[4])
    assert z[5] == pytest.approx(0.8 / math.sqrt(0.2), rel=1e-9)  # sample [2, 2, 2, 2, 3]

    # The variance floor is relative: a variance of 0.2 on readings near 1e9 is below 1e-12 times their mean square.
    z = _z1([1e9, 1e9, 1e9, 1e9, 1e9 + 1.0])
    assert np.isnan(z[4])


# 3. No look-ahead in the z


@pytest.mark.parametrize("t", [50, 120, 250])
def test_03_changing_later_readings_leaves_earlier_z_unchanged(t):
    readings, has = random_readings(44030, 300, 3, 0.05, 0.1)
    base = trailing_z(readings, has, 40, 5)
    rng = np.random.default_rng(44031)
    changed = readings.copy()
    changed[t + 1 :] = rng.normal(size=changed[t + 1 :].shape) * 10.0
    after = trailing_z(changed, has, 40, 5)
    np.testing.assert_array_equal(base[: t + 1], after[: t + 1])
    assert not np.array_equal(base[t + 1 :], after[t + 1 :], equal_nan=True)


# 4. The book against the reference


@pytest.mark.parametrize("band", BANDS_UNDER_TEST)
@pytest.mark.parametrize(("seed", "n_bars", "n_coins"), BOOK_PANELS)
def test_04_run_book_equals_reference(seed, n_bars, n_coins, band):
    p = random_panel(seed, n_bars, n_coins, 0.05, 0.2)
    res = run_panel(p, band)
    ref = reference_of(p, band)
    assert isinstance(res, BookResult)
    assert ref["decided_while_pending"] == 0  # RULING 4: a fill follows exactly one decision
    assert_books_equal(res, ref)
    # The panel is not trivial.
    assert res.fills.sum() > 5
    assert len(res.funding) > 10
    assert res.no_z.any()
    assert np.isnan(res.targets).any() and np.isfinite(res.targets).any()
    assert np.any(res.long != 0.0) and np.any(res.short != 0.0)


# 5. The daily series against the reference


@pytest.mark.parametrize("band", BANDS_UNDER_TEST)
@pytest.mark.parametrize(("seed", "n_bars", "n_coins"), BOOK_PANELS)
def test_05_daily_series_equals_reference(seed, n_bars, n_coins, band):
    p = random_panel(seed, n_bars, n_coins, 0.05, 0.2)
    res = run_panel(p, band)
    ref = reference_daily(p.open_ms, reference_of(p, band))
    assert ref is not None
    daily = daily_series(p.open_ms, res)
    np.testing.assert_array_equal(daily.days.astype(np.float64), np.array(ref["days"]))
    for name in ("gross", "free", "cost", "funding", "net", "net_free"):
        np.testing.assert_allclose(getattr(daily, name), ref[name], rtol=0, atol=1e-12, err_msg=name)
    assert np.any(daily.funding != 0.0)


def test_05_daily_series_starts_on_the_first_held_day_and_empty_when_never_held():
    p = random_panel(44050, 60, 3, 0.0, 0.2)
    p.z[:] = NAN
    p.z[12, 0] = z_for(0.6)  # the decision at index 14 (bar 14 opens 56 hours in, on day 2) fills at index 14
    res = run_panel(p, 0.25)
    assert res.fills.sum() == 1 and res.fills[14, 0]
    ref = reference_daily(p.open_ms, reference_of(p, 0.25))
    daily = daily_series(p.open_ms, res)
    assert ref is not None
    assert int(daily.days[0]) == DAY0 // DAY_MS + 2
    assert daily.days.size == (int(p.open_ms[-1]) // DAY_MS) - (DAY0 // DAY_MS + 2) + 1
    np.testing.assert_allclose(daily.gross, ref["gross"], rtol=0, atol=1e-12)
    np.testing.assert_allclose(daily.net_free, ref["net_free"], rtol=0, atol=1e-12)

    p.z[:] = NAN
    res = run_panel(p, 0.25)
    assert not np.any(res.weights != 0.0)
    assert reference_daily(p.open_ms, reference_of(p, 0.25)) is None
    daily = daily_series(p.open_ms, res)
    for name in ("days", "gross", "free", "cost", "funding", "net", "net_free"):
        assert getattr(daily, name).size == 0


# 6. The lag


@pytest.mark.parametrize(("t", "sign"), [(6, 1.0), (15, -1.0), (33, 1.0)])
def test_06_the_decision_uses_the_z_of_the_bar_that_closed_four_hours_earlier(t, sign):
    inp = flat_inputs(40)
    inp["z"][t - 3, 0] = -2.6 * sign
    inp["z"][t - 2, 0] = 3.0 * sign
    inp["z"][t - 1, 0] = -2.2 * sign
    res = run(inp)
    expected = -math.tanh(3.0 * sign / 3.0)
    assert res.targets[t, 0] == expected  # exact
    assert res.targets[t - 1, 0] == -math.tanh(-2.6 * sign / 3.0)
    assert res.targets[t + 1, 0] == -math.tanh(-2.2 * sign / 3.0)
    assert res.fills[t, 0]
    assert np.sign(res.weights[t, 0]) == np.sign(expected)
    assert res.weights[t, 0] == pytest.approx(expected * 0.1, rel=1e-12)
    # The nine coins without any z take no decision.
    assert np.isnan(res.targets[:, 1:]).all()


# 7. The band thresholds


@pytest.mark.parametrize("sign", [1.0, -1.0])
@pytest.mark.parametrize("band", [0.25, 0.5])
def test_07_band_threshold_from_flat(band, sign):
    assert dr2_book.BANDS == (0.25, 0.5)
    zi = 5
    t = zi + 2
    above = sign * 3.0 * math.atanh(band) * (1.0 + 1e-9)
    inp = flat_inputs(14)
    inp["z"][zi, 0] = above
    res = run(inp, band)
    expected = -math.tanh(above / 3.0)
    assert abs(expected) > band
    assert res.fills[t, 0] and res.fills.sum() == 1
    assert res.weights[t, 0] == pytest.approx(expected * 0.1, rel=1e-12)
    assert abs(res.weights[t, 0] / 0.1) > band  # nothing was divided by the number of coins
    assert np.all(res.weights[:, 1:] == 0.0)

    below = sign * 3.0 * math.atanh(band) * (1.0 - 1e-9)
    inp = flat_inputs(14)
    inp["z"][zi, 0] = below
    res = run(inp, band)
    assert res.targets[t, 0] == pytest.approx(-math.tanh(below / 3.0), rel=1e-12)
    assert abs(res.targets[t, 0]) < band
    assert not res.fills.any()
    assert np.all(res.weights == 0.0)


@pytest.mark.parametrize("over", [True, False])
@pytest.mark.parametrize("sign", [1.0, -1.0])
@pytest.mark.parametrize("band", [0.25, 0.5])
def test_07_band_threshold_from_a_held_exposure(band, sign, over):
    first = 0.6 * sign
    second = first - sign * band * (1.0 + (1e-9 if over else -1e-9))
    inp = flat_inputs(14)
    inp["z"][5, 0] = z_for(first)
    inp["z"][6, 0] = z_for(second)
    res = run(inp, band)
    assert res.fills[7, 0]
    assert res.weights[7, 0] == pytest.approx(first * 0.1, rel=1e-9)
    if over:
        assert res.fills[8, 0]
        assert res.weights[8, 0] == pytest.approx(second * 0.1, rel=1e-9)
    else:
        assert not res.fills[8, 0]
        assert res.weights[8, 0] == res.weights[7, 0]
    assert res.fills[:, 0].sum() == (2 if over else 1)


# 8. Fixed contracts and the exposure valued at the decision close


def test_08_contracts_are_fixed_between_trades():
    inp = flat_inputs(12)
    path = np.array([100, 100, 100, 101, 103, 106, 104, 102, 103, 101, 100, 100], dtype=np.float64)
    inp["opens"][:, 0] = path
    inp["closes"][:, 0] = np.append(path[1:], 100.0)
    inp["z"][:, 0] = z_for(0.6)  # the target stays 0.6 and the price moves stay inside the band
    res = run(inp)
    assert np.flatnonzero(res.fills[:, 0]).tolist() == [2]
    contracts = res.weights[2:, 0] / path[2:]
    np.testing.assert_allclose(contracts, contracts[0], rtol=1e-12, atol=0)
    assert contracts[0] == pytest.approx(0.06 / 100.0, rel=1e-9)
    assert np.all(res.weights[:2, 0] == 0.0)


def test_08_band_is_compared_with_the_exposure_at_the_decision_close():
    inp = flat_inputs(12)
    inp["opens"][4:, 0] = 120.0
    inp["closes"][3, 0] = 150.0
    inp["closes"][4:, 0] = 120.0
    inp["z"][:, 0] = z_for(0.6)
    res = run(inp, 0.25)
    # Held exposure at the close of bar 3 is 0.6 * 150 / 100 = 0.9, so |0.6 - 0.9| = 0.3 is above 0.25. Valued at the
    # fill's open of 120 it would be 0.72 and the coin would hold.
    assert np.flatnonzero(res.fills[:, 0]).tolist() == [2, 4]
    assert res.weights[4, 0] == pytest.approx(0.06, rel=1e-9)
    assert res.traded[4] == pytest.approx(abs(0.06 - 0.06 / 100.0 * 120.0), rel=1e-6)
    assert res.weights[5, 0] / 120.0 == pytest.approx(0.06 / 120.0, rel=1e-9)


# 9. A missing bar


def test_09_missing_bar():
    inp = flat_inputs(14)
    inp["opens"][:, 0] = [100, 100, 100, 100, 100, 104, NAN, 110, 110, 110, 110, 110, 110, 110]
    inp["closes"][:, 0] = [100, 100, 100, 100, 100, 105, NAN, 110, 110, 110, 110, 110, 110, 110]
    inp["z"][1, 0] = z_for(0.6)  # decision at index 3, fill at 3
    inp["z"][4, 0] = 2.5  # decision at index 6 (close of bar 5), no bar at 6
    inp["z"][5, 0] = -3.0  # would be used at 7, but the coin has no bar 6
    inp["z"][6, 0] = -3.0  # sits at an index without a bar, would be used at 8
    inp["z"][3, 1] = 2.0  # another coin, decision at index 5
    res = run(inp)
    pend = -math.tanh(2.5 / 3.0) * 0.1

    assert res.fills[3, 0] and res.weights[5, 0] == pytest.approx(0.06 / 100.0 * 104.0, rel=1e-9)
    assert res.targets[6, 0] == -math.tanh(2.5 / 3.0)
    assert not res.fills[6, 0] and res.weights[6, 0] == 0.0
    assert res.fills[7, 0]
    assert res.weights[7, 0] == pytest.approx(pend, rel=1e-12)  # the fill is at the open of bar 7, at its price
    moved = abs(pend - 0.06 / 100.0 * 110.0)
    assert res.traded[7] == pytest.approx(moved, rel=1e-9)
    assert res.cost[7] == pytest.approx(moved * 7.0 / 1e4, rel=1e-9)
    assert np.isnan(res.targets[7, 0])  # no bar 6, so no decision at the instant of bar 7's open
    assert np.isnan(res.targets[8, 0])  # no bar closed four hours before, whatever z[6] and z[5] are
    assert not res.fills[8, 0]
    assert res.weights[8, 0] == pytest.approx(res.weights[7, 0], rel=1e-12)
    assert res.fills[:, 0].sum() == 2

    # The return of bar 5 spans two bars and uses the open of bar 7: 6e-4 contracts times (110 - 104).
    assert res.gross[5] == pytest.approx(0.06 / 100.0 * (110.0 - 104.0), rel=1e-9)
    assert res.gross[6] == 0.0

    # The other coin trades as decided.
    assert res.targets[5, 1] == -math.tanh(2.0 / 3.0)
    assert res.fills[5, 1]
    assert res.weights[5, 1] == pytest.approx(-math.tanh(2.0 / 3.0) * 0.1, rel=1e-12)


# 10. Costs by hand


def test_10_costs_by_hand():
    inp = flat_inputs(8)
    inp["slippage_bps"] = [2.0, 4.0] + [2.0] * 8
    inp["opens"][3:, 0] = 110.0
    inp["closes"][3:, 0] = 110.0
    inp["z"][0, 0] = z_for(0.6)  # from flat: moves 0.06
    inp["z"][0, 1] = z_for(0.4)  # from flat: moves 0.04, slippage 4
    inp["z"][1, 0] = z_for(-0.5)  # from a held 6e-4 contracts, at the open 110 worth 0.066, to -0.05: moves 0.116
    res = run(inp)
    assert res.traded[2] == pytest.approx(0.10, rel=1e-9)
    assert res.cost[2] == pytest.approx(0.06 * 7.0 / 1e4 + 0.04 * 9.0 / 1e4, rel=1e-9)
    assert res.traded[3] == pytest.approx(0.116, rel=1e-9)
    assert res.cost[3] == pytest.approx(0.116 * 7.0 / 1e4, rel=1e-9)
    assert res.cost[4:].sum() == 0.0 and res.traded[4:].sum() == 0.0
    assert res.cost[:2].sum() == 0.0
    free_fee = run(inp, fee_bps=0.0)
    assert free_fee.cost[2] == pytest.approx(0.06 * 2.0 / 1e4 + 0.04 * 4.0 / 1e4, rel=1e-9)
    assert free_fee.cost[3] == pytest.approx(0.116 * 2.0 / 1e4, rel=1e-9)


# 11. Funding by hand


def test_11_funding_by_hand():
    inp = flat_inputs(6, 2)
    inp["symbols"] = ["AAA", "BBB"]
    inp["slippage_bps"] = [2.0, 2.0]
    path = np.array([100.0, 100.0, 100.0, 102.0, 104.0, 106.0])
    inp["opens"][:, 0] = path
    inp["closes"][:, 0] = np.append(path[1:], 108.0)
    inp["z"][0, 0] = z_for(0.6)  # long, filled at index 2 at 100: contracts 6e-4
    inp["z"][2, 0] = z_for(-0.5)  # short, filled at index 4 at 104: contracts -0.05 / 104
    o = inp["open_ms"]
    inp["funding"] = {
        "AAA": (
            [
                int(o[0]) - H,  # before the first open
                int(o[3]),  # on the open of bar 3
                int(o[3]) + H,  # one hour inside bar 3
                int(o[4]),  # on the open of bar 4, where the coin trades
                int(o[5]),  # on the open of bar 5
                int(o[5]) + 2 * H,  # strictly inside the last bar
                int(o[-1]) + H4,  # at the end of the last bar
            ],
            [0.9, 0.0002, 0.0004, 0.0003, 0.0002, 0.0001, 0.5],
        ),
        "BBB": ([int(o[3])], [0.01]),
    }
    res = run(inp)
    q1 = 0.06 / 100.0
    q2 = -0.05 / 104.0
    expected = [
        (int(o[3]), 0.0002 * q1 * 102.0),
        (int(o[3]) + H, 0.0004 * q1 * 102.0),  # at the bar's open, on the contracts held over it
        (int(o[4]), 0.0003 * q1 * 104.0),  # the contracts before the fill at that open
        (int(o[5]), 0.0002 * q2 * 106.0),
        (int(o[5]) + 2 * H, 0.0001 * q2 * 106.0),
    ]
    got = sorted(res.funding, key=lambda x: (x[0], x[1]))
    assert len(got) == len(expected)
    for (s, coin, charge), (want_s, want_charge) in zip(got, expected, strict=True):
        assert s == want_s
        assert coin == 0
        assert charge == pytest.approx(want_charge, rel=1e-9)
    assert got[0][2] > 0.0  # a long pays a positive rate
    assert got[2][2] > 0.0  # on the contracts before the fill: the fill to a short does not turn it negative
    assert got[3][2] < 0.0  # a short is paid a positive rate
    assert all(int(o[0]) <= s < int(o[-1]) + H4 for s, _coin, _charge in res.funding)
    daily = daily_series(inp["open_ms"], res)
    assert daily.days.size == 1
    assert daily.funding[0] == pytest.approx(sum(c for _s, _i, c in res.funding), rel=1e-12)
    assert daily.net[0] == pytest.approx(daily.gross[0] - daily.cost[0] - daily.funding[0], rel=1e-12, abs=1e-15)


# 12. The last bar


def test_12_last_bar_uses_its_own_close_and_no_decision_is_filled_after_it():
    base = flat_inputs(8)
    base["z"][0, 0] = z_for(0.6)  # filled at index 2
    base["closes"][7, 0] = 110.0
    a = run(base)
    assert a.fills.sum() == 1
    assert a.gross[7] == pytest.approx(0.06 * 0.1, rel=1e-9)  # weight 0.06 times (110 / 100 - 1)

    later = flat_inputs(8)
    later["z"][0, 0] = z_for(0.6)
    later["closes"][7, 0] = 110.0
    later["z"][6, 0] = 3.0  # would be used by the decision at the close of the last bar
    later["z"][7, 0] = -3.0
    b = run(later)
    for name in ("gross", "free", "cost", "traded", "long", "short", "weights", "fills", "targets", "m"):
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name), err_msg=name)
    assert a.funding == b.funding
    # Only the flag differs: the decision at the last bar's close has no z in a and has one in b.
    assert a.no_z[7, 0] and not b.no_z[7, 0]
    assert np.array_equal(np.delete(a.no_z, 7, axis=0), np.delete(b.no_z, 7, axis=0))


# 13. The drift constant


def test_13_reduced_returns_sum_to_zero_per_coin():
    p = random_panel(44020, 400, 10, 0.1, 0.2)
    res = run_panel(p, 0.25)
    saw_gap = False
    for i in range(10):
        idx = [t for t in range(400) if not math.isnan(p.opens[t, i])]
        rets = []
        spans = []
        for a, b in zip(idx[:-1], idx[1:], strict=True):
            rets.append(float(p.opens[b, i]) / float(p.opens[a, i]) - 1.0)
            spans.append(b - a)
        rets.append(float(p.closes[idx[-1], i]) / float(p.opens[idx[-1], i]) - 1.0)
        spans.append(1)
        saw_gap = saw_gap or any(k > 1 for k in spans)
        assert res.m[i] == pytest.approx(math.fsum(rets) / sum(spans), rel=0, abs=1e-15)
        total = math.fsum(r - k * float(res.m[i]) for r, k in zip(rets, spans, strict=True))
        assert abs(total) < 1e-12
    assert saw_gap


# 14. no_z


def test_14_no_z_flag():
    inp = flat_inputs(8, 3)
    inp["z"][:, :] = 0.5
    inp["z"][1, 0] = NAN
    inp["z"][6, 0] = NAN
    inp["opens"][3, 1] = NAN  # a gap, its z at the index stays finite and must not matter
    inp["closes"][3, 1] = NAN
    inp["opens"][:2, 2] = NAN  # the coin's first bars are missing
    inp["closes"][:2, 2] = NAN
    res = run(inp)
    t_, f_ = True, False
    # Coin 0: first bar, bar after a bar with no z (index 2), last bar after a bar with no z (index 7).
    assert res.no_z[:, 0].tolist() == [t_, f_, t_, f_, f_, f_, f_, t_]
    # Coin 1: first bar, no bar at 3 (False), the bar after the gap (index 4).
    assert res.no_z[:, 1].tolist() == [t_, f_, f_, f_, t_, f_, f_, f_]
    # Coin 2: no bar at 0 and 1 (False), its first bar (index 2), then fine.
    assert res.no_z[:, 2].tolist() == [f_, f_, t_, f_, f_, f_, f_, f_]


# 15. Validation


def _z_args(**over):
    args = {"readings": np.zeros((10, 2)), "has": np.ones((10, 2), dtype=bool), "window": 5, "min_samples": 3}
    args.update(over)
    return args


TRAILING_Z_BAD = {
    "readings one dimensional": lambda: {"readings": np.zeros(10), "has": np.ones(10, dtype=bool)},
    "has shape differs": lambda: {"has": np.ones((10, 3), dtype=bool)},
    "has not bool": lambda: {"has": np.ones((10, 2), dtype=np.int64)},
    "window one": lambda: {"window": 1, "min_samples": 2},
    "window float": lambda: {"window": 5.0},
    "window bool": lambda: {"window": True},
    "min_samples one": lambda: {"min_samples": 1},
    "min_samples above window": lambda: {"min_samples": 6},
    "min_samples float": lambda: {"min_samples": 3.0},
}


def test_15_trailing_z_accepts_valid_arguments():
    assert trailing_z(**_z_args()).shape == (10, 2)


@pytest.mark.parametrize("name", list(TRAILING_Z_BAD))
def test_15_trailing_z_validation(name):
    with pytest.raises(ValueError):
        trailing_z(**_z_args(**TRAILING_Z_BAD[name]()))


def _run_args(**over):
    args = flat_inputs(6, 3)
    args["band"] = 0.25
    args.update(over)
    return args


def _flat_with(name, index, value):
    arr = flat_inputs(6, 3)[name]
    arr[index] = value
    return {name: arr}


RUN_BOOK_BAD = {
    "open_ms not regular": lambda: {"open_ms": DAY0 + H4 * np.array([0, 1, 3, 4, 5, 6], dtype=np.int64)},
    "open_ms float": lambda: {"open_ms": (DAY0 + H4 * np.arange(6)).astype(np.float64)},
    "open_ms single bar": lambda: {"open_ms": DAY0 + H4 * np.arange(1, dtype=np.int64)},
    "length_ms zero": lambda: {"length_ms": 0},
    "opens wrong shape": lambda: {"opens": np.full((6, 2), 100.0)},
    "closes wrong shape": lambda: {"closes": np.full((5, 3), 100.0)},
    "z wrong shape": lambda: {"z": np.full((5, 3), np.nan)},
    "open not above zero": lambda: _flat_with("opens", (2, 1), -1.0),
    "close missing under an open": lambda: _flat_with("closes", (2, 1), NAN),
    "close without an open": lambda: _flat_with("opens", (2, 1), NAN),
    "slippage wrong length": lambda: {"slippage_bps": [1.0, 2.0]},
    "slippage negative": lambda: {"slippage_bps": [1.0, -2.0, 1.0]},
    "slippage nan": lambda: {"slippage_bps": [1.0, NAN, 1.0]},
    "symbols empty": lambda: {"symbols": []},
    "symbols not distinct": lambda: {"symbols": ["A", "A", "B"]},
    "funding unknown symbol": lambda: {"funding": {"ZZZ": ([DAY0], [0.0001])}},
    "funding decreasing": lambda: {"funding": {"C0": ([DAY0 + 10, DAY0], [0.0001, 0.0001])}},
    "funding lengths differ": lambda: {"funding": {"C0": ([DAY0, DAY0 + 10], [0.0001])}},
    "band negative": lambda: {"band": -0.1},
    "band nan": lambda: {"band": NAN},
    "band infinite": lambda: {"band": math.inf},
    "scale zero": lambda: {"scale": 0.0},
    "scale nan": lambda: {"scale": NAN},
    "sleeve zero": lambda: {"sleeve": 0.0},
    "sleeve negative": lambda: {"sleeve": -0.1},
    "sleeve nan": lambda: {"sleeve": NAN},
    "fee negative": lambda: {"fee_bps": -1.0},
    "fee nan": lambda: {"fee_bps": NAN},
}


def test_15_run_book_accepts_valid_arguments():
    res = run_book(**_run_args())
    assert res.weights.shape == (6, 3)
    assert res.targets.shape == (6, 3)
    assert res.no_z.dtype == np.bool_ and res.fills.dtype == np.bool_


@pytest.mark.parametrize("name", list(RUN_BOOK_BAD))
def test_15_run_book_validation(name):
    with pytest.raises(ValueError):
        run_book(**_run_args(**RUN_BOOK_BAD[name]()))


# 16. The import list


def test_16_import_list_is_exactly_the_ruled_one():
    source = Path(dr2_book.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    modules: set[str] = set()
    names: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            assert node.module is not None
            modules.add(node.module)
            names.setdefault(node.module, set()).update(alias.name for alias in node.names)
    assert modules == {"__future__", "math", "collections.abc", "dataclasses", "numpy", "sandbox.dr1_book"}
    assert names["sandbox.dr1_book"] == {
        "DAY_MS",
        "FEE_BPS",
        "DailySeries",
        "daily_series",
        "_as_grid",
        "_as_matrix",
        "_as_slippage",
        "_bar_returns",
        "_check_prices",
        "_events",
    }
    # No file access and no printing.
    called = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert not called & {"open", "print", "exec", "eval", "__import__"}
    assert sorted(dr2_book.__all__) == sorted(
        [
            "BANDS",
            "DAY_MS",
            "FEE_BPS",
            "SCALE",
            "SLEEVE",
            "Z_MIN_SAMPLES",
            "Z_VARIANCE_FLOOR",
            "Z_WINDOW",
            "BookResult",
            "DailySeries",
            "daily_series",
            "run_book",
            "trailing_z",
        ]
    )
    assert (dr2_book.Z_WINDOW, dr2_book.Z_MIN_SAMPLES, dr2_book.Z_VARIANCE_FLOOR) == (540, 30, 1e-12)
    assert (dr2_book.SCALE, dr2_book.SLEEVE) == (3.0, 0.1)


# 17. Costs enter no decision


@pytest.mark.parametrize(("seed", "n_bars", "n_coins"), [(44040, 200, 10), (44041, 60, 3)])
def test_17_turning_costs_off_changes_no_decision(seed, n_bars, n_coins):
    p = random_panel(seed, n_bars, n_coins, 0.05, 0.2)
    on = run_panel(p, 0.25)
    off = run_book(p.open_ms, p.opens, p.closes, p.z, p.symbols, [0.0] * n_coins, {}, H4, 0.25, fee_bps=0.0)
    assert on.cost.sum() > 0.0 and len(on.funding) > 0
    assert off.cost.sum() == 0.0 and off.funding == ()
    assert on.fills.sum() > 5
    for name in ("weights", "fills", "gross", "targets", "no_z", "traded"):
        np.testing.assert_array_equal(getattr(on, name), getattr(off, name), err_msg=name)
