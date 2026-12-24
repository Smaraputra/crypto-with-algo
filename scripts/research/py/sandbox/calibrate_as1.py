"""The calibration of the two nulls of study AS1 on synthetic panels: the design and its hash, the synthetic activity
panel, the computation of one panel, the view, the lines of the verdict and the command (shards, merge, report and
timing). SANDBOX, calibration of study AS1 on synthetic data, no market data read, nothing charged.

The specification is build brief 62h (the registered calibration of AS1) and the section "The registered calibration"
of the study brief `briefs/AS1-activity-states-draft7.md`. The registered seed is `as1_declaration.CALIBRATION_SEED`
and the seed of the view is `as1_declaration.VIEW_SEED`. `synthetic_flow`, `compute_combo`, `view_panel` and
`compute_view` refuse both unless `registered=True`, which only the registered mode of the command sets, with the
registered seeds themselves. The module reads no market data and charges nothing (cost zero, funding zero).

The registered run is one run. Its seeds and its design are fixed in code, and a failed calibration is never rerun
with other seeds. Nothing here stops a run in a second, fresh directory, so that stop is the written word of the
research lead and not code.

The calibration has two kinds (`independent` and `stressed`), two shapes (`explore` and `sealed`) and 46 settings of
the three signals `avol`, `ats` and `vret` (the corner settings, the delay settings and the placebo settings). The
panel is the plain synthetic panel of `synth.make_panel` with a synthetic activity layer laid over it: a volume
persistence factor, a listing decay, a trade-size process and same-day ties to the day's own move. Every computation
reads that new panel. The study's own score layer (`as1_features.scores_from_activity`) makes the scores. The
stale-score twin (`book.twin_books`) and the book are the engine's, unchanged, and both nulls are drawn as X1's
calibration draws them.

The trade-size law is the one of XS2 draft 3 (lines 197 and 199). With `e` standard normal per coin, `z` an AR(1) with
coefficient 0.9, mean 0 and stationary standard deviation 0.15, and `u = min(abs(ln(close / open)) / 0.05, 4)` the same
capped move that ties the volume, `ln s = 0.8 e + z + 0.3 u` and `trades = quote_volume / s`, with no floor and no
rounding. Trades may be below 1 and need not be whole numbers.

Order of draws for a panel of kind index k (position in `synth.KINDS`), shape index s and panel index p:

1. Main generator `default_rng([seed, k, s, p])`: the panel (`synth.make_panel`), the placebo scores for L = 1 then
   L = 30 (`synth.placebo_scores`), the log of the volume persistence factor (innovations `standard_normal((T, N))`,
   then starting values `standard_normal(N)`), the trade-size mean `e = standard_normal(N)`, then the trade-size AR(1)
   `z` (innovations, then starting values). No taker share is drawn. Every draw has the full shape whatever the
   coins' lives. The listing decay and the same-day ties are arithmetic and draw nothing.
2. Null generator `default_rng([seed, k, s, p, 2, 0, 0])`: the block signs (`random((draws, n_blocks)) < 0.5` gives
   -1, with n_blocks the number of 5-day blocks the panel's days touch), then one bootstrap index matrix per distinct
   series length of at least `book.MIN_STAT_DAYS` among the settings, in ascending order of length
   (`book.bootstrap_indices_fast`, mean block 5).
3. View panel (independent kind, shape index s, panel index p below 500): ONE generator
   `default_rng([view seed, 9, s, p])`, with the view seed the argument of `view_panel` and `compute_view`: the panel
   (`synth.make_panel`), the score noise `standard_normal((T, N))` for c = 0.10, the score noise for c = 0.02, the
   block signs, then one bootstrap index matrix per distinct series length of at least `book.MIN_STAT_DAYS` among the
   two sizes, in ascending order. The view draws no activity layer.

The view shows what a stale-score twin with lags (3, 4, 5) can see of a planted signal. It does not show what the
settings of AS1 see, since they run the `res` carrier with lags of 63 days and more.

Rulings of build brief 62h carried here: a setting is not a grid cell, every key is the setting's own signal name, the
placebo decision is made from the setting's own signal and never from the carrier, no calibration path computes a `res`
score, and the module copies the functions it needs from `calibrate_xs2` and does not import it.

The command. `run --mode registered --shard <i>/<n> --out DIR` computes the shard of the registered calibration (the
registered seed and the view seed, 3,000 panels per kind and shape, 500 view panels per shape, 500 draws, with no seed,
panel, draws or revision option). It refuses to start in a directory that holds a shard or a result of another run.
`run --mode trial --seed S --panels P [--draws D] [--shard i/n] [--revision-file F]` computes a trial that carries no
verdict, with the trial seed as the seed of the panels and of the view. `merge --out DIR` reads every shard of one run,
recomputes every count from the data files and writes `calibration.md` and, last, `calibration.json`.
`timing --panels N` prints seconds, the hours projected from them and the peak memory only, on the calibration timing
seed. A shard is a data file
`shard-<i>-of-<n>.npz`
(`panels` and `view_panels` as int64, `p_boot` and `p_sign` as float64 and `stat` as float32 of shape (4, panels, 46)
with the combos in `calibrate_x1.combos()` order, `view_p_boot`, `view_p_sign` and `view_stat` of shape (2, view panels,
2) with the shapes in `synth.SHAPES` order and the sizes in `VIEW_SIZES` order) and the record `shard-<i>-of-<n>.json`
that names it, written last. The code digest of a shard is `calibrate_x1.code_digest()`: every `*.py` file of the
`sandbox` package folder except the `tests` folder, with the digest of the `r4` package. The record also holds the
sha256 of the eleven source files of `HASHED_FILES`, read from disk at the start of each shard and again at the merge.
The code cannot vouch for the commit: the commit comes from the revision file.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import os
import re
import resource
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple

import numpy as np

from sandbox import as1_declaration as decl
from sandbox import as1_features, book, calibrate_x1, synth
from sandbox.calibrate_c1m import Ar1, ar1_matrix
from sandbox.calibrate_x1 import (
    ENVIRONMENT_KEYS,
    JOINT_NAME,
    LEVELS,
    LINES,
    MEAN_BLOCK,
    MEAN_T_BOUND,
    MEAN_T_NAME,
    NO_FIGURE_LINE,
    NO_FIGURE_NAME,
    NULL_NAMES,
    NULLS,
    PRINTED_NO_LINE,
    REGISTERED_DRAWS,
    REGISTERED_PANELS,
    SHARD_NPZ_RE,
    SHARD_RE,
    TRIAL_BANNER,
    VIEW_PANELS,
    CalibrationError,
    code_digest,
    combo_index,
    combos,
    count_at_most,
    environment,
    expected_panels,
    parse_shard_spec,
    scaled_line,
    shard_paths,
    view_total,
)
from sandbox.runner import REVISION_FILE, RunnerError, read_commit

# 1. Constants and seeds

CALIBRATION_SEED = decl.CALIBRATION_SEED
CALIBRATION_TIMING_SEED = decl.CALIBRATION_TIMING_SEED
VIEW_SEED = decl.VIEW_SEED
TRIAL_SEED = decl.TRIAL_SEED
JOINT_LINE = calibrate_x1.JOINT_LINE
GROSS_JOINT_LINE = calibrate_x1.STRESSED_REAL_JOINT_LINE
# CHOICE: X1's banner (calibrate_x1.BANNER) has no study name, the brief gives this text for AS1 (X1's with the study's
# name), as calibrate_xs2.BANNER does for XS2.
BANNER = "SANDBOX, calibration of study AS1 on synthetic data, no market data read, nothing charged"
STUDY = "as1-calibration"
# CHOICE: the text of calibrate_xs2.SCOPE_RULE with commas in place of its semicolons.
SCOPE_RULE = (
    "level-checked: kind independent, or kind stressed and the setting is a placebo, "
    "gross-checked: kind stressed and the setting is a real signal, "
    "a panel with no figure counts as no rejection"
)
if (REGISTERED_PANELS, VIEW_PANELS, REGISTERED_DRAWS, MEAN_BLOCK) != (3_000, 500, 500, 5.0):
    raise RuntimeError("the registered panels, view panels, draws and mean block are those of the specification")
if LEVELS != (0.01, 0.05) or LINES != {0.01: 74, 0.05: 285}:
    raise RuntimeError("the levels and their lines are those of the specification")
if (JOINT_LINE, GROSS_JOINT_LINE, MEAN_T_BOUND, NO_FIGURE_LINE) != (51, 90, 0.40, 300):
    raise RuntimeError(
        "the joint line, gross joint line, mean t bound and no-figure line are those of the specification"
    )

KINDS = synth.KINDS
SHAPES = synth.SHAPES
SEALED_INDEX = SHAPES.index("sealed")
N_COMBOS = len(KINDS) * len(SHAPES)
# The calibration lookbacks are the smallest declared lookback of each signal and 30 (ruling A4 of build brief 62h).
LOOKBACKS_BY_SIGNAL: Mapping[str, tuple[int, ...]] = MappingProxyType(
    {"avol": (1, 30), "ats": (1, 30), "vret": (7, 30)}
)
PLACEBO_LS = (1, 30)
HOLDS = (1, 28)
VIEW_SIZES = (0.10, 0.02)
VIEW_STREAM_CODE = 9
VIEW_SETTING = {"L": 1, "H": 1, "U": 50, "weights": "q5", "direction": "mom", "delay": 0}
PLACEBO = "placebo"

# The activity laws (every constant is in the design).
VOLUME_FACTOR = Ar1(0.95, 0.0, 0.4)
LISTING_BOOST = 1.5
LISTING_DECAY_DAYS = 20.0
TIE_MOVE_SCALE = 0.05
TIE_MOVE_CAP = 4.0
TRADE_MEAN_SLOPE = 0.8
TRADE_NOISE = Ar1(0.9, 0.0, 0.15)
TRADE_TIE = 0.3


# CHOICE: the two lines of the private `calibrate_c1m._check_seed`, repeated here and extended with the view seed, since
# the registered mode of AS1 draws with two registered seeds (the calibration seed and the view seed).
def _check_seed(seed: int, registered: bool) -> None:
    if seed == CALIBRATION_SEED and not registered:
        raise CalibrationError("the registered seed is used by the registered mode only")
    if seed == VIEW_SEED and not registered:
        raise CalibrationError("the view seed is used by the registered mode only")


def _check_indices(kind_index: int, shape_index: int) -> None:
    if not 0 <= kind_index < len(KINDS) or not 0 <= shape_index < len(SHAPES):
        raise ValueError("kind_index and shape_index must name a registered kind and shape")


# CHOICE: the seed refusals are written here as `calibrate_xs2.RESERVED_SEEDS` and `calibrate_xs2.check_trial_seed` have
# them, with the AS1 seeds of the declaration (the view seed, the study timing seed and the reserved block are added).
RESERVED_SEEDS = tuple(
    dict.fromkeys(
        (
            CALIBRATION_SEED,
            decl.MODULE_SEED,
            decl.SIGN_SEED,
            CALIBRATION_TIMING_SEED,
            decl.STUDY_TIMING_SEED,
            VIEW_SEED,
            *decl.SEEDS_IN_USE,
        )
    )
)


def check_trial_seed(seed: int) -> None:
    """Refuse the seeds a trial must not use: the registered seed, the view seed, the module and sign seeds of AS1, the
    two timing seeds, every seed of `as1_declaration.SEEDS_IN_USE` and every seed that
    `as1_declaration.seed_is_reserved` names. Any other seed (the trial seed among them) is accepted. A
    CalibrationError names the reason."""
    if seed == CALIBRATION_SEED:
        raise CalibrationError("a trial never uses the registered seed")
    if seed == VIEW_SEED:
        raise CalibrationError("a trial never uses the view seed")
    if seed == CALIBRATION_TIMING_SEED:
        raise CalibrationError("a trial never uses the calibration timing seed")
    if seed == decl.STUDY_TIMING_SEED:
        raise CalibrationError("a trial never uses the study timing seed")
    if seed in (decl.MODULE_SEED, decl.SIGN_SEED):
        raise CalibrationError("a trial never uses the module seed or the sign seed of AS1")
    if seed in decl.SEEDS_IN_USE:
        raise CalibrationError("a trial never uses a seed that is in use")
    if decl.seed_is_reserved(seed):
        raise CalibrationError("a trial never uses a reserved seed")


# 2. Settings


# CHOICE: a copy of `calibrate_xs2.Setting` with the carrier `res` of AS1 as the book cell, the AS1 setting id and the
# group key of the setting's own signal name.
@dataclass(frozen=True)
class Setting:
    """One setting of the calibration. `signal` is `avol`, `ats`, `vret` or `placebo`.

    A setting is not a grid cell: 18 of the 30 real settings have H = 1 with U = 100, the one combination
    `as1_declaration.AS1Cell` refuses. Its book cell is built directly (signal `res`, S = 0, the carrier of the
    declaration), and its id is this module's own. The key of a group and of a score source is the setting's own signal
    name.
    """

    signal: str
    direction: str
    L: int
    H: int
    U: int
    weights: str
    delay: int

    @property
    def is_placebo(self) -> bool:
        """A placebo setting has scores independent of returns, so its tested series has mean zero in every kind. The
        decision reads the setting's own signal and never the signal of the carrier."""
        return self.signal == PLACEBO

    @property
    def book_cell(self) -> book.Cell:
        """The carrier cell the book runs with. It does not depend on the signal, so an `avol`, an `ats`, a `vret` and a
        placebo setting with equal other fields have the same book cell. The carrier gives the stale lags only."""
        return book.Cell(decl.CARRIER_SIGNAL, self.L, 0, self.direction, self.H, self.U, self.weights, self.delay)

    @property
    def mom_cell(self) -> book.Cell:
        """The same cell in the `mom` direction (a `rev` setting mirrors the `mom` books)."""
        return dataclasses.replace(self.book_cell, direction="mom")

    @property
    def stale_lags(self) -> tuple[int, ...]:
        return book.stale_lags(self.book_cell)

    @property
    def setting_id(self) -> str:
        """`as1cal-<signal>-L<L>-<direction>-H<H>-U<U>-q5-d<delay>`, never the id of the book cell."""
        return f"as1cal-{self.signal}-L{self.L}-{self.direction}-H{self.H}-U{self.U}-{self.weights}-d{self.delay}"

    @property
    def group_key(self) -> tuple[str, int, int, int, str, int]:
        """What the `mom` cell book, its twin books and its score matrix depend on: the setting's own signal name, L,
        H, U, weights and delay. It never holds a `book.Cell` or the id of one."""
        return (self.signal, self.L, self.H, self.U, self.weights, self.delay)


