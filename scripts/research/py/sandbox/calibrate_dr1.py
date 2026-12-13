"""The synthetic check of study DR1: panels, the fit of the planted relation, the readings and the verdict.

SANDBOX, exploration on synthetic data, no claim, no market data read, nothing charged, not a ledger trial.

The specification is "The generator", "Setting beta", "Reading the panels" and "The run" of build brief 41e, which holds
the part of the study brief DR1 (draft 5) that asks for this check. The check reads no pull, no export and no file
besides its own sources, and writes only into the folder given by `--out`:

    python -m sandbox.calibrate_dr1 --out DIR
    python -m sandbox.calibrate_dr1 --probe --out DIR

The first runs the registered check and exits 0 on PASS, 1 on FAIL and 3 on GENERATOR NOT CALIBRATED (a generator whose
fitted relation misses the band of the brief says nothing about the study's machinery). The second is a timing run on
a panel from the probe seed that touches no registered draw and writes seconds only. A refused folder exits 2.

Every panel is read with the study's own functions of `sandbox.studies.dr1_depth_rank`, which draw the intervals from
the study's own bootstrap seed. This module never names that seed. Every generator of this module is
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
from sandbox.bars import BAR_COLUMNS, INTERVAL_MS, resample
from sandbox.studies import dr1_depth_rank

CHECK_SEED = 20270232
PROBE_SEED = 41950
DAYS = 730
HOURS = DAYS * 24  # the hourly bars of a registered panel, counted from dr1_depth_rank.FIRST_OPEN_MS
SIGMA = 0.008  # standard deviation of an hourly log return
PHI_1 = 0.90  # hourly persistence of the band 1 latent
PHI_U = 0.97  # hourly persistence of the second latent
MIX_1, MIX_U = 0.6, 0.8  # band 5 latent = 0.6 * band 1 latent + 0.8 * second latent
FUNDING_MEAN, FUNDING_SD = 0.0001, 0.0002  # per 8-hour settlement
START_PRICE = 100.0
STREAM_NULL, STREAM_PLANTED, STREAM_FIT, STREAM_VALIDATE = 0, 1, 2, 3
N_NULL, N_PLANTED, N_FIT, N_VALIDATE = 200, 20, 60, 100
TARGET_SHARPE = 3.0
FIT_TOLERANCE = 0.02
VALIDATE_LOW, VALIDATE_HIGH = 2.7, 3.3
BETA_FIRST = 0.0005
MAX_EVALUATIONS = 8
MAX_NULL_PASS = 10  # 5 percent of 200
MIN_PLANTED_PASS = 16

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
FUNDING_STEP_MS = 28_800_000
SLOT_OFFSET_MS = 3_300_000  # the depth slot of an hour starts 55 minutes after the hour's open
PLANTED_CELL = "dr1-b1-1h"
PROGRESS_EVERY = 20

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_NOT_CALIBRATED = "GENERATOR NOT CALIBRATED"
EXIT_CODES = {VERDICT_PASS: 0, VERDICT_FAIL: 1, VERDICT_NOT_CALIBRATED: 3}
EXIT_REFUSED = 2

CHECK_FILE = "dr1-check.json"
PROBE_FILE = "dr1-probe.json"
MARK = "SANDBOX, exploration, no claim. DR1 synthetic check, read first and alone by the research lead."
PROBE_MARK = "SANDBOX, exploration, no claim. DR1 synthetic check, timing run, seconds only."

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
    "panel_frames",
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
    """One synthetic panel of ten coins with hourly bars, funding rows and depth slots.

    `eps`, `x1` and `x5` are the (hours, coins) arrays of the price noise and of the two readings, kept so that a test
    can rebuild the prices from them. The planted signal of an hour is `(x1 + x5) / 2`.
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
    frames_1h: dict[str, pd.DataFrame]
    funding: dict[str, pd.DataFrame]
    slots: dict[str, depth.CoinSlots]

    @property
    def end_ms(self) -> int:
        return dr1_depth_rank.FIRST_OPEN_MS + self.days * DAY_MS


def _latent(first: np.ndarray, noise: np.ndarray, phi: float) -> np.ndarray:
    """An AR(1) latent per coin with unit variance: row 0 is `first`, then `phi * last + sqrt(1 - phi**2) * noise`."""
    out = np.empty_like(noise)
    out[0] = first
    scale = math.sqrt(1.0 - phi**2)
    for h in range(1, noise.shape[0]):
        out[h] = phi * out[h - 1] + scale * noise[h]
    return out


