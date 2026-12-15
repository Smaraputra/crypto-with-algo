"""The synthetic check of study DR2: panels, the fit of the planted relation, the readings and the verdict.

SANDBOX, exploration on synthetic data, no claim, no market data read, nothing charged, not a ledger trial.

The specification is "The generator", "Setting beta", "Reading the panels" and "The run" of build brief 49c (draft 2),
which holds the part of the study brief DR2 (draft 4, with its errata) that asks for this check. The check reads no
pull, no export and no file besides its own sources, and writes only into the folder given by `--out`:

    python -m sandbox.calibrate_dr2 --out DIR
    python -m sandbox.calibrate_dr2 --probe --out DIR

The first runs the registered check and exits 0 on PASS, 1 on FAIL, 3 on GENERATOR NOT CALIBRATED (a generator whose
fitted relation misses the band of the brief says nothing about the study's machinery) and 4 on EMPTY BOOK (a cell
that never held a coin-bar can never show a PASS, so it cannot be read as a null result). The second is a timing run
on a panel from the probe seed that touches no registered draw and writes seconds only. A refused folder exits 2.

Every panel is read with the study's own functions of `sandbox.studies.dr2_depth_fade_banded`, which draw the intervals
from the study's own bootstrap seed. This module never names that seed. Every generator of this module is
`np.random.default_rng([seed, stream, panel])`, a list of three whole numbers and never arithmetic on a seed.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import depth
from sandbox.bars import BAR_COLUMNS
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import dr2_depth_fade_banded as dr2

CHECK_SEED = 20270252
PROBE_SEED = 44950
DAYS = 730
BARS_PER_DAY = 6
SIGMA = 0.016  # standard deviation of a 4h log return: DR1's hourly 0.008 times 2
PHI_1 = 0.90**4  # 4h persistence of the level 1 latent: DR1's hourly 0.90 to the fourth power
PHI_U = 0.97**4  # 4h persistence of the second latent: DR1's hourly 0.97 to the fourth power
MIX_1, MIX_U = 0.6, 0.8  # level 5 latent = 0.6 * level 1 latent + 0.8 * second latent
FUNDING_MEAN, FUNDING_SD = 0.0001, 0.0002  # per 8-hour settlement
START_PRICE = 100.0
STREAM_NULL, STREAM_PLANTED, STREAM_FIT, STREAM_VALIDATE = 0, 1, 2, 3
N_NULL, N_PLANTED, N_FIT, N_VALIDATE = 200, 20, 60, 100
TARGET_SHARPE = 3.0
FIT_TOLERANCE = 0.02
VALIDATE_LOW, VALIDATE_HIGH = 2.7, 3.3
BETA_FIRST = 0.001
MAX_EVALUATIONS = 8
PLANT_LAG_BARS = 2
BAR_MS = 14_400_000
DAY_MS = 86_400_000
FUNDING_STEP_MS = 28_800_000
SLOT_OFFSET_MS = 14_100_000  # the depth slot of a bar starts 5 minutes before the bar's close
PLANTED_CELL = "dr2-l1-b25"
PLANTED_LEVEL, PLANTED_BAND = 1, 0.25  # the level and the trading band of PLANTED_CELL
PROGRESS_EVERY = 20

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_NOT_CALIBRATED = "GENERATOR NOT CALIBRATED"
VERDICT_EMPTY_BOOK = "EMPTY BOOK"
EXIT_CODES = {VERDICT_PASS: 0, VERDICT_FAIL: 1, VERDICT_NOT_CALIBRATED: 3, VERDICT_EMPTY_BOOK: 4}
EXIT_REFUSED = 2

CHECK_FILE = "dr2-check.json"
PROBE_FILE = "dr2-probe.json"
MARK = "SANDBOX, exploration, no claim. DR2 synthetic check, read first and alone by the research lead."
PROBE_MARK = "SANDBOX, exploration, no claim. DR2 synthetic check, timing run, seconds only."

RESULT_KEYS = (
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

__all__ = [
    "CHECK_SEED",
    "PROBE_SEED",
    "RESULT_KEYS",
    "CheckError",
    "FitResult",
    "SynthPanel",
    "constants",
    "exit_code",
    "fit_beta",
    "generator_calibrated",
    "main",
    "make_panel",
    "max_null_pass",
    "min_planted_pass",
    "pooled_sharpe",
    "read_panel",
    "run_check",
    "run_probe",
    "sharpe_of",
    "verdict",
]


class CheckError(ValueError):
    """A refusal of the command line, such as an output folder that is not empty."""


# 1. The panel (pure)


@dataclass(frozen=True, eq=False)
class SynthPanel:
    """One synthetic panel of ten coins with 4h bars, funding rows and depth slots.

    `eps`, `x1` and `x5` are the (bars, coins) arrays of the price noise and of the two readings, kept so that a test
    can rebuild the prices from them. The planted signal of a bar is `(x1 + x5) / 2`.
    """

    seed: int
    stream: int
    panel: int
    beta: float
    days: int
    symbols: tuple[str, ...]
    eps: np.ndarray
    x1: np.ndarray
    x5: np.ndarray
    frames_4h: dict[str, pd.DataFrame]
    funding: dict[str, pd.DataFrame]
    slots: dict[str, depth.CoinSlots]

    @property
    def end_ms(self) -> int:
        return dr1.FIRST_OPEN_MS + self.days * DAY_MS


def _latent(first: np.ndarray, noise: np.ndarray, phi: float) -> np.ndarray:
    """Copied from `sandbox.calibrate_dr1` word for word, with this module's constants.

    An AR(1) latent per coin with unit variance: row 0 is `first`, then `phi * last + sqrt(1 - phi**2) * noise`.
    """
    out = np.empty_like(noise)
    out[0] = first
    scale = math.sqrt(1.0 - phi**2)
    for h in range(1, noise.shape[0]):
        out[h] = phi * out[h - 1] + scale * noise[h]
    return out


def _bar_frame(open_time: np.ndarray, opens: np.ndarray, closes: np.ndarray) -> pd.DataFrame:
    """Copied from `sandbox.calibrate_dr1` word for word: a bar frame with the columns of `BAR_COLUMNS`."""
    return pd.DataFrame(
        {
            "openTime": open_time,
            "open": np.ascontiguousarray(opens),
            "high": np.maximum(opens, closes),
            "low": np.minimum(opens, closes),
            "close": np.ascontiguousarray(closes),
            "volume": np.ones(opens.size),
            "quoteVolume": np.ones(opens.size),
            "trades": np.ones(opens.size),
            "takerBuyVolume": np.ones(opens.size),
        },
        columns=list(BAR_COLUMNS),
    )


def make_panel(seed: int, stream: int, panel: int, beta: float, days: int = DAYS) -> SynthPanel:
    """The synthetic panel of `(seed, stream, panel)` with the planted relation of size `beta`.

    The draws come from one generator in a fixed order, each in one call, and none depends on `beta`: the readings, the
    noise and the funding of two panels of one `(seed, stream, panel)` are equal at any two values of `beta`.

    The return of bar k is `SIGMA * eps[k] - SIGMA**2 / 2` and, for k of 2 or more, less `beta * signal[k - 2]`. Bar k
    opens at c, bar k - 1 closes at c and bar k - 2 is the bar that closed at c - 4h, so the return of the bar that
    opens at c depends on the planted reading of the bar that closed at c - 4h (DR2's lag 1, errata build note 3). Bars
    0 and 1 carry no planted term. The sign makes a high reading a low later return, so the fade earns it.
    """
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise ValueError("days must be a positive integer")
    if not math.isfinite(float(beta)):
        raise ValueError("beta must be finite")
    symbols = dr1.COINS
    n = len(symbols)
    bars = days * BARS_PER_DAY
    n_funding = days * 3 + 1
    rng = np.random.default_rng([seed, stream, panel])

    z0 = rng.standard_normal(n)
    eta = rng.standard_normal((bars, n))
    u0 = rng.standard_normal(n)
    nu = rng.standard_normal((bars, n))
    eps = rng.standard_normal((bars, n))
    fr = rng.standard_normal((n_funding, n))

    z = _latent(z0, eta, PHI_1)
    u = _latent(u0, nu, PHI_U)
    x1 = np.tanh(z)
    x5 = np.tanh(MIX_1 * z + MIX_U * u)
    signal = (x1 + x5) / 2.0

    log_return = SIGMA * eps - SIGMA**2 / 2.0
    log_return[PLANT_LAG_BARS:] = log_return[PLANT_LAG_BARS:] - beta * signal[:-PLANT_LAG_BARS]
    factors = np.exp(log_return)
    path = np.empty((bars + 1, n), dtype=np.float64)
    path[0] = START_PRICE
    for k in range(bars):
        path[k + 1] = path[k] * factors[k]
    opens = path[:bars]
    closes = path[1:]

    first_open = dr1.FIRST_OPEN_MS
    open_time = first_open + np.arange(bars, dtype=np.int64) * BAR_MS
    slot_start = open_time + SLOT_OFFSET_MS
    funding_time = first_open + np.arange(n_funding, dtype=np.int64) * FUNDING_STEP_MS
    ones = np.ones(bars, dtype=np.int64)
    frames: dict[str, pd.DataFrame] = {}
    funding: dict[str, pd.DataFrame] = {}
    slots: dict[str, depth.CoinSlots] = {}
    for i, symbol in enumerate(symbols):
        frames[symbol] = _bar_frame(open_time, opens[:, i], closes[:, i])
        funding[symbol] = pd.DataFrame(
            {
                "time": funding_time,
                "rate": FUNDING_MEAN + FUNDING_SD * fr[:, i],
                "intervalHours": np.full(n_funding, 8.0),
            }
        )
        slots[symbol] = depth.CoinSlots(
            start=slot_start,
            snapshots=ones,
            value={1: np.ascontiguousarray(x1[:, i]), 5: np.ascontiguousarray(x5[:, i])},
            kept={1: ones, 5: ones},
        )
    return SynthPanel(
        seed=seed,
        stream=stream,
        panel=panel,
        beta=float(beta),
        days=days,
        symbols=tuple(symbols),
        eps=eps,
        x1=x1,
        x5=x5,
        frames_4h=frames,
        funding=funding,
        slots=slots,
    )


# 2. Setting beta


def sharpe_of(net: np.ndarray) -> float:
    """Copied from `sandbox.calibrate_dr1` word for word.

    Mean over standard deviation (`ddof=1`) of a daily series, times the square root of 365. NaN when undefined.
    """
    arr = np.asarray(net, dtype=np.float64)
    if arr.size < 2:
        return math.nan
    deviation = float(np.std(arr, ddof=1))
    if not math.isfinite(deviation) or deviation == 0.0:
        return math.nan
    return float(np.mean(arr)) / deviation * math.sqrt(365.0)


def pooled_sharpe(
    beta: float,
    stream: int,
    n_panels: int,
    *,
    seed: int,
    days: int = DAYS,
    on_panel: Callable[[int], None] | None = None,
) -> float:
    """The pooled Sharpe of the daily net of cell `dr2-l1-b25` over panels 0 to `n_panels - 1` of `stream`.

    All days of all panels go into one array, in panel order. No interval is drawn here. `on_panel` is told the number
    of panels done.

    # CHOICE: `seed` is a required keyword argument, so that no helper of this module carries a default seed. The brief
    # names the signature `pooled_sharpe(beta, stream, n_panels, *, seed, days=DAYS, on_panel=None)` and the registered
    # run passes `CHECK_SEED`.
    """
    parts: list[np.ndarray] = []
    for index in range(n_panels):
        synth = make_panel(seed, stream, index, beta, days)
        panel = dr1.build_panel(synth.frames_4h, BAR_MS, dr1.FIRST_OPEN_MS, synth.end_ms)
        _readings, z = dr2.level_z(PLANTED_LEVEL, panel, synth.slots)
        built = dr2.cell_series(z, PLANTED_BAND, panel, synth.funding)
        parts.append(built.daily.net)
        if on_panel is not None:
            on_panel(index + 1)
    if not parts:
        return math.nan
    return sharpe_of(np.concatenate(parts))


@dataclass(frozen=True)
class FitResult:
    """The fit of beta: whether it succeeded, the beta it ended on and every evaluation as (beta, Sharpe)."""

    fitted: bool
    beta: float | None
    evaluations: tuple[tuple[float, float], ...]


def fit_beta(evaluate: Callable[[float], float]) -> FitResult:
    """Copied from `sandbox.calibrate_dr1` word for word, with this module's constants.

    Secant search for the beta whose pooled Sharpe is `TARGET_SHARPE`, within `FIT_TOLERANCE`.

    The first evaluation is at beta 0.0, the second at `BETA_FIRST`, then each step is the secant step
    `b_next = b_k + (TARGET - S_k) * (b_k - b_prev) / (S_k - S_prev)`. The search stops at the first evaluation within
    the tolerance and returns that beta. It gives up with `fitted` False after `MAX_EVALUATIONS` evaluations, on a step
    where `S_k == S_prev`, or on a next beta that is not finite or not above zero.

    # CHOICE: a Sharpe that is not finite (a flat daily series) also gives up, since no secant step is defined.
    """
    evaluations: list[tuple[float, float]] = []
    previous: tuple[float, float] | None = None
    beta = 0.0
    while True:
        sharpe = float(evaluate(beta))
        evaluations.append((beta, sharpe))
        if math.isfinite(sharpe) and abs(sharpe - TARGET_SHARPE) <= FIT_TOLERANCE:
            return FitResult(True, beta, tuple(evaluations))
        if not math.isfinite(sharpe) or len(evaluations) >= MAX_EVALUATIONS:
            return FitResult(False, None, tuple(evaluations))
        if previous is None:
            step = BETA_FIRST
        else:
            if sharpe == previous[1]:
                return FitResult(False, None, tuple(evaluations))
            step = beta + (TARGET_SHARPE - sharpe) * (beta - previous[0]) / (sharpe - previous[1])
            if not math.isfinite(step) or step <= 0.0:
                return FitResult(False, None, tuple(evaluations))
        previous = (beta, sharpe)
        beta = step


def generator_calibrated(fit: FitResult, validation_sharpe: float | None) -> bool:
    """Copied from `sandbox.calibrate_dr1` word for word, with this module's constants.

    True when the fit succeeded and the validation Sharpe lies in `VALIDATE_LOW` to `VALIDATE_HIGH`.
    """
    if not fit.fitted or validation_sharpe is None or not math.isfinite(validation_sharpe):
        return False
    return VALIDATE_LOW <= validation_sharpe <= VALIDATE_HIGH


# 3. The verdict (pure)


def max_null_pass(n_null: int) -> int:
    """Copied from `sandbox.calibrate_dr1` word for word: 5 percent of the null panels, rounded down, 10 of 200."""
    return n_null * 5 // 100


def min_planted_pass(n_planted: int) -> int:
    """Copied from `sandbox.calibrate_dr1` word for word: 80 percent of the planted panels, rounded up, 16 of 20."""
    return -(-n_planted * 4 // 5)


def verdict(
    null_pass_a: int,
    null_pass_b: int,
    null_empty: int,
    calibrated: bool,
    planted_pass: int | None,
    planted_empty: int,
    n_null: int,
    n_planted: int,
) -> str:
    """The first line that applies (RULING 1 of build brief 49c).

    FAIL on a loose null reading, EMPTY BOOK when a cell of a null panel held no coin-bar, GENERATOR NOT CALIBRATED,
    EMPTY BOOK when a cell of a planted panel held no coin-bar, FAIL on a weak planted reading, else PASS. EMPTY BOOK
    can only stop the study and never turns a FAIL into a PASS. `null_empty` and `planted_empty` count cells.

    # CHOICE: the brief names the order and not the signature. The two empty counts come in separately because the
    # order puts the null one before the calibration line and the planted one after it.
    """
    limit = max_null_pass(n_null)
    if null_pass_a > limit or null_pass_b > limit:
        return VERDICT_FAIL
    if null_empty > 0:
        return VERDICT_EMPTY_BOOK
    if not calibrated:
        return VERDICT_NOT_CALIBRATED
    if planted_pass is None:
        raise ValueError("a calibrated generator needs the planted count")
    if planted_empty > 0:
        return VERDICT_EMPTY_BOOK
    if planted_pass < min_planted_pass(n_planted):
        return VERDICT_FAIL
    return VERDICT_PASS


def exit_code(verdict_text: str) -> int:
    """Copied from `sandbox.calibrate_dr1` word for word, with this module's `EXIT_CODES`: 0 PASS, 1 FAIL, 3, 4."""
    return EXIT_CODES[verdict_text]


# 4. Reading a panel


def _finite_or_none(value: object) -> float | None:
    """Copied from `sandbox.calibrate_dr1` word for word."""
    if value is None:
        return None
    number = float(value)  # type: ignore[arg-type]
    return number if math.isfinite(number) else None


def _scored(scored: Any) -> dict[str, float | None]:
    return {
        "point": _finite_or_none(scored.point),
        "low": _finite_or_none(scored.low),
        "high": _finite_or_none(scored.high),
    }


def read_panel(
    synth: SynthPanel, *, zero_cost: bool = False, resamples: int = dr2.RESAMPLES
) -> dict[str, dict[str, Any]]:
    """The four cells of the study read on one synthetic panel, by cell id.

    Reading A is the study's `level_z` once per level and its `run_cell` with `verify_r4=False`. Each entry holds
    `outcome`, `net` and `netFree` (each `point`, `low`, `high`), `days`, `uncoveredShare`, `noZShare`, `heldCoinBars`
    (the entries of `book.weights` that are not 0, build note 5) and `fills` (the True entries of `book.fills`).

    With `zero_cost` the entry also holds reading B under `zeroCost`: with every cost at zero the book's positions are
    the same (capital is fixed at 1 and no cost enters a decision), so the daily net equals the daily gross of reading A
    and the daily net free equals its free. Reading B is therefore the study's `score_series` of those two series and
    `cell_outcome` with reading A's uncovered share, days and share without a z. A test proves the identity by running
    the book again with every cost off.

    # CHOICE: `zero_cost` and `resamples` are keyword options of mine. The brief names `read_panel(synth, *,
    # zero_cost=False, resamples=RESAMPLES)` and the registered run passes `zero_cost=True` for null panels only and
    # the study's own `RESAMPLES`.
    """
    panel = dr1.build_panel(synth.frames_4h, BAR_MS, dr1.FIRST_OPEN_MS, synth.end_ms)
    z_by_level = {
        level: dr2.level_z(level, panel, synth.slots)[1] for level in sorted({level for _id, level, _band in dr2.CELLS})
    }
    out: dict[str, dict[str, Any]] = {}
    for cell_id, level, band in dr2.CELLS:
        cell = dr2.run_cell(
            cell_id, z_by_level[level], band, panel, synth.funding, verify_r4=False, resamples=resamples
        )
        daily = cell.series.daily
        entry: dict[str, Any] = {
            "outcome": cell.outcome,
            "net": _scored(cell.net),
            "netFree": _scored(cell.net_free),
            "days": int(daily.days.size),
            "uncoveredShare": _finite_or_none(cell.uncovered_share),
            "noZShare": _finite_or_none(cell.no_z_share),
            "heldCoinBars": int(np.count_nonzero(cell.series.book.weights)),
            "fills": int(np.count_nonzero(cell.series.book.fills)),
        }
        if zero_cost:
            gross = dr2.score_series(daily.gross, resamples=resamples, verify_r4=False)
            free = dr2.score_series(daily.free, resamples=resamples, verify_r4=False)
            entry["zeroCost"] = {
                "outcome": dr1.cell_outcome(cell.uncovered_share, int(daily.days.size), cell.no_z_share, gross, free),
                "net": _scored(gross),
                "netFree": _scored(free),
            }
        out[cell_id] = entry
    return out


# 5. The run


def constants() -> dict[str, Any]:
    """Every constant of the brief, for the result file."""
    return {
        "CHECK_SEED": CHECK_SEED,
        "PROBE_SEED": PROBE_SEED,
        "DAYS": DAYS,
        "BARS_PER_DAY": BARS_PER_DAY,
        "SIGMA": SIGMA,
        "PHI_1": PHI_1,
        "PHI_U": PHI_U,
        "MIX_1": MIX_1,
        "MIX_U": MIX_U,
        "FUNDING_MEAN": FUNDING_MEAN,
        "FUNDING_SD": FUNDING_SD,
        "START_PRICE": START_PRICE,
        "STREAM_NULL": STREAM_NULL,
        "STREAM_PLANTED": STREAM_PLANTED,
        "STREAM_FIT": STREAM_FIT,
        "STREAM_VALIDATE": STREAM_VALIDATE,
        "N_NULL": N_NULL,
        "N_PLANTED": N_PLANTED,
        "N_FIT": N_FIT,
        "N_VALIDATE": N_VALIDATE,
        "TARGET_SHARPE": TARGET_SHARPE,
        "FIT_TOLERANCE": FIT_TOLERANCE,
        "VALIDATE_LOW": VALIDATE_LOW,
        "VALIDATE_HIGH": VALIDATE_HIGH,
        "BETA_FIRST": BETA_FIRST,
        "MAX_EVALUATIONS": MAX_EVALUATIONS,
        "PLANT_LAG_BARS": PLANT_LAG_BARS,
        "BAR_MS": BAR_MS,
        "DAY_MS": DAY_MS,
        "FUNDING_STEP_MS": FUNDING_STEP_MS,
        "SLOT_OFFSET_MS": SLOT_OFFSET_MS,
        "PLANTED_CELL": PLANTED_CELL,
    }


def _clean(value: Any) -> Any:
    """Copied from `sandbox.calibrate_dr1` word for word.

    A JSON-ready copy: numpy scalars become Python numbers and a value that is not finite becomes None.
    """
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, np.ndarray):
        return [_clean(item) for item in value.tolist()]
    if isinstance(value, list | tuple):
        return [_clean(item) for item in value]
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, float | np.floating):
        number = float(value)
        return number if math.isfinite(number) else None
    return value