# CHOICE: a copy of `calibrate_xs2.build_settings` with the three signals of AS1, their own lookbacks and the delay
# settings at the smallest calibration lookback of the signal (L is 1 for `avol` and `ats` and 7 for `vret`).
def build_settings() -> tuple[Setting, ...]:
    """The 46 settings: 24 real corners, 6 delay settings, 16 placebo settings, in this order."""
    out: list[Setting] = []
    for signal in decl.SIGNALS:
        for direction in decl.DIRECTIONS:
            for L in LOOKBACKS_BY_SIGNAL[signal]:
                for H in HOLDS:
                    out.append(Setting(signal, direction, L, H, 100, "q5", 0))
    for signal in decl.SIGNALS:
        for direction in decl.DIRECTIONS:
            out.append(Setting(signal, direction, min(LOOKBACKS_BY_SIGNAL[signal]), 1, 100, "q5", 1))
    for direction in decl.DIRECTIONS:
        for L in PLACEBO_LS:
            for H in HOLDS:
                for U in (30, 100):
                    out.append(Setting(PLACEBO, direction, L, H, U, "q5", 0))
    return tuple(out)


SETTINGS = build_settings()
N_SETTINGS = len(SETTINGS)
GROUPS: dict[tuple[str, int, int, int, str, int], list[int]] = {}
for _index, _setting in enumerate(SETTINGS):
    GROUPS.setdefault(_setting.group_key, []).append(_index)


def is_level_checked(kind: str, setting: Setting) -> bool:
    """True where the tested series has mean zero: every setting of kind `independent` and the placebo settings of
    kind `stressed`. The level of each null is held there."""
    return kind == "independent" or (kind == "stressed" and setting.is_placebo)


def is_gross_checked(kind: str, setting: Setting) -> bool:
    """True for the real-signal settings of kind `stressed`, held to gross bounds only."""
    return kind == "stressed" and not setting.is_placebo


# CHOICE: the counts and their guard are those of `calibrate_xs2` (lines 299 to 326) with the numbers of AS1.
N_LEVEL_SETTINGS = sum(is_level_checked(kind, s) for kind in KINDS for s in SETTINGS)
N_GROSS_SETTINGS = sum(is_gross_checked(kind, s) for kind in KINDS for s in SETTINGS)
N_LEVEL_CHECKS = N_LEVEL_SETTINGS * len(SHAPES) * len(NULLS) * len(LEVELS)
N_JOINT_CHECKS = N_LEVEL_SETTINGS
N_GROSS_JOINT_CHECKS = N_GROSS_SETTINGS
N_MEAN_T_CHECKS = N_GROSS_SETTINGS * len(SHAPES)
N_NO_FIGURE_CHECKS = len(KINDS) * N_SETTINGS * len(SHAPES)
N_ALL_CHECKS = N_LEVEL_CHECKS + N_JOINT_CHECKS + N_GROSS_JOINT_CHECKS + N_MEAN_T_CHECKS + N_NO_FIGURE_CHECKS
if (
    N_SETTINGS,
    N_LEVEL_SETTINGS,
    N_LEVEL_CHECKS,
    N_JOINT_CHECKS,
    N_GROSS_JOINT_CHECKS,
    N_MEAN_T_CHECKS,
    N_NO_FIGURE_CHECKS,
    N_ALL_CHECKS,
) != (46, 62, 496, 62, 30, 60, 184, 832):
    raise RuntimeError(
        "the design must have 46 settings, 62 level-checked settings, 496 per-null checks, 62 joint checks, 30 gross "
        "joint checks, 60 mean t checks, 184 no figure checks and 832 checks in all, got "
        f"{N_SETTINGS}, {N_LEVEL_SETTINGS}, {N_LEVEL_CHECKS}, {N_JOINT_CHECKS}, {N_GROSS_JOINT_CHECKS}, "
        f"{N_MEAN_T_CHECKS}, {N_NO_FIGURE_CHECKS} and {N_ALL_CHECKS}"
    )
if len({s.setting_id for s in SETTINGS}) != N_SETTINGS:
    raise RuntimeError("the settings must be distinct")
if len(GROUPS) != 23:
    raise RuntimeError("the settings must fall into 23 groups")


# 3. The design and its hash


def _ar1_row(process: Ar1) -> dict[str, float]:
    return {"coefficient": process.coefficient, "mean": process.mean, "sd": process.sd}


# CHOICE: a copy of `calibrate_xs2.flow_table` without the taker-buy share and with the trade-size law of XS2 draft 3.
def flow_table() -> dict[str, Any]:
    """Every constant of the synthetic activity layer, as the design holds it."""
    return {
        "volumeFactor": {"process": "exp of an ar1", **_ar1_row(VOLUME_FACTOR)},
        "listing": {
            "boost": LISTING_BOOST,
            "decayDays": LISTING_DECAY_DAYS,
            "rule": "volume times exp(boost * exp(-age / decayDays)), age in days, 0 on the coin's first day",
        },
        "tradeSize": {
            "process": "ar1",
            **_ar1_row(TRADE_NOISE),
            "meanSlope": TRADE_MEAN_SLOPE,
            "tie": TRADE_TIE,
            "rule": "ln s = meanSlope * e + z + tie * u, e standard normal per coin, z the ar1, u the capped move of "
            "the volume tie, trades = quote volume / exp(ln s), no floor, no rounding",
        },
        "tie": {
            "moveScale": TIE_MOVE_SCALE,
            "moveCap": TIE_MOVE_CAP,
            "volumeRule": "volume times exp(min(abs(ln(close / open)) / moveScale, moveCap))",
            "tradeRule": "u = min(abs(ln(close / open)) / moveScale, moveCap), and ln s gets tie * u",
            "kinds": "the ties act in both kinds, they are arithmetic on the panel's own move",
        },
        "multiplier": "exp(log factor) * exp(boost * exp(-age / decayDays)) * exp(min(abs(move) / moveScale, cap))",
        "volume": "the plain panel's volume and quote volume times the multiplier",
        "trades": "quote volume of the new panel divided by exp(ln s)",
        "life": "every activity array is NaN where the plain panel has no bar",
    }


def view_definition() -> dict[str, Any]:
    return {
        "kind": "independent",
        "stream": f"default_rng([view seed, {VIEW_STREAM_CODE}, shape index, panel index])",
        "streamCode": VIEW_STREAM_CODE,
        "setting": dict(VIEW_SETTING),
        "bookCell": "placebo L=1 S=0 mom H=1 U=50 q5 d0",
        "sizes": list(VIEW_SIZES),
        "score": "c * R[t + 1] / sd + sqrt(1 - c * c) * noise[t], R the open to open return of the plain panel, "
        "sd the standard deviation of its finite entries (numpy.std, default ddof)",
        "finite": "the score is finite where R[t + 1] is finite, the last row is NaN",
        "fill": "a book decided on the scores of row t is filled at the open of day t + 1 and earns R(t + 1)",
        "reads": "the plain synthetic panel: no activity layer, no trades, no avol, no ats, no vret",
        "scope": "what a stale-score twin with lags (3, 4, 5) can see of a planted signal, not what the settings of "
        "AS1 see, since they run the res carrier with lags of 63 days and more",
        "drawOrder": [
            "panel",
            "score noise for the first size",
            "score noise for the second size",
            "block signs",
            "bootstrap indices by ascending length",
        ],
        "line": "none",
    }


DRAW_ORDER = (
    "main generator [seed, kind, shape, panel]: panel, placebo L=1, placebo L=30, volume factor (innovations, "
    "starting values), trade-size mean e, trade-size ar1 z (innovations, starting values)",
    "null generator [seed, kind, shape, panel, 2, 0, 0]: block signs, then one bootstrap index matrix per distinct "
    "series length of at least 30 days in ascending order",
    "view generator [view seed, 9, shape, panel]: panel, score noise for c = 0.10, score noise for c = 0.02, block "
    "signs, bootstrap indices by ascending length",
)
RULINGS = (
    "R1: the module copies the functions it needs from calibrate_xs2 and does not import it, each copy is tied to its "
    "original by a test",
    "R2: the view is drawn from default_rng([view seed, 9, shape index, panel index]) and the view seed is an argument",
    "R3: the delay settings take the smallest calibration lookback of the signal and H = 1",
    "R8: no calibration path computes a res score, the placebo decision reads the setting's own signal",
    "R9: the trade-size law is that of XS2 draft 3 lines 197 and 199, trades below 1 and not whole are allowed",
    "R12: the holds of the corner and placebo settings are 1 and 28",
    "A2: every key of a group and of a score source is the setting's own signal name, never the fields or the id of "
    "the book cell",
    "A4: the calibration lookbacks are the smallest declared lookback of each signal and 30",
)
TESTED = "tested net of book.build_series(cell book, twin books), cost zero, funding zero"


