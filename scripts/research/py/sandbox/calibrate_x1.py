"""The calibration of the two nulls of study X1, on synthetic panels. A registered check that runs once.

SANDBOX, calibration on synthetic data, no market data read, nothing charged.

The study brief (`briefs/X1-cross-section.md`, draft 6, bullet "Calibration, before X1 runs") asks that the registered
null (`studentized-block-bootstrap`) and the second null (`book-sign-flip`) keep their level when the study's own
signal, universe, stale-score twin and book code runs on panels with no serial dependence in mean. This module runs
that check. Its seed and its design are fixed in code, the registered run is one run, and a failed calibration is
never rerun with other seeds: the registered mode refuses to start in a directory that holds a shard or a result, and
it has no seed and no panel option. (Nothing here stops a run in a second, fresh directory: a second attempt is
visible only in the handover and in the commit, and the owner and the research lead must not allow one.)

What is tested on a panel is the tested net series of a setting (`book.build_series` on the cell book and its twin
books, cost and funding at zero, so the tested net equals the tested gross), by both nulls with 500 resamples or
draws and a mean block of 5 days. A third kind of panel, `drifting` (a view), runs on `VIEW_PANELS` panels and is
printed under "View, no line": it never enters the verdict.

Lines (draft 6, gate review 5). Two properties are checked apart, and each count of panels with a figure treats a
panel with no figure as no rejection:

- The level of the nulls is held only where the tested series has mean zero: every setting of the `independent` kind
  and the 16 placebo settings of the `stressed` kind (the "level-checked" settings). Each null alone is held to
  `LINES` (1.5 times nominal, 928 checks), and in the sealed shape both nulls at 0.01 are held to `JOINT_LINE` (116
  checks).
- The 84 real-signal settings of the `stressed` kind (the "gross-checked" settings) are held to gross bounds only: in
  the sealed shape both nulls at 0.01 to `STRESSED_REAL_JOINT_LINE` (84 checks), and the mean tested t to
  `MEAN_T_BOUND` in absolute value in each shape (168 checks). Their per-null counts are printed with no line.
- A setting with more than `NO_FIGURE_LINE` panels without a figure in a kind and shape fails that check alone (400
  checks).

Order of draws inside one panel, one generator `default_rng([seed, kind_index, shape_index, panel_index])`, with
`kind_index` the position in `synth.ALL_KINDS` (the view kind has its own stream):

1. the panel (`synth.make_panel`, order in that module)
2. placebo scores for L = 1, then for L = 180 (`synth.placebo_scores`)
3. the block signs: `random((draws, n_blocks)) < 0.5` gives -1, otherwise +1, one matrix for the whole panel with
   n_blocks the number of 5-day blocks the panel's days touch
4. the bootstrap indices, one matrix per distinct series length of at least 30 days, in ascending order of length,
   `book.bootstrap_indices_fast(length, draws, rng, mean_block=5)`

Subcommands: `run` (modes `registered` and `trial`), `merge`, `timing`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import scipy

from sandbox import book, synth
from sandbox.runner import REVISION_FILE, RunnerError, r4_digest, read_commit

CALIBRATION_SEED = 20_261_203
TIMING_SEED = CALIBRATION_SEED + 1
REGISTERED_PANELS = 3_000
VIEW_PANELS = 500
REGISTERED_DRAWS = 500
MEAN_BLOCK = 5.0
LEVELS = (0.01, 0.05)
LINES = {0.01: 74, 0.05: 285}
JOINT_LINE = 51
STRESSED_REAL_JOINT_LINE = 90
MEAN_T_BOUND = 0.40
NO_FIGURE_LINE = 300
SCOPE_RULE = (
    "level-checked: kind independent, or kind stressed and the setting is a placebo; "
    "gross-checked: kind stressed and the setting is not a placebo; "
    "a panel with no figure counts as no rejection"
)
TOLERANCE = 1e-12
NULLS = ("bootstrap", "sign")
NULL_NAMES = {"bootstrap": "studentized-block-bootstrap", "sign": "book-sign-flip"}
JOINT_NAME = "both nulls"
MEAN_T_NAME = "mean tested t"
NO_FIGURE_NAME = "no figure"
BANNER = "SANDBOX, calibration on synthetic data, no market data read, nothing charged"
TRIAL_BANNER = "TRIAL, not the registered calibration"
VIEW_TITLE = "View, no line"
FORMAT = 2
FILE_SIGNALS = ("ret", "res", "high")
FILE_DIRECTIONS = book.DIRECTIONS
FILE_LS = (1, 30, 180)
FILE_HS = (1, 28)
FILE_US = (30, 100)
PLACEBO_LS = (1, 180)


class CalibrationError(Exception):
    """A refusal or an inconsistency of the calibration command."""


# 1. Settings


@dataclass(frozen=True)
class Setting:
    """One setting of the calibration: skip 0, delay 0 or 1."""

    signal: str
    direction: str
    L: int
    H: int
    U: int
    weights: str
    delay: int = 0

    @property
    def cell(self) -> book.Cell:
        return book.Cell(self.signal, self.L, 0, self.direction, self.H, self.U, self.weights, self.delay)

    @property
    def setting_id(self) -> str:
        return book.cell_id(self.cell)

    @property
    def is_placebo(self) -> bool:
        """A placebo setting has scores independent of returns, so its tested series has mean zero in every kind."""
        return self.signal == "placebo"

    @property
    def book_key(self) -> tuple[str, int, int, int, str, int]:
        """What the `mom` cell book and its twin books depend on (the direction only mirrors them)."""
        return (self.signal, self.L, self.H, self.U, self.weights, self.delay)


def build_settings() -> tuple[Setting, ...]:
    """The 100 settings: 72 with `q5`, 6 with `rk`, 6 with delay 1, 16 placebo."""
    out: list[Setting] = []
    for signal in FILE_SIGNALS:
        for direction in FILE_DIRECTIONS:
            for L in FILE_LS:
                for H in FILE_HS:
                    for U in FILE_US:
                        out.append(Setting(signal, direction, L, H, U, "q5"))
    for signal in FILE_SIGNALS:
        for direction in FILE_DIRECTIONS:
            out.append(Setting(signal, direction, 180, 28, 100, "rk"))
    for signal in FILE_SIGNALS:
        for direction in FILE_DIRECTIONS:
            out.append(Setting(signal, direction, 1, 1, 100, "q5", 1))
    for direction in FILE_DIRECTIONS:
        for L in PLACEBO_LS:
            for H in FILE_HS:
                for U in FILE_US:
                    out.append(Setting("placebo", direction, L, H, U, "q5"))
    return tuple(out)


SETTINGS = build_settings()
N_SETTINGS = len(SETTINGS)
KIND_NAMES = synth.ALL_KINDS
N_REGISTERED_KINDS = len(synth.KINDS)
N_COMBOS = N_REGISTERED_KINDS * len(synth.SHAPES)
N_VIEW_COMBOS = len(synth.VIEW_KINDS) * len(synth.SHAPES)
SEALED_INDEX = synth.SHAPES.index("sealed")


def is_level_checked(kind: str, setting: Setting) -> bool:
    """True where the tested series has mean zero: every setting of kind `independent` and the placebo settings of
    kind `stressed`. The level of each null is held there."""
    return kind == "independent" or (kind == "stressed" and setting.is_placebo)


def is_gross_checked(kind: str, setting: Setting) -> bool:
    """True for the real-signal settings of kind `stressed`, held to gross bounds only."""
    return kind == "stressed" and not setting.is_placebo


N_LEVEL_SETTINGS = sum(is_level_checked(kind, s) for kind in synth.KINDS for s in SETTINGS)
N_GROSS_SETTINGS = sum(is_gross_checked(kind, s) for kind in synth.KINDS for s in SETTINGS)
N_SEALED_SHAPES = 1
N_LEVEL_CHECKS = N_LEVEL_SETTINGS * len(synth.SHAPES) * len(NULLS) * len(LEVELS)
N_JOINT_CHECKS = N_LEVEL_SETTINGS * N_SEALED_SHAPES
N_GROSS_JOINT_CHECKS = N_GROSS_SETTINGS * N_SEALED_SHAPES
N_MEAN_T_CHECKS = N_GROSS_SETTINGS * len(synth.SHAPES)
N_NO_FIGURE_CHECKS = N_REGISTERED_KINDS * N_SETTINGS * len(synth.SHAPES)
N_ALL_CHECKS = N_LEVEL_CHECKS + N_JOINT_CHECKS + N_GROSS_JOINT_CHECKS + N_MEAN_T_CHECKS + N_NO_FIGURE_CHECKS
if (N_SETTINGS, N_LEVEL_CHECKS, N_JOINT_CHECKS, N_GROSS_JOINT_CHECKS, N_MEAN_T_CHECKS, N_NO_FIGURE_CHECKS) != (
    100,
    928,
    116,
    84,
    168,
    400,
):
    raise RuntimeError(
        "the design must have 100 settings, 928 per-null checks, 116 joint checks, 84 gross joint checks, "
        "168 mean t checks and 400 no figure checks, got "
        f"{N_SETTINGS}, {N_LEVEL_CHECKS}, {N_JOINT_CHECKS}, {N_GROSS_JOINT_CHECKS}, {N_MEAN_T_CHECKS} "
        f"and {N_NO_FIGURE_CHECKS}"
    )
if len({s.setting_id for s in SETTINGS}) != N_SETTINGS:
    raise RuntimeError("the settings must be distinct")

# The settings that share one `mom` cell book and its twin books, in order of first appearance.
GROUPS: dict[tuple[str, int, int, int, str, int], list[int]] = {}
for _index, _setting in enumerate(SETTINGS):
    GROUPS.setdefault(_setting.book_key, []).append(_index)


def combo_index(kind_index: int, shape_index: int) -> int:
    """Position of (kind, shape) in the arrays of a shard: kinds outer, shapes inner."""
    return kind_index * len(synth.SHAPES) + shape_index


def combos() -> list[tuple[int, int]]:
    """The (kind index, shape index) pairs of the registered kinds."""
    return [(k, s) for k in range(N_REGISTERED_KINDS) for s in range(len(synth.SHAPES))]


def view_combos() -> list[tuple[int, int]]:
    """The (kind index, shape index) pairs of the view kinds, indexed in `synth.ALL_KINDS`."""
    return [(N_REGISTERED_KINDS + k, s) for k in range(len(synth.VIEW_KINDS)) for s in range(len(synth.SHAPES))]


def view_total(total: int) -> int:
    """Panels of the view kind for a run of `total` panels per registered kind and shape: at most `VIEW_PANELS`."""
    return min(total, VIEW_PANELS)


def design(draws: int = REGISTERED_DRAWS) -> dict[str, Any]:
    """Every constant of the calibration, the panels' and the settings' included (JSON serialisable)."""
    return {
        "study": "x1-calibration",
        "synth": synth.design(),
        "synthHash": synth.design_hash(),
        "settings": [
            {
                "id": s.setting_id,
                "signal": s.signal,
                "direction": s.direction,
                "L": s.L,
                "S": 0,
                "H": s.H,
                "U": s.U,
                "weights": s.weights,
                "delay": s.delay,
                "staleLags": list(book.stale_lags(s.cell)),
            }
            for s in SETTINGS
        ],
        "tested": "tested net of book.build_series(cell book, twin books), cost and funding zero",
        "checks": N_LEVEL_CHECKS,
        "jointChecks": N_JOINT_CHECKS,
        "grossJointChecks": N_GROSS_JOINT_CHECKS,
        "meanTChecks": N_MEAN_T_CHECKS,
        "noFigureChecks": N_NO_FIGURE_CHECKS,
        "scopeRule": SCOPE_RULE,
        "draws": draws,
        "meanBlock": MEAN_BLOCK,
        "signBlockDays": book.SIGN_BLOCK_DAYS,
        "levels": list(LEVELS),
        "lines": {f"{level}": LINES[level] for level in LEVELS},
        "jointLine": JOINT_LINE,
        "stressedRealJointLine": STRESSED_REAL_JOINT_LINE,
        "meanTBound": MEAN_T_BOUND,
        "noFigureLine": NO_FIGURE_LINE,
        "registeredPanels": REGISTERED_PANELS,
        "viewKinds": list(synth.VIEW_KINDS),
        "viewPanels": VIEW_PANELS,
        "tolerance": TOLERANCE,
        "seed": CALIBRATION_SEED,
        "costAndFunding": "zero",
        "drawOrder": ["panel", "placebo L=1", "placebo L=180", "block signs", "bootstrap indices by ascending length"],
    }


def design_hash(draws: int = REGISTERED_DRAWS) -> str:
    return hashlib.sha256(synth.canonical_json(design(draws)).encode("ascii")).hexdigest()


# 2. One panel


def compute_combo(
    seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Run all settings on one panel of a kind and shape.

    `kind_index` is the position in `synth.ALL_KINDS` (the view kind comes after the registered kinds). Returns
    (p_bootstrap, p_sign, stat), each of shape (100,) in the order of `SETTINGS`, `stat` being the observed tested t.
    A setting with no figure has NaN in all three. The seed of the registered calibration is accepted only with
    `registered=True`, which the registered mode of the command sets.
    """
    if seed == CALIBRATION_SEED and not registered:
        raise CalibrationError("the registered seed is used by the registered mode only")
    if draws < 1:
        raise ValueError("draws must be positive")
    kind, shape = KIND_NAMES[kind_index], synth.SHAPES[shape_index]
    rng = np.random.default_rng([seed, kind_index, shape_index, panel_index])
    sp = synth.make_panel(rng, kind, shape)
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in PLACEBO_LS}
    panel = sp.panel
    returns, last_bar = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    cost = book.zero_cost(panel)
    rate_open, rate_intraday = book.zero_funding(panel)
    residuals = book.residual_returns(panel)

    scores: dict[tuple[str, int], np.ndarray] = {}

    def score_of(signal: str, L: int) -> np.ndarray:
        key = (signal, L)
        if key not in scores:
            if signal == "placebo":
                scores[key] = placebo[L]
            else:
                scores[key] = book.signal(panel, signal, L, 0, residuals=residuals if signal == "res" else None)
        return scores[key]

    series_list: list[book.Series | None] = [None] * N_SETTINGS
    for members in GROUPS.values():
        first = SETTINGS[members[0]]
        mom_cell = book.Cell(first.signal, first.L, 0, "mom", first.H, first.U, first.weights, first.delay)
        cell_book, twins = book.twin_books(
            panel,
            returns,
            last_bar,
            score_of(first.signal, first.L),
            rank,
            cost,
            rate_open,
            rate_intraday,
            cell=mom_cell,
        )
        for j in members:
            if SETTINGS[j].direction == "rev":
                series_list[j] = book.build_series(
                    book.mirror(cell_book), tuple(book.mirror(b) for b in twins), judge_from=sp.judge_from
                )
            else:
                series_list[j] = book.build_series(cell_book, twins, judge_from=sp.judge_from)

    all_blocks = book.sign_blocks(panel.days)
    first_block = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first_block + 1
    signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)

    p_boot = np.full(N_SETTINGS, np.nan)
    p_sign = np.full(N_SETTINGS, np.nan)
    stat = np.full(N_SETTINGS, np.nan)
    by_length: dict[int, list[int]] = {}
    for j, series in enumerate(series_list):
        assert series is not None and series.tested_net is not None
        length = len(series.tested_net)
        if length >= book.MIN_STAT_DAYS:
            by_length.setdefault(length, []).append(j)
    for length in sorted(by_length):
        indices = book.bootstrap_indices_fast(length, draws, rng, mean_block=MEAN_BLOCK)
        for j in by_length[length]:
            series = series_list[j]
            assert series is not None
            assert series.tested_net is not None and series.tested_gross is not None
            assert series.tested_funding is not None
            p_b, t_obs = book.bootstrap_p(series.tested_net, indices)
            if math.isnan(t_obs):
                continue
            blocks = all_blocks[series.start :] - first_block
            p_s, _ = book.sign_flip_p(series.tested_gross, series.cost, series.tested_funding, blocks, signs)
            p_boot[j], p_sign[j], stat[j] = p_b, p_s, t_obs
    return p_boot, p_sign, stat


