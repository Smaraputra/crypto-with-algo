"""SANDBOX, exploration, no claim. Synthetic intrabar profiles for the calibration of study AB1.

Nothing here reads a file, real data or the network, scores a rule or charges a trial. A profile is a pure function of
the generator it is given and of the 1h panel (`t1_synth.make_panel`) it is drawn for.

The specification is "Calibration before the run" of `briefs/AB1-absorption-and-retest-draft4.md` (the bullets
"Command and seeds", "Bars", "Profiles", "The profile law", "Two flow laws" and "Both laws are unchanged by the mirror
of the sign null") and build brief 37e. For every 1h bar this module draws 48 volume buckets and 48 taker-buy buckets
from a law that reads the bar's own high, low and volume and the bars before it, never a return and nothing after it.
The 4h and 1d profiles are built from the 1h buckets with the study's own builder
(`ab1_profile.profile_from_subranges`), one sub-range per 1h bucket, so volume is conserved. The not flow-usable flags
are drawn per timeframe, independently of everything.

With `x_k = (2k - 47) / 47` the position of bucket k from -1 at the low to +1 at the high, the law of one bar is

    volume bucket k   = V * g_k / sum(g),      g_k ~ Gamma(96 m_k(c))      (so the shares are Dirichlet(96 m(c)))
    taker-buy share k = clip(0.5 + tau x_k + 0.10 e_k, 0, 1),   e_k ~ N(0, 1)
    taker bucket k    = share k times volume bucket k

with `m_k(c)` proportional to `exp(c (|x_k| - 1/2))`. The plain law has `c = -1` and `tau = 0.05` on every bar. The
persistent law has `c_t = -1 + 0.75 z_t + 0.75 v_t` and `tau_t = min(0.20, 0.05 exp(0.5 y_t))`, where z and y are
independent unit-variance Gaussian AR(1) series per coin with a half-life of 480 bars and `v_t` is the clipped log of
the bar's log range over the mean log range of the 240 bars before it.

STREAMS. Three generators per panel, one per purpose, so that no draw of one purpose moves another:

- `bars_rng(seed, kind_code, panel)`: `default_rng([seed, kind_code, panel, 0])`, the panel's bars
- `profile_rng(seed, kind_code, panel)`: `default_rng([seed, kind_code, panel, 1])`, the 1h profiles
- `flag_rng(seed, kind_code, panel, timeframe_code)`: `default_rng([seed, kind_code, panel, 2, timeframe_code])`,
  the not flow-usable flags of one timeframe

`kind_code` is 0, 1, 2 or 3 and is NOT the kind argument of `t1_synth.make_panel`.

Order of draws inside `draw_profiles_1h`, one generator, coins in the panel's order on axis 1:

1. only for the persistent law: `standard_normal((bars, coins))` for z, then `standard_normal((bars, coins))` for y
2. the noise of the taker shares: `standard_normal((bars, coins, 48))`
3. the gamma variates: `standard_gamma(96 * m(c))` with c of shape `(bars, coins)`, giving `(bars, coins, 48)`

The gammas come last because the number of raw draws one gamma variate consumes depends on its shape. With the bars on
the first axis, nothing drawn for bar t then depends on a bar after t.

Order of draws inside `draw_flags`: one call of `random((bars, coins))`, nothing else.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from sandbox import ab1_profile
from sandbox.bars import BAR_COLUMNS

K = ab1_profile.K
LAWS = ("plain", "persistent")
DIRICHLET_TOTAL = 96.0
SHARE_NOISE_SD = 0.10
PLAIN_C = -1.0
PLAIN_TAU = 0.05
Z_WEIGHT = 0.75
V_WEIGHT = 0.75
TAU_BASE = 0.05
TAU_LOG_SCALE = 0.5
TAU_CAP = 0.20
REGIME_HALF_LIFE_BARS = 480
RANGE_LOOKBACK_BARS = 240
UNUSABLE_SHARE = 0.05
STREAM_BARS, STREAM_PROFILES, STREAM_FLAGS = 0, 1, 2
FLAGGED_REASON = 0
HOUR_MS = 3_600_000


def _plain_int(value: object, name: str) -> int:
    """`value` as a Python int, or a ValueError that quotes no value: a bool, a float or a negative number is refused.

    # CHOICE: a numpy integer is accepted (it is a plain integer in value), a numpy bool is not. No upper bound is
    # checked on a kind or timeframe code, since the brief states the codes and names no refusal of another one.
    """
    if isinstance(value, bool) or not isinstance(value, int | np.integer) or value < 0:
        raise ValueError(f"{name} must be a plain non-negative integer")
    return int(value)


def bars_rng(seed: int, kind_code: int, panel: int) -> np.random.Generator:
    """The stream of the bars of one panel: `default_rng([seed, kind_code, panel, 0])`."""
    return np.random.default_rng(
        [_plain_int(seed, "seed"), _plain_int(kind_code, "kind_code"), _plain_int(panel, "panel"), STREAM_BARS]
    )


def profile_rng(seed: int, kind_code: int, panel: int) -> np.random.Generator:
    """The stream of the 1h profiles of one panel: `default_rng([seed, kind_code, panel, 1])`."""
    return np.random.default_rng(
        [_plain_int(seed, "seed"), _plain_int(kind_code, "kind_code"), _plain_int(panel, "panel"), STREAM_PROFILES]
    )


def flag_rng(seed: int, kind_code: int, panel: int, timeframe_code: int) -> np.random.Generator:
    """The stream of the not flow-usable flags of one timeframe: `default_rng([seed, kind_code, panel, 2, tf code])`."""
    return np.random.default_rng(
        [
            _plain_int(seed, "seed"),
            _plain_int(kind_code, "kind_code"),
            _plain_int(panel, "panel"),
            STREAM_FLAGS,
            _plain_int(timeframe_code, "timeframe_code"),
        ]
    )


def bucket_positions() -> np.ndarray:
    """`x_k = (2k - 47) / 47`, shape (48,): -1 at bucket 0, +1 at bucket 47, and `x[k] == -x[47 - k]` exactly.

    The numerator is an odd integer held exactly in a float and the division is correctly rounded, so the symmetry is
    exact and not only close.
    """
    return (2.0 * np.arange(K, dtype=np.float64) - float(K - 1)) / float(K - 1)


def volume_means(c: object) -> np.ndarray:
    """`m_k(c)` proportional to `exp(c (|x_k| - 1/2))`, normalised to sum 1 on the last axis.

    A c of shape s gives an array of shape s + (48,).

    # CHOICE: the largest exponent of the row is subtracted before the exponential, so no finite c overflows (the
    # exponents are then at most 0, and a very small term underflows to 0). A c that is not finite raises.
    """
    value = np.asarray(c, dtype=np.float64)
    if not np.isfinite(value).all():
        raise ValueError("c must be finite")
    exponent = value[..., None] * (np.abs(bucket_positions()) - 0.5)
    exponent -= exponent.max(axis=-1, keepdims=True)
    np.exp(exponent, out=exponent)
    exponent /= exponent.sum(axis=-1, keepdims=True)
    return exponent


def ar1(innovations: object, half_life: float) -> np.ndarray:
    """A Gaussian AR(1) series along axis 0 from standard normal innovations, shape `(n,)` or `(n, coins)`.

    `phi = 0.5 ** (1 / half_life)`, `x[0] = innovations[0]` and `x[t] = phi x[t - 1] + sqrt(1 - phi^2) innovations[t]`,
    so the series has unit stationary variance from its first value.

    # CHOICE: a plain loop over time with the two products and one sum written as in the formula, so that a loop in
    # plain Python gives the same floats bit for bit. A half-life that is a bool, not finite or not above 0 raises.
    """
    series = np.asarray(innovations, dtype=np.float64)
    if series.ndim not in (1, 2):
        raise ValueError("innovations must have shape (n,) or (n, coins)")
    if not np.isfinite(series).all():
        raise ValueError("innovations must be finite")
    if isinstance(half_life, bool) or not math.isfinite(float(half_life)) or not float(half_life) > 0.0:
        raise ValueError("half_life must be a finite number above 0")
    phi = 0.5 ** (1.0 / float(half_life))
    scale = math.sqrt(1.0 - phi * phi)
    out = np.empty_like(series)
    if series.shape[0] == 0:
        return out
    out[0] = series[0]
    for t in range(1, series.shape[0]):
        out[t] = phi * out[t - 1] + scale * series[t]
    return out


def range_state(high: object, low: object) -> np.ndarray:
    """The volatility state `v_t` of one coin, shape `(n,)`, from its highs and lows.

    With `lr[t] = ln(high[t] / low[t])`, `v[t] = clip(ln(lr[t] / mean(lr[t - 240 : t])), -1, 1)` for `t >= 240` and 0
    before. It reads bars before t for the mean and bar t itself, nothing after t.

    # CHOICE: a bar with `lr[t] == 0` gets -1 (the clipped logarithm of 0), a window whose mean is 0 gives 0 (both are
    # the brief's pins). When both hold at once the window rule wins and the value is 0, since 0 / 0 has no logarithm.
    # CHOICE: the window mean is a sum added in time order, one vector addition per lag, so the value of bar t does
    # not depend on the length of the series or on any bar after t, bit for bit. No warning escapes.
    # CHOICE: a high below its low, a low not above 0 or a value that is not finite raises (the logarithm of the range
    # would not exist).
    """
    top = np.asarray(high, dtype=np.float64)
    bottom = np.asarray(low, dtype=np.float64)
    if top.ndim != 1 or bottom.shape != top.shape:
        raise ValueError("high and low must be 1-D arrays of one length")
    if not (np.isfinite(top).all() and np.isfinite(bottom).all() and (bottom > 0.0).all() and (top >= bottom).all()):
        raise ValueError("every bar must satisfy 0 < low <= high, with finite values")
    n = top.shape[0]
    out = np.zeros(n, dtype=np.float64)
    window = RANGE_LOOKBACK_BARS
    if n <= window:
        return out
    log_range = np.log(top / bottom)
    count = n - window
    total = np.zeros(count, dtype=np.float64)
    for lag in range(window):
        total += log_range[lag : lag + count]
    mean = total / window
    with np.errstate(divide="ignore", invalid="ignore"):
        value = np.clip(np.log(log_range[window:] / mean), -1.0, 1.0)
        out[window:] = np.where(mean > 0.0, value, 0.0)
    return out


def persistent_parameters(z: object, y: object, v: object) -> tuple[np.ndarray, np.ndarray]:
    """`(c, tau)` of the persistent law: `c = -1 + 0.75 z + 0.75 v` and `tau = min(0.20, 0.05 exp(0.5 y))`."""
    z_values = np.asarray(z, dtype=np.float64)
    y_values = np.asarray(y, dtype=np.float64)
    v_values = np.asarray(v, dtype=np.float64)
    c = PLAIN_C + Z_WEIGHT * z_values + V_WEIGHT * v_values
    with np.errstate(over="ignore"):
        tau = np.minimum(TAU_CAP, TAU_BASE * np.exp(TAU_LOG_SCALE * y_values))
    return c, tau


def assemble(volume: object, gammas: object, noise: object, tau: object) -> tuple[np.ndarray, np.ndarray]:
    """The whole law after the draws, pure, for bars of any leading shape s.

    `volume` has shape s, `gammas` and `noise` have shape s + (48,), `tau` has shape s or is a scalar. The volume
    buckets are `volume[..., None] * gammas / gammas.sum(-1)`. The taker-buy share is
    `clip(0.5 + tau x_k + 0.10 noise, 0, 1)` and the taker buckets are the share times the volume bucket. c is not an
    argument: it enters only through the gamma shapes at the draw. Returns `(volume buckets, taker buckets)`.

    # CHOICE: a gamma that is negative, or a bar volume that is negative or not finite, raises like a row whose gammas
    # sum to 0 or are not finite (a ValueError that quotes no value), since none of them is a draw of the law.
    """
    vol = np.asarray(volume, dtype=np.float64)
    gam = np.asarray(gammas, dtype=np.float64)
    noi = np.asarray(noise, dtype=np.float64)
    tilt = np.asarray(tau, dtype=np.float64)
    if gam.shape != vol.shape + (K,) or noi.shape != vol.shape + (K,):
        raise ValueError("gammas and noise must have the shape of volume plus (48,)")
    if tilt.ndim != 0 and tilt.shape != vol.shape:
        raise ValueError("tau must be a scalar or have the shape of volume")
    if not (np.isfinite(vol).all() and (vol >= 0.0).all()):
        raise ValueError("volume must be finite and at least 0")
    if not (np.isfinite(gam).all() and (gam >= 0.0).all()):
        raise ValueError("gammas must be finite and at least 0")
    if not (np.isfinite(noi).all() and np.isfinite(tilt).all()):
        raise ValueError("noise and tau must be finite")
    total = gam.sum(axis=-1)
    if not (total > 0.0).all():
        raise ValueError("every row of gammas must have a positive sum")
    volume_buckets = vol[..., None] * gam / total[..., None]
    share = 0.5 + tilt[..., None] * bucket_positions() + SHARE_NOISE_SD * noi
    np.clip(share, 0.0, 1.0, out=share)
    return volume_buckets, share * volume_buckets


def draw_profiles_1h(
    rng: np.random.Generator,
    panel_1h: dict[str, pd.DataFrame],
    law: str,
) -> tuple[dict[str, pd.DataFrame], dict[str, tuple[np.ndarray, np.ndarray]]]:
    """Draw the 48-bucket profile of every 1h bar of a panel from `rng`. The order of draws is in the module text.

    `panel_1h` is what `t1_synth.make_panel` returns (symbols in insertion order, equal open times). Returns a NEW panel
    in which only `takerBuyVolume` differs, now the sum over the bar's 48 taker buckets (`numpy.sum` along the last
    axis, in `BAR_COLUMNS` order), and per symbol the pair `(volume buckets, taker buckets)`, each `(n, 48)` float64.
    The input frames are not changed.

    # CHOICE: `assemble` is called coin by coin on contiguous copies of that coin's gammas and noise, not once on the
    # whole array, so the peak memory stays near the two big draws plus the two outputs (about 0.6 GB for ten coins and
    # 36,000 bars). Every operation of `assemble` is element by element along the bar axes, so the values are the same.
    # CHOICE: the frames are not checked for a consistent open, high and close (the law reads none of the three), only
    # for the columns of `BAR_COLUMNS`, one length and equal open times. The persistent law needs `0 < low <= high`.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    if law not in LAWS:
        raise ValueError(f"law must be one of {LAWS}")
    symbols = list(panel_1h)
    if not symbols:
        raise ValueError("panel_1h must not be empty")
    reference = panel_1h[symbols[0]]
    reference_times = reference["openTime"].to_numpy() if "openTime" in reference.columns else None
    for symbol in symbols:
        frame = panel_1h[symbol]
        absent = [name for name in BAR_COLUMNS if name not in frame.columns]
        if absent:
            raise ValueError(f"{symbol}: the frame is missing the columns {absent}")
        same_times = len(frame) == len(reference) and np.array_equal(frame["openTime"].to_numpy(), reference_times)
        if not same_times:
            raise ValueError("every frame of the panel must have the same open times")
    n = len(reference)
    coins = len(symbols)
    if n < 1:
        raise ValueError("the panel must hold at least one bar")
    volume = np.column_stack([panel_1h[s]["volume"].to_numpy(dtype=np.float64) for s in symbols])

    if law == "persistent":
        high = np.column_stack([panel_1h[s]["high"].to_numpy(dtype=np.float64) for s in symbols])
        low = np.column_stack([panel_1h[s]["low"].to_numpy(dtype=np.float64) for s in symbols])
        z = ar1(rng.standard_normal((n, coins)), REGIME_HALF_LIFE_BARS)
        y = ar1(rng.standard_normal((n, coins)), REGIME_HALF_LIFE_BARS)
        v = np.column_stack([range_state(high[:, j], low[:, j]) for j in range(coins)])
        c, tau = persistent_parameters(z, y, v)
        del z, y, v, high, low
    else:
        c = np.full((n, coins), PLAIN_C, dtype=np.float64)
        tau = np.full((n, coins), PLAIN_TAU, dtype=np.float64)

    noise = rng.standard_normal((n, coins, K))
    shapes = volume_means(c)
    shapes *= DIRICHLET_TOTAL
    gammas = rng.standard_gamma(shapes)
    del shapes, c

    frames: dict[str, pd.DataFrame] = {}
    buckets: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for j, symbol in enumerate(symbols):
        volume_buckets, taker_buckets = assemble(
            volume[:, j],
            np.ascontiguousarray(gammas[:, j, :]),
            np.ascontiguousarray(noise[:, j, :]),
            tau[:, j],
        )
        frame = panel_1h[symbol].loc[:, list(BAR_COLUMNS)].copy()
        frame["takerBuyVolume"] = np.sum(taker_buckets, axis=1)
        frames[symbol] = frame
        buckets[symbol] = (volume_buckets, taker_buckets)
    return frames, buckets