def _setting_row(setting: Setting) -> dict[str, Any]:
    return {
        "id": setting.setting_id,
        "signal": setting.signal,
        "direction": setting.direction,
        "L": setting.L,
        "H": setting.H,
        "U": setting.U,
        "weights": setting.weights,
        "delay": setting.delay,
        "isPlacebo": setting.is_placebo,
        "levelChecked": {kind: is_level_checked(kind, setting) for kind in KINDS},
        "grossChecked": {kind: is_gross_checked(kind, setting) for kind in KINDS},
        "bookCell": dataclasses.asdict(setting.book_cell),
        "staleLags": list(setting.stale_lags),
    }


# CHOICE: a copy of `calibrate_xs2.design` with the AS1 seeds (calibration, view, timing, trial, module and sign), the
# signals and their lookbacks and the activity layer of `flow_table`.
def design(draws: int = REGISTERED_DRAWS) -> dict[str, Any]:
    """Every constant of the calibration, the panels', the activity layer's and the settings' included (JSON
    serialisable)."""
    return {
        "study": STUDY,
        "synth": synth.design(),
        "synthHash": synth.design_hash(),
        "kinds": list(KINDS),
        "shapes": list(SHAPES),
        "flow": flow_table(),
        "settings": [_setting_row(s) for s in SETTINGS],
        "groups": len(GROUPS),
        "signals": list(decl.SIGNALS),
        "lookbacksBySignal": {signal: list(LOOKBACKS_BY_SIGNAL[signal]) for signal in decl.SIGNALS},
        "placeboLs": list(PLACEBO_LS),
        "holds": list(HOLDS),
        "carrierSignal": decl.CARRIER_SIGNAL,
        "referenceWindowDays": decl.REFERENCE_WINDOW_DAYS,
        "view": view_definition(),
        "tested": TESTED,
        "checks": {
            "level": N_LEVEL_CHECKS,
            "joint": N_JOINT_CHECKS,
            "grossJoint": N_GROSS_JOINT_CHECKS,
            "meanT": N_MEAN_T_CHECKS,
            "noFigure": N_NO_FIGURE_CHECKS,
        },
        "scopeRule": SCOPE_RULE,
        "draws": draws,
        "meanBlock": MEAN_BLOCK,
        "signBlockDays": book.SIGN_BLOCK_DAYS,
        "levels": list(LEVELS),
        "lines": {f"{level}": LINES[level] for level in LEVELS},
        "jointLine": JOINT_LINE,
        "grossJointLine": GROSS_JOINT_LINE,
        "meanTBound": MEAN_T_BOUND,
        "noFigureLine": NO_FIGURE_LINE,
        "registeredPanels": REGISTERED_PANELS,
        "viewPanels": VIEW_PANELS,
        "tolerance": calibrate_x1.TOLERANCE,
        "seeds": {
            "calibration": CALIBRATION_SEED,
            "view": VIEW_SEED,
            "timing": CALIBRATION_TIMING_SEED,
            "trial": TRIAL_SEED,
            "module": decl.MODULE_SEED,
            "sign": decl.SIGN_SEED,
        },
        "minStatDays": book.MIN_STAT_DAYS,
        "minCandidates": book.MIN_CANDIDATES,
        "lamLags": book.LAM_LAGS,
        "drawOrder": list(DRAW_ORDER),
        "rulings": list(RULINGS),
    }


def design_hash(draws: int = REGISTERED_DRAWS) -> str:
    return hashlib.sha256(synth.canonical_json(design(draws)).encode("ascii")).hexdigest()


# 4. The synthetic activity panel and the scores


class FlowArrays(NamedTuple):
    """What `flow_from_draws` returns, every array of the panel's shape (NaN where the coin has no bar, `bar` aside)."""

    bar: np.ndarray
    multiplier: np.ndarray
    volume: np.ndarray
    quote_volume: np.ndarray


# CHOICE: a copy of `calibrate_xs2.flow_from_draws` with the share lines removed (AS1 draws no taker-buy share). A test
# ties `bar`, `multiplier`, `volume` and `quote_volume` to the original.
# DATA-TO-SCORE: audit scope of rule A
def flow_from_draws(panel: book.Panel, start: np.ndarray, end: np.ndarray, log_factor: np.ndarray) -> FlowArrays:
    """The arithmetic after the draws, with no draw of its own.

    `panel` is the plain synthetic panel, `start[i]` and `end[i]` the first day and the first day after the last bar of
    coin i, `log_factor` the AR(1) matrix of the shape (T, N). `bar` is true on the days of a coin's life. `age` is the
    day number less the coin's first day and the listing term is computed on bar days only, so that no overflow is
    raised for the days before a listing. With `move` = ln(close / open) of the plain panel the multiplier is
    `exp(log_factor) * exp(1.5 * exp(-age / 20)) * exp(min(abs(move) / 0.05, 4))`, and the new volume and quote volume
    are the plain ones times it.
    """
    shape = panel.open.shape
    if log_factor.shape != shape:
        raise ValueError(f"log_factor must have the shape {shape} of the panel")
    if start.shape != (shape[1],) or end.shape != (shape[1],):
        raise ValueError("start and end must hold one day per coin")
    day = np.arange(shape[0])[:, None]
    bar = (day >= start[None, :]) & (day < end[None, :])
    age = np.where(bar, day - start[None, :], 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        move = np.where(bar, np.log(panel.close / panel.open), 0.0)
    listing = np.exp(LISTING_BOOST * np.exp(-age / LISTING_DECAY_DAYS))
    tie = np.exp(np.minimum(np.abs(move) / TIE_MOVE_SCALE, TIE_MOVE_CAP))
    multiplier = np.where(bar, np.exp(log_factor) * listing * tie, np.nan)
    return FlowArrays(
        bar=bar,
        multiplier=multiplier,
        volume=panel.volume * multiplier,
        quote_volume=panel.quote_volume * multiplier,
    )


# CHOICE: the trade-size law of XS2 draft 3 (lines 197 and 199), written new because calibrate_xs2 never had it (draft 4
# of XS2 removed it before the code was written). The panel is the NEW panel (its quote volume is the final one).
# DATA-TO-SCORE: audit scope of rule A
def trades_from_draws(panel: book.Panel, bar: np.ndarray, e: np.ndarray, z: np.ndarray) -> np.ndarray:
    """The trade counts of the new panel, with no draw of its own.

    With `u = min(abs(ln(close / open)) / 0.05, 4)` on bar days, `ln s = 0.8 e + z + 0.3 u` and `trades = quote_volume /
    exp(ln s)` on bar days and NaN elsewhere. `e` holds one value per coin and `z` has the shape of the panel. There is
    no floor and no rounding. Returns a float64 array of the panel's shape.
    """
    shape = panel.open.shape
    if bar.shape != shape or z.shape != shape:
        raise ValueError(f"bar and z must have the shape {shape} of the panel")
    if e.shape != (shape[1],):
        raise ValueError("e must hold one value per coin")
    with np.errstate(invalid="ignore", divide="ignore"):
        move = np.where(bar, np.log(panel.close / panel.open), 0.0)
    capped = np.minimum(np.abs(move) / TIE_MOVE_SCALE, TIE_MOVE_CAP)
    ln_s = TRADE_MEAN_SLOPE * e[None, :] + z + TRADE_TIE * capped
    with np.errstate(invalid="ignore", over="ignore"):
        trades = np.where(bar, panel.quote_volume / np.exp(ln_s), np.nan)
    return np.asarray(trades, dtype=np.float64)


# CHOICE: log_factor, e and z are kept as `ar1_matrix` and `standard_normal` return them, unmasked, as
# `calibrate_xs2.SyntheticFlow` keeps its `log_factor` and `y`. They hold values before a coin's first day and after its
# last, which are not meaningful and which the arithmetic never reads. The arrays derived from them are masked.
@dataclass(frozen=True, eq=False)
class SyntheticFlow:
    """The synthetic panel of one panel index and the activity layer laid over it.

    `sp` is the plain synthetic panel, `panel` the NEW `book.Panel` (same days, symbols, open, high, low and close, with
    the volume and quote volume times the multiplier), `trades` the trade count (NaN without a bar), `placebo` the
    placebo scores of L = 1 and L = 30. For the tests: `bar`, `log_factor`, `e`, `z` and `multiplier`.
    """

    sp: synth.SynthPanel
    panel: book.Panel
    trades: np.ndarray
    placebo: Mapping[int, np.ndarray]
    bar: np.ndarray
    log_factor: np.ndarray
    e: np.ndarray
    z: np.ndarray
    multiplier: np.ndarray


# CHOICE: a copy of `calibrate_xs2.synthetic_flow` with the share draw replaced by the trade-size draws (XS2 draft 3).
# DATA-TO-SCORE: audit scope of rule A
def synthetic_flow(
    seed: int, kind_index: int, shape_index: int, panel_index: int, *, registered: bool = False
) -> SyntheticFlow:
    """The panel, the placebo scores and the activity layer of one panel index, drawn in the order of the module
    docstring."""
    _check_seed(seed, registered)
    _check_indices(kind_index, shape_index)
    rng = np.random.default_rng([seed, kind_index, shape_index, panel_index])
    sp = synth.make_panel(rng, KINDS[kind_index], SHAPES[shape_index])
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in PLACEBO_LS}
    t_len, n_coins = sp.panel.open.shape
    log_factor = ar1_matrix(rng, t_len, sp.start, VOLUME_FACTOR)
    e = rng.standard_normal(n_coins)
    z = ar1_matrix(rng, t_len, sp.start, TRADE_NOISE)
    arrays = flow_from_draws(sp.panel, sp.start, sp.end, log_factor)
    panel = dataclasses.replace(sp.panel, volume=arrays.volume, quote_volume=arrays.quote_volume)
    return SyntheticFlow(
        sp=sp,
        panel=panel,
        trades=trades_from_draws(panel, arrays.bar, e, z),
        placebo=MappingProxyType(placebo),
        bar=arrays.bar,
        log_factor=log_factor,
        e=e,
        z=z,
        multiplier=arrays.multiplier,
    )


# CHOICE: the pattern of `calibrate_xs2.flow_scores`, with `as1_features.scores_from_activity`. No month is masked
# because Stage 0 of AS1 masked none.
# DATA-TO-SCORE: audit scope of rule A
def flow_scores(flow: SyntheticFlow) -> as1_features.ActivityScores:
    """The study's own scores of the new panel: `as1_features.scores_from_activity` with no masked month, the three
    signals at the lookbacks of the calibration."""
    return as1_features.scores_from_activity(
        flow.panel, flow.trades, masked_months=None, signals=decl.SIGNALS, lookbacks=LOOKBACKS_BY_SIGNAL
    )


# 5. One panel


# CHOICE: a copy of `calibrate_xs2.PanelContext`.
@dataclass(frozen=True, eq=False)
class PanelContext:
    """What every setting of a panel shares: the panel, its first judged day, the daily returns, the last-bar flags,
    the decision ranks, the cost array (zeros) and the two funding arrays (zeros): the calibration charges nothing."""

    panel: book.Panel
    judge_from: int
    returns: np.ndarray
    last_bar: np.ndarray
    rank: np.ndarray
    cost: np.ndarray
    rate_open: np.ndarray
    rate_intraday: np.ndarray


