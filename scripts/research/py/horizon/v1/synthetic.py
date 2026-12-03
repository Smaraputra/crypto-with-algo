"""Synthetic generator, the dry run of rule 14 and the power table for horizon-v1 (inside the lock digest).

SYNTHETIC DATA ONLY. This module opens no market data file and uses no network.

The generator (draft DRAFT 5, section 7, base setting, rebuilt in build brief 04). Per coin and day the log variance
is ``h = ln(0.03^2) + 0.40 * slow + 0.28 * fast + 0.42 * noise``. ``slow`` is a stationary AR(1) with coefficient 0.97
and unit variance, ``fast`` one with coefficient 0.5 and unit variance, ``noise`` is white with unit variance. Each of
the three is ``sqrt(rho) * common + sqrt(1 - rho) * own``, the common series shared by the ten coins of a set, so the
correlation of ``h`` between two coins is ``rho`` (base 0.85). The observed day RV is ``exp(h + 0.08 * z)``, and the
coin day return is ``exp(h / 2) * (sqrt(0.7) * common_shock + sqrt(0.3) * own_shock)``. The basket B(D) is the mean of
the ten coins' returns plus the day's drift. A coin's RV exists from its recorded first full day.

Drift. A drift "worth an annual Sharpe ratio of B of s" has the daily mean ``s / sqrt(365) * basket_sd(rho)``, where
``basket_sd(rho)`` is the UNCONDITIONAL standard deviation of one day's basket B (the mean of the ten coins' returns,
before any drift) in this generator. The Sharpe ratio of B is the unconditional ratio of the mean to the standard
deviation of B, annualised by ``sqrt(365)`` (the closed form of the variance is in ``basket_sd``). The
0.03 above is the MEDIAN volatility of a coin, not its standard deviation: ``h`` is lognormal, so the variance of a coin
return is ``exp(m + v / 2)`` with ``m = ln(0.03^2)`` and ``v = 0.40^2 + 0.28^2 + 0.42^2``. The two proportional drifts
of the power table are defined so that the average daily drift over the judged days equals that of a Sharpe ratio of
0.5 at the scenario's ``rho``, exactly in every replicate:

* proportional to volatility: ``mu(D) = d * v(D) / mean_D(v)`` with ``v(D) = mean over the ten coins of exp(h / 2)``,
* proportional to variance: ``mu(D) = d * w(D) / mean_D(w)`` with ``w(D) = mean over the ten coins of exp(h)``,

where ``d`` is the daily drift of annual Sharpe 0.5 at the scenario's ``rho``, ``h`` is the latent log variance of the
stream's own set and ``mean_D`` runs over the judged days.

Seeds. The generator of replicate r of part k in run j is ``numpy.random.default_rng([BASE, j, k, r])``, the null
generators are ``[BASE, j, k, r, 1]`` (trial M) and ``[BASE, j, k, r, 2]`` (trial F), with ``BASE`` equal to
``DRY_RUN_SEED`` for the dry run and ``POWER_SEED`` for the power table. A replicate's result depends on nothing but
these numbers.

Commands. ``dry-run``, ``second-run`` and ``power`` need the environment variables ``HORIZON_GIT_HEAD`` (the 40
lowercase hex characters of the commit) and ``HORIZON_TREE_CLEAN`` equal to ``1``: the server wrapper attests that the
tree is clean, and each command appends one line to ``dry_run_attempts.jsonl`` with the sha256 of every
``horizon/v1/*.py`` file before its first replicate. ``second-run`` and ``power`` refuse when any of those files
differs from the one stored in ``dry_run_result.json``. ``smoke`` is exempt and writes nothing.

Run the registered commands in ONE folder named ``registered``. A second folder is a second dry run.

The dry run writes ``dry_run_replicates.jsonl`` (one line per replicate) FIRST and ``dry_run_result.json`` second, both
by exclusive creation, and refuses when either exists. A crash between the two writes leaves the replicates file and
needs a manual removal that the research lead logs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from horizon.v1.data import SIGNAL_COINS
from horizon.v1.judge import TRIAL_F, TRIAL_M, VERDICT_PASS, verdict
from horizon.v1.null import circular_shift_p, null_sharpes, p_value
from horizon.v1.state import (
    JUDGE_LAST_DAY,
    STATE_HIGH,
    coin_forecasts,
    coin_ranks,
    flag_ranks,
    flag_series,
    judge_first,
    median_reading,
    spells,
    state_series,
)
from horizon.v1.stream import filtered_stream, sharpe

DRY_RUN_SEED: int = 20261204  # Rule 14: base seed of the dry run, fixed before its first run
POWER_SEED: int = 20261205  # Base seed of the power table
NULL_STREAM_M: int = 1  # Last seed element of trial M's null generator
NULL_STREAM_F: int = 2  # Last seed element of trial F's null generator

DRAWS: int = 1_000  # Rule 14: 1,000 permutation draws in place of 10,000
CIRCULAR_DRAWS: int = 1_000  # Rule 14: 1,000 circular shifts in place of 2,000
NO_COST: float = 0.0  # Rule 14: no cost and no funding
P_PASS: float = 0.10  # Rule 10: a trial passes at p <= 0.10

N_COINS: int = 10
RHO_BASE: float = 0.85
DAILY_VOL: float = 0.03  # Median daily volatility of every coin
LN_BASE: float = math.log(DAILY_VOL**2)
SLOW_COEF: float = 0.97
FAST_COEF: float = 0.5
WEIGHT_SLOW: float = 0.40
WEIGHT_FAST: float = 0.28
WEIGHT_NOISE: float = 0.42
RV_NOISE: float = 0.08
LOGVAR_VARIANCE: float = WEIGHT_SLOW**2 + WEIGHT_FAST**2 + WEIGHT_NOISE**2  # Variance of h about ln(0.03^2)
COMMON_SHOCK_SHARE: float = 0.7
REGIME_FLIP_PROBABILITY: float = 1.0 / 120.0  # Mean regime length 120 days
REGIME_SHARPE: float = 1.0
PLANTED_EFFECT: float = 0.004  # 0.4% a day worse on a state's HIGH days (rule 14 (c))

LEVEL_GATE_MAX: int = 125  # Rule 14 (a) and (b): a miss is above 125 of 1,000
PLANTED_GATE_MIN: int = 140  # Rule 14 (c): a miss is below 140 of 200

_EPOCH = dt.date(1970, 1, 1)


def _day(year: int, month: int, day: int) -> int:
    return (dt.date(year, month, day) - _EPOCH).days


START_DAY: int = _day(2020, 1, 1)
END_DAY: int = _day(2026, 6, 30)
N_DAYS: int = END_DAY - START_DAY + 1
EXPECTED_JUDGE_FIRST: int = _day(2022, 5, 1)
EXPECTED_N: int = 1521

LISTING_DAYS: dict[str, int] = {  # A coin's RV exists from its recorded first full day
    "BTCUSDT": _day(2020, 1, 1),
    "ETHUSDT": _day(2020, 1, 1),
    "XRPUSDT": _day(2020, 1, 7),
    "LINKUSDT": _day(2020, 1, 18),
    "ADAUSDT": _day(2020, 2, 1),
    "BNBUSDT": _day(2020, 2, 11),
    "DOGEUSDT": _day(2020, 7, 11),
    "DOTUSDT": _day(2020, 8, 23),
    "SOLUSDT": _day(2020, 9, 15),
    "AVAXUSDT": _day(2020, 9, 24),
}
FIRST_INDEX: tuple[int, ...] = tuple(LISTING_DAYS[c] - START_DAY for c in SIGNAL_COINS)

STATE_REGISTERED: str = "registered"
STATE_REGISTERED_CIRCULAR: str = "registered with the circular-shift condition"
STATE_SECOND_RUN: str = "second run needed"
STATE_STRUCK: str = "struck"
STATE_NOT_REGISTERED: str = "not registered"

RESULT_FILE: str = "dry_run_result.json"
ATTEMPTS_FILE: str = "dry_run_attempts.jsonl"
POWER_FILE: str = "power_result.json"
DRY_RUN_REPLICATES_FILE: str = "dry_run_replicates.jsonl"
POWER_REPLICATES_FILE: str = "power_replicates.jsonl"
SMOKE_MAX_REPLICATES: int = 20


# ---------------------------------------------------------------------------
# The generator
# ---------------------------------------------------------------------------


def basket_sd(rho: float = RHO_BASE) -> float:
    """Unconditional standard deviation of one day's basket B (mean of the ten coins' returns, no drift).

    With ``m = ln(0.03^2)``, ``v = 0.40^2 + 0.28^2 + 0.42^2`` (the variance of each coin's ``h`` about ``m``, every
    component having unit variance), ``n = 10`` coins and ``share = 0.7`` (the common-shock share), a coin return is
    ``exp(h / 2) * (sqrt(share) * c + sqrt(1 - share) * e_i)`` with ``c`` and ``e_i`` independent standard normals,
    independent of ``h``. Its mean is zero, so ``Var(B) = E[B^2]`` and, using ``E exp(X) = exp(E X + Var X / 2)``:

    * a coin's second moment is ``E exp(h_i) = exp(m + v / 2)``, and the diagonal terms carry
      ``share + (1 - share) = 1``;
    * for two coins ``Cov(h_i, h_j) = rho * v``, so ``Var((h_i + h_j) / 2) = v * (1 + rho) / 2`` and
      ``E[r_i r_j] = share * exp(m + v * (1 + rho) / 4)``.

    ``Var(B) = (1 / n^2) * [n * exp(m + v / 2) + n * (n - 1) * share * exp(m + v * (1 + rho) / 4)]``.
    """
    n = N_COINS
    diagonal = n * math.exp(LN_BASE + LOGVAR_VARIANCE / 2.0)
    off_diagonal = n * (n - 1) * COMMON_SHOCK_SHARE * math.exp(LN_BASE + LOGVAR_VARIANCE * (1.0 + rho) / 4.0)
    return math.sqrt((diagonal + off_diagonal) / (n * n))


def daily_mean_for_sharpe(annual_sharpe: float, rho: float = RHO_BASE) -> float:
    """Daily mean of B worth an annual Sharpe ratio of B of `annual_sharpe` (rule 14, draft section 7).

    The Sharpe ratio of B is the unconditional ratio of the mean to the standard deviation of B, annualised by
    ``sqrt(365)``, so the daily mean is ``annual_sharpe / sqrt(365) * basket_sd(rho)`` (closed form in `basket_sd`).
    """
    return annual_sharpe / math.sqrt(365.0) * basket_sd(rho)


def _ar1(rng: np.random.Generator, phi: float, rows: int, n_days: int) -> np.ndarray:
    """Stationary AR(1) series with unit variance, one per row."""
    eps = rng.standard_normal((rows, n_days))
    out = np.empty_like(eps)
    out[:, 0] = eps[:, 0]
    scale = math.sqrt(1.0 - phi * phi)
    for t in range(1, n_days):
        out[:, t] = phi * out[:, t - 1] + scale * eps[:, t]
    return out


def _mixed(rng: np.random.Generator, phi: float | None, n_coins: int, n_days: int, rho: float) -> np.ndarray:
    """One component of h for every coin: sqrt(rho) * common + sqrt(1 - rho) * own (white when phi is None)."""
    rows = n_coins + 1
    series = rng.standard_normal((rows, n_days)) if phi is None else _ar1(rng, phi, rows, n_days)
    return math.sqrt(rho) * series[0] + math.sqrt(1.0 - rho) * series[1:]


@dataclass(frozen=True)
class CoinSet:
    """Ten coins' latent log variance, observed day RV (NaN before the coin's first day) and day returns."""

    log_var: np.ndarray
    rv: np.ndarray
    ret: np.ndarray


def draw_set(
    rng: np.random.Generator,
    rho: float = RHO_BASE,
    *,
    n_coins: int = N_COINS,
    n_days: int = N_DAYS,
    first_index: Sequence[int] | None = FIRST_INDEX,
) -> CoinSet:
    """Draw one set from `rng`: slow, fast and noise components, RV noise z, then the common and own shocks."""
    if not 0.0 <= rho <= 1.0:
        raise ValueError("rho must be in [0, 1]")
    if first_index is not None and len(first_index) != n_coins:
        raise ValueError("first_index needs one entry per coin")
    slow = _mixed(rng, SLOW_COEF, n_coins, n_days, rho)
    fast = _mixed(rng, FAST_COEF, n_coins, n_days, rho)
    noise = _mixed(rng, None, n_coins, n_days, rho)
    log_var = LN_BASE + WEIGHT_SLOW * slow + WEIGHT_FAST * fast + WEIGHT_NOISE * noise
    z = rng.standard_normal((n_coins, n_days))
    rv = np.exp(log_var + RV_NOISE * z)
    common_shock = rng.standard_normal(n_days)
    own_shock = rng.standard_normal((n_coins, n_days))
    ret = np.exp(log_var / 2.0) * (
        math.sqrt(COMMON_SHOCK_SHARE) * common_shock + math.sqrt(1.0 - COMMON_SHOCK_SHARE) * own_shock
    )
    if first_index is not None:
        for i, start in enumerate(first_index):
            rv[i, :start] = np.nan
    return CoinSet(log_var=log_var, rv=rv, ret=ret)


def rv_dicts(coin_set: CoinSet) -> dict[str, dict[int, float]]:
    """The set's RV as the package reads it: per coin a dict of day number to RV, from the coin's first day."""
    out: dict[str, dict[int, float]] = {}
    for i, coin in enumerate(SIGNAL_COINS):
        start = FIRST_INDEX[i]
        values = coin_set.rv[i, start:].tolist()
        out[coin] = {START_DAY + start + j: v for j, v in enumerate(values)}
    return out


# ---------------------------------------------------------------------------
# States of one replicate, built with the package's own functions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StatePair:
    """JUDGE_FIRST and both states as 0/1 arrays over the judged days."""

    first: int
    states_m: np.ndarray
    states_f: np.ndarray


def build_states(rv_by_coin: Mapping[str, dict[int, float]]) -> StatePair:
    """Rules 4b to 5f on the given RV, over JUDGE_FIRST to 2026-06-29, with horizon.v1.state only."""
    forecasts = {c: coin_forecasts(rv_by_coin[c]) for c in SIGNAL_COINS}
    ranks = {c: coin_ranks(forecasts[c]) for c in SIGNAL_COINS}
    first = judge_first(ranks, exact_signal_coins=True)
    n = JUDGE_LAST_DAY - first + 1
    if first != EXPECTED_JUDGE_FIRST or n != EXPECTED_N:
        raise RuntimeError(f"JUDGE_FIRST {first} and N {n} differ from {EXPECTED_JUDGE_FIRST} and {EXPECTED_N}")
    readings_m = median_reading(ranks)
    states_m = state_series(readings_m, first, JUDGE_LAST_DAY)
    flag_by_coin = {c: flag_ranks(rv_by_coin[c]) for c in SIGNAL_COINS}
    readings_f = median_reading(flag_by_coin)
    states_f = flag_series(readings_f, first, JUDGE_LAST_DAY)
    days = range(first, JUDGE_LAST_DAY + 1)
    if any(d not in readings_m for d in days) or any(d not in readings_f for d in days):
        raise RuntimeError("a judged day has no reading")
    return StatePair(
        first=first,
        states_m=np.array([states_m[d] for d in days], dtype=np.int64),
        states_f=np.array([states_f[d] for d in days], dtype=np.int64),
    )


# ---------------------------------------------------------------------------
# Scenario, stream and one replicate
# ---------------------------------------------------------------------------

STATE_INDEPENDENT: str = "independent"  # The state is built from a second set, independent of the stream
STATE_OWN: str = "own"  # The state is built from the stream's own set
DRIFT_CONSTANT: str = "constant"
DRIFT_REGIMES: str = "regimes"
DRIFT_VOLATILITY: str = "volatility"
DRIFT_VARIANCE: str = "variance"
_DRIFT_KINDS = (DRIFT_CONSTANT, DRIFT_REGIMES, DRIFT_VOLATILITY, DRIFT_VARIANCE)


@dataclass(frozen=True)
class Scenario:
    """One generator setting: where the state comes from, the stream's drift and an optional planted effect."""

    state_source: str
    drift: str = DRIFT_CONSTANT
    sharpe: float = 0.0  # Annual Sharpe of B of the drift (regimes use plus and minus REGIME_SHARPE)
    planted_on: str | None = None  # "M" or "F": that trial's HIGH days are worse for the stream
    planted_effect: float = 0.0
    rho: float = RHO_BASE

    def __post_init__(self) -> None:
        if self.state_source not in (STATE_INDEPENDENT, STATE_OWN):
            raise ValueError(f"unknown state source {self.state_source!r}")
        if self.drift not in _DRIFT_KINDS:
            raise ValueError(f"unknown drift {self.drift!r}")
        if self.planted_on not in (None, TRIAL_M, TRIAL_F):
            raise ValueError(f"unknown planted trial {self.planted_on!r}")
        if self.planted_on is not None and self.state_source != STATE_OWN:
            raise ValueError("a planted effect needs the state from the stream's own set")