def _hour_edges(low: np.ndarray, high: np.ndarray) -> np.ndarray:
    """The 49 price edges of the 48 buckets of every 1h bar, shape `(n, 49)`, on the last axis.

    `exp(ln L + k w)` with `w = (ln H - ln L) / 48`, every edge clipped into `[L, H]`, edge 0 exactly L and edge 48
    exactly H. The upper edge of bucket k and the lower edge of bucket k + 1 are one float, the same array element.
    """
    ln_low = np.log(low)
    width = (np.log(high) - ln_low) / K
    raw = np.exp(ln_low[:, None] + np.arange(K + 1, dtype=np.float64) * width[:, None])
    edges = np.clip(raw, low[:, None], high[:, None])
    edges[:, 0] = low
    edges[:, K] = high
    return edges


def _integer_column(frame: pd.DataFrame, name: str, label: str) -> np.ndarray:
    if name not in frame.columns:
        raise ValueError(f"{label} is missing the column {name}")
    values = frame[name].to_numpy()
    if values.dtype.kind not in "iu":
        raise ValueError(f"{label} {name} must hold integers")
    return values.astype(np.int64, copy=False)


def _float_column(frame: pd.DataFrame, name: str, label: str) -> np.ndarray:
    if name not in frame.columns:
        raise ValueError(f"{label} is missing the column {name}")
    return frame[name].to_numpy(dtype=np.float64)