def _bar_frame(open_time: np.ndarray, opens: np.ndarray, closes: np.ndarray) -> pd.DataFrame:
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
    """
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise ValueError("days must be a positive integer")
    if not math.isfinite(float(beta)):
        raise ValueError("beta must be finite")
    symbols = dr1_depth_rank.COINS
    n = len(symbols)
    hours = days * 24
    n_funding = days * 3 + 1
    rng = np.random.default_rng([seed, stream, panel])

    z0 = rng.standard_normal(n)
    eta = rng.standard_normal((hours, n))
    z = _latent(z0, eta, PHI_1)
    u0 = rng.standard_normal(n)
    nu = rng.standard_normal((hours, n))
    u = _latent(u0, nu, PHI_U)
    eps = rng.standard_normal((hours, n))
    fr = rng.standard_normal((n_funding, n))

    x1 = np.tanh(z)
    x5 = np.tanh(MIX_1 * z + MIX_U * u)
    signal = (x1 + x5) / 2.0

    log_return = SIGMA * eps - SIGMA**2 / 2.0
    log_return[1:] = log_return[1:] - beta * signal[:-1]
    factors = np.exp(log_return)
    path = np.empty((hours + 1, n), dtype=np.float64)
    path[0] = START_PRICE
    for h in range(hours):
        path[h + 1] = path[h] * factors[h]
    opens = path[:hours]
    closes = path[1:]

    first_open = dr1_depth_rank.FIRST_OPEN_MS
    open_time = first_open + np.arange(hours, dtype=np.int64) * HOUR_MS
    slot_start = open_time + SLOT_OFFSET_MS
    funding_time = first_open + np.arange(n_funding, dtype=np.int64) * FUNDING_STEP_MS
    ones = np.ones(hours, dtype=np.int64)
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
        frames_1h=frames,
        funding=funding,
        slots=slots,
    )


def panel_frames(synth: SynthPanel, timeframe: str) -> dict[str, pd.DataFrame]:
    """The bar frames of the ten coins at `timeframe`: the 1h frames, or the 4h frames that `resample` builds."""
    if timeframe == "1h":
        return synth.frames_1h
    if timeframe == "4h":
        return {symbol: resample(synth.frames_1h[symbol], "1h", "4h")[0] for symbol in synth.symbols}
    raise ValueError(f"timeframe must be 1h or 4h, got {timeframe!r}")


# 2. Setting beta


def sharpe_of(net: np.ndarray) -> float:
    """Mean over standard deviation (`ddof=1`) of a daily series, times the square root of 365. NaN when undefined."""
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
    """The pooled Sharpe of the daily net of cell `dr1-b1-1h` over panels 0 to `n_panels - 1` of `stream`.

    All days of all panels go into one array, in panel order. `on_panel` is told the number of panels done.

    # CHOICE: `seed` is a required keyword argument, so that no helper of this module carries a default seed. The brief
    # names the signature `pooled_sharpe(beta, stream, n_panels)` and the registered run passes `CHECK_SEED`.
    """
    length = INTERVAL_MS["1h"]
    parts: list[np.ndarray] = []
    for index in range(n_panels):
        synth = make_panel(seed, stream, index, beta, days)
        panel = dr1_depth_rank.build_panel(synth.frames_1h, length, dr1_depth_rank.FIRST_OPEN_MS, synth.end_ms)
        built = dr1_depth_rank.cell_series(1, panel, synth.slots, synth.funding, length)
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
    """Secant search for the beta whose pooled Sharpe is `TARGET_SHARPE`, within `FIT_TOLERANCE`.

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
    """True when the fit succeeded and the validation Sharpe lies in `VALIDATE_LOW` to `VALIDATE_HIGH`."""
    if not fit.fitted or validation_sharpe is None or not math.isfinite(validation_sharpe):
        return False
    return VALIDATE_LOW <= validation_sharpe <= VALIDATE_HIGH


# 3. The verdict (pure)


def max_null_pass(n_null: int) -> int:
    """5 percent of the null panels, rounded down: 10 of 200."""
    return n_null * 5 // 100