def plant(basket: np.ndarray, states: np.ndarray, effect: float) -> np.ndarray:
    """B less `effect` on the days on which `states` is HIGH (rule 14 (c)). Other days are untouched."""
    return basket - effect * (states == STATE_HIGH)


def drift_series(scenario: Scenario, coin_set: CoinSet, first: int, n: int, rng: np.random.Generator) -> np.ndarray:
    """The daily drift added to B over the judged days (first index first - START_DAY)."""
    if scenario.drift == DRIFT_CONSTANT:
        return np.full(n, daily_mean_for_sharpe(scenario.sharpe, scenario.rho))
    if scenario.drift == DRIFT_REGIMES:
        # CHOICE: "each day the sign flips with chance 1/120" starts on the first judged day, the first sign is
        # drawn with equal chance, then one uniform draw per later day.
        sign = 1.0 if int(rng.integers(0, 2)) == 1 else -1.0
        flips = rng.random(n - 1) < REGIME_FLIP_PROBABILITY
        signs = sign * np.concatenate(([1.0], np.where(flips, -1.0, 1.0))).cumprod()
        return signs * daily_mean_for_sharpe(REGIME_SHARPE, scenario.rho)
    i0 = first - START_DAY
    h = coin_set.log_var[:, i0 : i0 + n]
    # CHOICE: the average daily drift is made equal to that of Sharpe 0.5 exactly in each replicate (docstring).
    shape = np.exp(h / 2.0).mean(axis=0) if scenario.drift == DRIFT_VOLATILITY else np.exp(h).mean(axis=0)
    return daily_mean_for_sharpe(scenario.sharpe, scenario.rho) * shape / shape.mean()