# CHOICE: a copy of `calibrate_xs2.panel_context`.
# DATA-TO-SCORE: audit scope of rule A
def panel_context(panel: book.Panel, judge_from: int) -> PanelContext:
    returns, last_bar = book.daily_returns(panel)
    rate_open, rate_intraday = book.zero_funding(panel)
    return PanelContext(
        panel=panel,
        judge_from=judge_from,
        returns=returns,
        last_bar=last_bar,
        rank=book.decision_ranks(panel),
        cost=book.zero_cost(panel),
        rate_open=rate_open,
        rate_intraday=rate_intraday,
    )


# CHOICE: a copy of `calibrate_xs2.score_of` (gate 290 of the AS1 declaration, note 11). A setting is a placebo from its
# OWN signal, never from the signal of its carrier, and no `res` score is ever computed on this path.
# DATA-TO-SCORE: audit scope of rule A
def score_of(setting: Setting, flow: SyntheticFlow, scores: as1_features.ActivityScores) -> np.ndarray:
    """The score matrix of a setting: the placebo matrix of its L, else the study's matrix of its own signal and L."""
    if setting.is_placebo:
        return flow.placebo[setting.L]
    return as1_features.signal_matrix(scores, setting.signal, setting.L)


# CHOICE: a copy of `calibrate_xs2.group_matrices`.
# DATA-TO-SCORE: audit scope of rule A
def group_matrices(flow: SyntheticFlow, scores: as1_features.ActivityScores) -> dict[Any, np.ndarray]:
    """One score matrix per group, the object every member reads."""
    return {key: score_of(SETTINGS[members[0]], flow, scores) for key, members in GROUPS.items()}


# CHOICE: a copy of `calibrate_xs2.group_books`.
def group_books(ctx: PanelContext, setting: Setting, score: np.ndarray) -> tuple[book.Book, tuple[book.Book, ...]]:
    """The `mom` cell book and its stale-score twin books of a group (`book.twin_books` on the `mom` cell)."""
    return book.twin_books(
        ctx.panel,
        ctx.returns,
        ctx.last_bar,
        score,
        ctx.rank,
        ctx.cost,
        ctx.rate_open,
        ctx.rate_intraday,
        cell=setting.mom_cell,
    )


# CHOICE: a copy of `calibrate_xs2.setting_series`, whose series start rule is kept as it is.
# DATA-TO-SCORE: audit scope of rule A
def setting_series(ctx: PanelContext, matrices: Mapping[Any, np.ndarray]) -> list[book.Series]:
    """The tested series of every setting, one book per group (a `rev` setting mirrors the `mom` books)."""
    # CHOICE: a delay-1 setting's series starts on its own first invested day (`book.build_series` with no `start`), as
    # in X1's and C1m's calibrations (calibrate_x1, calibrate_c1m), where the study starts a delay-1 line on the start
    # of its delay-0 line. The two are equal in the sealed shape and about one day apart in the explore shape.
    out: list[book.Series | None] = [None] * N_SETTINGS
    for key, members in GROUPS.items():
        cell_book, twins = group_books(ctx, SETTINGS[members[0]], matrices[key])
        for j in members:
            if SETTINGS[j].direction == "rev":
                out[j] = book.build_series(
                    book.mirror(cell_book), tuple(book.mirror(b) for b in twins), judge_from=ctx.judge_from
                )
            else:
                out[j] = book.build_series(cell_book, twins, judge_from=ctx.judge_from)
    series = [s for s in out if s is not None]
    if len(series) != N_SETTINGS:
        raise RuntimeError("every setting belongs to one group")
    return series


# CHOICE: a copy of the block-sign lines of `calibrate_x1.compute_combo` (the same lines as
# `calibrate_c1m.block_signs`), tied by a test to `calibrate_c1m.block_signs` on the same input.
# DATA-TO-SCORE: audit scope of rule A
def block_signs(rng: np.random.Generator, panel_days: np.ndarray, draws: int) -> tuple[np.ndarray, np.ndarray, int]:
    """The block signs `where(random((draws, n_blocks)) < 0.5, -1, 1)`, the block index of every day and the first
    block."""
    all_blocks = book.sign_blocks(panel_days)
    first_block = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first_block + 1
    signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)
    return signs, all_blocks, first_block


