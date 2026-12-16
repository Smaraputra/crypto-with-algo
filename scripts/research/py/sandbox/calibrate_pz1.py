"""The synthetic check of study PZ1: panels, the fit of the planted relation, the readings and the verdict.

SANDBOX, exploration on synthetic data, no claim, no market data read, nothing charged, not a ledger trial.

The specification is "The generator", "Setting beta", "Reading the panels", "The run" and "The probe" of build brief 58c
(draft 3), the third build part of the study brief PZ1 (draft 5). It is DR2's check (build brief 49c) adapted: DR2's two
latent depth readings become one reading of an account ratio, read at three windows. The check reads no pull, no export
and no file besides its own sources, and writes only into the folder given by `--out`:

    python -m sandbox.calibrate_pz1 --out DIR
    python -m sandbox.calibrate_pz1 --probe --out DIR

The first runs the registered check and exits 0 on PASS, 1 on FAIL, 3 on GENERATOR NOT CALIBRATED (a generator whose
fitted relation misses the band of the brief says nothing about the study's machinery) and 4 on EMPTY BOOK (a cell
that never held a coin-bar can never show a PASS, so it cannot be read as a null result). The second is a timing run
on a panel from the probe seed and writes seconds only. The probe passes `PROBE_SEED` to the study's bootstrap too, and
puts the study's own seed back afterwards. A refused folder exits 2.

Every panel is read with the study's own functions of `sandbox.studies.pz1_positioning_fade_banded`, which draw the
intervals from the study's own bootstrap seed. This module never names that seed. Every generator of this module is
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

from sandbox import pz1_reading
from sandbox.bars import BAR_COLUMNS
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import dr2_depth_fade_banded as dr2
from sandbox.studies import pz1_positioning_fade_banded as pz1

CHECK_SEED = 20270272
PROBE_SEED = 46950
DAYS = 1126  # 2021-12-01 to 2024-12-31 00:00 UTC, the span of the study
BARS_PER_DAY = 6
SIGMA = 0.016  # as DR2's check
PHI_1 = 0.90**4  # as DR2's check
PHI_U = 0.97**4  # as DR2's check
MIX_1, MIX_U = 0.6, 0.8  # the one latent = 0.6 * first latent + 0.8 * second latent (DR2's level 5 mix)
RATIO_CENTRE, RATIO_HALF = 1.5, 0.5  # the reading = 1.5 + 0.5 * tanh(latent), always in (1.0, 2.0)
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
ROW_OFFSET_MS = 14_400_000  # the metrics row of a bar is stamped at the bar's close
PLANTED_CELL = "pz1-w360-b25"
PROGRESS_EVERY = 20

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_NOT_CALIBRATED = "GENERATOR NOT CALIBRATED"
VERDICT_EMPTY_BOOK = "EMPTY BOOK"
EXIT_CODES = {VERDICT_PASS: 0, VERDICT_FAIL: 1, VERDICT_NOT_CALIBRATED: 3, VERDICT_EMPTY_BOOK: 4}
EXIT_REFUSED = 2

CHECK_FILE = "pz1-check.json"
PROBE_FILE = "pz1-probe.json"
MARK = "SANDBOX, exploration, no claim. PZ1 synthetic check, read first and alone by the research lead."
PROBE_MARK = "SANDBOX, exploration, no claim. PZ1 synthetic check, timing run, seconds only."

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
    """One synthetic panel of ten coins with 4h bars, funding rows and one account-ratio reading per bar.

    `eps`, `latent`, `signal` and `reading` are the (bars, coins) arrays of the price noise, of the one latent, of its
    tanh and of the reading `RATIO_CENTRE + RATIO_HALF * signal`, kept so that a test can rebuild the prices from them.
    `metrics` holds one frame per coin with the columns `time` and `pz1_reading.COLUMN`, one row per bar, stamped at the
    bar's close.
    """

    seed: int
    stream: int
    panel: int
    beta: float
    days: int
    symbols: tuple[str, ...]
    eps: np.ndarray
    latent: np.ndarray
    signal: np.ndarray
    reading: np.ndarray
    frames_4h: dict[str, pd.DataFrame]
    funding: dict[str, pd.DataFrame]
    metrics: dict[str, pd.DataFrame]

    @property
    def end_ms(self) -> int:
        return pz1_reading.FIRST_OPEN_MS + self.days * DAY_MS


def _latent(first: np.ndarray, noise: np.ndarray, phi: float) -> np.ndarray:
    """Copied from `sandbox.calibrate_dr2` word for word, with this module's constants.

    An AR(1) latent per coin with unit variance: row 0 is `first`, then `phi * last + sqrt(1 - phi**2) * noise`.
    """
    out = np.empty_like(noise)
    out[0] = first
    scale = math.sqrt(1.0 - phi**2)
    for h in range(1, noise.shape[0]):
        out[h] = phi * out[h - 1] + scale * noise[h]
    return out


def _bar_frame(open_time: np.ndarray, opens: np.ndarray, closes: np.ndarray) -> pd.DataFrame:
    """Copied from `sandbox.calibrate_dr2` word for word: a bar frame with the columns of `BAR_COLUMNS`."""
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

    The one latent is `MIX_1 * z + MIX_U * u` (DR2's level 5 mix), its tanh is the signal and the reading of a bar is
    `RATIO_CENTRE + RATIO_HALF * signal`, always in (1.0, 2.0) so that it is finite and above zero as an account ratio.

    The return of bar k is `SIGMA * eps[k] - SIGMA**2 / 2` and, for k of 2 or more, less `beta * signal[k - 2]`. Bar k
    opens at c, bar k - 1 closes at c and bar k - 2 is the bar that closed at c - 4h, so the return of the bar that
    opens at c depends on the reading of the bar that closed at c - 4h (DR2's lag 1). Bars 0 and 1 carry no planted
    term. The sign makes a high reading a low later return, so the fade earns it.

    The metrics row of a bar is stamped at the bar's close, where the last 5-minute row of a real bar stands.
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
    latent = MIX_1 * z + MIX_U * u
    signal = np.tanh(latent)
    reading = RATIO_CENTRE + RATIO_HALF * signal

    log_return = SIGMA * eps - SIGMA**2 / 2.0
    log_return[PLANT_LAG_BARS:] = log_return[PLANT_LAG_BARS:] - beta * signal[:-PLANT_LAG_BARS]
    factors = np.exp(log_return)
    path = np.empty((bars + 1, n), dtype=np.float64)
    path[0] = START_PRICE
    for k in range(bars):
        path[k + 1] = path[k] * factors[k]
    opens = path[:bars]
    closes = path[1:]

    first_open = pz1_reading.FIRST_OPEN_MS
    open_time = first_open + np.arange(bars, dtype=np.int64) * BAR_MS
    row_time = open_time + ROW_OFFSET_MS
    funding_time = first_open + np.arange(n_funding, dtype=np.int64) * FUNDING_STEP_MS
    frames: dict[str, pd.DataFrame] = {}
    funding: dict[str, pd.DataFrame] = {}
    metrics: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(symbols):
        frames[symbol] = _bar_frame(open_time, opens[:, i], closes[:, i])
        funding[symbol] = pd.DataFrame(
            {
                "time": funding_time,
                "rate": FUNDING_MEAN + FUNDING_SD * fr[:, i],
                "intervalHours": np.full(n_funding, 8.0),
            }
        )
        metrics[symbol] = pd.DataFrame({"time": row_time, pz1_reading.COLUMN: np.ascontiguousarray(reading[:, i])})
    return SynthPanel(
        seed=seed,
        stream=stream,
        panel=panel,
        beta=float(beta),
        days=days,
        symbols=tuple(symbols),
        eps=eps,
        latent=latent,
        signal=signal,
        reading=reading,
        frames_4h=frames,
        funding=funding,
        metrics=metrics,
    )


def _planted_row() -> tuple[int, float]:
    """The z window and the trading band of `PLANTED_CELL`, read from the study's `CELLS` at call time.

    # CHOICE: neither number is typed again in this module, as the brief asks, so the row is looked up by cell id.
    """
    for cell_id, window, band in pz1.CELLS:
        if cell_id == PLANTED_CELL:
            return window, band
    raise ValueError(f"{PLANTED_CELL} is not a cell of the study")


def _panel_readings(synth: SynthPanel, panel: Any) -> np.ndarray:
    """The readings (T, N) of the bar panel through the study's reader `pz1_reading.frame_readings`, per coin.

    # CHOICE: a private helper shared by `pooled_sharpe`, `read_panel` and the probe, so that all three read the
    # metrics frames the same way. The columns follow the panel's symbols. `panel` is typed `Any` because the brief
    # lets this module read only six names from DR1's module, and the panel's class is not one of them.
    """
    columns = [
        pz1_reading.frame_readings(synth.metrics[symbol], panel.open_ms, panel.length_ms) for symbol in panel.symbols
    ]
    return np.column_stack(columns)


# 2. Setting beta


def sharpe_of(net: np.ndarray) -> float:
    """Copied from `sandbox.calibrate_dr2` word for word.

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
    """The pooled Sharpe of the daily net of cell `PLANTED_CELL` over panels 0 to `n_panels - 1` of `stream`.

    All days of all panels go into one array, in panel order. No interval is drawn here. `on_panel` is told the number
    of panels done.

    # CHOICE: `seed` is a required keyword argument, so that no helper of this module carries a default seed. The brief
    # names the signature `pooled_sharpe(beta, stream, n_panels, *, seed, days=DAYS, on_panel=None)` and the registered
    # run passes `CHECK_SEED`.
    """
    window, band = _planted_row()
    parts: list[np.ndarray] = []
    for index in range(n_panels):
        synth = make_panel(seed, stream, index, beta, days)
        panel = dr1.build_panel(synth.frames_4h, BAR_MS, pz1_reading.FIRST_OPEN_MS, synth.end_ms)
        z = pz1.window_z(window, panel, _panel_readings(synth, panel))
        built = dr2.cell_series(z, band, panel, synth.funding)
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
    """Copied from `sandbox.calibrate_dr2` word for word, with this module's constants.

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
    """Copied from `sandbox.calibrate_dr2` word for word, with this module's constants.

    True when the fit succeeded and the validation Sharpe lies in `VALIDATE_LOW` to `VALIDATE_HIGH`.
    """
    if not fit.fitted or validation_sharpe is None or not math.isfinite(validation_sharpe):
        return False
    return VALIDATE_LOW <= validation_sharpe <= VALIDATE_HIGH


# 3. The verdict (pure)


def max_null_pass(n_null: int) -> int:
    """Copied from `sandbox.calibrate_dr2` word for word: 5 percent of the null panels, rounded down, 10 of 200."""
    return n_null * 5 // 100


def min_planted_pass(n_planted: int) -> int:
    """Copied from `sandbox.calibrate_dr2` word for word: 80 percent of the planted panels, rounded up, 16 of 20."""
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
    """Copied from `sandbox.calibrate_dr2` word for word, with this module's constants.

    The first line that applies (RULING 1 of build brief 49c, kept by build brief 58c).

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
    """Copied from `sandbox.calibrate_dr2` word for word, with this module's `EXIT_CODES`: 0 PASS, 1 FAIL, 3, 4."""
    return EXIT_CODES[verdict_text]