@dataclass(frozen=True)
class TrialRead:
    """One trial in one replicate."""

    p: float
    circular_p: float
    k: int
    high_days: int
    changes: int
    passes: bool
    passes_circular: bool


@dataclass(frozen=True)
class ReplicateResult:
    """Both trials of one replicate (a trial that was not asked for is None)."""

    m: TrialRead | None
    f: TrialRead | None
    both_high_days: int | None


def _read_trial(
    trial: str,
    basket: np.ndarray,
    states: np.ndarray,
    seed_base: int,
    j: int,
    k: int,
    r: int,
    draws: int,
    circular_draws: int,
) -> TrialRead:
    """Rules 6d to 8, 10 and 11 (a) and (d) for one trial with its own generator, no cost (rule 14)."""
    rng = np.random.default_rng([seed_base, j, k, r, NULL_STREAM_M if trial == TRIAL_M else NULL_STREAM_F])
    obs = sharpe(filtered_stream(basket, states, cost=NO_COST))
    null = null_sharpes(basket, states, rng, draws=draws, cost=NO_COST)
    p = p_value(obs, null)
    circ = circular_shift_p(basket, states, rng, draws=circular_draws, cost=NO_COST)
    k_spells = len(spells({i: int(s) for i, s in enumerate(states)}))
    high_days = int(np.count_nonzero(states == STATE_HIGH))
    changes = int(np.count_nonzero(states[1:] != states[:-1]))
    # Rule 14 names rule 11 (a) and (d) only: the synthetic data has no void day and every judged day has a reading
    # (build_states raises otherwise), and N is checked there.
    plain = verdict(p, len(states), k_spells, 0, 0, high_days)
    with_circular = verdict(p, len(states), k_spells, 0, 0, high_days, circular_required=True, circular_p=circ)
    return TrialRead(
        p=float(p),
        circular_p=float(circ),
        k=k_spells,
        high_days=high_days,
        changes=changes,
        passes=plain.status == VERDICT_PASS,
        passes_circular=with_circular.status == VERDICT_PASS,
    )