def coarse_profiles(
    frame_1h: pd.DataFrame,
    volume_1h: object,
    taker_1h: object,
    coarse_frame: pd.DataFrame,
    step_ms: int,
) -> tuple[np.ndarray, np.ndarray]:
    """The 4h or 1d profiles of one coin from its 1h buckets, built with the study's own builder. Returns two arrays of
    shape `(n_coarse, 48)`.

    `frame_1h` is the 1h frame returned by `draw_profiles_1h` (it needs `openTime`, `high` and `low`), `volume_1h` and
    `taker_1h` are that coin's `(n, 48)` buckets, and `coarse_frame` is the 4h or 1d frame that `t1_synth.panels_for`
    built from the returned panel (it needs `openTime`, `high` and `low`). The 1h bars of the coarse bar with open
    time T are those with `T <= open time < T + step_ms`, and there must be exactly `step_ms / 3,600,000` of them.
    Each of their 48 buckets is one sub-range with that bucket's volume and taker volume, between the edges of
    `_hour_edges`. `ab1_profile.profile_from_subranges` is called once per coarse bar.

    # CHOICE: a coarse bar whose low or high is not exactly the smallest 1h low or the largest 1h high of its bars
    # raises, so that a coarse frame not built from these 1h bars cannot give a profile on a wrong range. A frame from
    # `bars.resample` always passes (it takes the min and the max).
    # CHOICE: the open times of the 1h bars must be strictly increasing integers on the hour, else a count of the right
    # size could hide a gap.
    """
    if isinstance(step_ms, bool) or not isinstance(step_ms, int | np.integer):
        raise ValueError("step_ms must be an integer")
    step = int(step_ms)
    if step <= 0 or step % HOUR_MS != 0:
        raise ValueError("step_ms must be a positive multiple of one hour")
    per_bar = step // HOUR_MS
    times = _integer_column(frame_1h, "openTime", "frame_1h")
    low = _float_column(frame_1h, "low", "frame_1h")
    high = _float_column(frame_1h, "high", "frame_1h")
    n = times.shape[0]
    volume = np.asarray(volume_1h, dtype=np.float64)
    taker = np.asarray(taker_1h, dtype=np.float64)
    if volume.shape != (n, K) or taker.shape != (n, K):
        raise ValueError("volume_1h and taker_1h must have shape (n, 48), n being the number of 1h bars")
    if n > 1 and not (np.diff(times) > 0).all():
        raise ValueError("the open times of the 1h bars must be strictly increasing")
    if (times % HOUR_MS != 0).any():
        raise ValueError("the open times of the 1h bars must lie on the hour")
    if not (np.isfinite(low).all() and np.isfinite(high).all() and (low > 0.0).all() and (high > low).all()):
        raise ValueError("every 1h bar must satisfy 0 < low < high, with finite values")
    coarse_time = _integer_column(coarse_frame, "openTime", "coarse_frame")
    coarse_low = _float_column(coarse_frame, "low", "coarse_frame")
    coarse_high = _float_column(coarse_frame, "high", "coarse_frame")

    starts = np.searchsorted(times, coarse_time, side="left")
    ends = np.searchsorted(times, coarse_time + step, side="left")
    if ((ends - starts) != per_bar).any():
        raise ValueError(f"every coarse bar must hold exactly {per_bar} 1h bars")

    edges = _hour_edges(low, high)
    sub_low = edges[:, :-1]
    sub_high = edges[:, 1:]
    count = coarse_time.shape[0]
    out_volume = np.empty((count, K), dtype=np.float64)
    out_taker = np.empty((count, K), dtype=np.float64)
    for i in range(count):
        s = int(starts[i])
        e = int(ends[i])
        if not (low[s:e].min() == coarse_low[i] and high[s:e].max() == coarse_high[i]):
            raise ValueError("a coarse bar's low and high must be the extremes of its 1h bars")
        out_volume[i], out_taker[i] = ab1_profile.profile_from_subranges(
            sub_low[s:e].reshape(-1),
            sub_high[s:e].reshape(-1),
            volume[s:e].reshape(-1),
            taker[s:e].reshape(-1),
            coarse_low[i],
            coarse_high[i],
        )
    return out_volume, out_taker


