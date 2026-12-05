"""The calibration of the two nulls of study XS2, on synthetic panels: the design, its hash, the synthetic flow, the
computation of one panel, the view and the lines of the verdict. SANDBOX, calibration of study XS2 on synthetic data, no
market data read, nothing charged.

The specification is the study brief `briefs/XS2-flow-activity-draft4.md` ("Candidates and the stale-score twin",
"Funding as a cost", "The registered calibration for XS2" and the seeds paragraph of "The book") and build brief 32g,
Part 1. The registered seed is `xs2_declaration.CALIBRATION_SEED`. `synthetic_flow`, `compute_combo`, `view_panel` and
`compute_view` refuse the registered seed unless `registered=True`, which only the registered mode of the command sets,
with the registered seed itself. The module reads no market data and charges nothing (cost zero, funding zero).

The registered run is one run. Its seed and its design are fixed in code, the registered mode has no seed, panel, draws
or revision option, and it refuses to start in a directory that holds a shard or a result of another run, and a failed
calibration is never rerun with other seeds. (Nothing here stops a run in a second, fresh directory: a second attempt
is visible only in the handover and in the commit, and the owner and the research lead must not allow one.)

XS2 has one calibration part. Kinds `independent` and `stressed`, shapes `explore` and `sealed`, 36 settings (both
kept signals `tbi` and `clv`, the delay arm and the placebo settings). The panel is the plain synthetic panel of
`synth.make_panel` with a synthetic flow laid over it (a volume persistence factor, a listing decay, a taker-buy share
and same-day ties to the day's own move), and every computation reads that new panel. The study's own score layer
(`xs2_features.scores_from_flow`) makes the scores. The stale-score twin (`book.twin_books`) and the book are the
engine's, unchanged, and both nulls are drawn as X1's calibration draws them.

Order of draws for a panel of kind index k (position in `synth.KINDS`), shape index s and panel index p:

1. Main generator `default_rng([seed, k, s, p])`: the panel (`synth.make_panel`), the placebo scores for L = 1 then
   L = 30 (`synth.placebo_scores`), the log of the volume persistence factor (innovations `standard_normal((T, N))`,
   then starting values `standard_normal(N)`), then the share's y (innovations, then starting values). Every draw has
   the full shape whatever the coins' lives. The listing decay and the same-day ties are arithmetic and draw nothing.
2. Null generator `default_rng([seed, k, s, p, 2, 0, 0])`: the block signs (`random((draws, n_blocks)) < 0.5` gives
   -1, with n_blocks the number of 5-day blocks the panel's days touch), then one bootstrap index matrix per distinct
   series length of at least `book.MIN_STAT_DAYS` among the settings, in ascending order of length
   (`book.bootstrap_indices_fast`, mean block 5).
3. View panel (independent kind, shape index s, panel index p below 500): ONE generator `default_rng([seed, 9, s, p])`:
   the panel (`synth.make_panel`), the score noise `standard_normal((T, N))` for c = 0.10, the score noise for
   c = 0.02, the block signs, then one bootstrap index matrix per distinct series length of at least
   `book.MIN_STAT_DAYS` among the two sizes, in ascending order. The view draws no flow: its ranks and returns come
   from the plain panel (ruling R4).

Rulings of build brief 32g: R1 a setting is not a grid cell (its book cell is built directly, its id is this module's
own), R2 every key is the setting's own signal name, R3 the seeds are read from `xs2_declaration` and the trial mode
refuses the reserved ones, R4 the view reads the plain synthetic panel, R5 the view's score, R6 the calibration is for
both kept signals.
"""

from __future__ import annotations

import dataclasses
import hashlib
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, NamedTuple

import numpy as np

from sandbox import book, calibrate_x1, synth, xs2_declaration, xs2_features
from sandbox.calibrate_c1m import Ar1, ar1_matrix
from sandbox.calibrate_x1 import (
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
    REGISTERED_DRAWS,
    REGISTERED_PANELS,
    VIEW_PANELS,
    CalibrationError,
    combos,
    count_at_most,
    scaled_line,
)