def min_planted_pass(n_planted: int) -> int:
    """80 percent of the planted panels, rounded up: 16 of 20."""
    return -(-n_planted * 4 // 5)


def verdict(
    null_pass_a: int,
    null_pass_b: int,
    calibrated: bool,
    planted_pass: int | None,
    n_null: int,
    n_planted: int,
) -> str:
    """FAIL on a loose null reading, else GENERATOR NOT CALIBRATED, else FAIL on a weak planted reading, else PASS."""
    limit = max_null_pass(n_null)
    if null_pass_a > limit or null_pass_b > limit:
        return VERDICT_FAIL
    if not calibrated:
        return VERDICT_NOT_CALIBRATED
    if planted_pass is None:
        raise ValueError("a calibrated generator needs the planted count")
    if planted_pass < min_planted_pass(n_planted):
        return VERDICT_FAIL
    return VERDICT_PASS


def exit_code(verdict_text: str) -> int:
    """0 on PASS, 1 on FAIL, 3 on GENERATOR NOT CALIBRATED."""
    return EXIT_CODES[verdict_text]


# 4. Reading a panel


def _finite_or_none(value: object) -> float | None:
    if value is None:
        return None
    number = float(value)  # type: ignore[arg-type]
    return number if math.isfinite(number) else None


def _scored(scored: dr1_depth_rank.Scored) -> dict[str, float | None]:
    return {
        "point": _finite_or_none(scored.point),
        "low": _finite_or_none(scored.low),
        "high": _finite_or_none(scored.high),
    }


def read_panel(
    synth: SynthPanel, *, zero_cost: bool = False, resamples: int = dr1_depth_rank.RESAMPLES
) -> dict[str, dict[str, Any]]:
    """The four cells of the study read on one synthetic panel, by cell id.

    Reading A is the study's `run_cell` with `verify_r4=False`. With `zero_cost` the entry also holds reading B under
    `zeroCost`: with every cost at zero the book's positions are the same (capital is fixed at 1 and no cost enters a
    decision), so the daily net equals the daily gross of reading A and the daily net free equals its free. Reading B is
    therefore the study's `score_series` of those two series and its `cell_outcome` with reading A's uncovered share,
    days and held share. A test proves the identity by running the book again with every cost off.

    # CHOICE: `zero_cost` and `resamples` are keyword options of mine. The brief names `read_panel(panel)`, and the
    # registered run passes `zero_cost=True` for null panels only and the study's own `RESAMPLES`.
    """
    panels = {
        timeframe: dr1_depth_rank.build_panel(
            panel_frames(synth, timeframe), INTERVAL_MS[timeframe], dr1_depth_rank.FIRST_OPEN_MS, synth.end_ms
        )
        for timeframe in dr1_depth_rank.TIMEFRAMES
    }
    out: dict[str, dict[str, Any]] = {}
    for cell_id, band, timeframe in dr1_depth_rank.CELLS:
        length = INTERVAL_MS[timeframe]
        cell = dr1_depth_rank.run_cell(
            cell_id, band, panels[timeframe], synth.slots, synth.funding, length, verify_r4=False, resamples=resamples
        )
        daily = cell.series.daily
        entry: dict[str, Any] = {
            "outcome": cell.outcome,
            "net": _scored(cell.net),
            "netFree": _scored(cell.net_free),
            "days": int(daily.days.size),
            "uncoveredShare": _finite_or_none(cell.uncovered_share),
            "heldShare": _finite_or_none(cell.held_share),
        }
        if zero_cost:
            gross = dr1_depth_rank.score_series(daily.gross, resamples=resamples, verify_r4=False)
            free = dr1_depth_rank.score_series(daily.free, resamples=resamples, verify_r4=False)
            entry["zeroCost"] = {
                "outcome": dr1_depth_rank.cell_outcome(
                    cell.uncovered_share, int(daily.days.size), cell.held_share, gross, free
                ),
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
        "HOURS": HOURS,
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
        "MAX_NULL_PASS": MAX_NULL_PASS,
        "MIN_PLANTED_PASS": MIN_PLANTED_PASS,
    }


def _clean(value: Any) -> Any:
    """A JSON-ready copy: numpy scalars become Python numbers and a value that is not finite becomes None."""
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
    path = Path(out_dir)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise CheckError(f"the output folder {path} exists and is not empty")
    return path


def _progress(label: str, done: int, total: int, started: float) -> None:
    """One line on standard error per `PROGRESS_EVERY` panels: a count and the seconds so far, no figure of a panel."""
    if done % PROGRESS_EVERY == 0:
        print(f"{label}: {done} of {total} panels, {time.monotonic() - started:.0f} s", file=sys.stderr, flush=True)


def run_check(
    out_dir: str | Path,
    *,
    seed: int = CHECK_SEED,
    days: int = DAYS,
    n_null: int = N_NULL,
    n_planted: int = N_PLANTED,
    n_fit: int = N_FIT,
    n_validate: int = N_VALIDATE,
    resamples: int = dr1_depth_rank.RESAMPLES,
) -> dict[str, Any]:
    """The registered check, in order: null panels, the fit and validation of beta, planted panels, the verdict.

    Writes `dr1-check.json` into `out_dir` once, at the end, and returns the same record.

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
    for index in range(n_null):
        cells = read_panel(make_panel(seed, STREAM_NULL, index, 0.0, days), zero_cost=True, resamples=resamples)
        null_pass_a += any(entry["outcome"] == dr1_depth_rank.OUTCOME_PASS for entry in cells.values())
        null_pass_b += any(entry["zeroCost"]["outcome"] == dr1_depth_rank.OUTCOME_PASS for entry in cells.values())
        not_readable += sum(entry["outcome"] == dr1_depth_rank.OUTCOME_NOT_READABLE for entry in cells.values())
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
    if calibrated and fit.beta is not None:
        planted_pass = 0
        for index in range(n_planted):
            cells = read_panel(make_panel(seed, STREAM_PLANTED, index, fit.beta, days), resamples=resamples)
            planted_pass += cells[PLANTED_CELL]["outcome"] == dr1_depth_rank.OUTCOME_PASS
            not_readable += sum(entry["outcome"] == dr1_depth_rank.OUTCOME_NOT_READABLE for entry in cells.values())
            planted_panels.append({"panel": index, "cells": cells})
            _progress("planted panels", index + 1, n_planted, started)

    final = verdict(null_pass_a, null_pass_b, calibrated, planted_pass, n_null, n_planted)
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


def run_probe(out_dir: str | Path, *, days: int = DAYS, resamples: int = dr1_depth_rank.RESAMPLES) -> dict[str, Any]:
    """Time one null panel from the probe seed: the panel maker, each cell's `cell_series` and each `score_series`.

    The file holds seconds only: no outcome, no mean and no bound. The first `score_series` call of a series length
    also builds the study's cached index sequences, so it is the slowest of its kind.

    # CHOICE: `days` and `resamples` exist for the tests, the command line never sets them. The seconds of building
    # the bar panels are written too, under `buildSeconds`, since they are part of reading a panel.
    """
    out = _check_out_dir(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    mark = time.perf_counter()
    synth = make_panel(PROBE_SEED, 0, 0, 0.0, days)
    make_seconds = time.perf_counter() - mark

    mark = time.perf_counter()
    panels = {
        timeframe: dr1_depth_rank.build_panel(
            panel_frames(synth, timeframe), INTERVAL_MS[timeframe], dr1_depth_rank.FIRST_OPEN_MS, synth.end_ms
        )
        for timeframe in dr1_depth_rank.TIMEFRAMES
    }
    build_seconds = time.perf_counter() - mark

    cells: dict[str, dict[str, float]] = {}
    for cell_id, band, timeframe in dr1_depth_rank.CELLS:
        length = INTERVAL_MS[timeframe]
        mark = time.perf_counter()
        built = dr1_depth_rank.cell_series(band, panels[timeframe], synth.slots, synth.funding, length)
        series_seconds = time.perf_counter() - mark
        mark = time.perf_counter()
        dr1_depth_rank.score_series(built.daily.net, resamples=resamples, verify_r4=False)
        net_seconds = time.perf_counter() - mark
        mark = time.perf_counter()
        dr1_depth_rank.score_series(built.daily.net_free, resamples=resamples, verify_r4=False)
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
            "cells": cells,
            "totalSeconds": time.perf_counter() - started,
        }
    )
    (out / PROBE_FILE).write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result


# 7. The command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_dr1")
    parser.add_argument("--out", required=True, help="the output folder, which must not exist or must be empty")
    parser.add_argument("--probe", action="store_true", help="a timing run on one panel of the probe seed")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the check (exit 0 PASS, 1 FAIL, 3 GENERATOR NOT CALIBRATED) or the probe (exit 0). A refusal exits 2.

    # CHOICE: the verdict is not printed. The file `dr1-check.json` and the exit code carry it, and the brief allows no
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