def run_replicate(
    scenario: Scenario,
    seed_base: int,
    j: int,
    k: int,
    r: int,
    *,
    trials: Sequence[str] = (TRIAL_M, TRIAL_F),
    draws: int = DRAWS,
    circular_draws: int = CIRCULAR_DRAWS,
    timings: dict[str, float] | None = None,
) -> ReplicateResult:
    """One replicate of `scenario`: generator `[seed_base, j, k, r]`, null generators with a last element 1 or 2."""
    t0 = time.perf_counter()
    rng = np.random.default_rng([seed_base, j, k, r])
    stream_set = draw_set(rng, scenario.rho)
    state_set = draw_set(rng, scenario.rho) if scenario.state_source == STATE_INDEPENDENT else stream_set
    pair = build_states(rv_dicts(state_set))
    n = len(pair.states_m)
    i0 = pair.first - START_DAY
    basket = stream_set.ret[:, i0 : i0 + n].mean(axis=0) + drift_series(scenario, stream_set, pair.first, n, rng)
    if scenario.planted_on is not None:
        planted_states = pair.states_m if scenario.planted_on == TRIAL_M else pair.states_f
        basket = plant(basket, planted_states, scenario.planted_effect)
    t1 = time.perf_counter()
    reads: dict[str, TrialRead] = {}
    for trial, states in ((TRIAL_M, pair.states_m), (TRIAL_F, pair.states_f)):
        if trial in trials:
            reads[trial] = _read_trial(trial, basket, states, seed_base, j, k, r, draws, circular_draws)
    both = int(np.count_nonzero((pair.states_m == STATE_HIGH) & (pair.states_f == STATE_HIGH)))
    if timings is not None:
        timings["state"] = timings.get("state", 0.0) + (t1 - t0)
        timings["trials"] = timings.get("trials", 0.0) + (time.perf_counter() - t1)
    return ReplicateResult(m=reads.get(TRIAL_M), f=reads.get(TRIAL_F), both_high_days=both if len(reads) == 2 else None)


# ---------------------------------------------------------------------------
# Parts of rule 14
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Part:
    """One part of rule 14: its key, its index k in the seeds, its scenario and its number of replicates."""

    key: str
    k: int
    title: str
    scenario: Scenario
    replicates: int


PARTS: tuple[Part, ...] = (
    Part(
        "a", 1, "(a) level, constant drift 0.5, state from a second set", Scenario(STATE_INDEPENDENT, sharpe=0.5), 1000
    ),
    Part(
        "b",
        2,
        "(b) level, drift regimes of plus and minus 1.0, state from a second set",
        Scenario(STATE_INDEPENDENT, drift=DRIFT_REGIMES, sharpe=REGIME_SHARPE),
        1000,
    ),
    Part(
        "c_m",
        3,
        "(c) planted 0.4% on trial M's HIGH days",
        Scenario(STATE_OWN, planted_on=TRIAL_M, planted_effect=PLANTED_EFFECT),
        200,
    ),
    Part(
        "c_f",
        4,
        "(c) planted 0.4% on the flag's HIGH days",
        Scenario(STATE_OWN, planted_on=TRIAL_F, planted_effect=PLANTED_EFFECT),
        200,
    ),
    Part("d0", 5, "(d) no information, Sharpe 0", Scenario(STATE_OWN, sharpe=0.0), 1000),
    Part("d05", 6, "(d) no information, Sharpe 0.5", Scenario(STATE_OWN, sharpe=0.5), 1000),
    Part("d10", 7, "(d) no information, Sharpe 1.0", Scenario(STATE_OWN, sharpe=1.0), 1000),
)


def _pct(values: Sequence[float]) -> dict[str, float]:
    p5, p50, p95 = (float(x) for x in np.percentile(np.asarray(values, dtype=np.float64), [5, 50, 95]))
    return {"p5": p5, "p50": p50, "p95": p95}


@dataclass(frozen=True)
class FinalRule:
    """A trial's final verdict rule after rule 14: plain, with the circular-shift condition, or struck."""

    circular_required: bool
    status: str

    @property
    def struck(self) -> bool:
        return self.status == STATE_STRUCK


def _final_flag(read: TrialRead, rule: FinalRule | None) -> bool:
    """The trial's pass under its final rule (plain when no final rule is given)."""
    return read.passes_circular if rule is not None and rule.circular_required else read.passes


def summarise(results: Sequence[ReplicateResult], rules: Mapping[str, FinalRule] | None = None) -> dict[str, Any]:
    """Counts and percentiles of a list of replicate results (rule 14, section 3 of the brief).

    Without `rules` every trial is read under the plain rule (the first run). With `rules` (the final rule of each
    trial, from `final_rules`) a trial's ``passes`` and the ``joint`` and ``both`` counts use that trial's own rule
    (its circular-shift pass when its rule is circular), and a struck trial's entry is None. ``passes_plain`` and
    ``passes_circular`` and ``joint_plain``, ``both_plain``, ``joint_circular``, ``both_circular`` keep both readings
    so a row can be re-tabulated.
    """
    summary: dict[str, Any] = {"replicates": len(results)}
    final: dict[str, FinalRule | None] = {t: (rules or {}).get(t) for t in (TRIAL_M, TRIAL_F)}
    for name, reads in ((TRIAL_M, [x.m for x in results]), (TRIAL_F, [x.f for x in results])):
        rule = final[name]
        if rule is not None and rule.struck:
            summary[name] = None
            continue
        valid = [x for x in reads if x is not None]
        if not valid:
            continue
        summary[name] = {
            "passes": sum(1 for x in valid if _final_flag(x, rule)),
            "passes_plain": sum(1 for x in valid if x.passes),
            "passes_circular": sum(1 for x in valid if x.passes_circular),
            "k": _pct([x.k for x in valid]),
            "high_share": _pct([x.high_days / EXPECTED_N for x in valid]),
            "changes": _pct([x.changes for x in valid]),
        }
    f_rule = final[TRIAL_F]
    if f_rule is not None and f_rule.struck:
        m_reads = [x.m for x in results if x.m is not None]
        if m_reads:
            summary["joint"] = sum(1 for m in m_reads if _final_flag(m, final[TRIAL_M]))
            summary["both"] = None
            summary["joint_note"] = "trial F is struck: JOINT equals trial M's count and BOTH is not defined"
        return summary
    both_reads = [(x.m, x.f) for x in results if x.m is not None and x.f is not None]
    if both_reads:
        m_rule = final[TRIAL_M]
        summary["joint"] = sum(1 for m, f in both_reads if _final_flag(m, m_rule) or _final_flag(f, f_rule))
        summary["both"] = sum(1 for m, f in both_reads if _final_flag(m, m_rule) and _final_flag(f, f_rule))
        summary["joint_plain"] = sum(1 for m, f in both_reads if m.passes or f.passes)
        summary["both_plain"] = sum(1 for m, f in both_reads if m.passes and f.passes)
        summary["joint_circular"] = sum(1 for m, f in both_reads if m.passes_circular or f.passes_circular)
        summary["both_circular"] = sum(1 for m, f in both_reads if m.passes_circular and f.passes_circular)
        both_days = [x.both_high_days for x in results if x.both_high_days is not None]
        summary["both_high_days"] = _pct(both_days)
    return summary


