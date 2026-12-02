"""Synthetic ragged daily panels for the calibration of study X1, and placebo scores.

SANDBOX, calibration on synthetic data, no market data read, nothing charged. Nothing here reads a file or touches
the network. A panel is a pure function of the generator it is given.

Three kinds of panel, all with no serial dependence in the mean of a return except where a kind says so:

- `independent`: the lives of the coins do not depend on their returns.
- `stressed`: coins listed in the last two thirds of the panel have a lower mean, a coin is delisted on the first day
  its close is at or below 0.2 times its listing open, the variance has a GJR leverage term of 0.10, and every coin but
  BTC has single-day jumps of +100% whose daily probability is 0.002 times the coin's conditional variance over its
  base variance (at most 0.05), compensated each day so that the conditional mean of the day is unchanged.
- `drifting` (a view, not in `KINDS`, in `VIEW_KINDS`): as `independent`, plus a slowly moving part of every coin
  mean, an AR(1) with coefficient 1 - 1 / 365 and a stationary standard deviation of 0.002, zero for BTC.

In every kind the quote volume of a coin and day is its close times the coin's size times the day's noise, so that
volume ranks follow past returns (units traded are independent of price).

Two shapes: `explore` (1,500 days, judged from day 0) and `sealed` (520 warm-up days and 669 judged days, 120
coins from the start with a start day uniform on 0 to 10, so that the longest history a calibrated setting needs, 509
days for `res` at L = 180 and H = 28, exists for every judged day, and 250 coins listed on days 520 to T - 31).

Order of draws (one generator per panel, a panel is a pure function of its seed). `make_panel` draws, in this order:

1. start days of the coins that start early: `integers(0, early_start_max + 1, n_early)` (0 for `explore`,
   10 for `sealed`)
2. start days of the coins listed later: `integers(late_lo, late_hi + 1, n_late)`
3. lives: `integers(150, 1801, n)`
4. standard normal for mu: `standard_normal(n)`
5. betas: `uniform(0.6, 1.4, n)`
6. volatility scales: `uniform(0.03, 0.08, n)`
7. the common factor: `normal(0, 0.03, T)`
8. the innovations: `standard_t(4, (T, n))`, divided by sqrt(2)
9. coin sizes: `standard_normal(n)`, then the volume noise: `standard_normal((T, n))`
10. high and low excursions: `normal(0, 0.01, (T, n))` for u, then `normal(0, 0.01, (T, n))` for v
11. stressed only: the jump draws `random((T, n))`
12. drifting only: the drift innovations `standard_normal((T, n))`

`placebo_scores` then draws, per call: the innovations `standard_normal((T, n))`, then the starting values
`standard_normal(n)`. The caller draws the panel first, then the placebo scores for L = 1, then for L = 180.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from sandbox import book

KINDS = ("independent", "stressed")
VIEW_KINDS = ("drifting",)
ALL_KINDS = KINDS + VIEW_KINDS
SHAPES = ("explore", "sealed")

PANEL_START_DAY = 18_262  # 2020-01-01, as a day number since 1970-01-01
BTC = "BTCUSDT"

LIFE_MIN = 150
LIFE_MAX = 1_800
MU_SD = 0.002
FACTOR_SD = 0.03
BETA_LOW, BETA_HIGH = 0.6, 1.4
SCALE_LOW, SCALE_HIGH = 0.03, 0.08
GARCH_OMEGA_SHARE = 0.05
GARCH_ALPHA = 0.10
GARCH_BETA = 0.85
LEVERAGE = 0.10
JUMP_P_CAP = 0.05
DRIFT_PHI = 1.0 - 1.0 / 365.0
DRIFT_SD = 0.002
T_DF = 4
RETURN_CLIP = (-0.9, 3.0)
LATE_MU_MEAN = -0.0015
JUMP_PROB = 0.002
JUMP_SIZE = 1.0
DELIST_LEVEL = 0.2
EXCURSION_SD = 0.01
LOW_CAP = 0.5
VOLUME_NOISE_SD = 0.5
SIZE_SD = 1.5

# `early_start_max` is the last start day, inclusive, of the coins that start early. The coins listed later start on
# a day uniform on `late_lo` to `late_hi` inclusive.
SHAPE_TABLE: dict[str, dict[str, int]] = {
    "explore": {
        "days": 1_500,
        "judge_from": 0,
        "early_count": 25,
        "early_start_max": 0,
        "late_count": 225,
        "late_lo": 0,
        "late_hi": 1_500 - 151,
    },
    "sealed": {
        "days": 1_189,
        "judge_from": 520,
        "early_count": 120,
        "early_start_max": 10,
        "late_count": 250,
        "late_lo": 520,
        "late_hi": 1_189 - 31,
    },
}

DRAW_ORDER = (
    "early start days",
    "late start days",
    "lives",
    "mu normal",
    "betas",
    "volatility scales",
    "common factor",
    "t innovations",
    "coin sizes",
    "volume noise",
    "high excursion u",
    "low excursion v",
    "jump uniforms (stressed only)",
    "drift innovations (drifting only)",
)
PLACEBO_DRAW_ORDER = ("innovations", "starting values")


def design() -> dict[str, Any]:
    """Every constant of the panels as one dictionary (JSON serialisable)."""
    return {
        "kinds": list(KINDS),
        "viewKinds": list(VIEW_KINDS),
        "shapes": list(SHAPES),
        "panelStartDay": PANEL_START_DAY,
        "lifeMin": LIFE_MIN,
        "lifeMax": LIFE_MAX,
        "muSd": MU_SD,
        "factorSd": FACTOR_SD,
        "beta": [BETA_LOW, BETA_HIGH],
        "scale": [SCALE_LOW, SCALE_HIGH],
        "garch": {"omegaShare": GARCH_OMEGA_SHARE, "alpha": GARCH_ALPHA, "beta": GARCH_BETA},
        "leverage": {
            "stressedOnly": True,
            "gamma": LEVERAGE,
            "alphaInStressed": GARCH_ALPHA - LEVERAGE / 2.0,
            "rule": "h gets gamma times the squared shock extra after a negative shock",
        },
        "tDf": T_DF,
        "returnClip": list(RETURN_CLIP),
        "lateMuMean": LATE_MU_MEAN,
        "lateFrom": "start day at least T // 3",
        "jumpProb": JUMP_PROB,
        "jumpProbRule": "jumpProb times h over the coin's base variance, at most jumpPCap, BTC none",
        "jumpPCap": JUMP_P_CAP,
        "jumpSize": JUMP_SIZE,
        "jumpCompensation": "each day, size times the day's jump probability is subtracted from the return",
        "drift": {"phi": DRIFT_PHI, "sd": DRIFT_SD, "start": "stationary at the coin's first day", "btc": 0.0},
        "delistLevel": DELIST_LEVEL,
        "excursionSd": EXCURSION_SD,
        "lowCap": LOW_CAP,
        "volumeNoiseSd": VOLUME_NOISE_SD,
        "sizeSd": SIZE_SD,
        "quoteVolume": "close times size times the day's noise",
        "shapeTable": {name: dict(row) for name, row in SHAPE_TABLE.items()},
        "drawOrder": list(DRAW_ORDER),
        "placeboDrawOrder": list(PLACEBO_DRAW_ORDER),
        "placebo": "AR(1), coefficient 1 - 1 / L, standard normal innovations, stationary start",
    }


def canonical_json(obj: Any) -> str:
    """Canonical JSON: sorted keys, no spaces, ASCII only."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def design_hash() -> str:
    """sha256 of the canonical JSON of `design()`."""
    return hashlib.sha256(canonical_json(design()).encode("ascii")).hexdigest()