# 3. Counts, lines and the verdict


def count_at_most(p: np.ndarray, level: float) -> np.ndarray:
    """Number of panels (axis 1 of a (combo, panel, setting) array) with p at most `level`, to a tolerance."""
    with np.errstate(invalid="ignore"):
        return (p <= level + TOLERANCE).sum(axis=1).astype(np.int64)


def summarize(p_boot: np.ndarray, p_sign: np.ndarray, stat: np.ndarray) -> dict[str, Any]:
    """Every count and summary of the report from the arrays of shape (combo, panel, setting)."""
    for name, arr in (("p_boot", p_boot), ("p_sign", p_sign), ("stat", stat)):
        if arr.ndim != 3 or arr.shape[2] != N_SETTINGS or arr.shape != p_boot.shape:
            raise ValueError(f"{name} must have the shape (combos, panels, {N_SETTINGS}) of p_boot")
    n_combos = p_boot.shape[0]
    stat64 = stat.astype(np.float64)
    with_figure = np.isfinite(stat64)
    n_figure = with_figure.sum(axis=1)
    # A panel with no figure counts as no rejection in every count, whatever its p values hold.
    p_boot = np.where(with_figure, p_boot, np.nan)
    p_sign = np.where(with_figure, p_sign, np.nan)
    counts = {
        "bootstrap": {level: count_at_most(p_boot, level) for level in LEVELS},
        "sign": {level: count_at_most(p_sign, level) for level in LEVELS},
    }
    with np.errstate(invalid="ignore"):
        both = ((p_boot <= LEVELS[0] + TOLERANCE) & (p_sign <= LEVELS[0] + TOLERANCE)).sum(axis=1).astype(np.int64)
    mean = np.full((n_combos, N_SETTINGS), np.nan)
    sd = np.full((n_combos, N_SETTINGS), np.nan)
    for c in range(n_combos):
        for j in range(N_SETTINGS):
            values = stat64[c, with_figure[c, :, j], j]
            if len(values) >= 1:
                mean[c, j] = values.mean()
            if len(values) >= 2:
                sd[c, j] = values.std(ddof=1)
    return {
        "panels": int(p_boot.shape[1]),
        "combos": n_combos,
        "counts": counts,
        "noFigure": (p_boot.shape[1] - n_figure).astype(np.int64),
        "statMean": mean,
        "statSd": sd,
        "bothAt001": both,
    }