# CHOICE: a copy of the null loop of `calibrate_x1.compute_combo` (the same lines as `calibrate_c1m.run_nulls` with
# every setting a member), tied by a test to `calibrate_c1m.run_nulls` on the same input.
# DATA-TO-SCORE: audit scope of rule A
def run_nulls(
    panel_days: np.ndarray, series_list: Sequence[book.Series], draws: int, rng: np.random.Generator
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Both nulls for every series: the block signs, then one bootstrap index matrix per distinct series length of at
    least `book.MIN_STAT_DAYS`, in ascending order of length. Returns (p_boot, p_sign, stat) of the length of
    `series_list`, with NaN for a series that has no figure (shorter than 30 days, or a tested net with no
    statistic)."""
    signs, all_blocks, first_block = block_signs(rng, panel_days, draws)
    n = len(series_list)
    p_boot, p_sign, stat = (np.full(n, np.nan) for _ in range(3))
    by_length: dict[int, list[int]] = {}
    for j, series in enumerate(series_list):
        tested = series.tested_net
        assert tested is not None
        if len(tested) >= book.MIN_STAT_DAYS:
            by_length.setdefault(len(tested), []).append(j)
    for length in sorted(by_length):
        indices = book.bootstrap_indices_fast(length, draws, rng, mean_block=MEAN_BLOCK)
        for j in by_length[length]:
            series = series_list[j]
            assert series.tested_net is not None and series.tested_gross is not None
            assert series.tested_funding is not None
            p_b, t_obs = book.bootstrap_p(series.tested_net, indices)
            if math.isnan(t_obs):
                continue
            blocks = all_blocks[series.start :] - first_block
            p_s, _ = book.sign_flip_p(series.tested_gross, series.cost, series.tested_funding, blocks, signs)
            p_boot[j], p_sign[j], stat[j] = p_b, p_s, t_obs
    return p_boot, p_sign, stat


# CHOICE: `seconds` (the time of the stages `flow_and_scores`, `books` and `nulls`) is carried for the timing command of
# part 2, as `calibrate_xs2.ComboResult` carries it. It is not one of the figures and no data file holds it.
@dataclass(frozen=True, eq=False)
class ComboResult:
    """The figures of one panel (NaN for a setting with no figure), each of shape (46,) in the order of `SETTINGS`.
    `stat` is the observed t of the tested net."""

    p_boot: np.ndarray
    p_sign: np.ndarray
    stat: np.ndarray
    seconds: Mapping[str, float]


# CHOICE: a copy of `calibrate_xs2.compute_combo` with the 46 settings of AS1.
def compute_combo(
    seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
) -> ComboResult:
    """Run all 46 settings on one panel of a kind and shape.

    `kind_index` is the position in `synth.KINDS` and `shape_index` that in `synth.SHAPES`. The registered seed and the
    view seed are accepted only with `registered=True`, which the registered mode of the command sets.
    """
    _check_seed(seed, registered)
    if draws < 1:
        raise ValueError("draws must be positive")
    _check_indices(kind_index, shape_index)
    seconds: dict[str, float] = {}
    clock = time.perf_counter()

    def lap(name: str) -> None:
        nonlocal clock
        now = time.perf_counter()
        seconds[name] = now - clock
        clock = now

    flow = synthetic_flow(seed, kind_index, shape_index, panel_index, registered=registered)
    scores = flow_scores(flow)
    lap("flow_and_scores")
    ctx = panel_context(flow.panel, flow.sp.judge_from)
    series = setting_series(ctx, group_matrices(flow, scores))
    lap("books")
    p_boot, p_sign, stat = run_nulls(
        ctx.panel.days, series, draws, np.random.default_rng([seed, kind_index, shape_index, panel_index, 2, 0, 0])
    )
    lap("nulls")
    return ComboResult(p_boot=p_boot, p_sign=p_sign, stat=stat, seconds=MappingProxyType(seconds))


# 6. The view


# CHOICE: a copy of `calibrate_xs2.view_score`, tied by a test to the original on one random input.
# DATA-TO-SCORE: audit scope of rule A
def view_score(returns: np.ndarray, noise: np.ndarray, c: float) -> np.ndarray:
    """The view's score. With `R = returns` (R(d) is open to open from day d to day d + 1) and `sd` the standard
    deviation of the finite entries of R (`numpy.std`, default `ddof`), the score of row t is
    `c * R[t + 1] / sd + sqrt(1 - c * c) * noise[t]`, finite where `R[t + 1]` is finite and NaN elsewhere (the last row
    is NaN). A book decided on the scores of row t is filled at the open of day t + 1 and earns R(t + 1).
    """
    sd = float(np.std(returns[np.isfinite(returns)]))
    nxt = np.full(returns.shape, np.nan)
    nxt[:-1] = returns[1:]
    return np.where(np.isfinite(nxt), c * nxt / sd + math.sqrt(1.0 - c * c) * noise, np.nan)


# CHOICE: the view is split into `view_panel` (panel, returns, scores) and `compute_view` (books and nulls), as in
# `calibrate_xs2`, so that a test can read the scores without running the books. The generator is positioned after both
# score noises.
@dataclass(frozen=True, eq=False)
class ViewPanel:
    """A view panel before its books: the plain synthetic panel, its daily returns and last-bar flags, the score of each
    size of `VIEW_SIZES`, and the generator positioned after the score noises (it draws the block signs and the
    bootstrap indices next)."""

    sp: synth.SynthPanel
    returns: np.ndarray
    last_bar: np.ndarray
    scores: tuple[np.ndarray, ...]
    rng: np.random.Generator


# CHOICE: a copy of `calibrate_xs2.view_panel`. The generator is built from the `seed` ARGUMENT, which is the view seed
# in the registered mode and the trial seed in the trial mode.
def view_panel(seed: int, shape_index: int, panel_index: int, *, registered: bool = False) -> ViewPanel:
    """The panel and the scores of one view panel from one generator `default_rng([seed, 9, shape index, panel
    index])`, in this order: the panel (independent kind), the score noise `standard_normal((T, N))` for the first
    size, then the one for the second size. The scores are those of `view_score` on the plain panel's returns. The view
    shows what a stale-score twin with lags (3, 4, 5) can see of a planted signal and does not claim to show what the
    settings of AS1 see."""
    _check_seed(seed, registered)
    if not 0 <= shape_index < len(SHAPES):
        raise ValueError("shape_index must name a registered shape")
    rng = np.random.default_rng([seed, VIEW_STREAM_CODE, shape_index, panel_index])
    sp = synth.make_panel(rng, "independent", SHAPES[shape_index])
    returns, last_bar = book.daily_returns(sp.panel)
    noises = [rng.standard_normal(sp.panel.open.shape) for _ in VIEW_SIZES]
    scores = tuple(view_score(returns, noise, c) for noise, c in zip(noises, VIEW_SIZES, strict=True))
    return ViewPanel(sp=sp, returns=returns, last_bar=last_bar, scores=scores, rng=rng)


# CHOICE: a copy of `calibrate_xs2.ViewResult`.
@dataclass(frozen=True, eq=False)
class ViewResult:
    """The figures of one view panel, each of shape (2,) in the order of `VIEW_SIZES` (NaN with no figure)."""

    p_boot: np.ndarray
    p_sign: np.ndarray
    stat: np.ndarray


# CHOICE: a copy of `calibrate_xs2.compute_view`, with the seed argument that `view_panel` takes.
# DATA-TO-SCORE: audit scope of rule A
def compute_view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> ViewResult:
    """One view panel: independent kind, the plain panel, the book cell `placebo L=1 S=0 mom H=1 U=50 q5 d0` (lags 3, 4,
    5) and the score of each size. One generator draws the panel, the two score noises, the block signs and the
    bootstrap indices, in that order. A size whose series is shorter than `book.MIN_STAT_DAYS` draws nothing and has
    NaN figures."""
    _check_seed(seed, registered)
    if not 0 <= shape_index < len(SHAPES):
        raise ValueError("shape_index must name a registered shape")
    if draws < 1:
        raise ValueError("draws must be positive")
    vp = view_panel(seed, shape_index, panel_index, registered=registered)
    panel = vp.sp.panel
    ctx = panel_context(panel, vp.sp.judge_from)
    cell = book.Cell(
        PLACEBO,
        VIEW_SETTING["L"],
        0,
        VIEW_SETTING["direction"],
        VIEW_SETTING["H"],
        VIEW_SETTING["U"],
        VIEW_SETTING["weights"],
        VIEW_SETTING["delay"],
    )
    series: list[book.Series] = []
    for score in vp.scores:
        cell_book, twins = book.twin_books(
            panel, vp.returns, vp.last_bar, score, ctx.rank, ctx.cost, ctx.rate_open, ctx.rate_intraday, cell=cell
        )
        series.append(book.build_series(cell_book, twins, judge_from=ctx.judge_from))
    p_boot, p_sign, stat = run_nulls(panel.days, series, draws, vp.rng)
    return ViewResult(p_boot=p_boot, p_sign=p_sign, stat=stat)


# 7. Counts, lines and the verdict


# CHOICE: a copy of `calibrate_x1.summarize`, which checks the last axis against X1's own `N_SETTINGS` (100). Here the
# last axis is checked against `n_settings` (default: this module's 46), as `calibrate_xs2.summarize` does. A test calls
# both on the same arrays.
# DATA-TO-SCORE: audit scope of rule A
def summarize(p_boot: np.ndarray, p_sign: np.ndarray, stat: np.ndarray, n_settings: int = N_SETTINGS) -> dict[str, Any]:
    """Every count and summary of the report from arrays of shape (combo, panel, setting). A panel with no figure
    counts as no rejection in every count and is left out of the means."""
    width = n_settings
    for name, arr in (("p_boot", p_boot), ("p_sign", p_sign), ("stat", stat)):
        if arr.ndim != 3 or arr.shape[2] != width or arr.shape != p_boot.shape:
            raise ValueError(f"{name} must have the shape (combos, panels, {width}) of p_boot")
    tolerance = calibrate_x1.TOLERANCE
    n_combos = p_boot.shape[0]
    stat64 = stat.astype(np.float64)
    with_figure = np.isfinite(stat64)
    n_figure = with_figure.sum(axis=1)
    p_boot = np.where(with_figure, p_boot, np.nan)
    p_sign = np.where(with_figure, p_sign, np.nan)
    counts = {
        "bootstrap": {level: count_at_most(p_boot, level) for level in LEVELS},
        "sign": {level: count_at_most(p_sign, level) for level in LEVELS},
    }
    with np.errstate(invalid="ignore"):
        both = ((p_boot <= LEVELS[0] + tolerance) & (p_sign <= LEVELS[0] + tolerance)).sum(axis=1).astype(np.int64)
    mean = np.full((n_combos, width), np.nan)
    sd = np.full((n_combos, width), np.nan)
    for c in range(n_combos):
        for j in range(width):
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


# CHOICE: a copy of `calibrate_x1._entry` (a private name) with this module's setting id, as `calibrate_xs2._entry` is.
# A test ties it to the original.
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


# CHOICE: a copy of `calibrate_x1.checks_above_lines` with this module's settings and scope, as
# `calibrate_xs2.checks_above_lines` is. The line tests of the test file pin its behaviour.
# DATA-TO-SCORE: audit scope of rule A
def checks_above_lines(
    summary: dict[str, Any], panels: int | None = None, *, scaled: bool = False
) -> list[dict[str, Any]]:
    """The checks of the registered kinds and shapes that fail their lines.

    The count lines are scaled to `panels` (default: the summary's own count) by `ceil(line * panels / 3000)`, which is
    the registered line itself at 3,000 panels. The mean t bound is a bound on a mean and is never scaled. The
    checks, with their counts at 3,000 panels:

    - "level": one count of one null at one level in a level-checked setting (496),
    - "joint": in the sealed shape, the count of panels where both nulls give p at most 0.01, in a level-checked
      setting (62),
    - "grossJoint": the same count in a gross-checked setting, against `GROSS_JOINT_LINE` (30),
    - "meanT": the mean tested t of a gross-checked setting, in absolute value, against `MEAN_T_BOUND`, a mean that
      is not a number failing (60),
    - "noFigure": the panels of a setting without a figure, against `NO_FIGURE_LINE`, in every setting (184).

    Each entry names its check, so a setting above its no-figure line fails that check alone. With `scaled` (a
    trial) the reasons read "above the scaled line" instead of "above the line".
    """
    word = "above the scaled line" if scaled else "above the line"
    gross_word = "above the scaled gross line" if scaled else "above the gross line"
    if summary["combos"] != N_COMBOS:
        raise ValueError(f"the checks cover the {N_COMBOS} combos of the registered kinds and shapes")
    if summary["counts"]["bootstrap"][LEVELS[0]].shape[1] != N_SETTINGS:
        raise ValueError(f"the summary does not hold the {N_SETTINGS} settings of the calibration")
    tolerance = calibrate_x1.TOLERANCE
    count_panels = summary["panels"] if panels is None else panels
    out: list[dict[str, Any]] = []
    for c, (k, s) in enumerate(combos()):
        kind, shape = KINDS[k], SHAPES[s]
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
                    line = scaled_line(GROSS_JOINT_LINE, count_panels)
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
                if math.isnan(mean) or abs(mean) > MEAN_T_BOUND + tolerance:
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


# CHOICE: a copy of `calibrate_x1.failed_checks` with this module's settings, as `calibrate_xs2.failed_checks` is. The
# line tests pin it.
def failed_checks(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """The checks that fail, for a summary of the registered 3,000 panels (74 and 285 of 3,000 per null at 0.01 and
    0.05 and 51 of 3,000 for both nulls at 0.01 in the sealed shape, in the level-checked settings. 90 of 3,000 for
    both nulls at 0.01 in the sealed shape and a mean t of at most 0.40 in absolute value, in the gross-checked
    settings. 300 panels without a figure, in every setting)."""
    if summary["panels"] != REGISTERED_PANELS:
        raise ValueError(f"the lines apply to {REGISTERED_PANELS} panels, the summary has {summary['panels']}")
    return checks_above_lines(summary)


# CHOICE: `calibrate_x1` has no such function (its merge writes the verdict inline), so it is written here, as
# `calibrate_xs2.verdict_of` is.
# DATA-TO-SCORE: audit scope of rule A
def verdict_of(failed: Sequence[dict[str, Any]]) -> str:
    """The verdict of the registered run: "PASS" when no check is above its line, else "FAIL"."""
    return "PASS" if not failed else "FAIL"


# 8. Files, hashes and shards


# CHOICE: the constants of the file layer are those of `calibrate_xs2` (SHARD_FORMAT to SOURCE_FILES_LABEL), with the
# eleven hashed files of AS1 (`xs2_features.py` stays because `as1_features.py` imports its helpers).
SHARD_FORMAT = 1
ARRAY_NAMES = ("p_boot", "p_sign", "stat")
VIEW_ARRAY_NAMES = ("view_p_boot", "view_p_sign", "view_stat")
# CHOICE: the figures that are t statistics are stored as float32, the p values as float64, as `calibrate_xs2` does. A p
# value is of the form (1 + count) / (1 + draws) and must keep its exact form for the counts.
FLOAT32_ARRAYS = frozenset({"stat", "view_stat"})
VIEW_WIDTH = len(VIEW_SIZES)
N_VIEW_COMBOS = len(SHAPES)
VIEW_TITLE = calibrate_x1.VIEW_TITLE
HASHED_FILES = (
    "book.py",
    "costs.py",
    "synth.py",
    "calibrate_x1.py",
    "calibrate_c1m.py",
    "x1_cells.py",
    "xs2_features.py",
    "as1_features.py",
    "as1_cells.py",
    "as1_declaration.py",
    "calibrate_as1.py",
)
PACKAGE_DIR = Path(__file__).resolve().parent
SOURCE_FILES_LABEL = (
    "Source files that made the shards (sha256 read from disk at the start of each shard and again at the merge):"
)


# CHOICE: a copy of `calibrate_xs2.file_hashes`.
def file_hashes(package_dir: Path | None = None) -> dict[str, str]:
    """The sha256 of each of the eleven source files that the run's code is tied to, by file name."""
    root = PACKAGE_DIR if package_dir is None else Path(package_dir)
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in HASHED_FILES}


# CHOICE: a copy of `calibrate_xs2._publish` (itself a copy of `calibrate_x1._publish`). A test ties it.
def _publish(tmp: Path, final: Path) -> None:
    """Move a finished temporary file to its final name, refusing to overwrite."""
    try:
        os.link(tmp, final)
    except FileExistsError as exc:
        tmp.unlink(missing_ok=True)
        raise CalibrationError(f"{final.name} already exists") from exc
    tmp.unlink()


# CHOICE: a copy of `calibrate_xs2._write_bytes_atomic`. A test ties it.
def _write_bytes_atomic(final: Path, data: bytes) -> None:
    tmp = final.with_name(f".{final.name}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _publish(tmp, final)


# CHOICE: a copy of `calibrate_xs2._read_json`. A test ties it.
def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CalibrationError(f"cannot read {path.name}") from exc
    if not isinstance(data, dict):
        raise CalibrationError(f"{path.name} is not a shard record")
    return data


# CHOICE: a copy of `calibrate_xs2._canonical_shard_jsons`. A test ties it.
def _canonical_shard_jsons(out: Path) -> list[Path]:
    """The canonical shard record files of a folder, in name order. A file that looks like a shard file but has a
    non-canonical name is refused instead of ignored."""
    for path in sorted([*out.glob("shard-*-of-*.json"), *out.glob("shard-*-of-*.npz")]):
        regex = SHARD_RE if path.suffix == ".json" else SHARD_NPZ_RE
        if regex.fullmatch(path.name) is None:
            raise CalibrationError(
                f"{path.name} is not a canonical shard file name (shard-<i>-of-<n>, no leading zeros)"
            )
    return sorted(out.glob("shard-*-of-*.json"))


# CHOICE: a copy of `calibrate_xs2._check_p_and_figures`. A test ties it.
def _check_p_and_figures(
    name: str, arrays: Mapping[str, np.ndarray], names: Sequence[str], panel_ids: Sequence[int], draws: int
) -> None:
    """A figure is finite if and only if both p values are, and a finite p lies in [1 / (draws + 1), 1]. An infinity
    is never a stored value."""
    p_boot, p_sign, stat = (np.asarray(arrays[n], dtype=np.float64) for n in names[:3])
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


# CHOICE: a copy of `calibrate_xs2._meta` with the view seed beside the seed (ruling G2 of build brief 62h).
def _meta(
    mode: str, seed: int, view_seed: int, index: int, count: int, total: int, draws: int, commit: str
) -> dict[str, Any]:
    return {
        "format": SHARD_FORMAT,
        "study": STUDY,
        "mode": mode,
        "banner": BANNER if mode == "registered" else f"{BANNER}. {TRIAL_BANNER}",
        "seed": seed,
        "viewSeed": view_seed,
        "shard": index,
        "of": count,
        "panelsTotal": total,
        "viewPanelsTotal": view_total(total),
        "draws": draws,
        "designHash": design_hash(draws),
        "commit": commit,
        "codeDigest": code_digest(),
        "fileSha256": file_hashes(),
        "environment": environment(),
    }


# CHOICE: the list of `calibrate_xs2.META_COMPARED` with `viewSeed` added.
META_COMPARED = (
    "format",
    "study",
    "mode",
    "of",
    "designHash",
    "commit",
    "codeDigest",
    "fileSha256",
    "environment",
    "seed",
    "viewSeed",
    "panelsTotal",
    "viewPanelsTotal",
    "draws",
)


# CHOICE: a copy of `calibrate_xs2.check_directory`.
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
        for key in META_COMPARED:
            if record.get(key) != meta[key]:
                raise CalibrationError(f"{other.name} has another {key}, this directory belongs to another run")


# CHOICE: a copy of `calibrate_xs2._array_shape` with the 46 settings of AS1.
def _array_shape(name: str, n_panels: int, n_views: int) -> tuple[int, int, int]:
    if name in ARRAY_NAMES:
        return (N_COMBOS, n_panels, N_SETTINGS)
    return (N_VIEW_COMBOS, n_views, VIEW_WIDTH)


# CHOICE: a copy of `calibrate_xs2._array_dtype`.
def _array_dtype(name: str) -> type[np.floating]:
    return np.float32 if name in FLOAT32_ARRAYS else np.float64


# CHOICE: a copy of `calibrate_xs2.write_shard`.
def write_shard(
    out: Path,
    meta: dict[str, Any],
    panels: Sequence[int],
    view_panels: Sequence[int],
    arrays: Mapping[str, np.ndarray],
) -> Path:
    """Write the data file, then the JSON that names it (the JSON is the marker of a complete shard)."""
    json_path, npz_path = shard_paths(out, meta["shard"], meta["of"])
    names = (*ARRAY_NAMES, *VIEW_ARRAY_NAMES)
    if set(arrays) != set(names):
        raise ValueError("the arrays of a shard are exactly " + ", ".join(names))
    for name in names:
        shape = _array_shape(name, len(panels), len(view_panels))
        if arrays[name].shape != shape:
            raise ValueError(f"{name} must have shape {shape}")
    tmp = npz_path.with_name(f".{npz_path.name}.tmp")
    stored = {name: arrays[name].astype(_array_dtype(name)) for name in names}
    with open(tmp, "wb") as handle:
        np.savez(
            handle,
            panels=np.asarray(panels, dtype=np.int64),
            view_panels=np.asarray(view_panels, dtype=np.int64),
            **stored,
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
        "viewSizes": list(VIEW_SIZES),
    }
    _write_bytes_atomic(json_path, (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    return json_path


# 9. Runners and merge


# CHOICE: a copy of `calibrate_xs2._run_shard` with the view seed argument (ruling G2). The check that a trial's view
# seed equals its seed sits with the mode checks, before the commit is read (ruling F1).
def _run_shard(
    out: Path,
    mode: str,
    seed: int,
    view_seed: int,
    total: int,
    draws: int,
    index: int,
    count: int,
    revision_file: str | os.PathLike[str],
) -> Path:
    registered = mode == "registered"
    if registered:
        if seed != CALIBRATION_SEED:
            raise CalibrationError("the registered mode runs the registered seed only")
        if view_seed != VIEW_SEED:
            raise CalibrationError("the registered mode runs the registered view seed only")
    else:
        check_trial_seed(seed)
        if view_seed != seed:
            raise CalibrationError("the view seed of a trial is its seed")
    commit = read_commit(revision_file)
    meta = _meta(mode, seed, view_seed, index, count, total, draws, commit)
    out.mkdir(parents=True, exist_ok=True)
    check_directory(out, meta)
    panels = expected_panels(index, count, total)
    views = expected_panels(index, count, view_total(total))
    arrays: dict[str, np.ndarray] = {
        name: np.full(_array_shape(name, len(panels), len(views)), np.nan) for name in (*ARRAY_NAMES, *VIEW_ARRAY_NAMES)
    }
    for a, p in enumerate(panels):
        for k, s in combos():
            c = combo_index(k, s)
            result = compute_combo(seed, k, s, p, draws, registered=registered)
            arrays["p_boot"][c, a] = result.p_boot
            arrays["p_sign"][c, a] = result.p_sign
            arrays["stat"][c, a] = result.stat
    for a, p in enumerate(views):
        for s in range(len(SHAPES)):
            view = compute_view(view_seed, s, p, draws, registered=registered)
            arrays["view_p_boot"][s, a] = view.p_boot
            arrays["view_p_sign"][s, a] = view.p_sign
            arrays["view_stat"][s, a] = view.stat
    return write_shard(out, meta, panels, views, arrays)


# CHOICE: a copy of `calibrate_xs2.run_registered`, which passes the registered seed and the view seed.
def run_registered(
    out: str | os.PathLike[str],
    shard_index: int,
    shard_count: int,
    *,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
) -> Path:
    """The registered mode: the fixed seeds, 3,000 panels per kind and shape and 500 view panels per shape, 500 draws.
    No seed, no panel option. This is the one place that passes `registered=True` (through `_run_shard`)."""
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return _run_shard(
        Path(out),
        "registered",
        CALIBRATION_SEED,
        VIEW_SEED,
        REGISTERED_PANELS,
        REGISTERED_DRAWS,
        shard_index,
        shard_count,
        revision_file,
    )


# CHOICE: a copy of `calibrate_xs2.run_trial`. The trial seed is the seed of the panels and of the view.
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
    """The trial mode, for tests and trials: any seed that `check_trial_seed` allows (the trial seed among them)."""
    check_trial_seed(seed)
    if panels < 1:
        raise CalibrationError("--panels must be positive")
    if draws < 1:
        raise CalibrationError("--draws must be positive")
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return _run_shard(Path(out), "trial", seed, seed, panels, draws, shard_index, shard_count, revision_file)


# CHOICE: a copy of `calibrate_xs2.SHARD_DTYPES`.
SHARD_DTYPES = {"panels": np.dtype(np.int64), "view_panels": np.dtype(np.int64)} | {
    name: np.dtype(_array_dtype(name)) for name in (*ARRAY_NAMES, *VIEW_ARRAY_NAMES)
}


# CHOICE: a copy of `calibrate_xs2._check_provenance_fields` with the eleven files.
def _check_provenance_fields(name: str, record: dict[str, Any]) -> None:
    """A shard must carry the digest of the code, the sha256 of the eleven files and the environment that made it, in
    the stored form."""
    digest, env, hashes = record.get("codeDigest"), record.get("environment"), record.get("fileSha256")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise CalibrationError(f"{name} has no valid codeDigest, shards made before it was recorded are not merged")
    if (
        not isinstance(env, dict)
        or sorted(env) != sorted(ENVIRONMENT_KEYS)
        or not all(isinstance(v, str) and v for v in env.values())
    ):
        raise CalibrationError(f"{name} has no valid environment, shards made before it was recorded are not merged")
    if (
        not isinstance(hashes, dict)
        or sorted(hashes) != sorted(HASHED_FILES)
        or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in hashes.values())
    ):
        raise CalibrationError(f"{name} has no valid fileSha256, shards made before it was recorded are not merged")


# CHOICE: a copy of `calibrate_xs2.load_shards` with the view seed checks (ruling D3).
def load_shards(out: Path) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Read every shard of one run, check them against each other, and return (record, arrays by name).

    The arrays have shape (combo, panel, setting) with the panels in ascending order of panel index. The view arrays
    have the shapes (shape, view panel, size). A data file with another set of names, another shape or another dtype
    than the layout of the module docstring is refused.
    """
    records: dict[int, dict[str, Any]] = {}
    count = None
    for path in _canonical_shard_jsons(out):
        match = SHARD_RE.fullmatch(path.name)
        assert match is not None
        index, of = int(match.group(1)), int(match.group(2))
        record = _read_json(path)
        if record.get("format") != SHARD_FORMAT:
            raise CalibrationError(
                f"{path.name} has format {record.get('format')}, this code reads format {SHARD_FORMAT} only"
            )
        if record.get("study") != STUDY:
            raise CalibrationError(f"{path.name} belongs to another study than {STUDY}")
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
        for key in META_COMPARED:
            if record.get(key) != first.get(key):
                raise CalibrationError(f"shard {index} differs from shard 0 in {key}")
    mode, seed, total, draws = first["mode"], first["seed"], first["panelsTotal"], first["draws"]
    view_seed = first.get("viewSeed")
    if mode not in ("registered", "trial"):
        raise CalibrationError("unknown mode")
    if first["designHash"] != design_hash(draws):
        raise CalibrationError("the design hash of the shards is not the design of this code")
    if first["codeDigest"] != code_digest():
        raise CalibrationError("the code that made the shards is not the code that merges them")
    if first["fileSha256"] != file_hashes():
        raise CalibrationError("the files that made the shards are not the files that merge them")
    if first["viewPanelsTotal"] != view_total(total):
        raise CalibrationError("the view panels of the shards are not those of this code")
    if mode == "registered" and (
        seed != CALIBRATION_SEED or view_seed != VIEW_SEED or total != REGISTERED_PANELS or draws != REGISTERED_DRAWS
    ):
        raise CalibrationError("registered shards must carry the registered seed, view seed, panels and draws")
    if mode == "trial":
        check_trial_seed(seed)
        if view_seed != seed:
            raise CalibrationError("the view seed of a trial is its seed")
    names = (*ARRAY_NAMES, *VIEW_ARRAY_NAMES)
    parts: dict[str, list[np.ndarray]] = {name: [] for name in names}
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
            if sorted(data.files) != sorted(SHARD_DTYPES):
                raise CalibrationError(f"{npz_path.name} does not hold exactly the arrays of a shard")
            loaded = {name: np.asarray(data[name]) for name in SHARD_DTYPES}
        for name, arr in loaded.items():
            if arr.dtype != SHARD_DTYPES[name]:
                raise CalibrationError(f"{name} of shard {index} has the wrong dtype")
        shard_panels, shard_views = loaded["panels"], loaded["view_panels"]
        arrays = {name: loaded[name] for name in names}
        want = expected_panels(index, count, total)
        want_views = expected_panels(index, count, view_total(total))
        if shard_panels.tolist() != want or record.get("panels") != want:
            raise CalibrationError(f"shard {index} does not hold exactly its panels")
        if shard_views.tolist() != want_views or record.get("viewPanels") != want_views:
            raise CalibrationError(f"shard {index} does not hold exactly its view panels")
        for name, arr in arrays.items():
            if arr.shape != _array_shape(name, len(want), len(want_views)):
                raise CalibrationError(f"{name} of shard {index} has the wrong shape")
            parts[name].append(arr)
        _check_p_and_figures(npz_path.name, arrays, VIEW_ARRAY_NAMES, want_views, draws)
        _check_p_and_figures(npz_path.name, arrays, ARRAY_NAMES, want, draws)
        panels.append(shard_panels)
        view_panels.append(shard_views)
    merged: dict[str, np.ndarray] = {}
    for label, found, group, wanted in (
        ("panel", panels, ARRAY_NAMES, total),
        ("view panel", view_panels, VIEW_ARRAY_NAMES, view_total(total)),
    ):
        every = np.concatenate(found)
        if len(np.unique(every)) != len(every) or sorted(every.tolist()) != list(range(wanted)):
            raise CalibrationError(f"every {label} index must be present exactly once")
        order = np.argsort(every, kind="stable")
        for name in group:
            merged[name] = np.concatenate(parts[name], axis=1)[:, order, :]
    return first, merged


# CHOICE: a copy of `calibrate_xs2.merge` with two added fields (rulings G12 and D4): the sha256 of `calibration.md`,
# taken from the bytes before they are written, and the sorted sha256 of every shard record. Both texts are built before
# either file is written and the JSON is written last.
def merge(out: str | os.PathLike[str]) -> dict[str, Any]:
    """Merge the shards of a directory into `calibration.md` and `calibration.json`. Refuses to overwrite."""
    out_dir = Path(out)
    json_path, md_path = out_dir / "calibration.json", out_dir / "calibration.md"
    if json_path.exists() or md_path.exists():
        raise CalibrationError("calibration.json or calibration.md exists, nothing is overwritten")
    record, arrays = load_shards(out_dir)
    result = build_result(record, arrays)
    # Both texts are built before either file is written, so a failure leaves nothing that blocks the next merge. The
    # report is rendered before the two fields are added, so it does not hold its own hash.
    md_bytes = render_markdown(result).encode("utf-8")
    result["calibrationMdSha256"] = hashlib.sha256(md_bytes).hexdigest()
    result["shardRecordSha256"] = sorted(
        hashlib.sha256(path.read_bytes()).hexdigest() for path in _canonical_shard_jsons(out_dir)
    )
    json_bytes = (json.dumps(result, indent=2, allow_nan=False) + "\n").encode("utf-8")
    _write_bytes_atomic(md_path, md_bytes)
    _write_bytes_atomic(json_path, json_bytes)
    return result


# 10. Result and report


# CHOICE: the three texts are those of `calibrate_xs2` (PLACEBO_NOTE, LEAN_SENTENCE, MOM_MEAN_LABEL) with the changes of
# ruling G11 only. CHANCE_TEXT is the exact text of ruling G10 (the chances of XS2 draft 3 case B).
PLACEBO_NOTE = (
    "The 16 settings with the signal `placebo` are the placebo settings of AS1: scores independent of returns, so "
    "their tested series has mean zero in every kind. The placebo settings keep no id of a grid cell, their ids are "
    "this module's own (`as1cal-placebo-...`)."
)
LEAN_SENTENCE = (
    "The mean tested t of each `mom` real setting of the kind stressed, per shape, over the panels with a figure, and "
    "the mean of those over the fifteen `mom` settings. Each `rev` setting is the mirror of its `mom` setting (minus "
    "the same figure, panel by panel), so a mean over all thirty real settings is zero by construction and is not "
    "printed. The synthetic flow is independent of returns apart from the same-day ties to the day's own move, so "
    "this size shows the lean of the engine and of the scores on this panel, and it does not measure the lean of a "
    "real score."
)
MOM_MEAN_LABEL = "mean over the fifteen `mom` settings (each `rev` setting is its mirror, with minus the same figure)"
CHANCE_TEXT = (
    "Chances of failing by sampling alone (n = 3, XS2 draft 3 case B): about 0.010 if both nulls sit at their nominal "
    "level, about 0.022 if each null sits at 1.5 times nominal with the joint rate at nominal."
)


# CHOICE: a copy of `calibrate_xs2.scope_of`.
def scope_of(kind: str, setting: Setting) -> str:
    """ "level" or "gross" for a setting of a registered kind."""
    return "level" if is_level_checked(kind, setting) else "gross"


# CHOICE: a copy of `calibrate_xs2._num`. A test ties it.
def _num(x: float) -> float | None:
    return None if not math.isfinite(x) else float(x)


# CHOICE: a copy of `calibrate_xs2._setting_rows`. `bothNullsAt0.01` is recorded in every shape, and only the sealed
# shape holds it to a line.
def _setting_rows(summary: dict[str, Any], c: int, kind: str) -> list[dict[str, Any]]:
    rows = []
    for j, setting in enumerate(SETTINGS):
        rows.append(
            {
                "id": setting.setting_id,
                "noFigure": int(summary["noFigure"][c, j]),
                "panelsWithFigure": int(summary["panels"] - summary["noFigure"][c, j]),
                "counts": {
                    NULL_NAMES[null]: {f"{level}": int(summary["counts"][null][level][c, j]) for level in LEVELS}
                    for null in NULLS
                },
                "statMean": _num(summary["statMean"][c, j]),
                "statSd": _num(summary["statSd"][c, j]),
                "bothNullsAt0.01": int(summary["bothAt001"][c, j]),
                "scope": scope_of(kind, setting),
            }
        )
    return rows


# CHOICE: a copy of `calibrate_xs2._view_rows`.
def _view_rows(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """One entry per shape, one row per size of `VIEW_SIZES`."""
    out = []
    for s, shape in enumerate(SHAPES):
        sizes = []
        for j, size in enumerate(VIEW_SIZES):
            sizes.append(
                {
                    "size": size,
                    "panelsWithFigure": int(summary["panels"] - summary["noFigure"][s, j]),
                    "noFigure": int(summary["noFigure"][s, j]),
                    "counts": {
                        NULL_NAMES[null]: {f"{level}": int(summary["counts"][null][level][s, j]) for level in LEVELS}
                        for null in NULLS
                    },
                    "bothNullsAt0.01": int(summary["bothAt001"][s, j]),
                    "statMean": _num(summary["statMean"][s, j]),
                }
            )
        out.append({"shape": shape, "sizes": sizes})
    return out


# CHOICE: a copy of `calibrate_xs2._lean_rows`.
def _lean_rows(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """The mean tested t of each `mom` real setting of the kind stressed, per shape, and the mean of those. Each `rev`
    setting is the mirror of its `mom` setting (minus the same figure, panel by panel), so a mean over all thirty real
    settings is zero by construction and says nothing: it is not computed."""
    out = []
    for c, (k, s) in enumerate(combos()):
        if KINDS[k] != "stressed":
            continue
        rows = [
            {
                "id": setting.setting_id,
                "panelsWithFigure": int(summary["panels"] - summary["noFigure"][c, j]),
                "statMean": _num(summary["statMean"][c, j]),
            }
            for j, setting in enumerate(SETTINGS)
            if is_gross_checked("stressed", setting) and setting.direction == "mom"
        ]
        values = [row["statMean"] for row in rows if row["statMean"] is not None]
        out.append(
            {
                "shape": SHAPES[s],
                "settings": rows,
                "meanOverMomSettings": _num(float(np.mean(values))) if values else None,
                "momSettingsWithAMean": len(values),
            }
        )
    return out


# CHOICE: a copy of `calibrate_xs2.build_result` with the view seed and the chance text (rulings D3 and D5).
def build_result(record: dict[str, Any], arrays: dict[str, np.ndarray]) -> dict[str, Any]:
    """The content of `calibration.json` from the shard record and the merged arrays. Every count is computed here from
    the data arrays, never read from a shard's own summary (a shard has none)."""
    mode, draws, total = record["mode"], record["draws"], record["panelsTotal"]
    summary = summarize(arrays["p_boot"], arrays["p_sign"], arrays["stat"], N_SETTINGS)
    view_summary = summarize(arrays["view_p_boot"], arrays["view_p_sign"], arrays["view_stat"], VIEW_WIDTH)
    result: dict[str, Any] = {
        "banner": BANNER if mode == "registered" else f"{BANNER}. {TRIAL_BANNER}",
        "study": STUDY,
        "mode": mode,
        "design": design(draws),
        "designHash": record["designHash"],
        "commit": record["commit"],
        "codeDigest": record["codeDigest"],
        "fileSha256": record["fileSha256"],
        "environment": record["environment"],
        "seed": record["seed"],
        "viewSeed": record["viewSeed"],
        "panels": total,
        "viewPanels": record["viewPanelsTotal"],
        "draws": draws,
        "checks": {
            "level": N_LEVEL_CHECKS,
            "joint": N_JOINT_CHECKS,
            "grossJoint": N_GROSS_JOINT_CHECKS,
            "meanT": N_MEAN_T_CHECKS,
            "noFigure": N_NO_FIGURE_CHECKS,
            "all": N_ALL_CHECKS,
        },
        "lines": {f"{level}": LINES[level] for level in LEVELS}
        | {"joint": JOINT_LINE, "grossJoint": GROSS_JOINT_LINE, "meanT": MEAN_T_BOUND, "noFigure": NO_FIGURE_LINE},
        "chanceText": CHANCE_TEXT,
        "combos": [
            {"kind": KINDS[k], "shape": SHAPES[s], "settings": _setting_rows(summary, c, KINDS[k])}
            for c, (k, s) in enumerate(combos())
        ],
        "view": {
            "title": VIEW_TITLE,
            "note": "never part of the verdict",
            "panels": record["viewPanelsTotal"],
            "combos": _view_rows(view_summary),
        },
        "lean": _lean_rows(summary),
        "leanNote": LEAN_SENTENCE,
        "placeboNote": PLACEBO_NOTE,
    }
    if mode == "registered":
        failed = failed_checks(summary)
        result["failedChecks"] = failed
        result["verdict"] = verdict_of(failed)
    else:
        result["scaledLines"] = {f"{level}": scaled_line(LINES[level], total) for level in LEVELS} | {
            "joint": scaled_line(JOINT_LINE, total),
            "grossJoint": scaled_line(GROSS_JOINT_LINE, total),
            "noFigure": scaled_line(NO_FIGURE_LINE, total),
        }
        result["aboveScaledLine"] = checks_above_lines(summary, scaled=True)
        result["verdict"] = "trial"
    return result


# CHOICE: a copy of `calibrate_xs2._fmt`. A test ties it.
def _fmt(x: float | None, digits: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


# CHOICE: a copy of `calibrate_xs2._fmt_with_n` (itself a copy of `calibrate_c1m._fmt_with_n`). A test ties it.
def _fmt_with_n(mean: float | None, n: int) -> str:
    return f"{_fmt(mean)} (n {n})"


# CHOICE: a copy of `calibrate_xs2._fmt_check_value`. A test ties it.
def _fmt_check_value(x: float | int | None) -> str:
    if x is None:
        return "n/a"
    return f"{x:.3f}" if isinstance(x, float) else str(x)


# CHOICE: a copy of `calibrate_xs2._render_check_table`. A test ties it.
def _render_check_table(rows: Sequence[dict[str, Any]], line_name: str) -> list[str]:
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


# CHOICE: a copy of `calibrate_xs2._family_table`.
def _family_table(result: dict[str, Any]) -> list[str]:
    """The checks by family, with the number of checks, the line and the number of checks that fail (or, in a trial,
    that are above the scaled line)."""
    trial = result["mode"] == "trial"
    marked = result["aboveScaledLine"] if trial else result["failedChecks"]
    scaled = result["scaledLines"] if trial else None

    def line(key: str) -> str:
        return str(scaled[key]) if scaled is not None else str(result["lines"][key])

    checks = result["checks"]
    rows = [
        (
            "level",
            checks["level"],
            f"{line('0.01')} at 0.01 and {line('0.05')} at 0.05, per null, level-checked settings",
        ),
        ("joint", checks["joint"], f"{line('joint')}, both nulls at 0.01, sealed shape, level-checked settings"),
        (
            "grossJoint",
            checks["grossJoint"],
            f"{line('grossJoint')}, both nulls at 0.01, sealed shape, the real settings of kind stressed",
        ),
        (
            "meanT",
            checks["meanT"],
            f"{MEAN_T_BOUND:.2f} in absolute value, the real settings of kind stressed",
        ),
        ("noFigure", checks["noFigure"], f"{line('noFigure')} panels without a figure, every setting"),
    ]
    head = "Above the scaled line" if trial else "Failing"
    lines = [f"| Family | Checks | Line | {head} |", "| :--- | ---: | :--- | ---: |"]
    for family, n_checks, text in rows:
        failing = sum(1 for f in marked if f["check"] == family)
        lines.append(f"| {family} | {n_checks:,} | {text} | {failing} |")
    lines.append("")
    return lines


# CHOICE: a copy of `calibrate_xs2._held_sentence`.
def _held_sentence(lines_of_run: Mapping[str, Any], stressed: bool) -> str:
    """The sentence above the rows of a kind and shape: the lines the rows are held to, with the numbers of the run
    (the registered lines, or the lines scaled to the panel count of a trial)."""
    text = (
        f"The level-checked rows are held to {lines_of_run['0.01']} at 0.01 and {lines_of_run['0.05']} at 0.05, per "
        f"null, and to {lines_of_run['joint']} for both nulls at 0.01 in the sealed shape"
        + (
            f" (lines scaled to {lines_of_run['panels']} panels, a trial)."
            if lines_of_run["scaled"]
            else " (the registered lines)."
        )
    )
    if stressed:
        text += (
            f" The gross-checked rows (the real settings of this kind) are held to {lines_of_run['grossJoint']} for "
            f"both nulls at 0.01 in the sealed shape and to a mean tested t of at most {MEAN_T_BOUND:.2f} in absolute "
            "value, and their per-null counts are printed with no line."
        )
    text += f" Every row is held to {lines_of_run['noFigure']} panels without a figure."
    return text


# CHOICE: a copy of `calibrate_xs2._render_combo`.
def _render_combo(combo: dict[str, Any], lines_of_run: Mapping[str, Any]) -> list[str]:
    sealed = combo["shape"] == "sealed"
    lines = [
        f"### {combo['kind']}, {combo['shape']}",
        "",
        "Panels with a figure, panels without a figure, counts of panels per null and level, panels in which both "
        "nulls give p at most 0.01, and mean and standard deviation of the tested t over the panels with a figure.",
        "",
        _held_sentence(lines_of_run, combo["kind"] == "stressed"),
        "",
        "| Setting | Panels with a figure | No figure | Bootstrap 0.01 | Bootstrap 0.05 | Sign 0.01 | Sign 0.05 "
        "| Both at 0.01 | t mean | t sd | Per-null counts |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]
    for row in combo["settings"]:
        boot = row["counts"][NULL_NAMES["bootstrap"]]
        sign = row["counts"][NULL_NAMES["sign"]]
        gross = row["scope"] == "gross"
        t_mean = _fmt(row["statMean"]) + (f" (bound {MEAN_T_BOUND:.2f})" if gross else "")
        both = str(row["bothNullsAt0.01"])
        if sealed:
            both += f" (line {lines_of_run['grossJoint'] if gross else lines_of_run['joint']})"
        lines.append(
            f"| {row['id']} | {row['panelsWithFigure']} | {row['noFigure']} | {boot['0.01']} | {boot['0.05']} "
            f"| {sign['0.01']} | {sign['0.05']} | {both} | {t_mean} | {_fmt(row['statSd'])} "
            f"| {PRINTED_NO_LINE if gross else 'held'} |"
        )
    lines.append("")
    return lines


# CHOICE: a copy of `calibrate_xs2.render_markdown` with the fixed texts of AS1, the view seed on the seed line (ruling
# D3) and the chance text after the verdict line (rulings G10 and D5).
def render_markdown(result: dict[str, Any]) -> str:
    """The tables and the verdict in plain words."""
    trial = result["mode"] == "trial"
    lines = [f"# {BANNER}", "", "Study AS1 (activity states), signals `avol`, `ats` and `vret`.", ""]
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
        f"Seed: {result['seed']}. View seed: {result['viewSeed']}. Panels per kind and shape: {result['panels']}. "
        f"View panels per shape: {result['viewPanels']}. Draws per null: {result['draws']}.",
        "",
        SOURCE_FILES_LABEL,
        "",
        "| File | sha256 |",
        "| :--- | :--- |",
        *(f"| {name} | {result['fileSha256'][name]} |" for name in HASHED_FILES),
        "",
    ]
    checks = result["checks"]
    if trial:
        scaled = result["scaledLines"]
        above = result["aboveScaledLine"]
        lines += [
            "Verdict: none, this is a trial.",
            "",
            result["chanceText"],
            "",
            f"Lines scaled to {result['panels']} panels: {scaled['0.01']} at 0.01 and {scaled['0.05']} at 0.05 for "
            f"each null alone and {scaled['joint']} for both nulls at 0.01 in the sealed shape (settings held to the "
            f"level of the nulls), {scaled['grossJoint']} for both nulls at 0.01 in the sealed shape in the "
            f"gross-checked settings, {scaled['noFigure']} panels without a figure. The mean tested t of a "
            f"gross-checked setting is held to {MEAN_T_BOUND:.2f} in absolute value at any panel count.",
            "",
            f"Checks above the scaled line: {len(above)} of {checks['all']:,}.",
            "",
        ]
        lines_of_run = {**scaled, "panels": result["panels"], "scaled": True}
    else:
        above = result["failedChecks"]
        lines_of_run = {**result["lines"], "panels": result["panels"], "scaled": False}
        if not above:
            lines += [
                f"Verdict: PASS. All {checks['all']:,} checks keep their lines: {checks['level']:,} per-null checks, "
                f"{checks['joint']:,} joint checks, {checks['grossJoint']:,} gross joint checks, "
                f"{checks['meanT']:,} mean t checks and {checks['noFigure']:,} no figure checks.",
                "",
            ]
        else:
            lines += [f"Verdict: FAIL. {len(above)} of {checks['all']:,} checks fail their lines.", ""]
        lines += [result["chanceText"], ""]
    lines += ["## Checks by family", ""] + _family_table(result)
    if above:
        lines += ["## Checks that " + ("are above the scaled line" if trial else "fail"), ""]
        lines += _render_check_table(above, "Scaled line" if trial else "Line")
    lines += ["## Settings", "", PLACEBO_NOTE, ""]
    for combo in result["combos"]:
        lines += _render_combo(combo, lines_of_run)
    view = result["view"]
    lines += [
        f"## {VIEW_TITLE}",
        "",
        "One setting (kind independent, the plain synthetic panel, `placebo` L 1, H 1, U 50, `q5`, `mom`, delay 0) "
        "with a score that is a noisy copy of the next day's return, at the sizes c of the table, on "
        f"{view['panels']} panels per shape. It has no line and never enters the verdict. The t mean is the mean of "
        "the tested t over the panels with a figure. It shows what a stale-score twin with lags (3, 4, 5) can see of "
        "a planted signal, not what the settings of AS1 see, since they run the `res` carrier with lags of 63 days "
        "and more.",
        "",
        "| Shape | Size c | Panels with a figure | Bootstrap 0.01 | Sign 0.01 | Both at 0.01 | t mean |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for entry in view["combos"]:
        for row in entry["sizes"]:
            boot = row["counts"][NULL_NAMES["bootstrap"]]
            sign = row["counts"][NULL_NAMES["sign"]]
            lines.append(
                f"| {entry['shape']} | {row['size']:.2f} | {row['panelsWithFigure']} | {boot['0.01']} "
                f"| {sign['0.01']} | {row['bothNullsAt0.01']} | {_fmt(row['statMean'])} |"
            )
    lines.append("")
    lines += [
        "## Size of the lean",
        "",
        result["leanNote"],
        "",
        "| Shape | Setting | t mean |",
        "| :--- | :--- | ---: |",
    ]
    for entry in result["lean"]:
        for row in entry["settings"]:
            lines.append(
                f"| {entry['shape']} | {row['id']} | {_fmt_with_n(row['statMean'], row['panelsWithFigure'])} |"
            )
        lines.append(
            f"| {entry['shape']} | {MOM_MEAN_LABEL} "
            f"| {_fmt(entry['meanOverMomSettings'])} (n {entry['momSettingsWithAMean']} settings) |"
        )
    lines.append("")
    return "\n".join(lines)


# 11. Timing and the command line


# CHOICE: a copy of `calibrate_xs2._peak_memory_mb` (itself a copy of `calibrate_c1m._peak_memory_mb`): the peak
# resident memory of this process in MB (bytes on macOS, KB on Linux). A test ties it.
def _peak_memory_mb() -> float:
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale


TIMING_PROCESSES = 6
TIMING_STAGES = ("flow_and_scores", "books", "nulls")


# CHOICE: a copy of `calibrate_xs2.timing_lines` on the calibration timing seed, for the panels and the view alike. The
# stages are printed under their names (`flow_and_scores`, `books`, `nulls`) as build brief 62h asks.
def timing_lines(panels: int) -> list[str]:
    """Run `panels` panels of each kind and shape and `panels` view panels per shape on the calibration timing seed and
    describe the seconds only. The projection is for the registered design: 3,000 panels of each of the 4 kind and
    shape pairs and 500 view panels of each of the 2 shapes. It prints no count and no p value. A view panel is timed
    from outside the call, `compute_view` returns no seconds."""
    if panels < 1:
        raise CalibrationError("--panels must be positive")
    lines = [f"timing, panels per kind and shape: {panels}"]
    core_seconds = 0.0
    for k, s in combos():
        totals = dict.fromkeys(TIMING_STAGES, 0.0)
        began = time.perf_counter()
        for p in range(panels):
            result = compute_combo(CALIBRATION_TIMING_SEED, k, s, p, REGISTERED_DRAWS)
            for name in TIMING_STAGES:
                totals[name] += result.seconds[name]
        per_panel = (time.perf_counter() - began) / panels
        core_seconds += per_panel * REGISTERED_PANELS
        stages = ", ".join(f"{name} {totals[name] / panels:.2f}" for name in TIMING_STAGES)
        lines.append(f"{KINDS[k]} {SHAPES[s]}: {per_panel:.2f} s per panel, of which {stages}")
    for s, shape in enumerate(SHAPES):
        began = time.perf_counter()
        for p in range(panels):
            compute_view(CALIBRATION_TIMING_SEED, s, p, REGISTERED_DRAWS)
        per_panel = (time.perf_counter() - began) / panels
        core_seconds += per_panel * VIEW_PANELS
        lines.append(f"view {shape}: {per_panel:.2f} s per panel")
    lines.append(f"peak memory: {_peak_memory_mb():.0f} MB in this process")
    core_hours = core_seconds / 3600.0
    lines.append(f"projected core-hours of the registered design: {core_hours:.1f}")
    # CHOICE: the hours on six processes are the core-hours divided by six, with no allowance for the slower cores of
    # the research server or for processes that slow each other, as `calibrate_xs2.timing_lines` does.
    lines.append(f"projected hours on {TIMING_PROCESSES} processes: {core_hours / TIMING_PROCESSES:.1f}")
    return lines


# CHOICE: a copy of `calibrate_xs2.build_parser` with the help strings of build brief 62h.
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_as1")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="compute the panels of one shard")
    run.add_argument("--mode", choices=("registered", "trial"), required=True, help="registered or trial")
    run.add_argument("--out", required=True, help="output folder")
    run.add_argument("--shard", default=None, help="shard index and count, for example 0/6")
    run.add_argument("--seed", type=int, default=None, help="trial seed")
    run.add_argument("--panels", type=int, default=None, help="panels per kind and shape")
    run.add_argument("--draws", type=int, default=None, help="draws per panel")
    run.add_argument("--revision-file", default=None, help="file that names the commit")
    merge_parser = sub.add_parser("merge", help="merge the shards of a directory")
    merge_parser.add_argument("--out", required=True, help="output folder")
    timing = sub.add_parser("timing", help="print seconds per panel, no count")
    timing.add_argument("--panels", type=int, required=True, help="panels per kind and shape")
    return parser


# CHOICE: a copy of `calibrate_xs2.main`.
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
