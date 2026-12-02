"""Synthetic ragged daily panels for the calibration of study X1, and placebo scores.

SANDBOX, calibration on synthetic data, no market data read, nothing charged. Nothing here reads a file or touches
the network. A panel is a pure function of the generator it is given.

Two kinds of panel, both with no serial dependence in the mean of a return:

- `independent`: the lives of the coins do not depend on their returns.
- `stressed`: coins listed in the last two thirds of the panel have a lower mean, a coin is delisted on the first day
  its close is at or below 0.2 times its listing open, and every coin but BTC has rare single-day jumps of +100%,
  with the mean of every day adjusted so that the jump leaves it unchanged.

Two shapes: `explore` (1,500 days, judged from day 0) and `sealed` (400 warm-up days and 669 judged days).

Order of draws (one generator per panel, a panel is a pure function of its seed). `make_panel` draws, in this order:

1. start days of the coins that start early: `integers(0, EARLY_START_MAX + 1, n_early)`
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
        "days": 1_069,
        "judge_from": 400,
        "early_count": 120,
        "early_start_max": 299,
        "late_count": 250,
        "late_lo": 400,
        "late_hi": 1_069 - 31,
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
)
PLACEBO_DRAW_ORDER = ("innovations", "starting values")


def design() -> dict[str, Any]:
    """Every constant of the panels as one dictionary (JSON serialisable)."""
    return {
        "kinds": list(KINDS),
        "shapes": list(SHAPES),
        "panelStartDay": PANEL_START_DAY,
        "lifeMin": LIFE_MIN,
        "lifeMax": LIFE_MAX,
        "muSd": MU_SD,
        "factorSd": FACTOR_SD,
        "beta": [BETA_LOW, BETA_HIGH],
        "scale": [SCALE_LOW, SCALE_HIGH],
        "garch": {"omegaShare": GARCH_OMEGA_SHARE, "alpha": GARCH_ALPHA, "beta": GARCH_BETA},
        "tDf": T_DF,
        "returnClip": list(RETURN_CLIP),
        "lateMuMean": LATE_MU_MEAN,
        "lateFrom": "start day at least T // 3",
        "jumpProb": JUMP_PROB,
        "jumpSize": JUMP_SIZE,
        "delistLevel": DELIST_LEVEL,
        "excursionSd": EXCURSION_SD,
        "lowCap": LOW_CAP,
        "volumeNoiseSd": VOLUME_NOISE_SD,
        "sizeSd": SIZE_SD,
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

    `start[i]` is the coin's first day, `end[i]` the first day after its last bar (exclusive), `mean[i]` the mean of
    its daily return in the formula (for the stressed kind, with the jump adjustment of every coin but BTC),
    `life[i]` the drawn life before any cut, `delisted[i]` whether the delisting rule ended it, `jumps[d, i]` whether
    the coin jumped on a day of its life.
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


def make_panel(rng: np.random.Generator, kind: str, shape: str) -> SynthPanel:
    """Draw one panel. The order of draws is the one in the module docstring."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if shape not in SHAPES:
        raise ValueError(f"shape must be one of {SHAPES}")
    spec = SHAPE_TABLE[shape]
    t_len = spec["days"]
    n_early, n_late = spec["early_count"], spec["late_count"]
    n = n_early + n_late
    stressed = kind == "stressed"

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

    s2 = scale * scale
    omega = GARCH_OMEGA_SHARE * s2
    h = np.zeros(n)
    prev = np.zeros(n)
    eps = np.empty((t_len, n))
    for t in range(t_len):
        h = np.where(start == t, s2, omega + GARCH_ALPHA * prev * prev + GARCH_BETA * h)
        prev = np.sqrt(h) * z[t]
        eps[t] = prev

    size = np.exp(SIZE_SD * rng.standard_normal(n))
    quote_volume = size[None, :] * np.exp(VOLUME_NOISE_SD * rng.standard_normal((t_len, n)))
    up = np.abs(rng.normal(0.0, EXCURSION_SD, (t_len, n)))
    down = np.minimum(np.abs(rng.normal(0.0, EXCURSION_SD, (t_len, n))), LOW_CAP)

    day = np.arange(t_len)[:, None]
    in_life = (day >= start[None, :]) & (day < end[None, :])

    if stressed:
        jumps = rng.random((t_len, n)) < JUMP_PROB
        jumps[:, 0] = False
        jumps &= in_life
        mean = mean.copy()
        mean[1:] -= JUMP_PROB * JUMP_SIZE
    else:
        jumps = np.zeros((t_len, n), dtype=bool)

    ret = mean[None, :] + factor[:, None] * beta[None, :] + eps + JUMP_SIZE * jumps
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
