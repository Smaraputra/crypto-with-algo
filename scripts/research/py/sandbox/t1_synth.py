"""Synthetic 1h panels for the calibration of study T1, and the 4h and 1d panels built from them.

SANDBOX, calibration on synthetic data, no market data read, nothing charged. Nothing here reads a file or touches
the network. A panel is a pure function of the generator it is given.

The specification is "Calibration before the run" of `briefs/T1-time-series-exits-draft4.md` and brief 30f1. One panel
is ten coins of 1h bars, all listed on day 0, with no gap. The 4h and 1d panels are never drawn: `panels_for` builds
them from the 1h panel with `bars.resample`, so one volatility process serves all three timeframes.

The hourly log return of coin i at hour t is

    r = mu_h + beta * sigma_f * f_t + s_it * e_it + jump_it,    s_it = sigma_h * pattern(hour) * sqrt(h_it)

with `e` and `f` independent unit-variance Student t(4) series (a t(4) draw divided by sqrt(2)), `h` the variance
recursion of the kind and setting (kinds 0 and 1 GARCH(1,1), kind 2 GJR) in the squared innovation, `pattern` the
hour-of-day shape (a mean square of 1 over the 24 hours), and a jump of 5 `s_it` times a uniform(1, 2) draw with a
random sign, with probability `JUMP_PROB` per coin and hour.

CONSTANTS AND SOURCES. Every constant is UNVERIFIED for crypto intraday returns. They are a stated range from the
literature, a middle value of it, and they are NOT estimated on the ten signal coins, which the owner's hold forbids
until E2's result is committed.

- `SIGMA_H` = `SIGMA_F` = 0.0061: a daily volatility of 3% divided by sqrt(24). Source: the range of 2 to 5% daily
  for large coins, a middle value. The idiosyncratic and the factor part have the same size, with a loading of 0.6.
- `BETA` = 0.6: a common loading, chosen so that the correlation of two coins is about 0.26 (a middle of the usual
  0.2 to 0.6 for large coins; no source beyond the range).
- GARCH `A` = 0.05: Bollerslev 1986 form, `a` in the usual range 0.03 to 0.10 of daily and intraday fits. The
  persistence `P = a + b` is set by the half-life of a variance shock: setting 1 has 240 bars (ten days of clock
  time, the gate's "memory of at least ten days"), setting 2 has 120 bars (the second setting that halves it).
- Hour-of-day pattern: `sqrt(1 + 0.4 cos(2 pi (hour - 14) / 24))`, divided by its root mean square over the 24 hours.
  Source: the usual intraday U-shape or peak around the US session, with an amplitude of 0.4, a middle value of 0.2
  to 0.6.
- Jumps: `JUMP_PROB` 0.0005 per coin and hour (about one a month), sign-symmetric, size 5 `s_it` times a uniform(1, 2)
  draw. No source beyond "rare".
- Kind 2 (printed only): GJR form (Glosten, Jagannathan and Runkle 1993), `h_t = (1 - P) + ((a + g 1[e_{t-1} < 0])
  e_{t-1}^2 + b) h_{t-1}` (the multiplier form, so that the mean of h stays 1) with `a` 0.03, `g` 0.04 and
  `b = P - a - g / 2`, so the persistence of the setting is held.
  A leverage term of this size is found in equity indices. UNVERIFIED for crypto.
- High and low excursions: see `EXCURSION_RATIO` below.

KINDS (the kind code of the seed stream `[seed, kind code, panel]`):

- 0, zero mean in every coin.
- 1, a common drift of 0.1% a day in every coin, a drift in the log return: `mu_h = 0.001 / 24`.
- 2, zero mean, asymmetric volatility response (GJR). Printed only.

Kinds 0 and 1 are sign-symmetric: symmetric innovations and jump sizes, a variance recursion in squared innovations,
and high and low excursions whose law the mirror of `surrogates.joint_sign_surrogates` leaves unchanged.

Order of draws inside one panel, one generator, `panel_rng(seed, kind, panel)` or any generator the caller gives:

1. the innovations `e`: `standard_t(4, (burn + bars, coins))`, divided by sqrt(2)
2. the factor innovations: `standard_t(4, bars)`, divided by sqrt(2)
3. the jump uniforms `random((bars, coins))`, the jump signs `integers(0, 2, (bars, coins))` and the jump magnitudes
   `uniform(1, 2, (bars, coins))`
4. the high excursion `standard_normal((bars, coins))`, then the low excursion `standard_normal((bars, coins))`
5. the volume noise `standard_normal((bars, coins))`
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from sandbox import synth
from sandbox.bars import BAR_COLUMNS, DAY_MS, INTERVAL_MS, resample

HOUR_MS = INTERVAL_MS["1h"]
BARS_PER_DAY = 24
KIND_CODES = (0, 1, 2)
SETTINGS = (1, 2)
DEFAULT_DAYS = 1_500
DEFAULT_COINS = 10

# CHOICE: the ten coins of the study (`t1_time_series.SIGNAL_COINS`, a study module that this one does not import),
# in that order, so that the study's own cost of a side applies to the synthetic panel. A test ties the tuple to the
# study's.
SIGNAL_COINS = (
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "DOGEUSDT",
    "AVAXUSDT",
    "DOTUSDT",
    "LINKUSDT",
)

# CHOICE: the open time of the first bar of every panel, 2020-01-01 00:00 UTC (day 18,262), the start day of
# `synth.PANEL_START_DAY`. A fixed epoch, so a panel does not depend on the clock. It is aligned to the day, so every
# 4h and 1d bucket of the resample is complete.
PANEL_START_MS = synth.PANEL_START_DAY * DAY_MS
FIRST_OPEN = 100.0

SIGMA_H = 0.0061
SIGMA_F = 0.0061
BETA = 0.6
GARCH_A = 0.05
GJR_A = 0.03
GJR_G = 0.04
HALF_LIFE_BARS = {1: 240, 2: 120}
BURN_IN = 2_400
DAILY_DRIFT = 0.001
T_DF = 4
PATTERN_AMPLITUDE = 0.4
PATTERN_PEAK_HOUR = 14
JUMP_PROB = 0.0005
JUMP_SCALE = 5.0
JUMP_LOW, JUMP_HIGH = 1.0, 2.0
# CHOICE: the excursion beyond max(open, close) above and below min(open, close) is |normal| with a standard deviation
# of `EXCURSION_RATIO` times the bar's own volatility `s_it`. `synth.py` draws |normal(0, 0.01)| for a daily bar whose
# volatility scale runs from 0.03 to 0.08, so the ratio is 0.01 over the middle 0.055 of that range. The factor is
# taken from the public constants of `synth`.
EXCURSION_RATIO = synth.EXCURSION_SD / (0.5 * (synth.SCALE_LOW + synth.SCALE_HIGH))
# CHOICE: `synth.py` writes the excursions as high = max(o, c) (1 + u) and low = min(o, c) (1 - d), whose mirror
# (`joint_sign_surrogates` sets the new high ratio to close / low) is not the same law: 1 / (1 - d) is not 1 + u. The
# brief asks for the law to be unchanged by that mirror, so the excursions are drawn in log space, high = max(o, c)
# exp(u) and low = min(o, c) exp(-d), with u and d independent and identically distributed. The mirror then swaps u
# and d exactly (a test shows it on the surrogate itself).
VOLUME_NOISE_SD = 0.5
BASE_VOLUME = 1_000.0
TAKER_SHARE = 0.5
TRADES_PER_VOLUME = 0.1


def persistence(setting: int) -> float:
    """`P = 0.5 ** (1 / half-life in bars)` of a setting: 240 bars for setting 1, 120 for setting 2."""
    _check_setting(setting)
    return 0.5 ** (1.0 / HALF_LIFE_BARS[setting])


def hour_pattern() -> np.ndarray:
    """The 24 values of the hour-of-day volatility pattern, scaled to a mean square of exactly 1."""
    hours = np.arange(BARS_PER_DAY, dtype=np.float64)
    raw = np.sqrt(1.0 + PATTERN_AMPLITUDE * np.cos(2.0 * math.pi * (hours - PATTERN_PEAK_HOUR) / BARS_PER_DAY))
    return raw / math.sqrt(float(np.mean(raw * raw)))


def panel_rng(seed: int, kind: int, panel: int) -> np.random.Generator:
    """The panel generation stream `default_rng([seed, kind code, panel])`. The setting is not in it."""
    _check_kind(kind)
    return np.random.default_rng([int(seed), int(kind), int(panel)])


def variance_coefficients(kind: int, setting: int) -> tuple[float, float, float]:
    """`(a, g, b)` of the recursion `h_t = (1 - P) + ((a + g 1[e < 0]) e^2 + b) h_{t-1}`, with `a + g / 2 + b = P`."""
    _check_kind(kind)
    p = persistence(setting)
    if kind == 2:
        return GJR_A, GJR_G, p - GJR_A - GJR_G / 2.0
    return GARCH_A, 0.0, p - GARCH_A


def variance_path(e: np.ndarray, kind: int, setting: int) -> np.ndarray:
    """The variance of every bar from the innovations `e` (bars by coins).

    `h[0] = 1` and `h[t] = (1 - P) + ((a + g 1[e[t-1] < 0]) e[t-1]^2 + b) h[t-1]`. A pure function of `e`.
    """
    e = np.asarray(e, dtype=np.float64)
    if e.ndim != 2:
        raise ValueError("e must have two dimensions (bars, coins)")
    a, g, b = variance_coefficients(kind, setting)
    p = persistence(setting)
    multiplier = (a + g * (e < 0.0)) * e * e + b
    h = np.empty_like(e)
    h[0] = 1.0
    for t in range(1, e.shape[0]):
        h[t] = (1.0 - p) + multiplier[t - 1] * h[t - 1]
    return h


def _check_kind(kind: int) -> None:
    if isinstance(kind, bool) or kind not in KIND_CODES:
        raise ValueError(f"kind must be one of {KIND_CODES}")


def _check_setting(setting: int) -> None:
    if isinstance(setting, bool) or setting not in SETTINGS:
        raise ValueError(f"setting must be one of {SETTINGS}")


def unit_t4(rng: np.random.Generator, shape: int | tuple[int, ...]) -> np.ndarray:
    """Student t(4) draws divided by sqrt(2), which makes the variance 1 (the variance of t(4) is 2)."""
    return rng.standard_t(T_DF, shape) / math.sqrt(T_DF / (T_DF - 2))


def make_panel(
    rng: np.random.Generator,
    kind: int,
    setting: int,
    days: int = DEFAULT_DAYS,
    coins: int = DEFAULT_COINS,
) -> dict[str, pd.DataFrame]:
    """One panel of `coins` coins of 1h bars over `days` days, by symbol. The order of draws is in the module text."""
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    _check_kind(kind)
    _check_setting(setting)
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise ValueError("days must be an integer of at least 1")
    if isinstance(coins, bool) or not isinstance(coins, int) or not 1 <= coins <= len(SIGNAL_COINS):
        raise ValueError(f"coins must be an integer from 1 to {len(SIGNAL_COINS)}")
    n = days * BARS_PER_DAY
    shape = (n, coins)

    e_all = unit_t4(rng, (BURN_IN + n, coins))
    factor = unit_t4(rng, n)
    jump_draw = rng.random(shape)
    jump_sign = np.where(rng.integers(0, 2, shape) == 1, 1.0, -1.0)
    jump_size = rng.uniform(JUMP_LOW, JUMP_HIGH, shape)
    up_draw = np.abs(rng.standard_normal(shape))
    down_draw = np.abs(rng.standard_normal(shape))
    volume_noise = rng.standard_normal(shape)

    e = e_all[BURN_IN:]
    h = variance_path(e_all, kind, setting)[BURN_IN:]
    pattern = np.tile(hour_pattern(), days)[:, None]
    s = SIGMA_H * pattern * np.sqrt(h)
    mu = DAILY_DRIFT / BARS_PER_DAY if kind == 1 else 0.0
    jump = np.where(jump_draw < JUMP_PROB, jump_sign * JUMP_SCALE * s * jump_size, 0.0)
    ret = mu + BETA * SIGMA_F * factor[:, None] + s * e + jump

    close = FIRST_OPEN * np.exp(np.cumsum(ret, axis=0))
    opens = np.empty_like(close)
    opens[0] = FIRST_OPEN
    opens[1:] = close[:-1]
    sd = EXCURSION_RATIO * s
    high = np.maximum(opens, close) * np.exp(up_draw * sd)
    low = np.minimum(opens, close) * np.exp(-down_draw * sd)

    volume = BASE_VOLUME * np.exp(VOLUME_NOISE_SD * volume_noise)
    open_time = PANEL_START_MS + HOUR_MS * np.arange(n, dtype=np.int64)
    frames: dict[str, pd.DataFrame] = {}
    for j in range(coins):
        frame = pd.DataFrame(
            {
                "openTime": open_time,
                "open": opens[:, j],
                "high": high[:, j],
                "low": low[:, j],
                "close": close[:, j],
                "volume": volume[:, j],
                "quoteVolume": volume[:, j] * close[:, j],
                "trades": np.maximum(1.0, np.round(TRADES_PER_VOLUME * volume[:, j])),
                "takerBuyVolume": TAKER_SHARE * volume[:, j],
            }
        )
        frames[SIGNAL_COINS[j]] = frame[list(BAR_COLUMNS)]
    return frames


def panels_for(panel_1h: dict[str, pd.DataFrame]) -> dict[str, dict[str, pd.DataFrame]]:
    """The panels of every timeframe, `{"1h": ..., "4h": ..., "1d": ...}`, the last two by `bars.resample` of 1h.

    The 1h panel is returned as given. Raises if a bucket of the resample is incomplete, which a panel made here, whole
    days from midnight with no gap, never has.
    """
    if not panel_1h:
        raise ValueError("panel_1h must not be empty")
    out: dict[str, dict[str, pd.DataFrame]] = {"1h": dict(panel_1h)}
    for interval in ("4h", "1d"):
        built: dict[str, pd.DataFrame] = {}
        for symbol, frame in panel_1h.items():
            resampled, dropped = resample(frame, "1h", interval)
            if dropped:
                raise ValueError(f"{symbol}: {dropped} incomplete {interval} buckets in a synthetic panel")
            built[symbol] = resampled
        out[interval] = built
    return out