# 4. Reading a panel


def _finite_or_none(value: object) -> float | None:
    """Copied from `sandbox.calibrate_dr2` word for word."""
    if value is None:
        return None
    number = float(value)  # type: ignore[arg-type]
    return number if math.isfinite(number) else None


def _scored(scored: Any) -> dict[str, float | None]:
    """Copied from `sandbox.calibrate_dr2` word for word: the point and the two bounds of a score, or None."""
    return {
        "point": _finite_or_none(scored.point),
        "low": _finite_or_none(scored.low),
        "high": _finite_or_none(scored.high),
    }


def read_panel(
    synth: SynthPanel, *, zero_cost: bool = False, resamples: int = pz1.RESAMPLES
) -> dict[str, dict[str, Any]]:
    """The six cells of the study read on one synthetic panel, by cell id.

    The readings come from the study's reader `pz1_reading.frame_readings`, the z of each window from `window_z` once
    per window, and each cell from the study's `run_cell` with `verify_r4=False`, in `CELLS` order. Each entry holds
    `outcome`, `net` and `netFree` (each `point`, `low`, `high`), `days`, `uncoveredShare`, `noZShare`, `heldCoinBars`
    (the entries of `book.weights` that are not 0, build note 5) and `fills` (the True entries of `book.fills`).

    With `zero_cost` the entry also holds reading B under `zeroCost`: with every cost at zero the book's positions are
    the same (capital is fixed at 1 and no cost enters a decision), so the daily net equals the daily gross of reading A
    and the daily net free equals its free. Reading B is therefore the study's `score_series` of those two series and
    `cell_outcome` with reading A's uncovered share, days and share without a z. A test proves the identity by running
    the book again with every cost off.

    # CHOICE: `zero_cost` and `resamples` are keyword options of mine. The brief names `read_panel(synth, *,
    # zero_cost=False, resamples=pz1.RESAMPLES)` and the registered run passes `zero_cost=True` for null panels only and
    # the study's own `RESAMPLES`.
    """
    panel = dr1.build_panel(synth.frames_4h, BAR_MS, pz1_reading.FIRST_OPEN_MS, synth.end_ms)
    readings = _panel_readings(synth, panel)
    z_by_window = {
        window: pz1.window_z(window, panel, readings) for window in sorted({window for _id, window, _band in pz1.CELLS})
    }
    out: dict[str, dict[str, Any]] = {}
    for cell_id, window, band in pz1.CELLS:
        cell = pz1.run_cell(
            cell_id, z_by_window[window], band, panel, synth.funding, verify_r4=False, resamples=resamples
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
            gross = pz1.score_series(daily.gross, resamples=resamples, verify_r4=False)
            free = pz1.score_series(daily.free, resamples=resamples, verify_r4=False)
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
        "RATIO_CENTRE": RATIO_CENTRE,
        "RATIO_HALF": RATIO_HALF,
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
        "ROW_OFFSET_MS": ROW_OFFSET_MS,
        "PLANTED_CELL": PLANTED_CELL,
    }