CALIBRATION_SEED = xs2_declaration.CALIBRATION_SEED
TIMING_SEED = xs2_declaration.TIMING_SEED
TRIAL_SEED = xs2_declaration.TRIAL_SEED
JOINT_LINE = calibrate_x1.JOINT_LINE
GROSS_JOINT_LINE = calibrate_x1.STRESSED_REAL_JOINT_LINE
# CHOICE: X1's banner has no study name, the brief gives this text for XS2 (X1's with the study's name).
BANNER = "SANDBOX, calibration of study XS2 on synthetic data, no market data read, nothing charged"
VIEW_TITLE = calibrate_x1.VIEW_TITLE
STUDY = "xs2-calibration"
SCOPE_RULE = (
    "level-checked: kind independent, or kind stressed and the setting is a placebo; "
    "gross-checked: kind stressed and the setting is a real signal; "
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
LOOKBACKS = (1, 30)
PLACEBO_LS = (1, 30)
HOLDS = (1, 28)
VIEW_SIZES = (0.10, 0.02)
VIEW_STREAM_CODE = 9
VIEW_SETTING = {"L": 1, "H": 1, "U": 50, "weights": "q5", "direction": "mom", "delay": 0}
PLACEBO = "placebo"

# The flow laws (the specification's table, every constant is in the design).
VOLUME_FACTOR = Ar1(0.95, 0.0, 0.4)
LISTING_BOOST = 1.5
LISTING_DECAY_DAYS = 20.0
SHARE_PROCESS = Ar1(0.5, 0.0, 0.04)
SHARE_CENTRE = 0.5
SHARE_CLIP = (0.02, 0.98)
TIE_MOVE_SCALE = 0.05
TIE_MOVE_CAP = 4.0
SHARE_TIE = 0.15
SHARE_TIE_SCALE = 0.03


# CHOICE: the two lines of the private `calibrate_c1m._check_seed`, repeated here with this module's seed (too small
# for a tie test, the guard tests of the test file pin the behaviour).
def _check_seed(seed: int, registered: bool) -> None:
    if seed == CALIBRATION_SEED and not registered:
        raise CalibrationError("the registered seed is used by the registered mode only")


def _check_indices(kind_index: int, shape_index: int) -> None:
    if not 0 <= kind_index < len(KINDS) or not 0 <= shape_index < len(SHAPES):
        raise ValueError("kind_index and shape_index must name a registered kind and shape")


# 1. Seeds

# CHOICE: the seed refusals of R3 are written here (`RESERVED_SEEDS`, `check_trial_seed`) in Part 1, as C1m's module
# has them, so that a test pins them before the command that uses them exists. The trial mode of Part 2 calls
# `check_trial_seed` before any panel.
RESERVED_SEEDS = tuple(
    dict.fromkeys(
        (
            CALIBRATION_SEED,
            xs2_declaration.MODULE_SEED,
            xs2_declaration.SIGN_SEED,
            TIMING_SEED,
            *xs2_declaration.SEEDS_IN_USE,
        )
    )
)


def check_trial_seed(seed: int) -> None:
    """Refuse the seeds a trial must not use (R3): the registered seed, XS2's module and sign seeds, the timing seed
    and every seed of `xs2_declaration.SEEDS_IN_USE`. Any other seed (the trial seed among them) is accepted. A
    CalibrationError names the reason."""
    if seed == CALIBRATION_SEED:
        raise CalibrationError("a trial never uses the registered seed")
    if seed == TIMING_SEED:
        raise CalibrationError("a trial never uses the timing seed")
    if seed in (xs2_declaration.MODULE_SEED, xs2_declaration.SIGN_SEED):
        raise CalibrationError("a trial never uses the module seed or the sign seed of XS2")
    if seed in xs2_declaration.SEEDS_IN_USE:
        raise CalibrationError("a trial never uses a seed that is in use")


# 2. Settings


@dataclass(frozen=True)
class Setting:
    """One setting of the calibration. `signal` is `tbi`, `clv` or `placebo`.

    A setting is not a grid cell (R1): 12 of the 20 real settings have H = 1 with U = 100, the one combination
    `xs2_declaration.XS2Cell` refuses. Its book cell is built directly (signal `placebo`, S = 0), and its id is this
    module's own. The key of a group and of a score source is the setting's own signal name (R2).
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
        """A placebo setting has scores independent of returns, so its tested series has mean zero in every kind."""
        return self.signal == PLACEBO

    @property
    def book_cell(self) -> book.Cell:
        """The carrier cell the book runs with. It does not depend on the signal: a `tbi`, a `clv` and a placebo
        setting with equal other fields have the same book cell."""
        return book.Cell(
            xs2_declaration.CARRIER_SIGNAL, self.L, 0, self.direction, self.H, self.U, self.weights, self.delay
        )

    @property
    def mom_cell(self) -> book.Cell:
        """The same cell in the `mom` direction (a `rev` setting mirrors the `mom` books)."""
        return dataclasses.replace(self.book_cell, direction="mom")

    @property
    def stale_lags(self) -> tuple[int, ...]:
        return book.stale_lags(self.book_cell)

    @property
    def setting_id(self) -> str:
        """`xs2cal-<signal>-L<L>-<direction>-H<H>-U<U>-q5-d<delay>`, never the id of the book cell."""
        return f"xs2cal-{self.signal}-L{self.L}-{self.direction}-H{self.H}-U{self.U}-{self.weights}-d{self.delay}"

    @property
    def group_key(self) -> tuple[str, int, int, int, str, int]:
        """What the `mom` cell book, its twin books and its score matrix depend on: the setting's own signal name, L,
        H, U, weights and delay. It never holds a `book.Cell` or the id of one."""
        return (self.signal, self.L, self.H, self.U, self.weights, self.delay)


def build_settings() -> tuple[Setting, ...]:
    """The 36 settings: 16 real corners, 4 delay settings, 16 placebo settings, in this order."""
    signals = xs2_declaration.SIGNALS
    directions = xs2_declaration.DIRECTIONS
    out: list[Setting] = []
    for signal in signals:
        for direction in directions:
            for L in LOOKBACKS:
                for H in HOLDS:
                    out.append(Setting(signal, direction, L, H, 100, "q5", 0))
    for signal in signals:
        for direction in directions:
            out.append(Setting(signal, direction, 1, 1, 100, "q5", 1))
    for direction in directions:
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
) != (36, 52, 416, 52, 20, 40, 144, 672):
    raise RuntimeError(
        "the design must have 36 settings, 52 level-checked settings, 416 per-null checks, 52 joint checks, 20 gross "
        "joint checks, 40 mean t checks, 144 no figure checks and 672 checks in all, got "
        f"{N_SETTINGS}, {N_LEVEL_SETTINGS}, {N_LEVEL_CHECKS}, {N_JOINT_CHECKS}, {N_GROSS_JOINT_CHECKS}, "
        f"{N_MEAN_T_CHECKS}, {N_NO_FIGURE_CHECKS} and {N_ALL_CHECKS}"
    )
if len({s.setting_id for s in SETTINGS}) != N_SETTINGS:
    raise RuntimeError("the settings must be distinct")
if len(GROUPS) != 18:
    raise RuntimeError("the settings must fall into 18 groups")


# 3. The design and its hash


def _ar1_row(process: Ar1) -> dict[str, float]:
    return {"coefficient": process.coefficient, "mean": process.mean, "sd": process.sd}


def flow_table() -> dict[str, Any]:
    """Every constant of the synthetic flow, as the design holds it."""
    return {
        "volumeFactor": {"process": "exp of an ar1", **_ar1_row(VOLUME_FACTOR)},
        "listing": {
            "boost": LISTING_BOOST,
            "decayDays": LISTING_DECAY_DAYS,
            "rule": "volume times exp(boost * exp(-age / decayDays)), age in days, 0 on the coin's first day",
        },
        "share": {
            "process": "ar1",
            **_ar1_row(SHARE_PROCESS),
            "centre": SHARE_CENTRE,
            "clip": list(SHARE_CLIP),
            "rule": "clip(centre + y + tie, clip low, clip high)",
        },
        "tie": {
            "moveScale": TIE_MOVE_SCALE,
            "moveCap": TIE_MOVE_CAP,
            "shareTie": SHARE_TIE,
            "shareTieScale": SHARE_TIE_SCALE,
            "volumeRule": "volume times exp(min(abs(ln(close / open)) / moveScale, moveCap))",
            "shareRule": "shareTie * tanh(ln(close / open) / shareTieScale)",
        },
        "multiplier": "exp(log factor) * exp(boost * exp(-age / decayDays)) * exp(min(abs(move) / moveScale, cap))",
        "takerBuy": "share times the new volume",
        "volume": "the plain panel's volume and quote volume times the multiplier",
        "life": "every flow array is NaN where the plain panel has no bar",
    }


def view_definition() -> dict[str, Any]:
    return {
        "kind": "independent",
        "stream": f"default_rng([seed, {VIEW_STREAM_CODE}, shape index, panel index])",
        "streamCode": VIEW_STREAM_CODE,
        "setting": dict(VIEW_SETTING),
        "bookCell": "placebo L=1 S=0 mom H=1 U=50 q5 d0",
        "sizes": list(VIEW_SIZES),
        "score": "c * R[t + 1] / sd + sqrt(1 - c * c) * noise[t], R the open to open return of the plain panel, "
        "sd the standard deviation of its finite entries (numpy.std, default ddof)",
        "finite": "the score is finite where R[t + 1] is finite, the last row is NaN",
        "fill": "a book decided on the scores of row t is filled at the open of day t + 1 and earns R(t + 1)",
        "reads": "the plain synthetic panel: no flow, no tbi, no clv",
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
    "starting values), share y (innovations, starting values)",
    "null generator [seed, kind, shape, panel, 2, 0, 0]: block signs, then one bootstrap index matrix per distinct "
    "series length of at least 30 days in ascending order",
    "view generator [seed, 9, shape, panel]: panel, score noise for c = 0.10, score noise for c = 0.02, block signs, "
    "bootstrap indices by ascending length",
)
RULINGS = (
    "R1: a setting is not a grid cell, its book cell is built directly and its id is xs2cal-<signal>-L<L>-<direction>"
    "-H<H>-U<U>-q5-d<delay>",
    "R2: every key of a group and of a score source is the setting's own signal name, never the fields or the id of "
    "the book cell",
    "R3: the registered, timing and trial seeds are read from xs2_declaration, the trial mode refuses the reserved "
    "ones",
    "R4: the view reads the plain synthetic panel, with no flow",
    "R5: the view's score is c * R[t + 1] / sd + sqrt(1 - c * c) * noise[t], finite where R[t + 1] is finite",
    "R6: the calibration is for both kept signals, tbi and clv",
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
        "bookCell": dataclasses.asdict(setting.book_cell),
        "staleLags": list(setting.stale_lags),
    }


def design(draws: int = REGISTERED_DRAWS) -> dict[str, Any]:
    """Every constant of the calibration, the panels', the flow's and the settings' included (JSON serialisable)."""
    return {
        "study": STUDY,
        "synth": synth.design(),
        "synthHash": synth.design_hash(),
        "flow": flow_table(),
        "settings": [_setting_row(s) for s in SETTINGS],
        "groups": len(GROUPS),
        "keptSignals": list(xs2_declaration.SIGNALS),
        "lookbacks": list(LOOKBACKS),
        "placeboLs": list(PLACEBO_LS),
        "holds": list(HOLDS),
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
        "seed": CALIBRATION_SEED,
        "timingSeed": TIMING_SEED,
        "minStatDays": book.MIN_STAT_DAYS,
        "minCandidates": book.MIN_CANDIDATES,
        "lamLags": book.LAM_LAGS,
        "drawOrder": list(DRAW_ORDER),
        "rulings": list(RULINGS),
    }


def design_hash(draws: int = REGISTERED_DRAWS) -> str:
    return hashlib.sha256(synth.canonical_json(design(draws)).encode("ascii")).hexdigest()


# 4. The synthetic flow


class FlowArrays(NamedTuple):
    """What `flow_from_draws` returns, every array of the panel's shape (NaN where the coin has no bar, `bar` aside)."""

    bar: np.ndarray
    multiplier: np.ndarray
    volume: np.ndarray
    quote_volume: np.ndarray
    share: np.ndarray
    taker_buy: np.ndarray


def flow_from_draws(
    panel: book.Panel, start: np.ndarray, end: np.ndarray, log_factor: np.ndarray, y: np.ndarray
) -> FlowArrays:
    """The arithmetic after the draws, with no draw of its own.

    `panel` is the plain synthetic panel, `start[i]` and `end[i]` the first day and the first day after the last bar of
    coin i, `log_factor` and `y` the two AR(1) matrices of the shape (T, N). `bar` is true on the days of a coin's life.
    `age` is the day number less the coin's first day and the listing term is computed on bar days only, so that no
    overflow is raised for the days before a listing. With `move` = ln(close / open) of the plain panel the multiplier
    is `exp(log_factor) * exp(1.5 * exp(-age / 20)) * exp(min(abs(move) / 0.05, 4))`, and the new volume and quote
    volume are the plain ones times it. `share = clip(0.5 + y + 0.15 * tanh(move / 0.03), 0.02, 0.98)` and
    `taker_buy` is the share times the new volume.
    """
    shape = panel.open.shape
    if log_factor.shape != shape or y.shape != shape:
        raise ValueError(f"log_factor and y must have the shape {shape} of the panel")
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
    volume = panel.volume * multiplier
    quote_volume = panel.quote_volume * multiplier
    share = np.where(
        bar,
        np.clip(SHARE_CENTRE + y + SHARE_TIE * np.tanh(move / SHARE_TIE_SCALE), SHARE_CLIP[0], SHARE_CLIP[1]),
        np.nan,
    )
    return FlowArrays(
        bar=bar,
        multiplier=multiplier,
        volume=volume,
        quote_volume=quote_volume,
        share=share,
        taker_buy=share * volume,
    )


# CHOICE: `log_factor` and `y` are kept as `ar1_matrix` returns them, unmasked: they hold values before a coin's first
# day and after its last, which are not meaningful and which `flow_from_draws` never reads. The flow arrays are masked.
# CHOICE: the field `bar` is carried beside the fields the brief lists, for the tests.
@dataclass(frozen=True, eq=False)
class SyntheticFlow:
    """The synthetic panel of one panel index and the flow laid over it.

    `sp` is the plain synthetic panel, `panel` the NEW `book.Panel` (same days, symbols, open, high, low and close, with
    the volume and quote volume times the multiplier), `taker_buy` the taker-buy volume (NaN without a bar), `placebo`
    the placebo scores of L = 1 and L = 30. For the tests: `bar`, `log_factor`, `y`, `multiplier` and `share`.
    """

    sp: synth.SynthPanel
    panel: book.Panel
    taker_buy: np.ndarray
    placebo: Mapping[int, np.ndarray]
    bar: np.ndarray
    log_factor: np.ndarray
    y: np.ndarray
    multiplier: np.ndarray
    share: np.ndarray


def synthetic_flow(
    seed: int, kind_index: int, shape_index: int, panel_index: int, *, registered: bool = False
) -> SyntheticFlow:
    """The panel, the placebo scores and the flow of one panel index, drawn in the order of the module docstring."""
    _check_seed(seed, registered)
    _check_indices(kind_index, shape_index)
    rng = np.random.default_rng([seed, kind_index, shape_index, panel_index])
    sp = synth.make_panel(rng, KINDS[kind_index], SHAPES[shape_index])
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in PLACEBO_LS}
    t_len, _ = sp.panel.open.shape
    log_factor = ar1_matrix(rng, t_len, sp.start, VOLUME_FACTOR)
    y = ar1_matrix(rng, t_len, sp.start, SHARE_PROCESS)
    arrays = flow_from_draws(sp.panel, sp.start, sp.end, log_factor, y)
    panel = dataclasses.replace(sp.panel, volume=arrays.volume, quote_volume=arrays.quote_volume)
    return SyntheticFlow(
        sp=sp,
        panel=panel,
        taker_buy=arrays.taker_buy,
        placebo=MappingProxyType(placebo),
        bar=arrays.bar,
        log_factor=log_factor,
        y=y,
        multiplier=arrays.multiplier,
        share=arrays.share,
    )