def replicate_record(key: str, r: int, result: ReplicateResult) -> dict[str, Any]:
    """One line of a replicates file: the part, the replicate number and every field of each trial's read."""
    return {
        "part": key,
        "r": r,
        "m": None if result.m is None else asdict(result.m),
        "f": None if result.f is None else asdict(result.f),
        "both_high_days": result.both_high_days,
    }


# ---------------------------------------------------------------------------
# The consequences of rule 14, as one pure function
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PartCounts:
    """A trial's pass counts in parts (a), (b) and (c)."""

    a: int
    b: int
    c: int


@dataclass(frozen=True)
class Consequences:
    """Rule 14's last paragraph: the lock and each trial."""

    lock: str
    trial_m: str
    trial_f: str
    reasons: tuple[str, ...]


def _misses_gate(counts: PartCounts) -> bool:
    return counts.a > LEVEL_GATE_MAX or counts.b > LEVEL_GATE_MAX or counts.c < PLANTED_GATE_MIN


def consequences(
    first_run_counts: Mapping[str, PartCounts],
    second_run_counts: Mapping[str, PartCounts] | None = None,
) -> Consequences:
    """Apply the gates of rule 14 to the first run's counts and, per trial, to a second run's counts.

    The level gates are one-sided: (a) and (b) miss only above 125 of 1,000, (c) misses below 140 of 200.
    CHOICE: when trial M's gates miss, the lock and both trials read "not registered" (neither trial is charged).
    """
    second = dict(second_run_counts or {})
    if set(first_run_counts) != {TRIAL_M, TRIAL_F}:
        raise ValueError("first_run_counts needs exactly the trials M and F")
    if not set(second) <= {TRIAL_M, TRIAL_F}:
        raise ValueError("second_run_counts may name only M and F")
    reasons: list[str] = []
    status: dict[str, str] = {}
    for trial in (TRIAL_M, TRIAL_F):
        first = first_run_counts[trial]
        if first.a > LEVEL_GATE_MAX or first.c < PLANTED_GATE_MIN:
            if trial in second:
                raise ValueError(f"trial {trial} missed (a) or (c) in the first run: no second run exists for it")
            status[trial] = "miss"
            reasons.append(f"trial {trial} misses (a) or (c) in the first run")
        elif first.b > LEVEL_GATE_MAX:
            if trial not in second:
                status[trial] = STATE_SECOND_RUN
                reasons.append(f"trial {trial}: (b) above {LEVEL_GATE_MAX}, the circular-shift condition applies")
            elif _misses_gate(second[trial]):
                status[trial] = "miss"
                reasons.append(f"trial {trial} misses a gate in the second run")
            else:
                status[trial] = STATE_REGISTERED_CIRCULAR
                reasons.append(f"trial {trial} meets every gate in the second run")
        else:
            if trial in second:
                raise ValueError(f"trial {trial}: (b) did not miss, no second run exists for it")
            status[trial] = STATE_REGISTERED
    if status[TRIAL_M] == "miss":
        return Consequences(STATE_NOT_REGISTERED, STATE_NOT_REGISTERED, STATE_NOT_REGISTERED, tuple(reasons))
    trial_f = STATE_STRUCK if status[TRIAL_F] == "miss" else status[TRIAL_F]
    pending = STATE_SECOND_RUN in (status[TRIAL_M], trial_f)
    lock = STATE_SECOND_RUN if pending else STATE_REGISTERED
    return Consequences(lock, status[TRIAL_M], trial_f, tuple(reasons))


def first_run_part_counts(summaries: Mapping[str, Mapping[str, Any]]) -> dict[str, PartCounts]:
    """Each trial's (a), (b) and (c) counts from the first run's part summaries."""
    return {
        TRIAL_M: PartCounts(
            summaries["a"][TRIAL_M]["passes"], summaries["b"][TRIAL_M]["passes"], summaries["c_m"][TRIAL_M]["passes"]
        ),
        TRIAL_F: PartCounts(
            summaries["a"][TRIAL_F]["passes"], summaries["b"][TRIAL_F]["passes"], summaries["c_f"][TRIAL_F]["passes"]
        ),
    }


# ---------------------------------------------------------------------------
# Running replicates
# ---------------------------------------------------------------------------


def _task(args: tuple[Any, ...]) -> ReplicateResult:
    scenario, seed_base, j, k, r, trials, draws, circular_draws = args
    return run_replicate(scenario, seed_base, j, k, r, trials=trials, draws=draws, circular_draws=circular_draws)


def run_part(
    part: Part,
    seed_base: int,
    j: int,
    workers: int,
    *,
    trials: Sequence[str] = (TRIAL_M, TRIAL_F),
    draws: int = DRAWS,
    circular_draws: int = CIRCULAR_DRAWS,
    scenario: Scenario | None = None,
    replicates: int | None = None,
) -> list[ReplicateResult]:
    """All replicates of one part, in the order of r. One worker runs in this process."""
    scn = part.scenario if scenario is None else scenario
    count = part.replicates if replicates is None else replicates
    tasks = [(scn, seed_base, j, part.k, r, tuple(trials), draws, circular_draws) for r in range(count)]
    if workers <= 1:
        return [_task(t) for t in tasks]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_task, tasks, chunksize=1))


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


TREE_ATTESTATION: str = "attested by environment"


def attested_head() -> str:
    """The commit of a registered command: HORIZON_GIT_HEAD (40 lowercase hex) with HORIZON_TREE_CLEAN equal to 1.

    The registered commands refuse (SystemExit) otherwise, before anything is written. The tree is not inspected here:
    the server wrapper attests it through the environment and the record says so.
    """
    head = os.environ.get("HORIZON_GIT_HEAD", "")
    # CHOICE: only a full 40-character lowercase SHA-1 is accepted as the attested commit.
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise SystemExit("HORIZON_GIT_HEAD must be the 40 lowercase hex characters of the commit")
    if os.environ.get("HORIZON_TREE_CLEAN") != "1":
        raise SystemExit("HORIZON_TREE_CLEAN must be 1: the registered commands run on a clean tree only")
    return head


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package_hashes() -> dict[str, str]:
    """sha256 of every horizon/v1/*.py file, by name."""
    return {p.name: _sha256(p) for p in sorted(Path(__file__).resolve().parent.glob("*.py"))}


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _publish(path: Path, text: str) -> None:
    """Write `text` to a temporary file in the folder, fsync it and publish it with a hard link (fails if it exists)."""
    # CHOICE: the temporary file is made by mkstemp (a fresh random name in the target's folder), so a stale file of an
    # earlier crash never blocks a publish, and it is removed in a finally. Its mode is set to 0o644, the usual mode of
    # a file made by open(), because mkstemp makes files readable by their owner only.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _dump(payload: Mapping[str, Any]) -> str:
    """The JSON text of a result file. Raises (TypeError) before anything is written when it cannot be serialised."""
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _write_new(path: Path, payload: Mapping[str, Any]) -> None:
    """Publish `payload` as JSON at `path` exclusively and atomically. Unserialisable payloads leave nothing."""
    _publish(path, _dump(payload))