def symbol_names(n_coins: int) -> tuple[str, ...]:
    """`BTCUSDT`, `S0001USDT`, `S0002USDT`, ... in ascending order."""
    return (BTC, *(f"S{i:04d}USDT" for i in range(1, n_coins)))


@dataclass(frozen=True, eq=False)
class SynthPanel:
    """A synthetic panel and its true parameters.

    `start[i]` is the coin's first day, `end[i]` the first day after its last bar (exclusive), `mean[i]` the constant
    part of the mean of its daily return (the draw of the coin plus the late shift of the stressed kind), `life[i]`
    the drawn life before any cut, `delisted[i]` whether the delisting rule ended it, `jumps[d, i]` whether the coin
    jumped on a day of its life, `jump_term[d, i]` the compensated jump term added to that day's return (zero outside
    the coin's life and for BTC), `drift[d, i]` the moving part of the coin's mean (zero except in the `drifting`
    kind).
    """

    panel: book.Panel
    judge_from: int
    kind: str
    shape: str
    start: np.ndarray
    end: np.ndarray
    mean: np.ndarray
    life: np.ndarray
    delisted: np.ndarray
    jumps: np.ndarray
    jump_term: np.ndarray
    drift: np.ndarray


def make_panel(rng: np.random.Generator, kind: str, shape: str) -> SynthPanel:
    """Draw one panel. The order of draws is the one in the module docstring."""
    if kind not in ALL_KINDS:
        raise ValueError(f"kind must be one of {ALL_KINDS}")
    if shape not in SHAPES:
        raise ValueError(f"shape must be one of {SHAPES}")
    spec = SHAPE_TABLE[shape]
    t_len = spec["days"]
    n_early, n_late = spec["early_count"], spec["late_count"]
    n = n_early + n_late
    stressed = kind == "stressed"
    drifting = kind == "drifting"

    start = np.empty(n, dtype=np.int64)
    start[:n_early] = rng.integers(0, spec["early_start_max"] + 1, n_early)
    start[n_early:] = rng.integers(spec["late_lo"], spec["late_hi"] + 1, n_late)
    start[0] = 0
    life = rng.integers(LIFE_MIN, LIFE_MAX + 1, n).astype(np.int64)
    life[0] = t_len
    end = np.minimum(start + life, t_len)

    mu_z = rng.standard_normal(n)
    mean = MU_SD * mu_z
    if stressed:
        late = start >= t_len // 3
        mean = np.where(late, LATE_MU_MEAN, 0.0) + mean
    beta = rng.uniform(BETA_LOW, BETA_HIGH, n)
    scale = rng.uniform(SCALE_LOW, SCALE_HIGH, n)
    factor = rng.normal(0.0, FACTOR_SD, t_len)
    z = rng.standard_t(T_DF, (t_len, n)) / math.sqrt(T_DF / (T_DF - 2))

    leverage = LEVERAGE if stressed else 0.0
    alpha = GARCH_ALPHA - leverage / 2.0
    s2 = scale * scale
    omega = GARCH_OMEGA_SHARE * s2
    h = np.zeros(n)
    prev = np.zeros(n)
    eps = np.empty((t_len, n))
    cond_var = np.empty((t_len, n))
    for t in range(t_len):
        h = np.where(
            start == t, s2, omega + alpha * prev * prev + leverage * prev * prev * (prev < 0.0) + GARCH_BETA * h
        )
        cond_var[t] = h
        prev = np.sqrt(h) * z[t]
        eps[t] = prev

    size = np.exp(SIZE_SD * rng.standard_normal(n))
    noise = np.exp(VOLUME_NOISE_SD * rng.standard_normal((t_len, n)))
    up = np.abs(rng.normal(0.0, EXCURSION_SD, (t_len, n)))
    down = np.minimum(np.abs(rng.normal(0.0, EXCURSION_SD, (t_len, n))), LOW_CAP)

    day = np.arange(t_len)[:, None]
    in_life = (day >= start[None, :]) & (day < end[None, :])

    if stressed:
        draws = rng.random((t_len, n))
        p = np.minimum(JUMP_PROB * cond_var / s2[None, :], JUMP_P_CAP)
        p[:, 0] = 0.0
        jumps = (draws < p) & in_life
        jump_term = JUMP_SIZE * (jumps - p)
    else:
        jumps = np.zeros((t_len, n), dtype=bool)
        jump_term = np.zeros((t_len, n))

    drift = np.zeros((t_len, n))
    if drifting:
        innov = rng.standard_normal((t_len, n))
        sd_step = DRIFT_SD * math.sqrt(1.0 - DRIFT_PHI * DRIFT_PHI)
        cur = DRIFT_SD * innov[0]
        for t in range(t_len):
            cur = np.where(start == t, DRIFT_SD * innov[t], DRIFT_PHI * cur + sd_step * innov[t])
            drift[t] = cur
        drift[:, 0] = 0.0

    ret = mean[None, :] + drift + factor[:, None] * beta[None, :] + eps + jump_term
    ret = np.clip(ret, RETURN_CLIP[0], RETURN_CLIP[1])
    growth = np.where(in_life, 1.0 + ret, 1.0)
    close = np.cumprod(growth, axis=0)
    opens = np.empty_like(close)
    opens[0] = 1.0
    opens[1:] = close[:-1]

    delisted = np.zeros(n, dtype=bool)
    if stressed:
        hit = (close <= DELIST_LEVEL) & in_life
        hit[:, 0] = False
        delisted = hit.any(axis=0)
        first = hit.argmax(axis=0)
        end = np.where(delisted, first + 1, end)
        in_life = (day >= start[None, :]) & (day < end[None, :])

    quote_volume = close * size[None, :] * noise
    top = np.maximum(opens, close) * (1.0 + up)
    bottom = np.minimum(opens, close) * (1.0 - down)
    nan = np.nan

    def keep(a: np.ndarray) -> np.ndarray:
        return np.where(in_life, a, nan)

    panel = book.Panel(
        days=(PANEL_START_DAY + np.arange(t_len, dtype=np.int64)) * book.DAY_MS,
        symbols=symbol_names(n),
        open=keep(opens),
        high=keep(top),
        low=keep(bottom),
        close=keep(close),
        volume=keep(quote_volume / close),
        quote_volume=keep(quote_volume),
    )
    return SynthPanel(
        panel=panel,
        judge_from=spec["judge_from"],
        kind=kind,
        shape=shape,
        start=start,
        end=end.astype(np.int64),
        mean=mean,
        life=life,
        delisted=delisted,
        jumps=jumps & in_life,
        jump_term=np.where(in_life, jump_term, 0.0),
        drift=np.where(in_life, drift, 0.0),
    )


def placebo_scores(rng: np.random.Generator, panel: SynthPanel, L: int) -> np.ndarray:
    """Placebo scores: per coin an AR(1) with coefficient 1 - 1 / L and standard normal innovations.

    Each coin starts on its first day from the stationary distribution. The score of day t is finite only if the
    coin has a bar on each of the L days up to t, as a `ret` signal with that L and no skip requires. The draws are
    independent of the panel and of every other call.
    """
    if not isinstance(L, (int, np.integer)) or isinstance(L, bool) or L < 1:
        raise ValueError("L must be an integer >= 1")
    t_len, n = panel.panel.open.shape
    phi = 1.0 - 1.0 / int(L)
    innov = rng.standard_normal((t_len, n))
    first = rng.standard_normal(n) * math.sqrt(1.0 / (1.0 - phi * phi))
    x = np.empty((t_len, n))
    cur = np.zeros(n)
    for t in range(t_len):
        cur = np.where(panel.start == t, first, phi * cur + innov[t])
        x[t] = cur
    gate = np.isfinite(book.signal(panel.panel, "ret", int(L), 0))
    return np.where(gate, x, np.nan)