def flow_scores(flow: SyntheticFlow) -> xs2_features.FlowScores:
    """The study's own scores of the new panel: `xs2_features.scores_from_flow` with no masked month, both signals at
    the lookbacks of the calibration."""
    return xs2_features.scores_from_flow(
        flow.panel, flow.taker_buy, signals=xs2_declaration.SIGNALS, lookbacks=LOOKBACKS
    )


# 5. One panel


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


def score_of(setting: Setting, flow: SyntheticFlow, scores: xs2_features.FlowScores) -> np.ndarray:
    """The score matrix of a setting: the placebo matrix of its L, else the study's matrix of its own signal and L."""
    if setting.is_placebo:
        return flow.placebo[setting.L]
    return xs2_features.signal_matrix(scores, setting.signal, setting.L)


def group_matrices(flow: SyntheticFlow, scores: xs2_features.FlowScores) -> dict[Any, np.ndarray]:
    """One score matrix per group, the object every member reads."""
    return {key: score_of(SETTINGS[members[0]], flow, scores) for key, members in GROUPS.items()}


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


def setting_series(ctx: PanelContext, matrices: Mapping[Any, np.ndarray]) -> list[book.Series]:
    """The tested series of every setting, one book per group (a `rev` setting mirrors the `mom` books)."""
    # CHOICE: a delay-1 setting's series starts on its own first invested day (`book.build_series` with no `start`),
    # as in X1's and C1m's calibrations, where the study starts a delay-1 line on the start of its delay-0 line (the two
    # are equal in the sealed shape and about one day apart in the explore shape).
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