def _clean(value: Any) -> Any:
    """Copied from `sandbox.calibrate_dr2` word for word.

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
    """Copied from `sandbox.calibrate_dr2` word for word: the folder must not exist or must be empty."""
    path = Path(out_dir)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise CheckError(f"the output folder {path} exists and is not empty")
    return path


def _progress(label: str, done: int, total: int, started: float) -> None:
    """Copied from `sandbox.calibrate_dr2` word for word.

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
    resamples: int = pz1.RESAMPLES,
) -> dict[str, Any]:
    """The registered check, in order: null panels, the fit and validation of beta, planted panels, the verdict.

    A null panel counts when any of its six cells shows a PASS. `plantedPass` counts the planted panels where
    `PLANTED_CELL` is PASS. Writes `pz1-check.json` into `out_dir` once, at the end, and returns the same record.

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


def _time_probe_panel(days: int, resamples: int) -> dict[str, Any]:
    """Time one null panel of `PROBE_SEED`: the panel, the bar panel, the readings, each window and each cell.

    Every figure is seconds. The first `score_series` call of a series length also builds the study's cached index
    sequences, so it is the slowest of its kind.

    # CHOICE: a private helper, so that `run_probe` can hold every draw of the probe inside one `try` that puts the
    # study's seed back. `PROBE_SEED` is read from the module at call time.
    """
    started = time.perf_counter()

    mark = time.perf_counter()
    synth = make_panel(PROBE_SEED, STREAM_NULL, 0, 0.0, days)
    make_seconds = time.perf_counter() - mark

    mark = time.perf_counter()
    panel = dr1.build_panel(synth.frames_4h, BAR_MS, pz1_reading.FIRST_OPEN_MS, synth.end_ms)
    build_seconds = time.perf_counter() - mark

    mark = time.perf_counter()
    readings = _panel_readings(synth, panel)
    reading_seconds = time.perf_counter() - mark

    z_by_window: dict[int, np.ndarray] = {}
    z_seconds: dict[str, float] = {}
    for window in sorted({window for _id, window, _band in pz1.CELLS}):
        mark = time.perf_counter()
        z_by_window[window] = pz1.window_z(window, panel, readings)
        z_seconds[f"window{window}"] = time.perf_counter() - mark

    cells: dict[str, dict[str, float]] = {}
    for cell_id, window, band in pz1.CELLS:
        mark = time.perf_counter()
        built = dr2.cell_series(z_by_window[window], band, panel, synth.funding)
        series_seconds = time.perf_counter() - mark
        mark = time.perf_counter()
        pz1.score_series(built.daily.net, resamples=resamples, verify_r4=False)
        net_seconds = time.perf_counter() - mark
        mark = time.perf_counter()
        pz1.score_series(built.daily.net_free, resamples=resamples, verify_r4=False)
        free_seconds = time.perf_counter() - mark
        cells[cell_id] = {
            "cellSeriesSeconds": series_seconds,
            "scoreNetSeconds": net_seconds,
            "scoreNetFreeSeconds": free_seconds,
        }
    return {
        "makePanelSeconds": make_seconds,
        "buildSeconds": build_seconds,
        "readingSeconds": reading_seconds,
        "zSeconds": z_seconds,
        "cells": cells,
        "totalSeconds": time.perf_counter() - started,
    }


def run_probe(out_dir: str | Path, *, days: int = DAYS, resamples: int = pz1.RESAMPLES) -> dict[str, Any]:
    """Time one null panel from the probe seed: the panel, the bar panel, the readings, each window and each cell.

    The file holds seconds only: no outcome, no mean and no bound. The probe passes `PROBE_SEED` to the study's
    bootstrap too: it saves the study's seed, sets `PROBE_SEED` in its place, empties the study's cache of index
    sequences, and in a `finally` puts the saved seed back and empties the cache again. The set of the seed and every
    draw of the probe lie inside the `try`.

    # CHOICE: `days` and `resamples` exist for the tests, the command line never sets them. The seconds of building
    # the bar panel, of the readings and of each window's z are written too, since they are part of reading a panel.
    """
    out = _check_out_dir(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    saved_seed = pz1.BOOT_SEED
    try:
        pz1.BOOT_SEED = PROBE_SEED
        pz1._INDEX_CACHE.clear()
        timings = _time_probe_panel(days, resamples)
    finally:
        pz1.BOOT_SEED = saved_seed
        pz1._INDEX_CACHE.clear()
    result = _clean(
        {
            "mark": PROBE_MARK,
            "probeSeed": PROBE_SEED,
            "days": days,
            "resamples": resamples,
            **timings,
        }
    )
    (out / PROBE_FILE).write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result


# 7. The command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_pz1")
    parser.add_argument("--out", required=True, help="the output folder, which must not exist or must be empty")
    parser.add_argument("--probe", action="store_true", help="a timing run on one panel of the probe seed")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the check (exit 0 PASS, 1 FAIL, 3 GENERATOR NOT CALIBRATED, 4 EMPTY BOOK) or the probe (exit 0).

    A refusal exits 2.

    # CHOICE: the verdict is not printed. The file `pz1-check.json` and the exit code carry it, and the brief allows no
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