def _provenance(head: str) -> dict[str, Any]:
    return {
        "commit": head,
        "tree": TREE_ATTESTATION,
        "synthetic_sha256": _sha256(Path(__file__).resolve()),
        "package_sha256": package_hashes(),
        "numpy": np.__version__,
        "pandas": pd.__version__,
    }


def _record_attempt(out: Path, command: str, provenance: Mapping[str, Any]) -> None:
    """Append one line to the attempts file, before the first replicate of a registered command."""
    attempt = {
        "time": _utc_now(),
        "command": command,
        "commit": provenance["commit"],
        "tree": provenance["tree"],
        "package_sha256": provenance["package_sha256"],
    }
    with open(out / ATTEMPTS_FILE, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(attempt, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _check_same_code(stored: Mapping[str, Any]) -> None:
    """Refuse (SystemExit) when any horizon/v1 file differs from the one the first run stored, naming the file."""
    before = stored.get("package_sha256")
    if not isinstance(before, dict):
        raise SystemExit(f"{RESULT_FILE} holds no package_sha256: the first run's code cannot be compared")
    now = package_hashes()
    differing = sorted(name for name in set(before) | set(now) if before.get(name) != now.get(name))
    if differing:
        raise SystemExit(f"horizon/v1 code differs from the first run in: {', '.join(differing)}")


def _check_same_libraries(stored: Mapping[str, Any]) -> None:
    """Refuse (SystemExit) when numpy or pandas differs from the first run's, naming the library and no version."""
    current = {"numpy": np.__version__, "pandas": pd.__version__}
    for library, version in current.items():
        before = stored.get(library)
        if not isinstance(before, str):
            raise SystemExit(f"{RESULT_FILE} holds no {library} version: the first run's libraries cannot be compared")
        if before != version:
            raise SystemExit(f"{library} differs from the first run: the registered commands need the same libraries")


def _fmt_pct(d: Mapping[str, float], scale: float = 1.0, digits: int = 1) -> str:
    return "/".join(f"{d[key] * scale:.{digits}f}" for key in ("p5", "p50", "p95"))


def format_table(
    summaries: Mapping[str, Mapping[str, Any]], titles: Mapping[str, str], heading: str | None = None
) -> str:
    """A plain-text table of passes, circular passes, JOINT, both and the percentiles of K, share and changes.

    `heading`, when given, is the first line (the second run says that its passes are the circular-shift ones).
    """
    lines = [] if heading is None else [heading]
    lines += [
        f"{'part':<6}{'trial':<6}{'passes':>7}{'circ':>6}{'joint':>7}{'both':>6}  "
        f"{'K p5/50/95':<14}{'HIGH % p5/50/95':<20}{'changes p5/50/95':<18}"
    ]
    for key, summary in summaries.items():
        for trial in (TRIAL_M, TRIAL_F):
            if trial not in summary:
                continue
            t = summary[trial]
            joint = summary.get("joint")
            both = summary.get("both")
            joint_text = "-" if joint is None else str(joint)
            both_text = "-" if both is None else str(both)
            if t is None:
                lines.append(f"{key:<6}{trial:<6}{'-':>7}{'-':>6}{joint_text:>7}{both_text:>6}  struck")
                continue
            lines.append(
                f"{key:<6}{trial:<6}{t['passes']:>7}{t['passes_circular']:>6}{joint_text:>7}{both_text:>6}  "
                f"{_fmt_pct(t['k'], 1.0, 0):<14}{_fmt_pct(t['high_share'], 100.0, 1):<20}"
                f"{_fmt_pct(t['changes'], 1.0, 0):<18}"
            )
        lines.append(f"      {titles.get(key, '')} ({summary['replicates']} replicates)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _log(message: str) -> None:
    print(f"[{_utc_now()}] {message}", file=sys.stderr, flush=True)


def _read_first_run(out: Path) -> dict[str, Any]:
    result_path = out / RESULT_FILE
    if not result_path.exists():
        raise SystemExit(f"{result_path} is absent: no first run exists")
    loaded: dict[str, Any] = json.loads(result_path.read_text(encoding="utf-8"))
    return loaded


def dry_run(out: Path, workers: int) -> dict[str, Any]:
    """The seven parts of the first run, run once (rule 14).

    Refuses when `dry_run_result.json` or `dry_run_replicates.jsonl` exists. Writes the replicates file FIRST and the
    result file second, each by exclusive atomic creation. A crash between the two writes needs a manual removal of
    the replicates file that the research lead logs.
    """
    head = attested_head()
    result_path = out / RESULT_FILE
    replicates_path = out / DRY_RUN_REPLICATES_FILE
    for path in (result_path, replicates_path):  # CHOICE: either file blocks a second dry run
        if path.exists():
            raise SystemExit(f"{path} exists: the dry run is run once (rule 14)")
    out.mkdir(parents=True, exist_ok=True)
    provenance = _provenance(head)
    _record_attempt(out, "dry-run", provenance)
    summaries: dict[str, dict[str, Any]] = {}
    lines: list[str] = []
    for part in PARTS:
        _log(f"part {part.key}: {part.replicates} replicates")
        results = run_part(part, DRY_RUN_SEED, 1, workers)
        summaries[part.key] = summarise(results)
        lines.extend(json.dumps(replicate_record(part.key, r, x), sort_keys=True) + "\n" for r, x in enumerate(results))
    replicates_text = "".join(lines)
    outcome = consequences(first_run_part_counts(summaries))
    payload = {
        "seed": DRY_RUN_SEED,
        "run": 1,
        "finished": _utc_now(),
        "parts": summaries,
        "first_run_counts": {t: asdict(c) for t, c in first_run_part_counts(summaries).items()},
        "consequences": asdict(outcome),
        "replicates_file": DRY_RUN_REPLICATES_FILE,
        "replicates_sha256": hashlib.sha256(replicates_text.encode("utf-8")).hexdigest(),
        **provenance,
    }
    payload_text = _dump(payload)  # both texts exist before either file is published
    _publish(replicates_path, replicates_text)
    _publish(result_path, payload_text)
    print(format_table(summaries, {p.key: p.title for p in PARTS}))
    print(json.dumps(payload["consequences"], indent=2, sort_keys=True))
    return payload


def second_run(out: Path, trial: str, workers: int) -> dict[str, Any]:
    """Parts (a), (b) and the trial's (c) once more with `j = 2` and the circular condition (rule 14).

    The counts are those of the circular-shift pass flag. JOINT under each trial's final rule is the business of
    `power`, which reads the result of this run through `final_rules`.
    """
    head = attested_head()
    if trial not in (TRIAL_M, TRIAL_F):
        raise SystemExit("trial must be M or F")
    first = _read_first_run(out)
    _check_same_code(first)
    _check_same_libraries(first)
    state = first["consequences"]["trial_m" if trial == TRIAL_M else "trial_f"]
    if state != STATE_SECOND_RUN:
        raise SystemExit(f"trial {trial} reads {state!r} in the first run, not {STATE_SECOND_RUN!r}")
    target = out / f"second_run_{trial}.json"
    if target.exists():
        raise SystemExit(f"{target} exists: there is no third run")
    first_counts = {t: PartCounts(**first["first_run_counts"][t]) for t in (TRIAL_M, TRIAL_F)}
    other = TRIAL_F if trial == TRIAL_M else TRIAL_M
    other_path = out / f"second_run_{other}.json"
    other_counts: dict[str, PartCounts] = {}
    if other_path.exists():
        other_counts[other] = PartCounts(**json.loads(other_path.read_text(encoding="utf-8"))["counts"])
    try:
        standing = consequences(first_counts, other_counts)
    except ValueError as err:
        raise SystemExit(f"the first and second runs are inconsistent: {err}") from err
    # CHOICE: a second run is refused once the lock cannot register (the other trial's second run missed a gate and
    # trial M's miss fails the lock), because it could not change the outcome of the lock and would spend a run.
    if standing.lock == STATE_NOT_REGISTERED:
        raise SystemExit(f"the lock already reads {STATE_NOT_REGISTERED!r}: no second run for trial {trial}")
    if (standing.trial_m if trial == TRIAL_M else standing.trial_f) == STATE_STRUCK:
        raise SystemExit(f"trial {trial} already reads {STATE_STRUCK!r}: no second run for it")
    provenance = _provenance(head)
    _record_attempt(out, f"second-run {trial}", provenance)
    c_key = "c_m" if trial == TRIAL_M else "c_f"
    by_key = {p.key: p for p in PARTS}
    summaries: dict[str, dict[str, Any]] = {}
    circular_rule = {trial: FinalRule(True, STATE_REGISTERED_CIRCULAR)}  # the second run's passes are the gated ones
    for key in ("a", "b", c_key):
        part = by_key[key]
        _log(f"second run, trial {trial}, part {key}: {part.replicates} replicates")
        summaries[key] = summarise(run_part(part, DRY_RUN_SEED, 2, workers, trials=(trial,)), circular_rule)
    counts = PartCounts(
        summaries["a"][trial]["passes_circular"],
        summaries["b"][trial]["passes_circular"],
        summaries[c_key][trial]["passes_circular"],
    )
    outcome = consequences(first_counts, {**other_counts, trial: counts})
    payload = {
        "seed": DRY_RUN_SEED,
        "run": 2,
        "trial": trial,
        "finished": _utc_now(),
        "parts": summaries,
        "counts": asdict(counts),
        "consequences": asdict(outcome),
        **provenance,
    }
    _write_new(target, payload)
    print(format_table(summaries, {p.key: p.title for p in PARTS}, heading="circular-shift condition counted"))
    print(json.dumps(payload["consequences"], indent=2, sort_keys=True))
    return payload


def final_rules(out: Path) -> dict[str, FinalRule]:
    """Each trial's final verdict rule from `dry_run_result.json` and every `second_run_<trial>.json` of the folder.

    Calls `consequences` on the first run's counts and the second runs' counts: "registered" is the plain rule,
    "registered with the circular-shift condition" the circular one, and "struck" (trial F) is not computed.
    Refuses (SystemExit) when the first run is absent, when the lock reads "not registered" and when a trial still
    reads "second run needed".
    """
    first = _read_first_run(out)
    first_counts = {t: PartCounts(**first["first_run_counts"][t]) for t in (TRIAL_M, TRIAL_F)}
    second_counts: dict[str, PartCounts] = {}
    for trial in (TRIAL_M, TRIAL_F):
        path = out / f"second_run_{trial}.json"
        if path.exists():
            second_counts[trial] = PartCounts(**json.loads(path.read_text(encoding="utf-8"))["counts"])
    try:
        outcome = consequences(first_counts, second_counts)
    except ValueError as err:
        raise SystemExit(f"the first and second runs are inconsistent: {err}") from err
    if outcome.lock == STATE_NOT_REGISTERED:
        raise SystemExit("the lock reads 'not registered': there is no final rule and no power table")
    rules: dict[str, FinalRule] = {}
    for trial, status in ((TRIAL_M, outcome.trial_m), (TRIAL_F, outcome.trial_f)):
        if status == STATE_SECOND_RUN:
            raise SystemExit(f"trial {trial} still reads 'second run needed': run its second run first")
        if status == STATE_REGISTERED:
            rules[trial] = FinalRule(False, STATE_REGISTERED)
        elif status == STATE_REGISTERED_CIRCULAR:
            rules[trial] = FinalRule(True, STATE_REGISTERED_CIRCULAR)
        elif status == STATE_STRUCK and trial == TRIAL_F:
            rules[trial] = FinalRule(False, STATE_STRUCK)
        else:
            raise SystemExit(f"trial {trial} reads {status!r}: there is no final rule")
    return rules


POWER_ROWS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("state independent, drift Sharpe 0.5", {"state_source": STATE_INDEPENDENT, "sharpe": 0.5}),
    ("state independent, no drift", {"state_source": STATE_INDEPENDENT, "sharpe": 0.0}),
    ("state from the stream's set, no drift", {"state_source": STATE_OWN, "sharpe": 0.0}),
    ("state from the stream's set, drift Sharpe 0.5", {"state_source": STATE_OWN, "sharpe": 0.5}),
    ("state from the stream's set, drift Sharpe 1.0", {"state_source": STATE_OWN, "sharpe": 1.0}),
    ("state from the stream's set, drift Sharpe -0.5", {"state_source": STATE_OWN, "sharpe": -0.5}),
    (
        "state from the stream's set, drift proportional to volatility",
        {"state_source": STATE_OWN, "drift": DRIFT_VOLATILITY, "sharpe": 0.5},
    ),
    (
        "state from the stream's set, drift proportional to variance",
        {"state_source": STATE_OWN, "drift": DRIFT_VARIANCE, "sharpe": 0.5},
    ),
    (
        "HIGH days 0.2% a day worse, trial M's days",
        {"state_source": STATE_OWN, "planted_on": TRIAL_M, "planted_effect": 0.002},
    ),
    (
        "HIGH days 0.2% a day worse, the flag's days",
        {"state_source": STATE_OWN, "planted_on": TRIAL_F, "planted_effect": 0.002},
    ),
    (
        "HIGH days 0.4% a day worse, trial M's days",
        {"state_source": STATE_OWN, "planted_on": TRIAL_M, "planted_effect": 0.004},
    ),
    (
        "HIGH days 0.4% a day worse, the flag's days",
        {"state_source": STATE_OWN, "planted_on": TRIAL_F, "planted_effect": 0.004},
    ),
    (
        "drift Sharpe 0.5 and 0.2% a day worse, trial M's days",
        {"state_source": STATE_OWN, "sharpe": 0.5, "planted_on": TRIAL_M, "planted_effect": 0.002},
    ),
    (
        "drift Sharpe 0.5 and 0.2% a day worse, the flag's days",
        {"state_source": STATE_OWN, "sharpe": 0.5, "planted_on": TRIAL_F, "planted_effect": 0.002},
    ),
)
POWER_RHOS: tuple[float, ...] = (RHO_BASE, 0.60, 0.30)
POWER_REPLICATES: int = 1_000


def power_parts() -> list[tuple[Part, str]]:
    """One part per power row and rho, with k counting from 1 over the rows of the base rho first."""
    out: list[tuple[Part, str]] = []
    k = 0
    for rho in POWER_RHOS:
        for name, kwargs in POWER_ROWS:
            k += 1
            scenario = Scenario(rho=rho, **kwargs)
            title = f"rho {rho:.2f}: {name}"
            out.append((Part(f"p{k}", k, title, scenario, POWER_REPLICATES), title))
    return out


ROW_DEFINITIONS: dict[str, str] = {
    "passes": "replicates in which the trial passes under its own final rule (circular-shift pass when circular)",
    "passes_plain": "replicates in which the trial's p is at most 0.10 and rule 11 holds, whatever its final rule",
    "passes_circular": "the same with the circular-shift p also at most 0.10",
    "joint": "replicates in which at least one trial passes under its own final rule (M's count when F is struck)",
    "both": "replicates in which both trials pass under their own final rules (null when F is struck)",
}


def power(out: Path, workers: int) -> dict[str, Any]:
    """The power table of the POWER block, base setting and rho 0.60 and 0.30, from POWER_SEED. Refuses to overwrite.

    Runs after the dry run: each trial is read under its FINAL rule (`final_rules`), and JOINT and BOTH use those
    per-trial flags. A struck trial F is not computed (its columns hold null) and JOINT equals trial M's count.
    Writes `power_replicates.jsonl` first and `power_result.json` second, each by exclusive atomic creation.
    """
    head = attested_head()
    target = out / POWER_FILE
    replicates_path = out / POWER_REPLICATES_FILE
    for path in (target, replicates_path):
        if path.exists():
            raise SystemExit(f"{path} exists")
    rules = final_rules(out)
    # CHOICE: the code check compares with the first run's stored hashes only (the second runs passed the same check).
    first = _read_first_run(out)
    _check_same_code(first)
    _check_same_libraries(first)
    # CHOICE: a struck trial F is not run at all in the power table, so its columns hold null and JOINT is M's count.
    trials = tuple(t for t in (TRIAL_M, TRIAL_F) if not rules[t].struck)
    provenance = _provenance(head)
    _record_attempt(out, "power", provenance)
    summaries: dict[str, dict[str, Any]] = {}
    titles: dict[str, str] = {}
    lines: list[str] = []
    for part, title in power_parts():
        _log(f"power row {part.key}: {title}")
        results = run_part(part, POWER_SEED, 1, workers, trials=trials)
        summaries[part.key] = summarise(results, rules)
        titles[part.key] = title
        lines.extend(json.dumps(replicate_record(part.key, r, x), sort_keys=True) + "\n" for r, x in enumerate(results))
    # CHOICE: the power table also keeps one line per replicate (`power_replicates.jsonl`, written before the result)
    # so a row can be re-tabulated under another rule; the text names no such file.
    replicates_text = "".join(lines)
    payload = {
        "seed": POWER_SEED,
        "run": 1,
        "finished": _utc_now(),
        "titles": titles,
        "final_rules": {t: asdict(rule) for t, rule in rules.items()},
        "row_definitions": ROW_DEFINITIONS,
        "rows": summaries,
        "replicates_file": POWER_REPLICATES_FILE,
        "replicates_sha256": hashlib.sha256(replicates_text.encode("utf-8")).hexdigest(),
        **provenance,
    }
    payload_text = _dump(payload)  # both texts exist before either file is published
    _publish(replicates_path, replicates_text)
    _publish(target, payload_text)
    print(format_table(summaries, titles))
    return payload


def smoke(part_index: int, replicates: int, base_seed: int) -> dict[str, Any]:
    """Any part at a small size, in this process, with a base seed that is neither registered seed. Writes nothing."""
    if base_seed in (DRY_RUN_SEED, POWER_SEED):
        raise SystemExit("smoke refuses the registered seeds of the dry run and the power table")
    if replicates < 1:
        raise SystemExit("replicates must be at least 1")
    if replicates > SMOKE_MAX_REPLICATES:
        raise SystemExit(f"smoke runs at most {SMOKE_MAX_REPLICATES} replicates")
    by_index = {p.k: p for p in PARTS}
    if part_index not in by_index:
        raise SystemExit(f"part must be one of {sorted(by_index)}")
    part = by_index[part_index]
    timings: dict[str, float] = {}
    started = time.perf_counter()
    results = [run_replicate(part.scenario, base_seed, 1, part.k, r, timings=timings) for r in range(replicates)]
    elapsed = time.perf_counter() - started
    summary = summarise(results)
    print(format_table({part.key: summary}, {part.key: part.title}))
    per = elapsed / replicates
    print(
        f"seconds per replicate: {per:.2f} (state part {timings['state'] / replicates:.2f}, "
        f"trials part {timings['trials'] / replicates:.2f}) over {replicates} replicates of part {part.key}"
    )
    return {"summary": summary, "seconds_per_replicate": per, "timings": timings}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m horizon.v1.synthetic", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_dry = sub.add_parser("dry-run", help="the seven parts of the first run of rule 14")
    p_dry.add_argument("--out", type=Path, required=True)
    p_dry.add_argument("--workers", type=int, default=1)
    p_second = sub.add_parser("second-run", help="parts (a), (b) and the trial's (c) with j = 2")
    p_second.add_argument("--out", type=Path, required=True)
    p_second.add_argument("--trial", choices=(TRIAL_M, TRIAL_F), required=True)
    p_second.add_argument("--workers", type=int, default=1)
    p_power = sub.add_parser("power", help="the power table of the POWER block")
    p_power.add_argument("--out", type=Path, required=True)
    p_power.add_argument("--workers", type=int, default=1)
    p_smoke = sub.add_parser("smoke", help="a small size for tests and timing, writes nothing")
    p_smoke.add_argument("--replicates", type=int, required=True)
    p_smoke.add_argument("--base-seed", type=int, required=True)
    p_smoke.add_argument("--part", type=int, default=1, help="part index k, 1 to 7")
    args = parser.parse_args(argv)
    if args.command == "dry-run":
        dry_run(args.out, args.workers)
    elif args.command == "second-run":
        second_run(args.out, args.trial, args.workers)
    elif args.command == "power":
        power(args.out, args.workers)
    else:
        smoke(args.part, args.replicates, args.base_seed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