def draw_flags(rng: np.random.Generator, n_bars: int, coins: int) -> np.ndarray:
    """The not flow-usable flags, shape `(n_bars, coins)` bool, True is NOT flow-usable: `rng.random(...) < 0.05`.

    One call of `random((n_bars, coins))` and nothing else is drawn.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    for name, value in (("n_bars", n_bars), ("coins", coins)):
        if isinstance(value, bool) or not isinstance(value, int | np.integer) or value < 1:
            raise ValueError(f"{name} must be an integer of at least 1")
    return rng.random((int(n_bars), int(coins))) < UNUSABLE_SHARE


def as_profiles(volume: object, taker: object, flagged: object) -> ab1_profile.Profiles:
    """An `ab1_profile.Profiles` for one coin and one timeframe: NaN rows where `flagged`, `usable = ~flagged`, `reason`
    -1 where usable and `FLAGGED_REASON` (int8) where flagged. New arrays, the inputs are not changed.

    `volume` and `taker` are `(n, 48)` and `flagged` is a bool array of shape `(n,)`, one column of `draw_flags`.
    """
    volume_out = np.array(volume, dtype=np.float64)
    taker_out = np.array(taker, dtype=np.float64)
    flag = np.asarray(flagged)
    if volume_out.ndim != 2 or volume_out.shape[1] != K or taker_out.shape != volume_out.shape:
        raise ValueError("volume and taker must both have shape (n, 48)")
    if flag.dtype != np.bool_ or flag.shape != (volume_out.shape[0],):
        raise ValueError("flagged must be a bool array of shape (n,)")
    volume_out[flag] = np.nan
    taker_out[flag] = np.nan
    reason = np.where(flag, FLAGGED_REASON, -1).astype(np.int8)
    return ab1_profile.Profiles(volume=volume_out, taker=taker_out, usable=~flag, reason=reason)