def scaled_line(line: int, panels: int) -> int:
    """`ceil(line * panels / REGISTERED_PANELS)`, in integers. For the registered 3,000 panels it is `line`."""
    return -(-line * panels // REGISTERED_PANELS)


def _entry(
    kind: str,
    shape: str,
    setting: Setting,
    no_figure: int,
    check: str,
    null: str,
    level: float | None,
    count: float | int | None,
    line: float | int,
    reason: str,
) -> dict[str, Any]:
    """One failed check as the report and the result file hold it."""
    return {
        "kind": kind,
        "shape": shape,
        "setting": setting.setting_id,
        "check": check,
        "null": null,
        "level": level,
        "count": count,
        "line": line,
        "noFigure": no_figure,
        "reasons": [reason],
    }


def checks_above_lines(
    summary: dict[str, Any], panels: int | None = None, *, scaled: bool = False
) -> list[dict[str, Any]]:
    """The checks of the registered kinds and shapes that fail their lines.

    The count lines are scaled to `panels` (default: the summary's own count) by `ceil(line * panels / 3000)`, which
    is the registered line itself at 3,000 panels. The mean t bound is a bound on a mean and is never scaled. The
    checks, with their counts at 3,000 panels:

    - "level": one count of one null at one level in a level-checked setting (928),
    - "joint": in the sealed shape, the count of panels where both nulls give p at most 0.01, in a level-checked
      setting (116),
    - "grossJoint": the same count in a gross-checked setting, against `STRESSED_REAL_JOINT_LINE` (84),
    - "meanT": the mean tested t of a gross-checked setting, in absolute value, against `MEAN_T_BOUND`, a mean that
      is not a number failing (168),
    - "noFigure": the panels of a setting without a figure, against `NO_FIGURE_LINE`, in every setting (400).

    Each entry names its check, so a setting above its no-figure line fails that check alone. With `scaled` (a
    trial) the reasons read "above the scaled line" instead of "above the line".
    """
    word = "above the scaled line" if scaled else "above the line"
    gross_word = "above the scaled gross line" if scaled else "above the gross line"
    if summary["combos"] != N_COMBOS:
        raise ValueError(f"the checks cover the {N_COMBOS} combos of the registered kinds and shapes")
    count_panels = summary["panels"] if panels is None else panels
    out: list[dict[str, Any]] = []
    for c, (k, s) in enumerate(combos()):
        kind, shape = synth.KINDS[k], synth.SHAPES[s]
        sealed = s == SEALED_INDEX
        for j, setting in enumerate(SETTINGS):
            no_figure = int(summary["noFigure"][c, j])
            if is_level_checked(kind, setting):
                for null in NULLS:
                    for level in LEVELS:
                        count = int(summary["counts"][null][level][c, j])
                        line = scaled_line(LINES[level], count_panels)
                        if count > line:
                            reason = f"count {word}"
                            out.append(
                                _entry(
                                    kind,
                                    shape,
                                    setting,
                                    no_figure,
                                    "level",
                                    NULL_NAMES[null],
                                    level,
                                    count,
                                    line,
                                    reason,
                                )
                            )
                if sealed:
                    count = int(summary["bothAt001"][c, j])
                    line = scaled_line(JOINT_LINE, count_panels)
                    if count > line:
                        reason = f"count {word}"
                        out.append(
                            _entry(kind, shape, setting, no_figure, "joint", JOINT_NAME, LEVELS[0], count, line, reason)
                        )
            elif is_gross_checked(kind, setting):
                if sealed:
                    count = int(summary["bothAt001"][c, j])
                    line = scaled_line(STRESSED_REAL_JOINT_LINE, count_panels)
                    if count > line:
                        reason = f"joint {gross_word}"
                        out.append(
                            _entry(
                                kind,
                                shape,
                                setting,
                                no_figure,
                                "grossJoint",
                                JOINT_NAME,
                                LEVELS[0],
                                count,
                                line,
                                reason,
                            )
                        )
                mean = float(summary["statMean"][c, j])
                if math.isnan(mean) or abs(mean) > MEAN_T_BOUND + TOLERANCE:
                    shown = None if math.isnan(mean) else mean
                    reason = "mean t above the bound"
                    out.append(
                        _entry(kind, shape, setting, no_figure, "meanT", MEAN_T_NAME, None, shown, MEAN_T_BOUND, reason)
                    )
            line = scaled_line(NO_FIGURE_LINE, count_panels)
            if no_figure > line:
                reason = f"no figure {word}"
                out.append(
                    _entry(kind, shape, setting, no_figure, "noFigure", NO_FIGURE_NAME, None, no_figure, line, reason)
                )
    return out


def failed_checks(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """The checks that fail, for a summary of the registered 3,000 panels (74 and 285 of 3,000 per null at 0.01 and
    0.05 and 51 of 3,000 for both nulls at 0.01 in the sealed shape, in the level-checked settings. 90 of 3,000 for
    both nulls at 0.01 in the sealed shape and a mean t of at most 0.40 in absolute value, in the gross-checked
    settings. 300 panels without a figure, in every setting)."""
    if summary["panels"] != REGISTERED_PANELS:
        raise ValueError(f"the lines apply to {REGISTERED_PANELS} panels, the summary has {summary['panels']}")
    return checks_above_lines(summary)


# 4. Files


def _publish(tmp: Path, final: Path) -> None:
    """Move a finished temporary file to its final name, refusing to overwrite."""
    try:
        os.link(tmp, final)
    except FileExistsError as exc:
        tmp.unlink(missing_ok=True)
        raise CalibrationError(f"{final.name} already exists") from exc
    tmp.unlink()


def _write_bytes_atomic(final: Path, data: bytes) -> None:
    tmp = final.with_name(f".{final.name}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _publish(tmp, final)


SHARD_NUMBERS = r"shard-(0|[1-9][0-9]*)-of-([1-9][0-9]*)"
SHARD_RE = re.compile(rf"^{SHARD_NUMBERS}\.json$")
SHARD_NPZ_RE = re.compile(rf"^{SHARD_NUMBERS}\.npz$")
PACKAGE_DIR = Path(__file__).resolve().parent
ENVIRONMENT_KEYS = ("python", "numpy", "scipy", "pandas", "machine")


def code_digest(package_dir: Path | None = None) -> str:
    """sha256 over the code that makes and merges the shards: every `*.py` file of the `sandbox` package folder except
    the `tests` folder, in sorted POSIX relative path order, each as the relative path, a zero byte, the file bytes and
    a zero byte (the scheme of `runner.r4_digest`), then the digest of the `r4` package. Lowercase hex."""
    root = PACKAGE_DIR if package_dir is None else Path(package_dir)
    files = sorted(
        (p for p in root.rglob("*.py") if p.is_file() and p.relative_to(root).parts[0] != "tests"),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    hasher = hashlib.sha256()
    for path in files:
        hasher.update(path.relative_to(root).as_posix().encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(path.read_bytes())
        hasher.update(b"\x00")
    hasher.update(r4_digest().encode("ascii"))
    return hasher.hexdigest().lower()


def environment() -> dict[str, str]:
    """The interpreter and the libraries that make the numbers, as strings."""
    return {
        "python": platform.python_version(),
        "numpy": str(np.__version__),
        "scipy": str(scipy.__version__),
        "pandas": str(pd.__version__),
        "machine": platform.machine(),
    }


def _canonical_shard_jsons(out: Path) -> list[Path]:
    """The canonical shard record files of a folder, in name order. A file that looks like a shard file but has a
    non-canonical name (a leading zero, a letter) is refused instead of ignored."""
    for path in sorted([*out.glob("shard-*-of-*.json"), *out.glob("shard-*-of-*.npz")]):
        regex = SHARD_RE if path.suffix == ".json" else SHARD_NPZ_RE
        if regex.fullmatch(path.name) is None:
            raise CalibrationError(
                f"{path.name} is not a canonical shard file name (shard-<i>-of-<n>, no leading zeros)"
            )
    return sorted(out.glob("shard-*-of-*.json"))


def shard_paths(out: Path, index: int, count: int) -> tuple[Path, Path]:
    return out / f"shard-{index}-of-{count}.json", out / f"shard-{index}-of-{count}.npz"


def expected_panels(index: int, count: int, total: int) -> list[int]:
    return [p for p in range(total) if p % count == index]


def parse_shard_spec(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d+)/(\d+)", text)
    if match is None:
        raise CalibrationError("--shard must read <i>/<n>")
    index, count = int(match.group(1)), int(match.group(2))
    if count < 1 or index >= count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return index, count


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CalibrationError(f"cannot read {path.name}") from exc
    if not isinstance(data, dict):
        raise CalibrationError(f"{path.name} is not a shard record")
    return data


def _meta(mode: str, seed: int, index: int, count: int, total: int, draws: int, commit: str) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "mode": mode,
        "banner": BANNER if mode == "registered" else f"{BANNER}. {TRIAL_BANNER}",
        "seed": seed,
        "shard": index,
        "of": count,
        "panelsTotal": total,
        "viewPanelsTotal": view_total(total),
        "draws": draws,
        "designHash": design_hash(draws),
        "commit": commit,
        "codeDigest": code_digest(),
        "environment": environment(),
    }


def check_directory(out: Path, meta: dict[str, Any]) -> None:
    """Refuse to start a shard when its files or a result exist, or when the shards present do not match."""
    index, count = meta["shard"], meta["of"]
    json_path, npz_path = shard_paths(out, index, count)
    if (out / "calibration.json").exists() or (out / "calibration.md").exists():
        raise CalibrationError("calibration.json exists, the calibration is done and is not rerun")
    if json_path.exists() or npz_path.exists():
        raise CalibrationError(f"{json_path.name} or its data file already exists, nothing is overwritten")
    for other in _canonical_shard_jsons(out):
        record = _read_json(other)
        for key in (
            "format",
            "mode",
            "of",
            "designHash",
            "commit",
            "codeDigest",
            "environment",
            "seed",
            "panelsTotal",
            "viewPanelsTotal",
            "draws",
        ):
            if record.get(key) != meta[key]:
                raise CalibrationError(f"{other.name} has another {key}, this directory belongs to another run")


def write_shard(
    out: Path,
    meta: dict[str, Any],
    panels: Sequence[int],
    p_boot: np.ndarray,
    p_sign: np.ndarray,
    stat: np.ndarray,
    view_panels: Sequence[int],
    view_p_boot: np.ndarray,
    view_p_sign: np.ndarray,
    view_stat: np.ndarray,
) -> Path:
    """Write the data file, then the JSON that names it (the JSON is the marker of a complete shard)."""
    json_path, npz_path = shard_paths(out, meta["shard"], meta["of"])
    shape = (N_COMBOS, len(panels), N_SETTINGS)
    for name, arr in (("p_boot", p_boot), ("p_sign", p_sign), ("stat", stat)):
        if arr.shape != shape:
            raise ValueError(f"{name} must have shape {shape}")
    view_shape = (N_VIEW_COMBOS, len(view_panels), N_SETTINGS)
    for name, arr in (("view_p_boot", view_p_boot), ("view_p_sign", view_p_sign), ("view_stat", view_stat)):
        if arr.shape != view_shape:
            raise ValueError(f"{name} must have shape {view_shape}")
    tmp = npz_path.with_name(f".{npz_path.name}.tmp")
    with open(tmp, "wb") as handle:
        np.savez(
            handle,
            panels=np.asarray(panels, dtype=np.int64),
            p_boot=p_boot.astype(np.float64),
            p_sign=p_sign.astype(np.float64),
            stat=stat.astype(np.float32),
            view_panels=np.asarray(view_panels, dtype=np.int64),
            view_p_boot=view_p_boot.astype(np.float64),
            view_p_sign=view_p_sign.astype(np.float64),
            view_stat=view_stat.astype(np.float32),
        )
        handle.flush()
        os.fsync(handle.fileno())
    sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
    _publish(tmp, npz_path)
    record = {
        **meta,
        "panels": [int(p) for p in panels],
        "viewPanels": [int(p) for p in view_panels],
        "npzSha256": sha,
        "settings": N_SETTINGS,
    }
    _write_bytes_atomic(json_path, (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    return json_path


def _run_shard(
    out: Path,
    mode: str,
    seed: int,
    total: int,
    draws: int,
    index: int,
    count: int,
    revision_file: str | os.PathLike[str],
) -> Path:
    commit = read_commit(revision_file)
    meta = _meta(mode, seed, index, count, total, draws, commit)
    out.mkdir(parents=True, exist_ok=True)
    check_directory(out, meta)
    panels = expected_panels(index, count, total)
    views = expected_panels(index, count, view_total(total))
    shape = (N_COMBOS, len(panels), N_SETTINGS)
    view_shape = (N_VIEW_COMBOS, len(views), N_SETTINGS)
    p_boot, p_sign, stat = (np.full(shape, np.nan) for _ in range(3))
    view_p_boot, view_p_sign, view_stat = (np.full(view_shape, np.nan) for _ in range(3))
    registered = mode == "registered"
    for a, p in enumerate(panels):
        for k, s in combos():
            c = combo_index(k, s)
            p_boot[c, a], p_sign[c, a], stat[c, a] = compute_combo(seed, k, s, p, draws, registered=registered)
    for a, p in enumerate(views):
        for v, (k, s) in enumerate(view_combos()):
            view_p_boot[v, a], view_p_sign[v, a], view_stat[v, a] = compute_combo(
                seed, k, s, p, draws, registered=registered
            )
    return write_shard(out, meta, panels, p_boot, p_sign, stat, views, view_p_boot, view_p_sign, view_stat)


def run_registered(
    out: str | os.PathLike[str],
    shard_index: int,
    shard_count: int,
    *,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
) -> Path:
    """The registered mode: the fixed seed, 3,000 panels per kind and shape and 500 of the view kind, 500 draws. No
    seed, no panel option."""
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return _run_shard(
        Path(out),
        "registered",
        CALIBRATION_SEED,
        REGISTERED_PANELS,
        REGISTERED_DRAWS,
        shard_index,
        shard_count,
        revision_file,
    )


def run_trial(
    out: str | os.PathLike[str],
    seed: int,
    panels: int,
    shard_index: int = 0,
    shard_count: int = 1,
    *,
    draws: int = REGISTERED_DRAWS,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
) -> Path:
    """The trial mode, for tests and trials: any seed but the registered one."""
    if seed == CALIBRATION_SEED:
        raise CalibrationError("the registered seed is not a trial seed")
    if panels < 1:
        raise CalibrationError("--panels must be positive")
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return _run_shard(Path(out), "trial", seed, panels, draws, shard_index, shard_count, revision_file)


# 5. Merge


ARRAY_NAMES = ("p_boot", "p_sign", "stat")
VIEW_ARRAY_NAMES = ("view_p_boot", "view_p_sign", "view_stat")


def _check_provenance_fields(name: str, record: dict[str, Any]) -> None:
    """A shard must carry the digest of the code and the environment that made it, in the stored form."""
    digest, env = record.get("codeDigest"), record.get("environment")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise CalibrationError(f"{name} has no valid codeDigest, shards made before it was recorded are not merged")
    if (
        not isinstance(env, dict)
        or sorted(env) != sorted(ENVIRONMENT_KEYS)
        or not all(isinstance(v, str) and v for v in env.values())
    ):
        raise CalibrationError(f"{name} has no valid environment, shards made before it was recorded are not merged")


def _check_p_and_figures(
    name: str, arrays: dict[str, np.ndarray], names: tuple[str, str, str], panel_ids: list[int], draws: int
) -> None:
    """A figure is finite if and only if both p values are, and a finite p has the form (1 + count) / (1 + draws), so
    it lies in [1 / (draws + 1), 1]. Nothing else (an infinity included) is a stored value."""
    p_boot, p_sign, stat = (np.asarray(arrays[n], dtype=np.float64) for n in names)
    low = 1.0 / (draws + 1)
    fin_stat, fin_boot, fin_sign = np.isfinite(stat), np.isfinite(p_boot), np.isfinite(p_sign)
    bad = (fin_stat != fin_boot) | (fin_stat != fin_sign)
    bad |= np.isinf(stat) | np.isinf(p_boot) | np.isinf(p_sign)
    bad |= fin_boot & ((p_boot < low) | (p_boot > 1.0))
    bad |= fin_sign & ((p_sign < low) | (p_sign > 1.0))
    if bad.any():
        c, a, j = (int(x) for x in np.argwhere(bad)[0])
        view = "view " if names[0].startswith("view_") else ""
        raise CalibrationError(
            f"{name} holds an inconsistent p value or figure at {view}combo {c}, panel {panel_ids[a]}, setting {j}"
        )


def load_shards(out: Path) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Read every shard of one run, check them against each other, and return (record, arrays by name).

    The arrays have shape (combo, panel, setting) with the panels in ascending order of panel index. The view arrays
    (`view_p_boot`, `view_p_sign`, `view_stat`) have the view combos in place of the registered ones. A shard of
    another format (a shard of format 1 has the floor share and no view) is refused.
    """
    records: dict[int, dict[str, Any]] = {}
    count = None
    for path in _canonical_shard_jsons(out):
        match = SHARD_RE.fullmatch(path.name)
        assert match is not None
        index, of = int(match.group(1)), int(match.group(2))
        record = _read_json(path)
        if record.get("format") != FORMAT:
            raise CalibrationError(
                f"{path.name} has format {record.get('format')}, this code reads format {FORMAT} only"
            )
        _check_provenance_fields(path.name, record)
        if record.get("shard") != index or record.get("of") != of:
            raise CalibrationError(f"{path.name} names another shard than its file")
        if count is None:
            count = of
        if of != count:
            raise CalibrationError("the shards in the directory have different n")
        records[index] = record
    if count is None:
        raise CalibrationError("no shard in the directory")
    missing = [i for i in range(count) if i not in records]
    if missing:
        raise CalibrationError(f"missing shards {missing} of {count}")
    first = records[0]
    for index, record in records.items():
        for key in (
            "format",
            "mode",
            "seed",
            "panelsTotal",
            "viewPanelsTotal",
            "draws",
            "designHash",
            "commit",
            "codeDigest",
            "environment",
        ):
            if record.get(key) != first.get(key):
                raise CalibrationError(f"shard {index} differs from shard 0 in {key}")
    mode, seed, total, draws = first["mode"], first["seed"], first["panelsTotal"], first["draws"]
    if mode not in ("registered", "trial"):
        raise CalibrationError("unknown mode")
    if first["designHash"] != design_hash(draws):
        raise CalibrationError("the design hash of the shards is not the design of this code")
    if first["codeDigest"] != code_digest():
        raise CalibrationError("the code that made the shards is not the code that merges them")
    if first["viewPanelsTotal"] != view_total(total):
        raise CalibrationError("the view panels of the shards are not those of this code")
    if mode == "registered" and (seed != CALIBRATION_SEED or total != REGISTERED_PANELS or draws != REGISTERED_DRAWS):
        raise CalibrationError("registered shards must carry the registered seed, panels and draws")
    if mode == "trial" and seed == CALIBRATION_SEED:
        raise CalibrationError("trial shards must not carry the registered seed")
    parts: dict[str, list[np.ndarray]] = {name: [] for name in (*ARRAY_NAMES, *VIEW_ARRAY_NAMES)}
    panels: list[np.ndarray] = []
    view_panels: list[np.ndarray] = []
    for index in range(count):
        record = records[index]
        _, npz_path = shard_paths(out, index, count)
        try:
            raw = npz_path.read_bytes()
        except OSError as exc:
            raise CalibrationError(f"cannot read {npz_path.name}") from exc
        if hashlib.sha256(raw).hexdigest() != record.get("npzSha256"):
            raise CalibrationError(f"{npz_path.name} does not match its record")
        with np.load(npz_path) as data:
            shard_panels = np.asarray(data["panels"], dtype=np.int64)
            shard_views = np.asarray(data["view_panels"], dtype=np.int64)
            arrays = {name: np.asarray(data[name]) for name in parts}
        want = expected_panels(index, count, total)
        want_views = expected_panels(index, count, view_total(total))
        if shard_panels.tolist() != want or record.get("panels") != want:
            raise CalibrationError(f"shard {index} does not hold exactly its panels")
        if shard_views.tolist() != want_views or record.get("viewPanels") != want_views:
            raise CalibrationError(f"shard {index} does not hold exactly its view panels")
        for name, arr in arrays.items():
            is_view = name in VIEW_ARRAY_NAMES
            expected_shape = (N_VIEW_COMBOS if is_view else N_COMBOS, len(want_views if is_view else want), N_SETTINGS)
            if arr.shape != expected_shape:
                raise CalibrationError(f"{name} of shard {index} has the wrong shape")
            parts[name].append(arr)
        _check_p_and_figures(npz_path.name, arrays, VIEW_ARRAY_NAMES, want_views, draws)
        _check_p_and_figures(npz_path.name, arrays, ARRAY_NAMES, want, draws)
        panels.append(shard_panels)
        view_panels.append(shard_views)
    merged: dict[str, np.ndarray] = {}
    for label, found, names, wanted in (
        ("panel", panels, ARRAY_NAMES, total),
        ("view panel", view_panels, VIEW_ARRAY_NAMES, view_total(total)),
    ):
        every = np.concatenate(found)
        if len(np.unique(every)) != len(every) or sorted(every.tolist()) != list(range(wanted)):
            raise CalibrationError(f"every {label} index must be present exactly once")
        order = np.argsort(every, kind="stable")
        for name in names:
            merged[name] = np.concatenate(parts[name], axis=1)[:, order, :]
    return first, merged


def scope_of(kind: str, setting: Setting) -> str | None:
    """ "level" or "gross" for a setting of a registered kind, None for a kind with no line (the view kind)."""
    if is_level_checked(kind, setting):
        return "level"
    if is_gross_checked(kind, setting):
        return "gross"
    return None


def _num(x: float) -> float | None:
    return None if not math.isfinite(x) else float(x)


def _combo_rows(
    summary: dict[str, Any], combo_list: list[tuple[int, int]], names: Sequence[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The per-setting rows and the pooled counts of a summary whose combos are `combo_list` (a kind index in
    `synth.ALL_KINDS` and a shape index each)."""
    combo_rows = []
    pooled = []
    for c, (k, s) in enumerate(combo_list):
        shape_name = synth.SHAPES[s]
        settings_rows = []
        for j, setting in enumerate(SETTINGS):
            row: dict[str, Any] = {
                "id": setting.setting_id,
                "noFigure": int(summary["noFigure"][c, j]),
                "counts": {
                    NULL_NAMES[null]: {f"{level}": int(summary["counts"][null][level][c, j]) for level in LEVELS}
                    for null in NULLS
                },
                "statMean": _num(summary["statMean"][c, j]),
                "statSd": _num(summary["statSd"][c, j]),
                "scope": scope_of(names[k], setting),
            }
            if shape_name == "sealed":
                row["bothNullsAt0.01"] = int(summary["bothAt001"][c, j])
            settings_rows.append(row)
        combo_rows.append({"kind": names[k], "shape": shape_name, "settings": settings_rows})
        for null in NULLS:
            pooled.append(
                {
                    "kind": names[k],
                    "shape": shape_name,
                    "null": NULL_NAMES[null],
                    **{f"count{level}": int(summary["counts"][null][level][c].sum()) for level in LEVELS},
                    "panelSettings": int(summary["panels"] * N_SETTINGS),
                    "panelSettingsWithFigure": int(summary["panels"] * N_SETTINGS - summary["noFigure"][c].sum()),
                }
            )
        if shape_name == "sealed":
            pooled.append(
                {
                    "kind": names[k],
                    "shape": shape_name,
                    "null": JOINT_NAME,
                    "count0.01": int(summary["bothAt001"][c].sum()),
                    "panelSettings": int(summary["panels"] * N_SETTINGS),
                    "panelSettingsWithFigure": int(summary["panels"] * N_SETTINGS - summary["noFigure"][c].sum()),
                }
            )
    return combo_rows, pooled


def build_result(record: dict[str, Any], arrays: dict[str, np.ndarray]) -> dict[str, Any]:
    """The content of `calibration.json` from the shard record and the merged arrays."""
    mode, draws = record["mode"], record["draws"]
    summary = summarize(arrays["p_boot"], arrays["p_sign"], arrays["stat"])
    view_summary = summarize(arrays["view_p_boot"], arrays["view_p_sign"], arrays["view_stat"])
    combo_rows, pooled = _combo_rows(summary, combos(), synth.KINDS)
    view_rows, view_pooled = _combo_rows(view_summary, view_combos(), KIND_NAMES)
    result: dict[str, Any] = {
        "banner": BANNER if mode == "registered" else f"{BANNER}. {TRIAL_BANNER}",
        "mode": mode,
        "design": design(draws),
        "designHash": record["designHash"],
        "commit": record["commit"],
        "codeDigest": record["codeDigest"],
        "environment": record["environment"],
        "seed": record["seed"],
        "panels": record["panelsTotal"],
        "viewPanels": record["viewPanelsTotal"],
        "draws": draws,
        "checks": N_LEVEL_CHECKS,
        "jointChecks": N_JOINT_CHECKS,
        "grossJointChecks": N_GROSS_JOINT_CHECKS,
        "meanTChecks": N_MEAN_T_CHECKS,
        "noFigureChecks": N_NO_FIGURE_CHECKS,
        "allChecks": N_ALL_CHECKS,
        "lines": {f"{level}": LINES[level] for level in LEVELS}
        | {
            "joint": JOINT_LINE,
            "grossJoint": STRESSED_REAL_JOINT_LINE,
            "meanT": MEAN_T_BOUND,
            "noFigure": NO_FIGURE_LINE,
        },
        "pooled": pooled,
        "combos": combo_rows,
        "view": {
            "title": VIEW_TITLE,
            "note": "never part of the verdict",
            "panels": record["viewPanelsTotal"],
            "pooled": view_pooled,
            "combos": view_rows,
        },
    }
    if mode == "registered":
        failed = failed_checks(summary)
        result["failedChecks"] = failed
        result["verdict"] = "PASS" if not failed else "FAIL"
    else:
        result["scaledLines"] = {f"{level}": scaled_line(LINES[level], record["panelsTotal"]) for level in LEVELS} | {
            "joint": scaled_line(JOINT_LINE, record["panelsTotal"]),
            "grossJoint": scaled_line(STRESSED_REAL_JOINT_LINE, record["panelsTotal"]),
            "noFigure": scaled_line(NO_FIGURE_LINE, record["panelsTotal"]),
        }
        result["aboveScaledLine"] = checks_above_lines(summary, scaled=True)
        result["verdict"] = "trial"
    return result


def _fmt(x: float | None, digits: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


PRINTED_NO_LINE = "printed, no line"


def _render_combo(combo: dict[str, Any], heading: str, gross_line: int | None = None) -> list[str]:
    """One table per kind and shape. In a registered combo a column names, per setting, whether the per-null counts
    are held to a line or are "printed, no line" (a gross-checked setting), and a gross-checked setting shows its
    mean t against `MEAN_T_BOUND` and, in the sealed shape, its joint count against `gross_line`."""
    sealed = combo["shape"] == "sealed"
    registered = any(row.get("scope") is not None for row in combo["settings"])
    lines = [
        f"{heading} {combo['kind']}, {combo['shape']}",
        "",
        "Counts of panels per null and level, panels without a figure, mean and standard deviation of the tested t "
        "over panels with a figure" + (", and panels in which both nulls give p at most 0.01." if sealed else "."),
        "",
    ]
    head = "| Setting | noFigure | Bootstrap 0.01 | Bootstrap 0.05 | Sign 0.01 | Sign 0.05 | t mean | t sd |"
    align = "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    if sealed:
        head += " Both at 0.01 |"
        align += " ---: |"
    if registered:
        head += " Per-null counts |"
        align += " :--- |"
    lines += [head, align]
    for row in combo["settings"]:
        boot = row["counts"][NULL_NAMES["bootstrap"]]
        sign = row["counts"][NULL_NAMES["sign"]]
        gross = row.get("scope") == "gross"
        t_mean = _fmt(row["statMean"])
        both = row.get("bothNullsAt0.01")
        if gross:
            t_mean += f" (bound {MEAN_T_BOUND:.2f})"
            if sealed and gross_line is not None:
                both = f"{both} (line {gross_line})"
        text = (
            f"| {row['id']} | {row['noFigure']} | {boot['0.01']} | {boot['0.05']} "
            f"| {sign['0.01']} | {sign['0.05']} "
            f"| {t_mean} | {_fmt(row['statSd'])} |"
        )
        if sealed:
            text += f" {both} |"
        if registered:
            text += f" {PRINTED_NO_LINE if gross else 'held'} |"
        lines.append(text)
    lines.append("")
    return lines


def _render_pooled(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| Kind | Shape | Null | At 0.01 | At 0.05 | Panel-settings with a figure | Panel-settings |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        at_05 = row.get("count0.05", "n/a")
        lines.append(
            f"| {row['kind']} | {row['shape']} | {row['null']} | {row['count0.01']} | {at_05} "
            f"| {row['panelSettingsWithFigure']} | {row['panelSettings']} |"
        )
    lines.append("")
    return lines


def _fmt_check_value(x: float | int | None) -> str:
    if x is None:
        return "n/a"
    return f"{x:.3f}" if isinstance(x, float) else str(x)


def _render_check_table(rows: list[dict[str, Any]], line_name: str) -> list[str]:
    lines = [
        f"| Kind | Shape | Setting | Check | Null | Level | Count | {line_name} | noFigure | Reason |",
        "| :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- |",
    ]
    for f in rows:
        level = "n/a" if f["level"] is None else f["level"]
        lines.append(
            f"| {f['kind']} | {f['shape']} | {f['setting']} | {f['check']} | {f['null']} | {level} "
            f"| {_fmt_check_value(f['count'])} | {_fmt_check_value(f['line'])} | {f['noFigure']} "
            f"| {', '.join(f['reasons'])} |"
        )
    lines.append("")
    return lines


def render_markdown(result: dict[str, Any]) -> str:
    """The tables and the verdict in plain words."""
    trial = result["mode"] == "trial"
    lines = [f"# {BANNER}", ""]
    if trial:
        lines += [
            f"{TRIAL_BANNER}. The counts below come from {result['panels']} panels per kind and shape and are "
            "tested against no registered line. A count above a line scaled to the panel count is marked "
            '"above the scaled line", which is a mark and no verdict.',
            "",
        ]
    lines += [
        f"Commit: {result['commit']}",
        "",
        f"Code digest: {result['codeDigest']}",
        "",
        "Environment: " + ", ".join(f"{key} {result['environment'][key]}" for key in ENVIRONMENT_KEYS),
        "",
        f"Design hash: {result['designHash']}",
        "",
        f"Seed: {result['seed']}. Panels per kind and shape: {result['panels']}. Panels of the view kind: "
        f"{result['viewPanels']}. Draws per null: {result['draws']}.",
        "",
    ]
    if trial:
        scaled = result["scaledLines"]
        lines += [
            "Verdict: none, this is a trial.",
            "",
            f"Lines scaled to {result['panels']} panels: {scaled['0.01']} at 0.01 and {scaled['0.05']} at 0.05 for "
            f"each null alone and {scaled['joint']} for both nulls at 0.01 in the sealed shape (settings held to the "
            f"level of the nulls), {scaled['grossJoint']} for both nulls at 0.01 in the sealed shape in the "
            f"gross-checked settings, {scaled['noFigure']} panels without a figure. The mean tested t of a "
            f"gross-checked setting is held to {MEAN_T_BOUND:.2f} in absolute value at any panel count.",
            "",
        ]
        above = result["aboveScaledLine"]
        lines += [f"Checks above the scaled line: {len(above)} of {result['allChecks']:,}.", ""]
        if above:
            lines += _render_check_table(above, "Scaled line")
    else:
        failed = result["failedChecks"]
        total_checks = result["allChecks"]
        if not failed:
            lines += [
                f"Verdict: PASS. All {result['checks']:,} per-null checks, {result['jointChecks']:,} joint checks, "
                f"{result['grossJointChecks']:,} gross joint checks, {result['meanTChecks']:,} mean t checks and "
                f"{result['noFigureChecks']:,} no figure checks keep their lines ({total_checks:,} in all).",
                "",
            ]
        else:
            lines += [f"Verdict: FAIL. {len(failed)} of {total_checks:,} checks fail their lines.", ""]
            lines += _render_check_table(failed, "Line")
    lines += [
        "## Pooled over settings",
        "",
        f"Counts of panels with p at most the level, summed over the {N_SETTINGS} settings. The joint rows count the "
        "panels in which both nulls give p at most 0.01.",
        "",
    ]
    lines += _render_pooled(result["pooled"])
    gross_line = result["scaledLines"]["grossJoint"] if trial else STRESSED_REAL_JOINT_LINE
    for combo in result["combos"]:
        lines += _render_combo(combo, "##", gross_line)
    view = result["view"]
    lines += [
        f"## {VIEW_TITLE}",
        "",
        f"The kind `drifting` (coin means that move as an AR(1)) on {view['panels']} panels. It has no line and "
        "never enters the verdict.",
        "",
    ]
    lines += _render_pooled(view["pooled"])
    for combo in view["combos"]:
        lines += _render_combo(combo, "###")
    return "\n".join(lines)


def merge(out: str | os.PathLike[str]) -> dict[str, Any]:
    """Merge the shards of a directory into `calibration.json` and `calibration.md`. Refuses to overwrite."""
    out_dir = Path(out)
    json_path, md_path = out_dir / "calibration.json", out_dir / "calibration.md"
    if json_path.exists() or md_path.exists():
        raise CalibrationError("calibration.json or calibration.md exists, nothing is overwritten")
    record, arrays = load_shards(out_dir)
    result = build_result(record, arrays)
    # Both texts are built before either file is written, so a failure leaves nothing that blocks the next merge.
    md_bytes = render_markdown(result).encode("utf-8")
    json_bytes = (json.dumps(result, indent=2, allow_nan=False) + "\n").encode("utf-8")
    _write_bytes_atomic(md_path, md_bytes)
    _write_bytes_atomic(json_path, json_bytes)
    return result


# 6. Timing


def timing_lines(panels: int) -> list[str]:
    """Run `panels` panels of each kind and shape (the view kind included) on the timing seed stream and describe the
    seconds only. The projection is for the registered design: 3,000 panels of each registered kind and shape and
    500 of the view kind."""
    if panels < 1:
        raise CalibrationError("--panels must be positive")
    lines = [f"timing, panels per kind and shape: {panels}"]
    total_hours = 0.0
    for k, s in [*combos(), *view_combos()]:
        began = time.perf_counter()
        for p in range(panels):
            compute_combo(TIMING_SEED, k, s, p, REGISTERED_DRAWS)
        per_panel = (time.perf_counter() - began) / panels
        registered_panels = REGISTERED_PANELS if k < N_REGISTERED_KINDS else VIEW_PANELS
        total_hours += per_panel * registered_panels / 3600.0
        lines.append(f"{KIND_NAMES[k]} {synth.SHAPES[s]}: {per_panel:.2f} s per panel")
    lines.append(f"projected core-hours of the registered design: {total_hours:.1f}")
    return lines


# 7. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_x1")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="compute the panels of one shard")
    run.add_argument("--mode", choices=("registered", "trial"), required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--shard", default=None, help="<i>/<n>, required in the registered mode")
    run.add_argument("--seed", type=int, default=None, help="trial mode only")
    run.add_argument("--panels", type=int, default=None, help="trial mode only")
    run.add_argument("--draws", type=int, default=None, help="trial mode only")
    run.add_argument("--revision-file", default=None, help="trial mode only")
    merge_parser = sub.add_parser("merge", help="merge the shards of a directory")
    merge_parser.add_argument("--out", required=True)
    timing = sub.add_parser("timing", help="print seconds per panel, no count")
    timing.add_argument("--panels", type=int, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            if args.mode == "registered":
                extras = [n for n in ("seed", "panels", "draws", "revision_file") if getattr(args, n) is not None]
                if extras:
                    raise CalibrationError(
                        "the registered mode has no "
                        + ", no ".join(f"--{n.replace('_', '-')}" for n in extras)
                        + " option"
                    )
                if args.shard is None:
                    raise CalibrationError("--shard <i>/<n> is required in the registered mode")
                index, count = parse_shard_spec(args.shard)
                path = run_registered(args.out, index, count)
            else:
                if args.seed is None or args.panels is None:
                    raise CalibrationError("the trial mode needs --seed and --panels")
                index, count = parse_shard_spec(args.shard) if args.shard else (0, 1)
                path = run_trial(
                    args.out,
                    args.seed,
                    args.panels,
                    index,
                    count,
                    draws=args.draws if args.draws is not None else REGISTERED_DRAWS,
                    revision_file=args.revision_file if args.revision_file is not None else REVISION_FILE,
                )
            print(f"shard written: {path}")
        elif args.command == "merge":
            result = merge(args.out)
            print(f"merged: {Path(args.out) / 'calibration.json'} (verdict {result['verdict']})")
        else:
            for line in timing_lines(args.panels):
                print(line)
    except (CalibrationError, RunnerError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    # `-m` runs this file as `__main__`. The module imported elsewhere is the same code, so call the entry point here.
    raise SystemExit(main())