def block_signs(rng: np.random.Generator, panel_days: np.ndarray, draws: int) -> tuple[np.ndarray, np.ndarray, int]:
    """The block signs `where(random((draws, n_blocks)) < 0.5, -1, 1)`, the block index of every day and the first
    block.

    # CHOICE: a copy of the block-sign lines of `calibrate_x1.compute_combo` (the brief allows only `Ar1` and
    # `ar1_matrix` from `calibrate_c1m`), tied by a test to `calibrate_c1m.block_signs` on the same input.
    """
    all_blocks = book.sign_blocks(panel_days)
    first_block = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first_block + 1
    signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)
    return signs, all_blocks, first_block


def run_nulls(
    panel_days: np.ndarray, series_list: Sequence[book.Series], draws: int, rng: np.random.Generator
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Both nulls for every series: the block signs, then one bootstrap index matrix per distinct series length of at
    least `book.MIN_STAT_DAYS`, in ascending order of length. Returns (p_boot, p_sign, stat) of the length of
    `series_list`, with NaN for a series that has no figure (shorter than 30 days, or a tested net with no statistic).

    # CHOICE: a copy of the null loop of `calibrate_x1.compute_combo` (the same lines as `calibrate_c1m.run_nulls`
    # with every setting a member), tied by a test to `calibrate_c1m.run_nulls` on the same input.
    """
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


# CHOICE: `seconds` (the time of the stages `flow_and_scores`, `books` and `nulls`) is carried for the timing command
# of Part 2. It is not one of the figures, enters no data file and no test compares it.
@dataclass(frozen=True, eq=False)
class ComboResult:
    """The figures of one panel (NaN for a setting with no figure), each of shape (36,) in the order of `SETTINGS`.
    `stat` is the observed t of the tested net."""

    p_boot: np.ndarray
    p_sign: np.ndarray
    stat: np.ndarray
    seconds: Mapping[str, float]


def compute_combo(
    seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
) -> ComboResult:
    """Run all 36 settings on one panel of a kind and shape.

    `kind_index` is the position in `synth.KINDS` and `shape_index` that in `synth.SHAPES`. The seed of the registered
    calibration is accepted only with `registered=True`, which the registered mode of the command sets.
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


def view_score(returns: np.ndarray, noise: np.ndarray, c: float) -> np.ndarray:
    """The view's score (ruling R5). With `R = returns` (R(d) is open to open from day d to day d + 1) and `sd` the
    standard deviation of the finite entries of R (`numpy.std`, default `ddof`), the score of row t is
    `c * R[t + 1] / sd + sqrt(1 - c * c) * noise[t]`, finite where `R[t + 1]` is finite and NaN elsewhere (the last row
    is NaN). A book decided on the scores of row t is filled at the open of day t + 1 and earns R(t + 1).
    """
    sd = float(np.std(returns[np.isfinite(returns)]))
    nxt = np.full(returns.shape, np.nan)
    nxt[:-1] = returns[1:]
    return np.where(np.isfinite(nxt), c * nxt / sd + math.sqrt(1.0 - c * c) * noise, np.nan)


# CHOICE: the view is split into `view_panel` (panel, returns, scores) and `compute_view` (books and nulls) so that a
# test can read the scores without running the books. `returns` and `last_bar` are kept and handed to the books by
# `compute_view`, whose `panel_context` call computes them a second time (time only, one `book.daily_returns` call
# per view panel). The generator is positioned after both score noises.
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


def view_panel(seed: int, shape_index: int, panel_index: int, *, registered: bool = False) -> ViewPanel:
    """The panel and the scores of one view panel from one generator `default_rng([seed, 9, shape index, panel
    index])`, in this order: the panel (independent kind), the score noise `standard_normal((T, N))` for the first
    size, then the one for the second size. The scores are those of `view_score` on the plain panel's returns."""
    _check_seed(seed, registered)
    if not 0 <= shape_index < len(SHAPES):
        raise ValueError("shape_index must name a registered shape")
    rng = np.random.default_rng([seed, VIEW_STREAM_CODE, shape_index, panel_index])
    sp = synth.make_panel(rng, "independent", SHAPES[shape_index])
    returns, last_bar = book.daily_returns(sp.panel)
    noises = [rng.standard_normal(sp.panel.open.shape) for _ in VIEW_SIZES]
    scores = tuple(view_score(returns, noise, c) for noise, c in zip(noises, VIEW_SIZES, strict=True))
    return ViewPanel(sp=sp, returns=returns, last_bar=last_bar, scores=scores, rng=rng)


@dataclass(frozen=True, eq=False)
class ViewResult:
    """The figures of one view panel, each of shape (2,) in the order of `VIEW_SIZES` (NaN with no figure)."""

    p_boot: np.ndarray
    p_sign: np.ndarray
    stat: np.ndarray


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


def summarize(p_boot: np.ndarray, p_sign: np.ndarray, stat: np.ndarray, n_settings: int = N_SETTINGS) -> dict[str, Any]:
    """Every count and summary of the report from arrays of shape (combo, panel, setting). A panel with no figure
    counts as no rejection in every count and is left out of the means.

    # CHOICE: a copy of `calibrate_x1.summarize`, which checks the last axis against X1's own `N_SETTINGS` (100). Here
    # the last axis is checked against `n_settings` (default: this module's 36). A test calls both on the same arrays.
    """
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
    """One failed check as the report and the result file hold it.

    # CHOICE: a copy of `calibrate_x1._entry` (a private name), with this module's setting id. The line tests of the
    # test file pin the keys and values.
    """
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

    # CHOICE: a copy of `calibrate_x1.checks_above_lines` with this module's settings and scope, pinned by the line
    # tests (row 18 of the test file), not by a tie.

    The count lines are scaled to `panels` (default: the summary's own count) by `ceil(line * panels / 3000)`, which is
    the registered line itself at 3,000 panels. The mean t bound is a bound on a mean and is never scaled. The
    checks, with their counts at 3,000 panels:

    - "level": one count of one null at one level in a level-checked setting (416),
    - "joint": in the sealed shape, the count of panels where both nulls give p at most 0.01, in a level-checked
      setting (52),
    - "grossJoint": the same count in a gross-checked setting, against `GROSS_JOINT_LINE` (20),
    - "meanT": the mean tested t of a gross-checked setting, in absolute value, against `MEAN_T_BOUND`, a mean that
      is not a number failing (40),
    - "noFigure": the panels of a setting without a figure, against `NO_FIGURE_LINE`, in every setting (144).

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


def failed_checks(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """The checks that fail, for a summary of the registered 3,000 panels (74 and 285 of 3,000 per null at 0.01 and
    0.05 and 51 of 3,000 for both nulls at 0.01 in the sealed shape, in the level-checked settings. 90 of 3,000 for
    both nulls at 0.01 in the sealed shape and a mean t of at most 0.40 in absolute value, in the gross-checked
    settings. 300 panels without a figure, in every setting).

    # CHOICE: a copy of `calibrate_x1.failed_checks` with this module's settings, pinned by the line tests.
    """
    if summary["panels"] != REGISTERED_PANELS:
        raise ValueError(f"the lines apply to {REGISTERED_PANELS} panels, the summary has {summary['panels']}")
    return checks_above_lines(summary)


def verdict_of(failed: Sequence[dict[str, Any]]) -> str:
    """The verdict of the registered run: "PASS" when no check is above its line, else "FAIL".

    # CHOICE: X1 has no such function (its merge writes the verdict inline), so it is written here.
    """
    return "PASS" if not failed else "FAIL"