def _check_out_dir(out_dir: str | Path) -> Path:
    """Copied from `sandbox.calibrate_dr1` word for word: the folder must not exist or must be empty."""
    path = Path(out_dir)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise CheckError(f"the output folder {path} exists and is not empty")
    return path


def _progress(label: str, done: int, total: int, started: float) -> None:
    """Copied from `sandbox.calibrate_dr1` word for word.

    One line on standard error per `PROGRESS_EVERY` panels: a count and the seconds so far, no figure of a panel.
    """
    if done % PROGRESS_EVERY == 0:
        print(f"{label}: {done} of {total} panels, {time.monotonic() - started:.0f} s", file=sys.stderr, flush=True)


def _any_pass(cells: Mapping[str, Mapping[str, Any]], reading: str | None) -> bool:
    """True when a cell shows PASS, in reading A (`reading` None) or in reading B (`reading` "zeroCost")."""
    return any(
        (entry if reading is None else entry[reading])["outcome"] == dr1.OUTCOME_PASS for entry in cells.values()
    )


def _not_readable(cells: Mapping[str, Mapping[str, Any]]) -> int:
    return sum(entry["outcome"] == dr1.OUTCOME_NOT_READABLE for entry in cells.values())


def _empty(cells: Mapping[str, Mapping[str, Any]]) -> int:
    return sum(entry["heldCoinBars"] == 0 for entry in cells.values())


def run_check(
    out_dir: str | Path,
    *,
    seed: int = CHECK_SEED,
    days: int = DAYS,
    n_null: int = N_NULL,
    n_planted: int = N_PLANTED,
    n_fit: int = N_FIT,
    n_validate: int = N_VALIDATE,
    resamples: int = dr2.RESAMPLES,
) -> dict[str, Any]:
    """The registered check, in order: null panels, the fit and validation of beta, planted panels, the verdict.

    Writes `dr2-check.json` into `out_dir` once, at the end, and returns the same record.

    # CHOICE: the function refuses an output folder that exists and is not empty, as the command line does, and creates
    # the folder before any panel is made so that a bad path stops the run early.
    """
    out = _check_out_dir(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    null_panels: list[dict[str, Any]] = []
    null_pass_a = 0
    null_pass_b = 0
    not_readable = 0
    null_empty = 0
    for index in range(n_null):
        cells = read_panel(make_panel(seed, STREAM_NULL, index, 0.0, days), zero_cost=True, resamples=resamples)
        null_pass_a += _any_pass(cells, None)
        null_pass_b += _any_pass(cells, "zeroCost")
        not_readable += _not_readable(cells)
        null_empty += _empty(cells)
        null_panels.append({"panel": index, "cells": cells})
        _progress("null panels", index + 1, n_null, started)

    evaluation_count = 0

    def evaluate(beta: float) -> float:
        nonlocal evaluation_count
        sharpe = pooled_sharpe(
            beta,
            STREAM_FIT,
            n_fit,
            seed=seed,
            days=days,
            on_panel=lambda done: _progress("fit panels", done, n_fit, started),
        )
        evaluation_count += 1
        print(
            f"fit evaluation {evaluation_count} done, {time.monotonic() - started:.0f} s", file=sys.stderr, flush=True
        )
        return sharpe

    fit = fit_beta(evaluate)
    validation_sharpe: float | None = None
    if fit.fitted and fit.beta is not None:
        # CHOICE: with no fitted beta there is nothing to validate, so the validation panels are not read.
        validation_sharpe = pooled_sharpe(
            fit.beta,
            STREAM_VALIDATE,
            n_validate,
            seed=seed,
            days=days,
            on_panel=lambda done: _progress("validation panels", done, n_validate, started),
        )
        print(f"validation done, {time.monotonic() - started:.0f} s", file=sys.stderr, flush=True)
    calibrated = generator_calibrated(fit, validation_sharpe)

    planted_panels: list[dict[str, Any]] = []
    planted_pass: int | None = None
    planted_empty = 0
    if calibrated and fit.beta is not None:
        planted_pass = 0
        for index in range(n_planted):
            cells = read_panel(make_panel(seed, STREAM_PLANTED, index, fit.beta, days), resamples=resamples)
            planted_pass += cells[PLANTED_CELL]["outcome"] == dr1.OUTCOME_PASS
            not_readable += _not_readable(cells)
            planted_empty += _empty(cells)
            planted_panels.append({"panel": index, "cells": cells})
            _progress("planted panels", index + 1, n_planted, started)

    final = verdict(null_pass_a, null_pass_b, null_empty, calibrated, planted_pass, planted_empty, n_null, n_planted)
    result = _clean(
        {
            "mark": MARK,
            "constants": constants(),
            "seed": seed,
            "days": days,
            "nNull": n_null,
            "nPlanted": n_planted,
            "nFit": n_fit,
            "nValidate": n_validate,
            "resamples": resamples,
            "nullPassA": null_pass_a,
            "nullPassB": null_pass_b,
            "plantedPass": planted_pass,
            "maxNullPass": max_null_pass(n_null),
            "minPlantedPass": min_planted_pass(n_planted),
            "notReadable": not_readable,
            "emptyCells": null_empty + planted_empty,
            "evaluations": [{"beta": beta, "sharpe": sharpe} for beta, sharpe in fit.evaluations],
            "fitted": fit.fitted,
            "fittedBeta": fit.beta,
            "validationSharpe": validation_sharpe,
            "calibrated": calibrated,
            "verdict": final,
            "nullPanels": null_panels,
            "plantedPanels": planted_panels,
        }
    )
    (out / CHECK_FILE).write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result


# 6. The timing probe


def run_probe(out_dir: str | Path, *, days: int = DAYS, resamples: int = dr2.RESAMPLES) -> dict[str, Any]:
    """Time one null panel from the probe seed: the panel, the bar panel, each level's z, each cell and each score.

    The file holds seconds only: no outcome, no mean and no bound. The first `score_series` call of a series length
    also builds the study's cached index sequences, so it is the slowest of its kind.

    # CHOICE: `days` and `resamples` exist for the tests, the command line never sets them. The seconds of building
    # the bar panel and of each level's z are written too, under `buildSeconds` and `zSeconds`, since they are part of
    # reading a panel.
    """
    out = _check_out_dir(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    mark = time.perf_counter()
    synth = make_panel(PROBE_SEED, STREAM_NULL, 0, 0.0, days)
    make_seconds = time.perf_counter() - mark

    mark = time.perf_counter()
    panel = dr1.build_panel(synth.frames_4h, BAR_MS, dr1.FIRST_OPEN_MS, synth.end_ms)
    build_seconds = time.perf_counter() - mark

    z_by_level: dict[int, np.ndarray] = {}
    z_seconds: dict[str, float] = {}
    for level in sorted({level for _id, level, _band in dr2.CELLS}):
        mark = time.perf_counter()
        z_by_level[level] = dr2.level_z(level, panel, synth.slots)[1]
        z_seconds[f"level{level}"] = time.perf_counter() - mark

    cells: dict[str, dict[str, float]] = {}
    for cell_id, level, band in dr2.CELLS:
        mark = time.perf_counter()
        built = dr2.cell_series(z_by_level[level], band, panel, synth.funding)
        series_seconds = time.perf_counter() - mark
        mark = time.perf_counter()
        dr2.score_series(built.daily.net, resamples=resamples, verify_r4=False)
        net_seconds = time.perf_counter() - mark
        mark = time.perf_counter()
        dr2.score_series(built.daily.net_free, resamples=resamples, verify_r4=False)
        free_seconds = time.perf_counter() - mark
        cells[cell_id] = {
            "cellSeriesSeconds": series_seconds,
            "scoreNetSeconds": net_seconds,
            "scoreNetFreeSeconds": free_seconds,
        }
    result = _clean(
        {
            "mark": PROBE_MARK,
            "probeSeed": PROBE_SEED,
            "days": days,
            "resamples": resamples,
            "makePanelSeconds": make_seconds,
            "buildSeconds": build_seconds,
            "zSeconds": z_seconds,
            "cells": cells,
            "totalSeconds": time.perf_counter() - started,
        }
    )
    (out / PROBE_FILE).write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result


# 7. The command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_dr2")
    parser.add_argument("--out", required=True, help="the output folder, which must not exist or must be empty")
    parser.add_argument("--probe", action="store_true", help="a timing run on one panel of the probe seed")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the check (exit 0 PASS, 1 FAIL, 3 GENERATOR NOT CALIBRATED, 4 EMPTY BOOK) or the probe (exit 0).

    A refusal exits 2.

    # CHOICE: the verdict is not printed. The file `dr2-check.json` and the exit code carry it, and the brief allows no
    # print besides the progress lines.
    """
    args = build_parser().parse_args(argv)
    try:
        if args.probe:
            run_probe(args.out)
            return 0
        result = run_check(args.out)
    except CheckError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_REFUSED
    return exit_code(result["verdict"])


if __name__ == "__main__":
    raise SystemExit(main())
