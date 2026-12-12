"""The registered calibration of K1, the combinations module, on synthetic panels: the design, the shared machinery and
the blocks of the X1, C1m and XS2 parts. SANDBOX, exploration, no claim.

A K1 line is a family book: the fixed-divisor average of the daily series of its member cells (`sandbox.k1_rules`). The
calibration asks whether the two nulls of a family book hold their level on synthetic panels. It builds family books
from the registered calibration settings of the three component studies (X1, C1m, XS2), with those studies' own
calibration code imported and not edited, and scores each family line with both nulls. Cost and funding are zero except
in the two funded blocks of the C1m part. No function here takes a seed: a caller passes a `Purpose` and the seed is
looked up in `seed_of(part, purpose)`. This file reads no file and no network, writes no file and prints nothing.

Draw order (binding, one generator per name, a panel is a pure function of its seed):

1. X1 block, panel of kind index k (position in `synth.ALL_KINDS`), shape index s, panel index p: the main generator
   `[seed, k, s, p]` draws the panel (`synth.make_panel`), then the placebo scores of L = 1, then of L = 180
   (`synth.placebo_scores`). The null generator `[seed, k, s, p, 2, 0, 0]` draws the block signs, then one bootstrap
   index matrix per distinct series length of at least 30 days among the block's lines, in ascending order of length.
2. C1m part, panel of kind index k (position in `synth.KINDS`), s, p: the main generator `[seed, k, s, p]` and the
   funding generators `[seed, k, s, p, 1, f]` for f = 0 then 1 are those of
   `calibrate_c1m.synthetic_inputs(seed, k, s, p)`. The null generator of block `c1m-A` is `[seed, k, s, p, 2, 0, 0]`,
   that of block `c1m-B<f>` is `[seed, k, s, p, 2, 1, f]`, each drawing the block signs and then the bootstrap index
   matrices as in item 1, over its own lines.
3. XS2 part, panel of kind index k (position in `synth.KINDS`), s, p: the main generator `[seed, k, s, p]` is that of
   `calibrate_xs2.synthetic_flow(seed, k, s, p)`. The null generator is `[seed, k, s, p, 2, 0, 0]`, drawing as in item
   1 over the six lines.
4. The delay-1 own books of the arm draw nothing. The seed of a part is `seed_of(part, purpose)`. No other generator is
   built from a K1 seed.

A generator is built in exactly two places, the private helpers `_main_generator` and `_null_generator`, always from
one of the keys above and never as a bare `default_rng(seed)` (gate note N1 of the addendum).

The files and the command (Part 2). The first paragraph holds for the panel and figure functions above, which are pure.
The command below reads the REVISION file and the hashed source files and writes the shard and result files, and
`main` prints.

One run covers the three parts and no option selects a part: taking a part out of the design is a reviewed edit of the
code, never an option. A shard is `shard-<i>-of-<n>.npz` with the panel indices and, for each of the five blocks and
each field of `BlockResult`, one array of shape (combos of the block, panels of the shard, lines of the block), and
`shard-<i>-of-<n>.json`, the record that names it and is the marker of a complete shard. `run_shard` computes a shard
for a `Purpose`: the registered mode (3,000 panels per kind and shape), the trial mode (500 panels) or the test mode
(any count, reached from tests only). The command line has no seed, no panels and no draws option in any mode.
`merge` checks the shards against each other and against this code, writes `calibration.md` and `calibration.json`,
and in the registered mode names the verdict over the 758 checks. A trial merge also computes the trial figure and its
triggers from `CHECKS`, which send a question to the owner or none and change nothing of the design. `timing` prints
seconds per panel and memory only.

The process rule of ruling 170 (K1's trial does not start before XS2's registered calibration has its verdict) cannot be
enforced by this command. The registered run needs the owner's approval of Amendment 3 before it is registered.

Subcommands: `run` (modes `registered` and `trial`), `merge`, `timing`.
"""

from __future__ import annotations

import argparse
import dataclasses
import enum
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
from typing import Any

import numpy as np

from sandbox import book, calibrate_c1m, calibrate_x1, calibrate_xs2, k1_rules, k1_seeds, synth
from sandbox.runner import REVISION_FILE, RunnerError, read_commit

__all__ = [
    "ARM_NOTE",
    "ARM_SENTENCE",
    "ARRAY_FIELDS",
    "ARRAY_NAMES",
    "BANNER",
    "BLOCKS",
    "BLOCK_OF",
    "CHECKS",
    "CHECK_COUNTS",
    "CHECK_TYPES",
    "DESIGN_TEXTS",
    "DRAW_ORDER",
    "GROSS_JOINT_LINE",
    "GROSS_SENTENCE",
    "GROUP_FLOOR",
    "GROUP_LINE",
    "HASHED_FILES",
    "HASHED_FILES_SENTENCE",
    "JOINT_LINE",
    "JOINT_NAME",
    "LEVELS",
    "LIMITS_TEXT",
    "LINES",
    "LINES_OF",
    "MEAN_BLOCK",
    "MEAN_T_BOUND",
    "MEAN_T_NAME",
    "META_COMPARED",
    "MODE_OF",
    "NONE_SENTENCE",
    "NOT_RUN_SENTENCE",
    "NO_FIGURE_LINE",
    "NO_FIGURE_NAME",
    "NULLS",
    "NULL_NAMES",
    "N_CHECKS",
    "N_LINES",
    "PACKAGE_DIR",
    "PARTS",
    "PLACEBO",
    "REGISTERED_DRAWS",
    "REGISTERED_PANELS",
    "RULINGS",
    "SEALED_INDEX",
    "SHAPES",
    "SHARD_DTYPES",
    "SHARD_FORMAT",
    "SHARD_NPZ_RE",
    "SHARD_RE",
    "STUDY",
    "TEST_SEED",
    "TIMING_PROCESSES",
    "TOLERANCE",
    "TRIAL_BANNER",
    "TRIAL_DESIGNS",
    "TRIAL_FEW_REASON",
    "TRIAL_FIGURE_NOTE",
    "TRIAL_FIGURE_THRESHOLD",
    "TRIAL_GROUPS",
    "TRIAL_MEAN_T_FACTOR",
    "TRIAL_MEAN_T_STATED",
    "TRIAL_NOTE",
    "TRIAL_OPTIONS_ALL",
    "TRIAL_OPTIONS_X1_ONLY",
    "TRIAL_PANELS",
    "TRIAL_QUESTION_COUNT",
    "TRIAL_STATED_COUNT",
    "Block",
    "BlockResult",
    "BlockSeries",
    "CalLine",
    "CalibrationError",
    "Check",
    "Purpose",
    "arm_components",
    "arm_sign_differs",
    "binomial_tail_above",
    "block_figures",
    "build_parser",
    "build_result",
    "c1m_block_series",
    "check_directory",
    "check_rejections",
    "check_value",
    "checks_above_lines",
    "design",
    "design_hash",
    "failed_checks",
    "family_components",
    "file_hashes",
    "group_of",
    "load_shards",
    "main",
    "mean_t_trial",
    "merge",
    "own_book",
    "panel_c1m",
    "panel_x1",
    "panel_xs2",
    "pooled_rate",
    "render_markdown",
    "run_line_nulls",
    "run_shard",
    "scope_of",
    "seed_of",
    "summarize_block",
    "timing_lines",
    "trial_entry",
    "trial_figure",
    "verdict_of",
    "write_shard",
    "x1_block_series",
    "xs2_block_series",
]

# 1. Constants and seeds

# CHOICE: the constants that K1 shares with X1's calibration are re-bound here as plain assignments (not re-exported
# imports), so each is a public name of this module and appears in `__all__`.
STUDY = "k1-calibration"
BANNER = "SANDBOX, calibration of study K1 on synthetic data, no market data read, nothing charged"
TRIAL_BANNER = calibrate_x1.TRIAL_BANNER
TRIAL_PANELS = 500
PARTS = k1_seeds.MODULES
SHAPES = synth.SHAPES
SEALED_INDEX = SHAPES.index("sealed")
PLACEBO = "placebo"

REGISTERED_PANELS = calibrate_x1.REGISTERED_PANELS
REGISTERED_DRAWS = calibrate_x1.REGISTERED_DRAWS
MEAN_BLOCK = calibrate_x1.MEAN_BLOCK
LEVELS = calibrate_x1.LEVELS
LINES = calibrate_x1.LINES
JOINT_LINE = calibrate_x1.JOINT_LINE
GROSS_JOINT_LINE = calibrate_x1.STRESSED_REAL_JOINT_LINE
MEAN_T_BOUND = calibrate_x1.MEAN_T_BOUND
NO_FIGURE_LINE = calibrate_x1.NO_FIGURE_LINE
TOLERANCE = calibrate_x1.TOLERANCE
NULLS = calibrate_x1.NULLS
NULL_NAMES = calibrate_x1.NULL_NAMES
JOINT_NAME = calibrate_x1.JOINT_NAME
MEAN_T_NAME = calibrate_x1.MEAN_T_NAME
NO_FIGURE_NAME = calibrate_x1.NO_FIGURE_NAME
CalibrationError = calibrate_x1.CalibrationError
verdict_of = calibrate_xs2.verdict_of

DESIGN_TEXTS = {
    "x1": ("K1-combinations-draft8.md", "3c6ca1138b2a842f74d33722af085bb9f842985b33a04eadfe3446e1b9b8f00f"),
    "c1m": ("K1-combinations-draft8.md", "3c6ca1138b2a842f74d33722af085bb9f842985b33a04eadfe3446e1b9b8f00f"),
    "xs2": (
        "K1-combinations-draft8-addendum-1-xs2-part.md",
        "dedb5b46cac716a985d77ac431077e4f457d0dd3fbbccac675ff57019d6944b9",
    ),
}

DRAW_ORDER = (
    (
        "X1 block, panel of kind index k (position in `synth.ALL_KINDS`), shape index s, panel index p: the main "
        "generator `[seed, k, s, p]` draws the panel (`synth.make_panel`), then the placebo scores of L = 1, then of "
        "L = 180 (`synth.placebo_scores`). The null generator `[seed, k, s, p, 2, 0, 0]` draws the block signs, then "
        "one bootstrap index matrix per distinct series length of at least 30 days among the block's lines, in "
        "ascending order of length."
    ),
    (
        "C1m part, panel of kind index k (position in `synth.KINDS`), s, p: the main generator `[seed, k, s, p]` and "
        "the funding generators `[seed, k, s, p, 1, f]` for f = 0 then 1 are those of "
        "`calibrate_c1m.synthetic_inputs(seed, k, s, p)`. The null generator of block `c1m-A` is "
        "`[seed, k, s, p, 2, 0, 0]`, that of block `c1m-B<f>` is `[seed, k, s, p, 2, 1, f]`, each drawing the block "
        "signs and then the bootstrap index matrices as in item 1, over its own lines."
    ),
    (
        "XS2 part, panel of kind index k (position in `synth.KINDS`), s, p: the main generator `[seed, k, s, p]` is "
        "that of `calibrate_xs2.synthetic_flow(seed, k, s, p)`. The null generator is `[seed, k, s, p, 2, 0, 0]`, "
        "drawing as in item 1 over the six lines."
    ),
    (
        "The delay-1 own books of the arm draw nothing. The seed of a part is `seed_of(part, purpose)`. No other "
        "generator is built from a K1 seed."
    ),
)

# CHOICE: the texts of rulings 99, 173, 174 and 176 are my short wording of the brief's section 12 and section 5.7. The
# texts of 144, 164, 165, 166 and 171 are the brief's quotations.
RULINGS = (
    (
        "99: a setting whose series has no figure in a panel (fewer than 30 days of tested series, or a tested net "
        "with no statistic) stays in the divisor n of its family book and contributes zero in that panel."
    ),
    (
        "144: the groups are rebuilt over the 96 delay-0 settings before `part_series` is called, and every delay-1 "
        "own book of the arm is the cell book on `restrict(score, stale_lags(carrier at delay 1))` with the twin "
        "books not run, so the 8 shared keys equal C1m's own delay-1 cell books."
    ),
    (
        "164: The delay arm runs on the days of its delay-0 line (ruling 48 made exact for the build). A delay-1 "
        "component contributes on the days of its own series that are days of the arm and zero elsewhere, and rows it "
        "has before the arm's first day are dropped."
    ),
    (
        "165: The family sum is taken in the declared order of the cells and divided once by n, so that the study and "
        "the reader compute the same floats."
    ),
    (
        "166: A component whose stored columns break a book identity (`net` against `gross - cost - funding`, "
        "`netExFunding` against `gross - cost`) by more than 1e-12 is refused by the rule itself, in the calibration "
        "and in the study alike."
    ),
    (
        "171: a setting of a calibration part is a component of its family book under the study's own rule (ruling "
        "99), so a setting whose series has no figure in a panel stays in the divisor n and contributes zero in that "
        "panel. A delay-1 own book of the arm whose series has fewer than 30 days from its start contributes zero in "
        "that panel."
    ),
    (
        "173: no public function of the calibration takes a seed, a caller passes a Purpose and the seed is looked "
        "up in `seed_of(part, purpose)`."
    ),
    "174: five blocks (x1, c1m-A, c1m-B0, c1m-B1, xs2), line ids `k1cal-<block>-<signal>-<direction>`.",
    (
        "176: the stored means of a line and of its delay arm, and the sign rule of the arm: the arm differs in sign "
        "from its line where both means are finite and their product is below zero."
    ),
)


class Purpose(enum.Enum):
    """What a run is for. The seed of a run is never a parameter: it is looked up in `seed_of(part, purpose)`."""

    REGISTERED = "registered"
    TRIAL = "trial"
    TIMING = "timing"
    TEST = "test"


TEST_SEED = 20261201

_SEED_TABLE = {
    ("x1", Purpose.REGISTERED): k1_seeds.CALIBRATION_SEED_X1,
    ("x1", Purpose.TRIAL): k1_seeds.TRIAL_SEED_X1,
    ("x1", Purpose.TIMING): k1_seeds.CALIBRATION_TIMING_SEED,
    ("x1", Purpose.TEST): TEST_SEED,
    ("c1m", Purpose.REGISTERED): k1_seeds.CALIBRATION_SEED_C1M,
    ("c1m", Purpose.TRIAL): k1_seeds.TRIAL_SEED_C1M,
    ("c1m", Purpose.TIMING): k1_seeds.CALIBRATION_TIMING_SEED,
    ("c1m", Purpose.TEST): TEST_SEED,
    ("xs2", Purpose.REGISTERED): k1_seeds.CALIBRATION_SEED_XS2,
    ("xs2", Purpose.TRIAL): k1_seeds.TRIAL_SEED_XS2,
    ("xs2", Purpose.TIMING): k1_seeds.CALIBRATION_TIMING_SEED,
    ("xs2", Purpose.TEST): TEST_SEED,
}


def seed_of(part: str, purpose: Purpose) -> int:
    """The seed of a part for a purpose, from one table. `ValueError` for an unknown part or a non-`Purpose`."""
    if not isinstance(purpose, Purpose):
        raise ValueError("purpose must be a Purpose")
    if not isinstance(part, str) or part not in PARTS:
        raise ValueError(f"part must be one of {PARTS}")
    return _SEED_TABLE[(part, purpose)]


def _check_seed_table() -> None:
    own = [_SEED_TABLE[(part, purpose)] for part in PARTS for purpose in (Purpose.REGISTERED, Purpose.TRIAL)]
    if len(set(own)) != len(own):
        raise RuntimeError("the six registered and trial seeds of the table must be distinct")
    if any(seed not in k1_seeds.OWN_SEEDS for seed in own):
        raise RuntimeError("every registered and trial seed of the table must be one of the seeds K1 owns")
    if TEST_SEED not in k1_seeds.SEEDS_OF_OTHERS:
        raise RuntimeError("the test seed must be in the seeds reserved by others")


_check_seed_table()


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# CHOICE: the brief names no error class for a refused argument. Every refusal of an argument (a bool, a negative int,
# a float or a numpy integer in an index, a seed, a draw count or a purpose) is a `ValueError`. `CalibrationError` is
# raised only for an inconsistency of the data (a member without a series, a family line of the wrong size).
def _check_ints(names: Sequence[str], values: Sequence[object]) -> None:
    for name, value in zip(names, values, strict=True):
        if not _is_plain_int(value) or value < 0:  # type: ignore[operator]
            raise ValueError(f"{name} must be a non-negative plain int")


def _main_generator(seed: int, k: int, s: int, p: int) -> np.random.Generator:
    _check_ints(("seed", "k", "s", "p"), (seed, k, s, p))
    return np.random.default_rng([seed, k, s, p])


def _null_generator(seed: int, k: int, s: int, p: int, a: int, b: int) -> np.random.Generator:
    _check_ints(("seed", "k", "s", "p", "a", "b"), (seed, k, s, p, a, b))
    return np.random.default_rng([seed, k, s, p, 2, a, b])


def _check_draws(draws: object) -> None:
    if not _is_plain_int(draws) or draws < 1:  # type: ignore[operator]
        raise ValueError("draws must be a plain int of at least 1")


def _check_indices(kind_index: object, shape_index: object, panel_index: object, n_kinds: int) -> None:
    for name, value in (("kind_index", kind_index), ("shape_index", shape_index), ("panel_index", panel_index)):
        if not _is_plain_int(value):
            raise ValueError(f"{name} must be a plain int")
    if not 0 <= kind_index < n_kinds:  # type: ignore[operator]
        raise ValueError("kind_index must name a kind of the block")
    if not 0 <= shape_index < len(SHAPES):  # type: ignore[operator]
        raise ValueError("shape_index must name a shape")
    if panel_index < 0:  # type: ignore[operator]
        raise ValueError("panel_index must be non-negative")


# 2. Blocks, settings and lines

BLOCKS = ("x1", "c1m-A", "c1m-B0", "c1m-B1", "xs2")
# CHOICE: `CHECK_COUNTS` maps a part to a mapping of the five check types (in this order) to their counts, and the total
# `N_CHECKS` is a separate constant.
CHECK_TYPES = ("level", "joint", "grossJoint", "meanT", "noFigure")
_SOURCE = {"x1": calibrate_x1, "c1m": calibrate_c1m, "xs2": calibrate_xs2}


@dataclass(frozen=True)
class Block:
    """One block of the calibration: a part, the kinds its panels have, its delay-0 settings in the order of the source
    tuple, the pair `(a, b)` of its null generator and whether it has a delay arm."""

    name: str
    part: str
    kinds: tuple[str, ...]
    settings: tuple[Any, ...]
    null_key: tuple[int, int]
    has_arm: bool


def _build_blocks() -> dict[str, Block]:
    funded = calibrate_c1m.SETTINGS_B
    blocks = {
        "x1": Block(
            "x1",
            "x1",
            synth.ALL_KINDS,
            tuple(s for s in calibrate_x1.SETTINGS if s.delay == 0),
            (0, 0),
            True,
        ),
        "c1m-A": Block(
            "c1m-A",
            "c1m",
            synth.KINDS,
            tuple(s for s in calibrate_c1m.SETTINGS_A if s.delay == 0),
            (0, 0),
            True,
        ),
        "c1m-B0": Block("c1m-B0", "c1m", synth.KINDS, tuple(s for s in funded if s.funding_kind == 0), (1, 0), False),
        "c1m-B1": Block("c1m-B1", "c1m", synth.KINDS, tuple(s for s in funded if s.funding_kind == 1), (1, 1), False),
        "xs2": Block(
            "xs2",
            "xs2",
            synth.KINDS,
            tuple(s for s in calibrate_xs2.SETTINGS if s.delay == 0),
            (0, 0),
            True,
        ),
    }
    sizes = tuple(len(blocks[name].settings) for name in BLOCKS)
    if tuple(blocks) != BLOCKS or sizes != (94, 96, 40, 40, 32):
        raise RuntimeError(f"the blocks must hold 94, 96, 40, 40 and 32 settings in their order, got {sizes}")
    return blocks


# CHOICE: the brief names the dataclass `Block` and no access path. The five `Block` objects are served by `BLOCK_OF`
# (name to block), and a block is named by its string in `LINES_OF`, `summarize_block`, `Check.block` and `BlockSeries`.
BLOCK_OF: Mapping[str, Block] = MappingProxyType(_build_blocks())


@dataclass(frozen=True)
class CalLine:
    """One calibration line: the family book of the settings `members` (indices into the block's settings, ascending)
    that share a signal and a direction."""

    block: str
    signal: str
    direction: str
    members: tuple[int, ...]

    @property
    def n(self) -> int:
        return len(self.members)

    @property
    def line_id(self) -> str:
        return f"k1cal-{self.block}-{self.signal}-{self.direction}"


def _build_lines(block: Block) -> tuple[CalLine, ...]:
    out: list[CalLine] = []
    for signal in dict.fromkeys(s.signal for s in block.settings):
        for direction in book.DIRECTIONS:
            members = tuple(j for j, s in enumerate(block.settings) if s.signal == signal and s.direction == direction)
            out.append(CalLine(block.name, signal, direction, members))
    return tuple(out)


LINES_OF: Mapping[str, tuple[CalLine, ...]] = MappingProxyType({name: _build_lines(BLOCK_OF[name]) for name in BLOCKS})

_EXPECTED_N = {
    "x1": (13, 13, 13, 13, 13, 13, 8, 8),
    "c1m-A": (5,) * 16 + (8, 8),
    "c1m-B0": (8, 8, 12, 12),
    "c1m-B1": (8, 8, 12, 12),
    "xs2": (4, 4, 4, 4, 8, 8),
}


def _validate_lines() -> None:
    found = {name: tuple(line.n for line in LINES_OF[name]) for name in BLOCKS}
    if found != _EXPECTED_N:
        raise RuntimeError(f"the lines of the blocks must have the sizes {_EXPECTED_N}, got {found}")
    ids = [line.line_id for name in BLOCKS for line in LINES_OF[name]]
    if len(ids) != 40 or len(set(ids)) != len(ids):
        raise RuntimeError(
            f"the five blocks must hold 40 different line ids, got {len(ids)} ({len(set(ids))} different)"
        )
    for name in BLOCKS:
        covered = sorted(j for line in LINES_OF[name] for j in line.members)
        if covered != list(range(len(BLOCK_OF[name].settings))):
            raise RuntimeError(f"every setting of block {name} must be a member of exactly one line")


_validate_lines()
N_LINES = sum(len(LINES_OF[name]) for name in BLOCKS)


# 3. Scope


def _scope_of_members(block: Block, line: CalLine, kind: str) -> str:
    if block.name == "x1" and kind == "drifting":
        return "level" if line.signal == PLACEBO else "notRun"
    source = _SOURCE[block.part]
    members = [block.settings[j] for j in line.members]
    level = [source.is_level_checked(kind, s) for s in members]
    gross = [source.is_gross_checked(kind, s) for s in members]
    if all(level):
        return "level"
    if all(gross):
        return "gross"
    if not any(level) and not any(gross):
        return "none"
    raise RuntimeError(f"the members of line {line.line_id} mix scopes in kind {kind}")


def _build_scopes() -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for name in BLOCKS:
        block = BLOCK_OF[name]
        for line in LINES_OF[name]:
            for kind in block.kinds:
                out[(line.line_id, kind)] = _scope_of_members(block, line, kind)
    return out


# CHOICE: the scope of every (line, kind) pair is computed once at import into `_SCOPES`, and `scope_of` looks it up.
_SCOPES = _build_scopes()


def scope_of(line: CalLine, kind: str) -> str:
    """`"level"`, `"gross"`, `"none"` or `"notRun"` for a line in a kind. `ValueError` for a kind that is not one of the
    block's kinds. A line is run in a kind when its scope is not `"notRun"`."""
    block = BLOCK_OF.get(line.block)
    if block is None:
        raise ValueError("the line names no block of the calibration")
    if kind not in block.kinds:
        raise ValueError(f"kind must be one of {block.kinds} for block {block.name}")
    key = (line.line_id, kind)
    if key not in _SCOPES:
        raise ValueError("the line is not a line of the calibration")
    return _SCOPES[key]


# 4. The table of checks


@dataclass(frozen=True)
class Check:
    """One check of the verdict. `bound` is the registered line at the registered number of panels."""

    part: str
    block: str
    kind: str
    shape: str
    line_index: int
    line_id: str
    check: str
    null: str | None
    level: float | None
    bound: float | int


def _check_row(
    block: Block,
    kind: str,
    shape: str,
    index: int,
    line: CalLine,
    check: str,
    null: str | None,
    level: float | None,
    bound: float | int,
) -> Check:
    return Check(block.part, block.name, kind, shape, index, line.line_id, check, null, level, bound)


def _build_checks() -> tuple[Check, ...]:
    out: list[Check] = []
    for name in BLOCKS:
        block = BLOCK_OF[name]
        for kind in block.kinds:
            for shape in SHAPES:
                sealed = shape == SHAPES[SEALED_INDEX]
                for index, line in enumerate(LINES_OF[name]):
                    scope = _SCOPES[(line.line_id, kind)]
                    if scope == "notRun":
                        continue
                    if scope == "level":
                        for null in NULLS:
                            for level in LEVELS:
                                out.append(
                                    _check_row(block, kind, shape, index, line, "level", null, level, LINES[level])
                                )
                        if sealed:
                            out.append(
                                _check_row(block, kind, shape, index, line, "joint", None, LEVELS[0], JOINT_LINE)
                            )
                    elif scope == "gross":
                        if sealed:
                            out.append(
                                _check_row(
                                    block, kind, shape, index, line, "grossJoint", None, LEVELS[0], GROSS_JOINT_LINE
                                )
                            )
                        out.append(_check_row(block, kind, shape, index, line, "meanT", None, None, MEAN_T_BOUND))
                    out.append(_check_row(block, kind, shape, index, line, "noFigure", None, None, NO_FIGURE_LINE))
    return tuple(out)


CHECKS = _build_checks()
N_CHECKS = len(CHECKS)

_EXPECTED_CHECKS = {
    "x1": {"level": 96, "joint": 12, "grossJoint": 6, "meanT": 12, "noFigure": 36},
    "c1m": {"level": 336, "joint": 42, "grossJoint": 2, "meanT": 4, "noFigure": 104},
    "xs2": {"level": 64, "joint": 8, "grossJoint": 4, "meanT": 8, "noFigure": 24},
}


def _count_checks() -> dict[str, dict[str, int]]:
    return {
        part: {kind: sum(1 for c in CHECKS if c.part == part and c.check == kind) for kind in CHECK_TYPES}
        for part in PARTS
    }


CHECK_COUNTS = _count_checks()
if CHECK_COUNTS != _EXPECTED_CHECKS or N_CHECKS != 758:
    raise RuntimeError(
        f"the table of checks must hold {_EXPECTED_CHECKS} and 758 checks in all, got {CHECK_COUNTS} and {N_CHECKS}"
    )


# 5. Design and its hash


def _block_row(name: str) -> dict[str, Any]:
    block = BLOCK_OF[name]
    return {
        "name": name,
        "part": block.part,
        "kinds": list(block.kinds),
        "nullKey": list(block.null_key),
        "hasArm": block.has_arm,
        "settings": [s.setting_id for s in block.settings],
        "lines": [
            {
                "id": line.line_id,
                "signal": line.signal,
                "direction": line.direction,
                "n": line.n,
                "members": list(line.members),
                "scope": {kind: _SCOPES[(line.line_id, kind)] for kind in block.kinds},
            }
            for line in LINES_OF[name]
        ],
    }


def design(draws: int = REGISTERED_DRAWS) -> dict[str, Any]:
    """Every constant of the calibration, JSON serialisable, no NaN."""
    _check_draws(draws)
    return {
        "study": STUDY,
        "designTexts": {part: list(DESIGN_TEXTS[part]) for part in PARTS},
        # CHOICE: `sourceDesigns` also holds the design hash of `synth`, because every panel is built by it.
        "sourceDesigns": {
            "synth": synth.design_hash(),
            "x1": calibrate_x1.design_hash(),
            "c1m": calibrate_c1m.design_hash(),
            "xs2": calibrate_xs2.design_hash(),
        },
        "blocks": [_block_row(name) for name in BLOCKS],
        "checks": {"counts": {part: dict(CHECK_COUNTS[part]) for part in PARTS}, "total": N_CHECKS},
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
        "trialPanels": TRIAL_PANELS,
        "tolerance": TOLERANCE,
        "minStatDays": book.MIN_STAT_DAYS,
        "seeds": {
            "registered": {part: seed_of(part, Purpose.REGISTERED) for part in PARTS},
            "trial": {part: seed_of(part, Purpose.TRIAL) for part in PARTS},
            "timing": k1_seeds.CALIBRATION_TIMING_SEED,
        },
        "costAndFunding": "zero, except the charged funding of blocks c1m-B0 and c1m-B1",
        "drawOrder": list(DRAW_ORDER),
        "rulings": list(RULINGS),
    }


def design_hash(draws: int = REGISTERED_DRAWS) -> str:
    return hashlib.sha256(synth.canonical_json(design(draws)).encode("ascii")).hexdigest()


# 6. The shared machinery


def own_book(
    panel: book.Panel,
    returns: np.ndarray,
    last_bar: np.ndarray,
    score: np.ndarray,
    rank: np.ndarray,
    cost: np.ndarray,
    rate_open: np.ndarray,
    rate_intraday: np.ndarray,
    *,
    cell: book.Cell,
) -> book.Book:
    """The `mom` cell book of a cell without its twin books: the first step of `book.twin_books` (ruling 144, the
    delay-1 own book of the arm)."""
    if cell.direction != "mom":
        raise ValueError("an own book is the mom book of a cell")
    return book.run_book(
        panel,
        returns,
        last_bar,
        book.restrict(score, book.stale_lags(cell)),
        rank,
        cost,
        rate_open,
        rate_intraday,
        H=cell.H,
        U=cell.U,
        weights=cell.weights,
        delay=cell.delay,
    )


@dataclass(frozen=True, eq=False)
class BlockSeries:
    """The series of one block on one panel. `series[j]` is the series of setting j of the block, or None when the
    setting's book is not run in this kind. `arm_series[j]` is the series of the delay-1 own book of setting j, or the
    whole field is None when the block has no arm in this kind."""

    block: str
    kind: str
    panel_days: np.ndarray  # the panel's `days`, one entry per row of every book
    series: tuple[book.Series | None, ...]
    arm_series: tuple[book.Series | None, ...] | None


def family_components(series: Sequence[book.Series | None], members: Sequence[int]) -> list[k1_rules.Component | None]:
    """The components of a family line, one entry per member in the declared order (ruling 171: a setting of a
    calibration part is a component of its family book under the study's own rule (ruling 99), so a setting whose
    series has no figure in a panel (fewer than 30 days of tested series, or a tested net with no statistic) stays in
    the divisor n and contributes zero in that panel). A member whose series is None is an error: a line that is run
    has every member built."""
    out: list[k1_rules.Component | None] = []
    for j in members:
        one = series[j]
        if one is None:
            raise CalibrationError("a member of a line that is run has no series")
        out.append(k1_rules.component_of_series(one) if k1_rules.figure_rule(one.tested_net) else None)
    return out


def arm_components(arm_series: Sequence[book.Series | None], members: Sequence[int]) -> list[k1_rules.Component | None]:
    """The components of a delay arm (ruling 171: a delay-1 own book of the arm whose series has fewer than 30 days
    from its start contributes zero in that panel). Only the length is tested: an arm book has no tested arrays and
    `k1_rules.figure_rule` is not called on it."""
    out: list[k1_rules.Component | None] = []
    for j in members:
        one = arm_series[j]
        if one is None:
            raise CalibrationError("a member of an arm that is run has no series")
        out.append(k1_rules.component_of_series(one) if len(one.net) >= book.MIN_STAT_DAYS else None)
    return out


def run_line_nulls(
    panel_days: np.ndarray, lines: Sequence[k1_rules.Line | None], draws: int, rng: np.random.Generator
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Both nulls for every line: `(p_boot, p_sign, stat)` of the length of `lines`. An entry that is None, or whose
    `tested_net` is None, is skipped and keeps NaN in all three. The block signs are drawn first, then one bootstrap
    index matrix per distinct length of at least `book.MIN_STAT_DAYS` among the entries that are not skipped, in
    ascending order of length (a copy of the null loop of `calibrate_xs2.run_nulls`)."""
    _check_draws(draws)
    signs, all_blocks, first_block = calibrate_xs2.block_signs(rng, panel_days, draws)
    n = len(lines)
    p_boot, p_sign, stat = (np.full(n, np.nan) for _ in range(3))
    by_length: dict[int, list[int]] = {}
    for j, line in enumerate(lines):
        if line is None or line.tested_net is None:
            continue
        if len(line.tested_net) >= book.MIN_STAT_DAYS:
            by_length.setdefault(len(line.tested_net), []).append(j)
    for length in sorted(by_length):
        indices = book.bootstrap_indices_fast(length, draws, rng, mean_block=MEAN_BLOCK)
        for j in by_length[length]:
            line = lines[j]
            if line is None or line.tested_net is None or line.tested_gross is None or line.tested_funding is None:
                raise CalibrationError("a line with a tested net must hold all its tested arrays")
            p_b, t_obs = book.bootstrap_p(line.tested_net, indices)
            if math.isnan(t_obs):
                continue
            blocks = all_blocks[line.start :] - first_block
            p_s, _ = book.sign_flip_p(line.tested_gross, line.cost, line.tested_funding, blocks, signs)
            p_boot[j], p_sign[j], stat[j] = p_b, p_s, t_obs
    return p_boot, p_sign, stat


@dataclass(frozen=True, eq=False)
class BlockResult:
    """The figures of one block on one panel, each of shape (number of lines of the block,) in the order of its lines.
    NaN in the float fields and zero in the count fields for a line that is not run. `stat` is the observed t of the
    line's tested net, NaN for a line with no figure."""

    p_boot: np.ndarray
    p_sign: np.ndarray
    stat: np.ndarray
    line_mean: np.ndarray  # mean of the line's net over its days, NaN with no line or no day
    arm_mean: np.ndarray  # mean of the arm's net over its days, NaN with no arm, no line or no day
    with_figure: np.ndarray  # int64, member settings with a figure (`Line.with_figure`, 0 with no line)
    arm_with_figure: np.ndarray  # int64, delay-1 own books that contributed, 0 with no arm


def block_figures(bs: BlockSeries, draws: int, rng: np.random.Generator) -> BlockResult:
    """The figures of the lines of block `bs.block` on one panel. `rng` is used only for the nulls."""
    _check_draws(draws)
    if bs.block not in LINES_OF:
        raise ValueError("the series name no block of the calibration")
    block = BLOCK_OF[bs.block]
    lines = LINES_OF[bs.block]
    if len(bs.series) != len(block.settings):
        raise ValueError("the block series must hold one entry per setting of the block")
    if bs.arm_series is not None and (not block.has_arm or len(bs.arm_series) != len(block.settings)):
        raise ValueError("the arm series must hold one entry per setting of a block with an arm")
    t_len = int(len(bs.panel_days))
    built: list[k1_rules.Line | None] = []
    for cal_line in lines:
        if scope_of(cal_line, bs.kind) == "notRun":
            built.append(None)
            continue
        line = k1_rules.family_line(family_components(bs.series, cal_line.members), t_len=t_len)
        # ruling 191: every declared member is passed, None for a member without a figure, and the line must keep n
        if line is not None and line.n != cal_line.n:
            raise CalibrationError("a family line must have the declared number of members of its calibration line")
        built.append(line)
    p_boot, p_sign, stat = run_line_nulls(bs.panel_days, built, draws, rng)
    n = len(lines)
    line_mean = np.full(n, np.nan)
    arm_mean = np.full(n, np.nan)
    with_figure = np.zeros(n, dtype=np.int64)
    arm_with_figure = np.zeros(n, dtype=np.int64)
    for i, line in enumerate(built):
        if line is None:
            continue
        with_figure[i] = line.with_figure
        if len(line.net) >= 1:
            line_mean[i] = float(np.mean(line.net))
        if bs.arm_series is None:
            continue
        arm = k1_rules.arm_line(arm_components(bs.arm_series, lines[i].members), t_len=t_len, line=line)
        if arm is None:
            continue
        # ruling 191: the arm keeps the declared number of members too
        if arm.n != lines[i].n:
            raise CalibrationError("a delay arm must have the declared number of members of its calibration line")
        arm_with_figure[i] = arm.with_figure
        if len(arm.net) >= 1:
            arm_mean[i] = float(np.mean(arm.net))
    return BlockResult(
        p_boot=p_boot,
        p_sign=p_sign,
        stat=stat,
        line_mean=line_mean,
        arm_mean=arm_mean,
        with_figure=with_figure,
        arm_with_figure=arm_with_figure,
    )


def arm_sign_differs(line_mean: np.ndarray | float, arm_mean: np.ndarray | float) -> np.ndarray:
    """Ruling 176: true where both means are finite and their product is below zero."""
    a = np.asarray(line_mean, dtype=np.float64)
    b = np.asarray(arm_mean, dtype=np.float64)
    with np.errstate(invalid="ignore"):
        return np.isfinite(a) & np.isfinite(b) & (a * b < 0.0)


# 7. Counts, lines and the verdict


# CHOICE: `summarize_block` takes the block's name (a string) and reads the number of settings from `LINES_OF`.
def summarize_block(block: str, p_boot: np.ndarray, p_sign: np.ndarray, stat: np.ndarray) -> dict[str, Any]:
    """The counts and means of one block from arrays of shape (combos, panels, lines of the block). The combo index of
    (kind index, shape index) is `kind_index * len(SHAPES) + shape_index`."""
    if block not in BLOCK_OF:
        raise ValueError("block must be one of the five blocks")
    n_combos = len(BLOCK_OF[block].kinds) * len(SHAPES)
    for arr in (p_boot, p_sign, stat):
        if not isinstance(arr, np.ndarray) or arr.ndim != 3 or arr.shape[0] != n_combos:
            raise ValueError(f"the arrays of block {block} must have the shape ({n_combos}, panels, lines)")
    return calibrate_xs2.summarize(p_boot, p_sign, stat, n_settings=len(LINES_OF[block]))


def _position(check: Check) -> tuple[int, int]:
    block = BLOCK_OF[check.block]
    return block.kinds.index(check.kind) * len(SHAPES) + SHAPES.index(check.shape), check.line_index


def check_value(check: Check, summaries: Mapping[str, dict[str, Any]]) -> float | int:
    """The count or mean a check reads from the summary of its block."""
    summary = summaries[check.block]
    c, i = _position(check)
    if check.check == "level":
        assert check.null is not None and check.level is not None
        return int(summary["counts"][check.null][check.level][c, i])
    if check.check in ("joint", "grossJoint"):
        return int(summary["bothAt001"][c, i])
    if check.check == "meanT":
        return float(summary["statMean"][c, i])
    if check.check == "noFigure":
        return int(summary["noFigure"][c, i])
    raise ValueError(f"unknown check {check.check}")


def _check_summaries(summaries: Mapping[str, dict[str, Any]]) -> int:
    if set(summaries) != set(BLOCKS):
        raise ValueError(f"the summaries must hold exactly the blocks {BLOCKS}")
    panels = {summaries[name]["panels"] for name in BLOCKS}
    if len(panels) != 1:
        raise ValueError("the five summaries must have equal panel counts")
    for name in BLOCKS:
        summary = summaries[name]
        shape = (len(BLOCK_OF[name].kinds) * len(SHAPES), len(LINES_OF[name]))
        if summary["combos"] != shape[0] or summary["counts"]["bootstrap"][LEVELS[0]].shape != shape:
            raise ValueError(f"the summary of block {name} must have the shape {shape}")
    return int(next(iter(panels)))


def _null_name(check: Check) -> str:
    if check.check == "level":
        assert check.null is not None
        return NULL_NAMES[check.null]
    if check.check in ("joint", "grossJoint"):
        return JOINT_NAME
    if check.check == "meanT":
        return MEAN_T_NAME
    return NO_FIGURE_NAME


def checks_above_lines(
    summaries: Mapping[str, dict[str, Any]], panels: int | None = None, *, scaled: bool = False
) -> list[dict[str, Any]]:
    """The checks of `CHECKS`, in order, that fail their lines. A count check fails when its count is above
    `calibrate_x1.scaled_line(bound, panels)`, a mean t check when its mean is NaN or its absolute value is above
    `MEAN_T_BOUND + TOLERANCE` (never scaled). `panels` defaults to the common panel count of the five summaries."""
    summary_panels = _check_summaries(summaries)
    if panels is not None and (not _is_plain_int(panels) or panels < 1):
        raise ValueError("panels must be a plain int of at least 1")
    count_panels = summary_panels if panels is None else panels
    word = "above the scaled line" if scaled else "above the line"
    gross_word = "above the scaled gross line" if scaled else "above the gross line"
    out: list[dict[str, Any]] = []
    for check in CHECKS:
        value = check_value(check, summaries)
        c, i = _position(check)
        no_figure = int(summaries[check.block]["noFigure"][c, i])
        shown: float | int | None
        if check.check == "meanT":
            mean = float(value)
            if not (math.isnan(mean) or abs(mean) > MEAN_T_BOUND + TOLERANCE):
                continue
            shown = None if math.isnan(mean) else mean
            line: float | int = MEAN_T_BOUND
            reason = "mean t above the bound"
        else:
            count = int(value)
            line = calibrate_x1.scaled_line(int(check.bound), count_panels)
            if count <= line:
                continue
            shown = count
            if check.check == "grossJoint":
                reason = f"joint {gross_word}"
            elif check.check == "noFigure":
                reason = f"no figure {word}"
            else:
                reason = f"count {word}"
        out.append(
            {
                "part": check.part,
                "block": check.block,
                "kind": check.kind,
                "shape": check.shape,
                "calLine": check.line_id,
                "check": check.check,
                "null": _null_name(check),
                "level": check.level,
                "count": shown,
                "line": line,
                "noFigure": no_figure,
                # CHOICE: the brief says "reasons (one string, worded as in `calibrate_x1.checks_above_lines`)". As
                # there, the key holds a list with that one string.
                "reasons": [reason],
            }
        )
    return out


def failed_checks(summaries: Mapping[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The checks that fail, for summaries of the registered number of panels."""
    panels = _check_summaries(summaries)
    if panels != REGISTERED_PANELS:
        raise ValueError(f"the lines apply to {REGISTERED_PANELS} panels, the summaries have {panels}")
    return checks_above_lines(summaries)


# 8. The X1 block


def _groups_of(block: Block) -> dict[Any, tuple[int, ...]]:
    out: dict[Any, list[int]] = {}
    for j, setting in enumerate(block.settings):
        out.setdefault(setting.book_key, []).append(j)
    return {key: tuple(members) for key, members in out.items()}


_X1_GROUPS = _groups_of(BLOCK_OF["x1"])
if len(_X1_GROUPS) != 47 or any(len(members) != 2 for members in _X1_GROUPS.values()):
    raise RuntimeError("the X1 block must hold 47 book keys of one mom and one rev setting each")


def x1_block_series(purpose: Purpose, kind_index: int, shape_index: int, panel_index: int) -> BlockSeries:
    """The 94 series of the X1 block on one panel, and the delay-1 own books of the arm (kinds `independent` and
    `stressed` only). In kind `drifting` only the placebo settings have a book. The panel and the scores are drawn as
    in `calibrate_x1`'s own panel function, the real scores draw nothing."""
    seed = seed_of("x1", purpose)
    block = BLOCK_OF["x1"]
    _check_indices(kind_index, shape_index, panel_index, len(block.kinds))
    kind = block.kinds[kind_index]
    rng = _main_generator(seed, kind_index, shape_index, panel_index)
    sp = synth.make_panel(rng, kind, SHAPES[shape_index])
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in calibrate_x1.PLACEBO_LS}
    panel = sp.panel
    returns, last_bar = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    cost = book.zero_cost(panel)
    rate_open, rate_intraday = book.zero_funding(panel)
    real = kind != "drifting"
    residuals = book.residual_returns(panel) if real else None
    scores: dict[tuple[str, int], np.ndarray] = {}

    def score_of(signal: str, L: int) -> np.ndarray:
        key = (signal, L)
        if key not in scores:
            if signal == PLACEBO:
                scores[key] = placebo[L]
            else:
                scores[key] = book.signal(panel, signal, L, 0, residuals=residuals if signal == "res" else None)
        return scores[key]

    series: list[book.Series | None] = [None] * len(block.settings)
    arm: list[book.Series | None] = [None] * len(block.settings)
    for members in _X1_GROUPS.values():
        first = block.settings[members[0]]
        if not real and first.signal != PLACEBO:
            continue
        mom_cell = book.Cell(first.signal, first.L, 0, "mom", first.H, first.U, first.weights, first.delay)
        score = score_of(first.signal, first.L)
        cell_book, twins = book.twin_books(
            panel, returns, last_bar, score, rank, cost, rate_open, rate_intraday, cell=mom_cell
        )
        own = (
            own_book(
                panel,
                returns,
                last_bar,
                score,
                rank,
                cost,
                rate_open,
                rate_intraday,
                cell=dataclasses.replace(mom_cell, delay=1),
            )
            if real
            else None
        )
        for j in members:
            rev = block.settings[j].direction == "rev"
            if rev:
                series[j] = book.build_series(
                    book.mirror(cell_book), tuple(book.mirror(b) for b in twins), judge_from=sp.judge_from
                )
            else:
                series[j] = book.build_series(cell_book, twins, judge_from=sp.judge_from)
            if own is not None:
                arm[j] = book.build_series(book.mirror(own) if rev else own, (), judge_from=sp.judge_from)
    return BlockSeries(
        block="x1",
        kind=kind,
        panel_days=panel.days,
        series=tuple(series),
        arm_series=tuple(arm) if real else None,
    )


def panel_x1(purpose: Purpose, kind_index: int, shape_index: int, panel_index: int, draws: int) -> BlockResult:
    """The figures of the X1 block on one panel: `block_figures` with the null generator `[seed, k, s, p, 2, 0, 0]`."""
    _check_draws(draws)
    seed = seed_of("x1", purpose)
    block = BLOCK_OF["x1"]
    _check_indices(kind_index, shape_index, panel_index, len(block.kinds))
    bs = x1_block_series(purpose, kind_index, shape_index, panel_index)
    null_a, null_b = block.null_key
    rng = _null_generator(seed, kind_index, shape_index, panel_index, null_a, null_b)
    return block_figures(bs, draws, rng)


# 9. The C1m part


def _groups_by_key(settings: Sequence[Any]) -> dict[Any, tuple[int, ...]]:
    """The indices of the settings of a block grouped by `setting.group_key`, in order of first appearance."""
    out: dict[Any, list[int]] = {}
    for j, setting in enumerate(settings):
        out.setdefault(setting.group_key, []).append(j)
    return {key: tuple(members) for key, members in out.items()}


def _check_groups(name: str, groups: Mapping[Any, tuple[int, ...]], settings: Sequence[Any], n_keys: int) -> None:
    mixed = [sorted(settings[j].direction for j in members) != ["mom", "rev"] for members in groups.values()]
    if len(groups) != n_keys or any(mixed) or any(setting.delay != 0 for setting in settings):
        raise RuntimeError(f"block {name} must hold {n_keys} book keys of one mom and one rev setting, all delay 0")


# CHOICE: the groups of a block of the C1m and XS2 parts are built once at import over the block's delay-0 settings by
# `setting.group_key` (the X1 block's `_groups_of` reads `book_key`, which these settings do not have). Block `c1m-A`
# has 48 keys, block `xs2` 16, each of one `mom` and one `rev` setting.
_C1M_BLOCKS = tuple(name for name in BLOCKS if BLOCK_OF[name].part == "c1m")
_C1M_A_GROUPS = _groups_by_key(BLOCK_OF["c1m-A"].settings)
_check_groups("c1m-A", _C1M_A_GROUPS, BLOCK_OF["c1m-A"].settings, 48)


def c1m_block_series(purpose: Purpose, kind_index: int, shape_index: int, panel_index: int) -> dict[str, BlockSeries]:
    """The series of the three C1m blocks on one panel, keyed `c1m-A`, `c1m-B0` and `c1m-B1`. The panel, the scores and
    the charged funding are C1m's own (`calibrate_c1m.synthetic_inputs`, `score_set`, `funding_frames`). Block `c1m-A`
    runs the 96 delay-0 settings with zero funding and has the delay-1 own books of the arm (ruling 144: the groups are
    rebuilt over the 96 delay-0 settings before `part_series` is called, and every delay-1 own book of the arm is the
    cell book on `restrict(score, stale_lags(carrier at delay 1))` with the twin books not run). The funded blocks
    have no arm."""
    seed = seed_of("c1m", purpose)
    block_a = BLOCK_OF["c1m-A"]
    _check_indices(kind_index, shape_index, panel_index, len(block_a.kinds))
    kind = block_a.kinds[kind_index]
    si = calibrate_c1m.synthetic_inputs(seed, kind_index, shape_index, panel_index)
    scores = calibrate_c1m.score_set(si)
    ctx = calibrate_c1m.panel_context(si.sp)
    zero = book.zero_funding(ctx.panel)
    matrices = calibrate_c1m.group_matrices(block_a.settings, _C1M_A_GROUPS, si, scores)
    series_a = calibrate_c1m.part_series(ctx, block_a.settings, _C1M_A_GROUPS, matrices, {None: zero})
    arm_a: list[book.Series | None] = [None] * len(block_a.settings)
    for key, members in _C1M_A_GROUPS.items():
        first = block_a.settings[members[0]]
        own = own_book(
            ctx.panel,
            ctx.returns,
            ctx.last_bar,
            matrices[key],
            ctx.rank,
            ctx.cost,
            *zero,
            cell=dataclasses.replace(first.mom_cell, delay=1),
        )
        for j in members:
            rev = block_a.settings[j].direction == "rev"
            arm_a[j] = book.build_series(book.mirror(own) if rev else own, (), judge_from=ctx.judge_from)
    if len(series_a) != len(block_a.settings) or any(one is None for one in arm_a):
        raise CalibrationError("every setting of block c1m-A must have a series and a delay-1 own book")
    out = {
        "c1m-A": BlockSeries(
            block="c1m-A", kind=kind, panel_days=ctx.panel.days, series=tuple(series_a), arm_series=tuple(arm_a)
        )
    }
    settings_b = calibrate_c1m.SETTINGS_B
    charged = {
        fk: book.funding_arrays(ctx.panel, calibrate_c1m.funding_frames(ctx.panel, si.bar, si.f_daily[fk]))
        for fk in range(len(calibrate_c1m.FUNDING_KINDS))
    }
    series_b = calibrate_c1m.part_series(
        ctx,
        settings_b,
        calibrate_c1m.GROUPS_B,
        calibrate_c1m.group_matrices(settings_b, calibrate_c1m.GROUPS_B, si, scores),
        charged,
    )
    for name in _C1M_BLOCKS[1:]:
        fk = BLOCK_OF[name].null_key[1]
        members = [j for j, setting in enumerate(settings_b) if setting.funding_kind == fk]
        if tuple(settings_b[j] for j in members) != BLOCK_OF[name].settings:
            raise CalibrationError(f"the settings of funding kind {fk} must be the settings of block {name}")
        out[name] = BlockSeries(
            block=name,
            kind=kind,
            panel_days=ctx.panel.days,
            series=tuple(series_b[j] for j in members),
            arm_series=None,
        )
    return out


def panel_c1m(
    purpose: Purpose, kind_index: int, shape_index: int, panel_index: int, draws: int
) -> dict[str, BlockResult]:
    """The figures of the three C1m blocks on one panel: `block_figures` of each block, in the order `c1m-A`,
    `c1m-B0`, `c1m-B1`, each with the null generator `[seed, k, s, p, 2, a, b]` of its own null key."""
    _check_draws(draws)
    seed = seed_of("c1m", purpose)
    _check_indices(kind_index, shape_index, panel_index, len(BLOCK_OF["c1m-A"].kinds))
    blocks = c1m_block_series(purpose, kind_index, shape_index, panel_index)
    out: dict[str, BlockResult] = {}
    for name in _C1M_BLOCKS:
        null_a, null_b = BLOCK_OF[name].null_key
        rng = _null_generator(seed, kind_index, shape_index, panel_index, null_a, null_b)
        out[name] = block_figures(blocks[name], draws, rng)
    return out


# 10. The XS2 part

_XS2_GROUPS = _groups_by_key(BLOCK_OF["xs2"].settings)
_check_groups("xs2", _XS2_GROUPS, BLOCK_OF["xs2"].settings, 16)


def xs2_block_series(purpose: Purpose, kind_index: int, shape_index: int, panel_index: int) -> BlockSeries:
    """The 32 series of the XS2 block on one panel and the delay-1 own books of its arm. The panel, the flow and the
    scores are XS2's own (`calibrate_xs2.synthetic_flow`, `flow_scores`). The arm is one delay-1 own book per book key
    of the 16 groups: `book.run_book` of the key's `mom` carrier cell at delay 1 on `book.restrict(score,
    book.stale_lags(that cell))`, with the key's own score matrix and the zero cost and zero funding of the panel
    context, mirrored for a `rev` setting, the twin books not run."""
    seed = seed_of("xs2", purpose)
    block = BLOCK_OF["xs2"]
    _check_indices(kind_index, shape_index, panel_index, len(block.kinds))
    kind = block.kinds[kind_index]
    flow = calibrate_xs2.synthetic_flow(seed, kind_index, shape_index, panel_index)
    scores = calibrate_xs2.flow_scores(flow)
    ctx = calibrate_xs2.panel_context(flow.panel, flow.sp.judge_from)
    series: list[book.Series | None] = [None] * len(block.settings)
    arm: list[book.Series | None] = [None] * len(block.settings)
    for members in _XS2_GROUPS.values():
        first = block.settings[members[0]]
        score = calibrate_xs2.score_of(first, flow, scores)
        cell_book, twins = calibrate_xs2.group_books(ctx, first, score)
        own = own_book(
            ctx.panel,
            ctx.returns,
            ctx.last_bar,
            score,
            ctx.rank,
            ctx.cost,
            ctx.rate_open,
            ctx.rate_intraday,
            cell=dataclasses.replace(first.mom_cell, delay=1),
        )
        for j in members:
            rev = block.settings[j].direction == "rev"
            if rev:
                series[j] = book.build_series(
                    book.mirror(cell_book), tuple(book.mirror(b) for b in twins), judge_from=ctx.judge_from
                )
            else:
                series[j] = book.build_series(cell_book, twins, judge_from=ctx.judge_from)
            arm[j] = book.build_series(book.mirror(own) if rev else own, (), judge_from=ctx.judge_from)
    if any(one is None for one in series) or any(one is None for one in arm):
        raise CalibrationError("every setting of block xs2 must have a series and a delay-1 own book")
    return BlockSeries(block="xs2", kind=kind, panel_days=ctx.panel.days, series=tuple(series), arm_series=tuple(arm))


def panel_xs2(purpose: Purpose, kind_index: int, shape_index: int, panel_index: int, draws: int) -> BlockResult:
    """The figures of the XS2 block on one panel: `block_figures` with the null generator `[seed, k, s, p, 2, 0, 0]`."""
    _check_draws(draws)
    seed = seed_of("xs2", purpose)
    block = BLOCK_OF["xs2"]
    _check_indices(kind_index, shape_index, panel_index, len(block.kinds))
    bs = xs2_block_series(purpose, kind_index, shape_index, panel_index)
    null_a, null_b = block.null_key
    rng = _null_generator(seed, kind_index, shape_index, panel_index, null_a, null_b)
    return block_figures(bs, draws, rng)


# 11. The files of a run (Part 2)

SHARD_FORMAT = 1
SHARD_RE = calibrate_x1.SHARD_RE
SHARD_NPZ_RE = calibrate_x1.SHARD_NPZ_RE
PACKAGE_DIR = Path(__file__).resolve().parent
MODE_OF = {Purpose.REGISTERED: "registered", Purpose.TRIAL: "trial", Purpose.TEST: "test"}
ARRAY_FIELDS = tuple(field.name for field in dataclasses.fields(BlockResult))
ARRAY_NAMES = tuple(f"{block}.{field}" for block in BLOCKS for field in ARRAY_FIELDS)
# CHOICE: a p value keeps its exact form (1 + count) / (1 + draws), so it is stored as float64. `stat` is stored as
# float32, like X1's, C1m's and XS2's. The two means are float64 and the two counts int64 (brief section 5.1).
_FIELD_DTYPES = {
    "p_boot": np.dtype(np.float64),
    "p_sign": np.dtype(np.float64),
    "stat": np.dtype(np.float32),
    "line_mean": np.dtype(np.float64),
    "arm_mean": np.dtype(np.float64),
    "with_figure": np.dtype(np.int64),
    "arm_with_figure": np.dtype(np.int64),
}
SHARD_DTYPES = {"panels": np.dtype(np.int64)} | {name: _FIELD_DTYPES[name.partition(".")[2]] for name in ARRAY_NAMES}


def _check_layout() -> None:
    if len(ARRAY_FIELDS) != 7 or len(ARRAY_NAMES) != 35 or set(_FIELD_DTYPES) != set(ARRAY_FIELDS):
        raise RuntimeError("a shard holds the panels and the seven fields of BlockResult for each of the five blocks")


_check_layout()

# The seven names of this package that K1's own code is tied to, then those of the C1m and XS2 calibrations (rulings 162
# and 187).
_OWN_FILES = ("k1_seeds.py", "k1_rules.py", "calibrate_k1.py", "book.py", "costs.py", "synth.py", "calibrate_x1.py")
HASHED_FILES = tuple(dict.fromkeys((*_OWN_FILES, *calibrate_c1m.HASHED_FILES, *calibrate_xs2.HASHED_FILES)))
HASHED_FILES_SENTENCE = (
    "The registered K1 study runs only from a tree in which each of these files is byte-identical to the registered "
    "calibration's (ruling 162)."
)


def _check_hashed_files() -> None:
    missing = [name for name in HASHED_FILES if not (PACKAGE_DIR / name).is_file()]
    if missing:
        raise RuntimeError(f"every hashed file must be a file of the package folder, missing {missing}")


_check_hashed_files()


def file_hashes(package_dir: Path | None = None) -> dict[str, str]:
    """The sha256 of each file of `HASHED_FILES` that the run's code is tied to, by file name."""
    root = PACKAGE_DIR if package_dir is None else Path(package_dir)
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in HASHED_FILES}


# CHOICE: a copy of `calibrate_x1._publish` (a private name), byte for byte, so that the source of the two is equal as
# a string. A test ties the two.
def _publish(tmp: Path, final: Path) -> None:
    """Move a finished temporary file to its final name, refusing to overwrite."""
    try:
        os.link(tmp, final)
    except FileExistsError as exc:
        tmp.unlink(missing_ok=True)
        raise CalibrationError(f"{final.name} already exists") from exc
    tmp.unlink()


# CHOICE: a copy of `calibrate_x1._write_bytes_atomic` (a private name), byte for byte. A test ties the two.
def _write_bytes_atomic(final: Path, data: bytes) -> None:
    tmp = final.with_name(f".{final.name}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _publish(tmp, final)


# CHOICE: a copy of `calibrate_x1._canonical_shard_jsons` (a private name), byte for byte. A test ties the two.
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


# CHOICE: a copy of `calibrate_x1._read_json` (a private name), byte for byte. A test ties the two.
def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CalibrationError(f"cannot read {path.name}") from exc
    if not isinstance(data, dict):
        raise CalibrationError(f"{path.name} is not a shard record")
    return data


def _banner_of(mode: str) -> str:
    if mode == "registered":
        return BANNER
    if mode == "trial":
        return f"{BANNER}. {TRIAL_BANNER}"
    if mode == "test":
        return f"{BANNER}. TEST, no trial and no registered run"
    raise ValueError(f"unknown mode {mode}")


def _layout() -> dict[str, int]:
    """The number of lines of each block, as a record names it."""
    return {block: len(LINES_OF[block]) for block in BLOCKS}


def _meta(
    mode: str, seeds: Mapping[str, int], index: int, count: int, total: int, draws: int, commit: str
) -> dict[str, Any]:
    return {
        "format": SHARD_FORMAT,
        "study": STUDY,
        "mode": mode,
        "banner": _banner_of(mode),
        "seeds": dict(seeds),
        "shard": index,
        "of": count,
        "panelsTotal": total,
        "draws": draws,
        "designHash": design_hash(draws),
        "designTexts": {part: list(DESIGN_TEXTS[part]) for part in PARTS},
        "commit": commit,
        "codeDigest": calibrate_x1.code_digest(),
        "fileSha256": file_hashes(),
        "environment": calibrate_x1.environment(),
    }


META_COMPARED = (
    "format",
    "study",
    "mode",
    "of",
    "designHash",
    "designTexts",
    "commit",
    "codeDigest",
    "fileSha256",
    "environment",
    "seeds",
    "panelsTotal",
    "draws",
)


def check_directory(out: Path, meta: dict[str, Any]) -> None:
    """Refuse to start a shard when its files or a result exist, or when the shards present do not match."""
    index, count = meta["shard"], meta["of"]
    json_path, npz_path = calibrate_x1.shard_paths(out, index, count)
    if (out / "calibration.json").exists() or (out / "calibration.md").exists():
        raise CalibrationError("calibration.json exists, the calibration is done and is not rerun")
    if json_path.exists() or npz_path.exists():
        raise CalibrationError(f"{json_path.name} or its data file already exists, nothing is overwritten")
    for other in _canonical_shard_jsons(out):
        record = _read_json(other)
        for key in META_COMPARED:
            if record.get(key) != meta[key]:
                raise CalibrationError(f"{other.name} has another {key}, this directory belongs to another run")


def _array_shape(name: str, n_panels: int) -> tuple[int, int, int]:
    block = name.partition(".")[0]
    return (len(BLOCK_OF[block].kinds) * len(SHAPES), n_panels, len(LINES_OF[block]))


def write_shard(out: Path, meta: dict[str, Any], panels: Sequence[int], arrays: Mapping[str, np.ndarray]) -> Path:
    """Write the data file, then the JSON that names it (the JSON is the marker of a complete shard)."""
    json_path, npz_path = calibrate_x1.shard_paths(out, meta["shard"], meta["of"])
    if set(arrays) != set(ARRAY_NAMES):
        raise ValueError("the arrays of a shard are exactly the names of ARRAY_NAMES")
    for name in ARRAY_NAMES:
        shape = _array_shape(name, len(panels))
        if arrays[name].shape != shape:
            raise ValueError(f"{name} must have shape {shape}")
    tmp = npz_path.with_name(f".{npz_path.name}.tmp")
    stored = {name: np.asarray(arrays[name]).astype(SHARD_DTYPES[name]) for name in ARRAY_NAMES}
    with open(tmp, "wb") as handle:
        np.savez(handle, panels=np.asarray(panels, dtype=np.int64), **stored)
        handle.flush()
        os.fsync(handle.fileno())
    sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
    _publish(tmp, npz_path)
    record = {
        **meta,
        "panels": [int(p) for p in panels],
        "npzSha256": sha,
        "blocks": _layout(),
        "checks": N_CHECKS,
    }
    _write_bytes_atomic(json_path, (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    return json_path


def _blank_arrays(n_panels: int) -> dict[str, np.ndarray]:
    """NaN for a float field and zero for a count field, in the stored dtypes."""
    out: dict[str, np.ndarray] = {}
    for name in ARRAY_NAMES:
        dtype = SHARD_DTYPES[name]
        shape = _array_shape(name, n_panels)
        out[name] = np.full(shape, np.nan, dtype=dtype) if dtype.kind == "f" else np.zeros(shape, dtype=dtype)
    return out


def _store(arrays: dict[str, np.ndarray], block: str, combo: int, a: int, result: BlockResult) -> None:
    for field in ARRAY_FIELDS:
        arrays[f"{block}.{field}"][combo, a, :] = getattr(result, field)


def _compute_panel(arrays: dict[str, np.ndarray], a: int, purpose: Purpose, p: int, draws: int) -> None:
    """The three parts on panel index p, in the order of brief section 4: X1, then C1m (one call, three blocks), then
    XS2. The order changes no figure."""
    n_shapes = len(SHAPES)
    for k in range(len(BLOCK_OF["x1"].kinds)):
        for s in range(n_shapes):
            _store(arrays, "x1", k * n_shapes + s, a, panel_x1(purpose, k, s, p, draws))
    for k in range(len(BLOCK_OF["c1m-A"].kinds)):
        for s in range(n_shapes):
            results = panel_c1m(purpose, k, s, p, draws)
            for name in _C1M_BLOCKS:
                _store(arrays, name, k * n_shapes + s, a, results[name])
    for k in range(len(BLOCK_OF["xs2"].kinds)):
        for s in range(n_shapes):
            _store(arrays, "xs2", k * n_shapes + s, a, panel_xs2(purpose, k, s, p, draws))


def _refuse_options(mode: str, panels: object, draws: object, revision_file: object) -> None:
    extras = []
    if panels is not None:
        extras.append("--panels")
    if draws is not None:
        extras.append("--draws")
    if not (isinstance(revision_file, (str, os.PathLike)) and Path(revision_file) == REVISION_FILE):
        extras.append("--revision-file")
    if extras:
        raise CalibrationError(f"the {mode} mode has no " + ", no ".join(extras) + " option")


def run_shard(
    out: str | os.PathLike[str],
    purpose: Purpose,
    shard_index: int,
    shard_count: int,
    *,
    panels: int | None = None,
    draws: int | None = None,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
) -> Path:
    """Compute one shard of a run for a `Purpose`: the registered mode (`REGISTERED_PANELS` panels per kind and shape),
    the trial mode (`TRIAL_PANELS` panels), both at `REGISTERED_DRAWS`, or the test mode (any count of panels and
    draws, reached from tests only). The seeds are looked up in `seed_of`, no seed is a parameter. Every refusal comes
    before the commit is read, the directory is made or a panel is built. `Purpose.TIMING` writes no shard."""
    if not isinstance(purpose, Purpose):
        raise CalibrationError("purpose must be a Purpose")
    if purpose is Purpose.TIMING:
        raise CalibrationError("the timing purpose writes no shard")
    if purpose is Purpose.TEST:
        if not (_is_plain_int(panels) and _is_plain_int(draws) and panels >= 1 and draws >= 1):
            raise CalibrationError("the test mode needs panels and draws, each a plain int of at least 1")
        total, n_draws = panels, draws
    else:
        _refuse_options(MODE_OF[purpose], panels, draws, revision_file)
        total = REGISTERED_PANELS if purpose is Purpose.REGISTERED else TRIAL_PANELS
        n_draws = REGISTERED_DRAWS
    ints = _is_plain_int(shard_index) and _is_plain_int(shard_count)
    if not (ints and shard_count >= 1 and 0 <= shard_index < shard_count):
        raise CalibrationError("--shard needs 0 <= i < n")
    seeds = {part: seed_of(part, purpose) for part in PARTS}
    commit = read_commit(revision_file)
    meta = _meta(MODE_OF[purpose], seeds, shard_index, shard_count, total, n_draws, commit)
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    check_directory(out_dir, meta)
    panel_ids = calibrate_x1.expected_panels(shard_index, shard_count, total)
    arrays = _blank_arrays(len(panel_ids))
    for a, p in enumerate(panel_ids):
        _compute_panel(arrays, a, purpose, p, n_draws)
    return write_shard(out_dir, meta, panel_ids, arrays)


# 12. The merge


def _check_provenance_fields(name: str, record: dict[str, Any]) -> None:
    """A shard must carry the digest of the code, the sha256 of the hashed files, the environment that made it and its
    seeds, in the stored form."""
    digest, env, hashes = record.get("codeDigest"), record.get("environment"), record.get("fileSha256")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise CalibrationError(f"{name} has no valid codeDigest, shards made before it was recorded are not merged")
    if (
        not isinstance(env, dict)
        or sorted(env) != sorted(calibrate_x1.ENVIRONMENT_KEYS)
        or not all(isinstance(v, str) and v for v in env.values())
    ):
        raise CalibrationError(f"{name} has no valid environment, shards made before it was recorded are not merged")
    if (
        not isinstance(hashes, dict)
        or sorted(hashes) != sorted(HASHED_FILES)
        or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in hashes.values())
    ):
        raise CalibrationError(f"{name} has no valid fileSha256, shards made before it was recorded are not merged")
    seeds = record.get("seeds")
    if (
        not isinstance(seeds, dict)
        or sorted(seeds) != sorted(PARTS)
        or not all(_is_plain_int(v) for v in seeds.values())
    ):
        raise CalibrationError(f"{name} has no valid seeds, shards made before they were recorded are not merged")


def _check_mode_record(mode: str, seeds: dict[str, int], total: int, draws: int) -> None:
    """The seeds, panels and draws a record of a mode must carry."""
    purpose = next(purpose for purpose, name in MODE_OF.items() if name == mode)
    if seeds != {part: seed_of(part, purpose) for part in PARTS}:
        raise CalibrationError(f"the seeds of the {mode} shards are not those of the {mode} mode")
    if mode == "registered" and (total != REGISTERED_PANELS or draws != REGISTERED_DRAWS):
        raise CalibrationError("registered shards must carry the registered panels and draws")
    if mode == "trial" and (total != TRIAL_PANELS or draws != REGISTERED_DRAWS):
        raise CalibrationError("trial shards must carry the trial panels and the registered draws")


def _has_arm(block: Block, kind: str) -> bool:
    """Whether the block builds a delay arm in a kind: not the funded blocks, not the X1 view kind."""
    return block.has_arm and not (block.name == "x1" and kind == "drifting")


def _check_block_figures(
    name: str, block: str, arrays: Mapping[str, np.ndarray], panel_ids: Sequence[int], draws: int
) -> None:
    """The stored figures of one block are consistent: a figure is finite if and only if both p values are, no infinity
    is stored, a finite p lies in [1 / (draws + 1), 1], the counts lie in [0, n of the line], a figure comes with a mean
    of its line, a line that is not run holds NaN and zero, and a block or kind with no arm holds no arm figure. A
    refusal names the file, the block, the combo, the panel and the line, never a value."""
    spec = BLOCK_OF[block]
    lines = LINES_OF[block]
    p_boot, p_sign, stat, line_mean, arm_mean = (
        np.asarray(arrays[f"{block}.{field}"], dtype=np.float64)
        for field in ("p_boot", "p_sign", "stat", "line_mean", "arm_mean")
    )
    with_figure, arm_with_figure = arrays[f"{block}.with_figure"], arrays[f"{block}.arm_with_figure"]
    n_combos = len(spec.kinds) * len(SHAPES)
    not_run = np.zeros((n_combos, 1, len(lines)), dtype=bool)
    no_arm = np.zeros((n_combos, 1, len(lines)), dtype=bool)
    for c in range(n_combos):
        kind = spec.kinds[c // len(SHAPES)]
        for i, line in enumerate(lines):
            not_run[c, 0, i] = scope_of(line, kind) == "notRun"
            no_arm[c, 0, i] = not _has_arm(spec, kind)
    size = np.array([line.n for line in lines], dtype=np.int64).reshape(1, 1, -1)
    low = 1.0 / (draws + 1)
    fin = np.isfinite
    with np.errstate(invalid="ignore"):
        odd_p = (fin(p_boot) & ((p_boot < low) | (p_boot > 1.0))) | (fin(p_sign) & ((p_sign < low) | (p_sign > 1.0)))
        odd_count = (with_figure < 0) | (with_figure > size) | (arm_with_figure < 0) | (arm_with_figure > size)
    held = fin(p_boot) | fin(p_sign) | fin(stat) | fin(line_mean) | fin(arm_mean)
    held = held | (with_figure != 0) | (arm_with_figure != 0)
    rules = (
        ("figure and p values not finite together", (fin(stat) != fin(p_boot)) | (fin(stat) != fin(p_sign))),
        ("an infinite value", np.isinf(p_boot) | np.isinf(p_sign) | np.isinf(stat) | np.isinf(line_mean)),
        ("an infinite arm mean", np.isinf(arm_mean)),
        ("a p value outside its range", odd_p),
        ("a count outside its range", odd_count),
        ("a figure with no mean of its line", fin(stat) & ~fin(line_mean)),
        ("a value on a line that is not run", not_run & held),
        ("an arm figure in a block or kind with no arm", no_arm & (fin(arm_mean) | (arm_with_figure != 0))),
    )
    for what, bad in rules:
        if bad.any():
            c, a, i = (int(x) for x in np.argwhere(bad)[0])
            raise CalibrationError(
                f"{name} holds an inconsistent figure ({what}) at block {block}, combo {c}, panel {panel_ids[a]}, "
                f"line {lines[i].line_id}"
            )


def load_shards(out: Path) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Read every shard of one run, check them against each other and against this code, and return (the first record,
    the 35 arrays by name). The arrays have shape (combos of the block, panels, lines of the block), the panels in
    ascending order of panel index. A data file with another set of names, another dtype or another shape than
    `SHARD_DTYPES` and the blocks is refused."""
    out = Path(out)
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
        if record.get("blocks") != _layout() or record.get("checks") != N_CHECKS:
            raise CalibrationError(f"{path.name} names another layout of blocks or checks than this code")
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
    mode, seeds, total, draws = first["mode"], first["seeds"], first["panelsTotal"], first["draws"]
    if mode not in MODE_OF.values():
        raise CalibrationError("unknown mode")
    if not (_is_plain_int(total) and total >= 1 and _is_plain_int(draws) and draws >= 1):
        raise CalibrationError("the panel and draw counts of the shards must be plain ints of at least 1")
    if first["designHash"] != design_hash(draws):
        raise CalibrationError("the design hash of the shards is not the design of this code")
    if first["designTexts"] != {part: list(DESIGN_TEXTS[part]) for part in PARTS}:
        raise CalibrationError("the design texts of the shards are not those of this code")
    if first["codeDigest"] != calibrate_x1.code_digest():
        raise CalibrationError("the code that made the shards is not the code that merges them")
    if first["fileSha256"] != file_hashes():
        raise CalibrationError("the files that made the shards are not the files that merge them")
    _check_mode_record(mode, seeds, total, draws)
    parts: dict[str, list[np.ndarray]] = {name: [] for name in ARRAY_NAMES}
    panels: list[np.ndarray] = []
    for index in range(count):
        record = records[index]
        _, npz_path = calibrate_x1.shard_paths(out, index, count)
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
        want = calibrate_x1.expected_panels(index, count, total)
        if loaded["panels"].tolist() != want or record.get("panels") != want:
            raise CalibrationError(f"shard {index} does not hold exactly its panels")
        for name in ARRAY_NAMES:
            if loaded[name].shape != _array_shape(name, len(want)):
                raise CalibrationError(f"{name} of shard {index} has the wrong shape")
            parts[name].append(loaded[name])
        for block in BLOCKS:
            _check_block_figures(npz_path.name, block, loaded, want, draws)
        panels.append(loaded["panels"])
    every = np.concatenate(panels)
    if len(np.unique(every)) != len(every) or sorted(every.tolist()) != list(range(total)):
        raise CalibrationError("every panel index must be present exactly once")
    order = np.argsort(every, kind="stable")
    merged = {name: np.concatenate(parts[name], axis=1)[:, order, :] for name in ARRAY_NAMES}
    return first, merged


# 13. The trial figure and its triggers (rulings 147 to 151, 154, 167 to 169, 171, 184 to 186)

TRIAL_GROUPS = ("bootstrap001", "sign001", "bootstrap005", "sign005", "joint", "grossJoint")
TRIAL_QUESTION_COUNT = {
    "bootstrap001": 16,
    "sign001": 16,
    "bootstrap005": 64,
    "sign005": 64,
    "joint": 16,
    "grossJoint": 11,
}
TRIAL_STATED_COUNT = {"bootstrap005": 47, "sign005": 47, "grossJoint": 9}
TRIAL_FIGURE_THRESHOLD = 0.12
TRIAL_MEAN_T_STATED = 0.30
TRIAL_MEAN_T_FACTOR = 1.175
TRIAL_FEW_REASON = "fewer than two panels with a figure"
TRIAL_DESIGNS = {
    "x1,c1m,xs2": ("x1", "c1m", "xs2"),
    "x1,c1m": ("x1", "c1m"),
    "x1,xs2": ("x1", "xs2"),
    "x1": ("x1",),
}
TRIAL_OPTIONS_X1_ONLY = ("run as designed", "back to the gate")
TRIAL_OPTIONS_ALL = (
    "run as designed (three parts)",
    "run without the XS2 part",
    "run without the C1m part",
    "run with the X1 part only",
    "back to the gate",
)
TRIAL_NOTE = (
    "The trial sends a question to the owner or none. It changes no line, no check and no verdict of the registered "
    "design, and the research lead changes nothing in the design after the trial on its own."
)
TRIAL_FIGURE_NOTE = (
    "The figure assumes independent checks and exact binomial tails for 3,000 panels at the pooled rates of the trial, "
    "each level group raised to its nominal rate where it is below it, and the threshold 0.12 is a benchmark by "
    "analogy with X1's trial, not a measured error rate."
)
ARM_NOTE = "printed with no line, never part of the verdict"
# CHOICE: the registered line of each group and its floor (the nominal rate, none for the gross joint group) are built
# from the constants of the source calibration, and the lines are asserted against the `bound` of `CHECKS`.
GROUP_LINE = {
    "bootstrap001": LINES[LEVELS[0]],
    "sign001": LINES[LEVELS[0]],
    "bootstrap005": LINES[LEVELS[1]],
    "sign005": LINES[LEVELS[1]],
    "joint": JOINT_LINE,
    "grossJoint": GROSS_JOINT_LINE,
}
GROUP_FLOOR = {
    "bootstrap001": LEVELS[0],
    "sign001": LEVELS[0],
    "bootstrap005": LEVELS[1],
    "sign005": LEVELS[1],
    "joint": LEVELS[0],
    "grossJoint": 0.0,
}
_LEVEL_GROUPS = {
    ("bootstrap", LEVELS[0]): "bootstrap001",
    ("bootstrap", LEVELS[1]): "bootstrap005",
    ("sign", LEVELS[0]): "sign001",
    ("sign", LEVELS[1]): "sign005",
}
# The one table of counts that is typed again: the number of checks of each part in each group, in the order of
# `TRIAL_GROUPS`. The counts computed from `CHECKS` are asserted against it at import.
_EXPECTED_GROUP_CHECKS = {
    "x1": (24, 24, 24, 24, 12, 6),
    "c1m": (84, 84, 84, 84, 42, 2),
    "xs2": (16, 16, 16, 16, 8, 4),
}


def group_of(check: Check) -> str | None:
    """The trial group of a check: a level check goes to the group of its null and level, a joint check to `joint`, a
    gross joint check to `grossJoint`, a mean t or no figure check to None."""
    if check.check == "level":
        return _LEVEL_GROUPS[(str(check.null), float(check.level or 0.0))]
    if check.check == "joint":
        return "joint"
    if check.check == "grossJoint":
        return "grossJoint"
    return None


def _validate_trial_groups() -> None:
    found = {
        part: tuple(sum(1 for c in CHECKS if c.part == part and group_of(c) == group) for group in TRIAL_GROUPS)
        for part in PARTS
    }
    if found != _EXPECTED_GROUP_CHECKS:
        raise RuntimeError(f"the checks of each part and group must be {_EXPECTED_GROUP_CHECKS}, got {found}")
    for group in TRIAL_GROUPS:
        if {c.bound for c in CHECKS if group_of(c) == group} != {GROUP_LINE[group]}:
            raise RuntimeError(f"every check of group {group} must carry the registered line {GROUP_LINE[group]}")


_validate_trial_groups()


def check_rejections(check: Check, arrays: Mapping[str, np.ndarray]) -> np.ndarray:
    """One bool per panel: the panel rejects at this check. A level check rejects where the p value of its null is
    finite and at most its level (the comparison of `calibrate_x1.count_at_most`), a joint or gross joint check where
    both p values are at most `LEVELS[0] + TOLERANCE`. A panel in which the line gives no figure (its `stat` is NaN)
    never rejects, whatever its p values hold."""
    if group_of(check) is None:
        raise ValueError("only a level, joint or gross joint check has rejections")
    combo, line = _position(check)
    stat = np.asarray(arrays[f"{check.block}.stat"][combo, :, line], dtype=np.float64)
    p_boot = np.asarray(arrays[f"{check.block}.p_boot"][combo, :, line], dtype=np.float64)
    p_sign = np.asarray(arrays[f"{check.block}.p_sign"][combo, :, line], dtype=np.float64)
    figure = np.isfinite(stat)
    with np.errstate(invalid="ignore"):
        if check.check == "level":
            assert check.level is not None
            p = p_boot if check.null == "bootstrap" else p_sign
            return figure & (p <= check.level + TOLERANCE)
        both = (p_boot <= LEVELS[0] + TOLERANCE) & (p_sign <= LEVELS[0] + TOLERANCE)
    return figure & both


def _pooled_rate(part: str, group: str, rejections: Mapping[int, np.ndarray]) -> dict[str, Any]:
    selected = [i for i, c in enumerate(CHECKS) if c.part == part and group_of(c) == group]
    counts = [int(rejections[i].sum()) for i in selected]
    n_panels = len(rejections[selected[0]])
    panel_checks = len(selected) * n_panels
    # ruling 149: no independence is assumed between the checks of a panel. Per kind and shape, x is the number of
    # rejecting checks of the part and group in a panel, over every block of the part.
    by_pair: dict[tuple[str, str], np.ndarray] = {}
    for i in selected:
        key = (CHECKS[i].kind, CHECKS[i].shape)
        x = rejections[i].astype(np.float64)
        by_pair[key] = x if key not in by_pair else by_pair[key] + x
    variance = 0.0
    for x in by_pair.values():
        # CHOICE: with fewer than two panels the sample variance is undefined and counts as zero.
        if n_panels >= 2:
            variance += n_panels * float(np.var(x, ddof=1))
    error = math.sqrt(variance / panel_checks**2)
    rate = sum(counts) / panel_checks
    floor = GROUP_FLOOR[group]
    best = max(range(len(selected)), key=lambda j: counts[j])
    largest = CHECKS[selected[best]]
    return {
        "checks": len(selected),
        "panelChecks": panel_checks,
        "rejections": sum(counts),
        "rate": rate,
        "largest": {
            "count": counts[best],
            "calLine": largest.line_id,
            "kind": largest.kind,
            "shape": largest.shape,
            "null": _null_name(largest),
        },
        "standardError": error,
        "used": max(rate, floor),
        "usedLow": max(rate - 2.0 * error, floor),
        "usedHigh": min(max(rate + 2.0 * error, floor), 1.0),
    }


def pooled_rate(part: str, group: str, arrays: Mapping[str, np.ndarray]) -> dict[str, Any]:
    """The pooled rejection rate of the checks of a part and a group over the panels of a trial, its largest single
    count, its clustered standard error (ruling 149) and the three rates the figure is computed at: `used` (the rate,
    raised to the floor of the group), `usedLow` and `usedHigh` (two standard errors below and above, each raised to
    the floor, the upper one capped at 1)."""
    if part not in PARTS or group not in TRIAL_GROUPS:
        raise ValueError("part and group must be a part of the calibration and a trial group")
    rejections = {
        i: check_rejections(c, arrays) for i, c in enumerate(CHECKS) if c.part == part and group_of(c) == group
    }
    return _pooled_rate(part, group, rejections)


def binomial_tail_above(k: int, n: int, p: float) -> float:
    """The exact chance of more than k successes in n trials at rate p, from the standard library only."""
    if not (_is_plain_int(n) and n >= 1) or not isinstance(k, int) or isinstance(k, bool):
        raise ValueError("k must be a plain int and n a plain int of at least 1")
    if not 0.0 <= p <= 1.0:
        raise ValueError("p must lie in [0, 1]")
    if k < 0:
        return 1.0
    if k >= n or p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    log_p, log_q, log_n = math.log(p), math.log1p(-p), math.lgamma(n + 1)
    terms = [
        math.exp(log_n - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * log_p + (n - j) * log_q)
        for j in range(k + 1, n + 1)
    ]
    return min(1.0, math.fsum(terms))


def trial_figure(rates: Mapping[tuple[str, str], float], parts: Sequence[str]) -> float:
    """The chance that the registered run fails at the given rates: `1 - prod(1 - tail)` over every check of `CHECKS`
    whose part is in `parts` and that has a group (so the mean t and no figure checks are out, ruling 168), with the
    tail of more than the registered line of the check in `REGISTERED_PANELS` panels at the rate of its part and group.
    The checks are taken as independent."""
    chosen = tuple(parts)
    if isinstance(parts, str) or any(part not in PARTS for part in chosen):
        raise ValueError("parts must be a sequence of parts of the calibration")
    tails: dict[tuple[str, str], float] = {}
    logs: list[float] = []
    for check in CHECKS:
        group = group_of(check)
        if group is None or check.part not in chosen:
            continue
        key = (check.part, group)
        if key not in tails:
            tails[key] = binomial_tail_above(int(check.bound), REGISTERED_PANELS, rates[key])
        if tails[key] >= 1.0:
            return 1.0
        logs.append(math.log1p(-tails[key]))
    return -math.expm1(math.fsum(logs))


def mean_t_trial(check: Check, arrays: Mapping[str, np.ndarray]) -> dict[str, Any]:
    """The mean tested t of a gross-checked line over the panels of a trial (ruling 169): `count` panels with a
    figure, their `mean` and `sd` (`ddof=1`), the `bound` the registered run's mean is held to after allowing for the
    trial's own sampling, whether the check sends the question and whether it is stated. A line with fewer than two
    panels with a figure cannot be measured, so it sends the question and is never stated."""
    if check.check != "meanT":
        raise ValueError("only a mean t check has a mean tested t")
    combo, line = _position(check)
    stat = np.asarray(arrays[f"{check.block}.stat"][combo, :, line], dtype=np.float64)
    values = stat[np.isfinite(stat)]
    count = int(len(values))
    if count < 2:
        # CHOICE of the lead (brief 8.5): a gross line that the trial cannot measure is told to the owner.
        return {
            "count": count,
            "mean": None,
            "sd": None,
            "bound": None,
            "question": True,
            "stated": False,
            "reason": TRIAL_FEW_REASON,
        }
    mean, sd = float(values.mean()), float(values.std(ddof=1))
    bound = MEAN_T_BOUND - TRIAL_MEAN_T_FACTOR * sd * math.sqrt(1.0 / TRIAL_PANELS + 1.0 / REGISTERED_PANELS)
    return {
        "count": count,
        "mean": mean,
        "sd": sd,
        "bound": bound,
        "question": abs(mean) > bound,
        "stated": abs(mean) > TRIAL_MEAN_T_STATED,
        "reason": None,
    }


def _figure_entry(by_key: Mapping[tuple[str, str], Mapping[str, Any]], parts: Sequence[str]) -> dict[str, float]:
    return {
        label: trial_figure({key: row[field] for key, row in by_key.items()}, parts)
        for label, field in (("point", "used"), ("low", "usedLow"), ("high", "usedHigh"))
    }


def _trigger_row(
    trigger: str, check: Check | None, group: str | None, value: Any, threshold: Any, reason: str | None
) -> dict[str, Any]:
    return {
        "trigger": trigger,
        "part": None if check is None else check.part,
        "block": None if check is None else check.block,
        "calLine": None if check is None else check.line_id,
        "kind": None if check is None else check.kind,
        "shape": None if check is None else check.shape,
        "group": group,
        "value": value,
        "threshold": threshold,
        "reason": reason,
    }


def _stated_row(check: Check, group: str | None, value: Any, threshold: Any) -> dict[str, Any]:
    return {
        "part": check.part,
        "block": check.block,
        "calLine": check.line_id,
        "kind": check.kind,
        "shape": check.shape,
        "group": group,
        "value": value,
        "threshold": threshold,
    }


def trial_entry(arrays: Mapping[str, np.ndarray]) -> dict[str, Any]:
    """The whole `trial` entry of the result from the merged arrays of a trial: the figure for the four designs and for
    each part alone, the 18 pooled rates, the triggers that send a question to the owner, the checks that are stated,
    and the options. `ValueError` unless the arrays hold `TRIAL_PANELS` panels. No random number."""
    for block in BLOCKS:
        if arrays[f"{block}.stat"].shape[1] != TRIAL_PANELS:
            raise ValueError(f"a trial holds exactly {TRIAL_PANELS} panels")
    rejections = {i: check_rejections(c, arrays) for i, c in enumerate(CHECKS) if group_of(c) is not None}
    rates = []
    for part in PARTS:
        for group in TRIAL_GROUPS:
            rates.append({"part": part, "group": group, **_pooled_rate(part, group, rejections)})
    by_key = {(row["part"], row["group"]): row for row in rates}
    figure = {label: _figure_entry(by_key, parts) for label, parts in TRIAL_DESIGNS.items()}
    per_part = {part: _figure_entry(by_key, (part,)) for part in PARTS}
    figure_triggers = []
    if figure["x1,c1m,xs2"]["point"] > TRIAL_FIGURE_THRESHOLD:
        point = figure["x1,c1m,xs2"]["point"]
        figure_triggers.append(_trigger_row("figure", None, None, point, TRIAL_FIGURE_THRESHOLD, None))
    single_triggers: list[dict[str, Any]] = []
    mean_triggers: list[dict[str, Any]] = []
    stated: list[dict[str, Any]] = []
    for i, check in enumerate(CHECKS):
        group = group_of(check)
        if group is not None:
            count = int(rejections[i].sum())
            if count > TRIAL_QUESTION_COUNT[group]:
                single_triggers.append(
                    _trigger_row("singleCheck", check, group, count, TRIAL_QUESTION_COUNT[group], None)
                )
            if group in TRIAL_STATED_COUNT and count > TRIAL_STATED_COUNT[group]:
                stated.append(_stated_row(check, group, count, TRIAL_STATED_COUNT[group]))
        elif check.check == "meanT":
            row = mean_t_trial(check, arrays)
            if row["question"]:
                mean_triggers.append(_trigger_row("meanT", check, None, row["mean"], row["bound"], row["reason"]))
            if row["stated"]:
                stated.append(_stated_row(check, None, row["mean"], TRIAL_MEAN_T_STATED))
    triggers = figure_triggers + single_triggers + mean_triggers
    only_x1_single = all(t["trigger"] in ("singleCheck", "meanT") and t["part"] == "x1" for t in triggers)
    # CHOICE of the lead (ruling 186): a mean t trigger of an X1-part line counts as a single-check trigger.
    if not triggers:
        options: list[str] = []
    elif only_x1_single:
        options = list(TRIAL_OPTIONS_X1_ONLY)
    else:
        options = list(TRIAL_OPTIONS_ALL)
    return {
        "figure": figure,
        "perPart": per_part,
        "rates": rates,
        "triggers": triggers,
        "stated": stated,
        "question": bool(triggers),
        "options": options,
        "note": TRIAL_NOTE,
    }


# 14. The result


def _num(x: float) -> float | None:
    return None if not math.isfinite(x) else float(x)


def _line_table() -> dict[str, Any]:
    """The registered lines, by the names of the result."""
    table: dict[str, Any] = {f"{level}": LINES[level] for level in LEVELS}
    table["joint"] = JOINT_LINE
    table["grossJoint"] = GROSS_JOINT_LINE
    table["meanT"] = MEAN_T_BOUND
    table["noFigure"] = NO_FIGURE_LINE
    return table


def _scaled_table(total: int) -> dict[str, Any]:
    """The count lines scaled to the panel count of a trial or a test (the mean t bound is never scaled)."""
    table: dict[str, Any] = {f"{level}": calibrate_x1.scaled_line(LINES[level], total) for level in LEVELS}
    table["joint"] = calibrate_x1.scaled_line(JOINT_LINE, total)
    table["grossJoint"] = calibrate_x1.scaled_line(GROSS_JOINT_LINE, total)
    table["noFigure"] = calibrate_x1.scaled_line(NO_FIGURE_LINE, total)
    return table


def _block_rows(block: str, summary: dict[str, Any], arrays: Mapping[str, np.ndarray]) -> dict[str, Any]:
    spec = BLOCK_OF[block]
    with_figure = arrays[f"{block}.with_figure"]
    arm_with_figure = arrays[f"{block}.arm_with_figure"]
    combos = []
    for k, kind in enumerate(spec.kinds):
        for s, shape in enumerate(SHAPES):
            c = k * len(SHAPES) + s
            rows = []
            for i, line in enumerate(LINES_OF[block]):
                scope = scope_of(line, kind)
                row: dict[str, Any] = {
                    "calLine": line.line_id,
                    "signal": line.signal,
                    "direction": line.direction,
                    "n": line.n,
                    "scope": scope,
                }
                if scope != "notRun":
                    row["counts"] = {
                        NULL_NAMES[null]: {f"{level}": int(summary["counts"][null][level][c, i]) for level in LEVELS}
                        for null in NULLS
                    }
                    row["bothAt001"] = int(summary["bothAt001"][c, i])
                    row["noFigure"] = int(summary["noFigure"][c, i])
                    row["statMean"] = _num(summary["statMean"][c, i])
                    row["panelsWithFigure"] = int(summary["panels"] - summary["noFigure"][c, i])
                    row["panelsBelowN"] = int(np.sum(with_figure[c, :, i] < line.n))
                    if _has_arm(spec, kind):
                        row["armPanelsBelowN"] = int(np.sum(arm_with_figure[c, :, i] < line.n))
                rows.append(row)
            combos.append({"kind": kind, "shape": shape, "lines": rows})
    return {"part": spec.part, "combos": combos}


def _mean_or_none(values: np.ndarray) -> float | None:
    finite = values[np.isfinite(values)]
    return float(finite.mean()) if len(finite) else None


def _arm_rows(arrays: Mapping[str, np.ndarray]) -> dict[str, Any]:
    """Draft 8: the arm's mean net is printed with no line, with a count of panels in which its sign differs from its
    delay-0 line's."""
    blocks: dict[str, Any] = {}
    for block in BLOCKS:
        spec = BLOCK_OF[block]
        if not spec.has_arm:
            continue
        combos = []
        for k, kind in enumerate(spec.kinds):
            if not _has_arm(spec, kind):
                continue
            for s, shape in enumerate(SHAPES):
                c = k * len(SHAPES) + s
                rows = []
                for i, line in enumerate(LINES_OF[block]):
                    if scope_of(line, kind) == "notRun":
                        continue
                    own = np.asarray(arrays[f"{block}.line_mean"][c, :, i], dtype=np.float64)
                    arm = np.asarray(arrays[f"{block}.arm_mean"][c, :, i], dtype=np.float64)
                    rows.append(
                        {
                            "calLine": line.line_id,
                            "lineMean": _mean_or_none(own),
                            "armMean": _mean_or_none(arm),
                            "panelsWithBoth": int((np.isfinite(own) & np.isfinite(arm)).sum()),
                            "signDiffers": int(arm_sign_differs(own, arm).sum()),
                        }
                    )
                combos.append({"kind": kind, "shape": shape, "lines": rows})
        blocks[block] = combos
    return {"note": ARM_NOTE, "blocks": blocks}


def build_result(record: dict[str, Any], arrays: Mapping[str, np.ndarray]) -> dict[str, Any]:
    """The content of `calibration.json` from the shard record and the merged arrays. Every count is computed here from
    the data arrays, never read from a shard's own summary (a shard has none)."""
    mode, draws, total = record["mode"], record["draws"], record["panelsTotal"]
    if mode not in MODE_OF.values():
        raise CalibrationError("unknown mode")
    if mode == "trial" and total != TRIAL_PANELS:
        raise CalibrationError(f"a trial record holds exactly {TRIAL_PANELS} panels")
    summaries = {
        block: summarize_block(block, arrays[f"{block}.p_boot"], arrays[f"{block}.p_sign"], arrays[f"{block}.stat"])
        for block in BLOCKS
    }
    result: dict[str, Any] = {
        "banner": _banner_of(mode),
        "study": STUDY,
        "mode": mode,
        "design": design(draws),
        "designHash": record["designHash"],
        "designTexts": record["designTexts"],
        "commit": record["commit"],
        "codeDigest": record["codeDigest"],
        "fileSha256": record["fileSha256"],
        "environment": record["environment"],
        "seeds": record["seeds"],
        "panels": total,
        "draws": draws,
        "checks": {"counts": {part: dict(CHECK_COUNTS[part]) for part in PARTS}, "total": N_CHECKS},
        "lines": _line_table(),
        "blocks": {block: _block_rows(block, summaries[block], arrays) for block in BLOCKS},
        "arm": _arm_rows(arrays),
    }
    if mode == "registered":
        failed = failed_checks(summaries)
        result["failedChecks"] = failed
        result["verdict"] = verdict_of(failed)
        return result
    result["scaledLines"] = _scaled_table(total)
    result["aboveScaledLine"] = checks_above_lines(summaries, scaled=True)
    if mode == "trial":
        result["verdict"] = "trial"
        result["trial"] = trial_entry(arrays)
    else:
        result["verdict"] = "test"
    return result


# 15. The report

LIMITS_TEXT = (
    "Part A runs at zero funding as A2.3 requires. Part B runs family books under two synthetic funding kinds, which "
    "is the only measurement of a family book with funding that is not zero, and its `fdelta` lines are held to no "
    "level line. The family books held to level lines hold 13 and 8 cells in the X1 part, 5 and 8 in the C1m part and "
    "4 and 8 in the XS2 part. Every panel is synthetic, drawn by the source calibrations' own generators, and nothing "
    "here is a market result."
)
GROSS_SENTENCE = (
    f"Gross-checked (mean tested t at most {MEAN_T_BOUND:.2f} in absolute value in each shape, both nulls together in "
    f"at most {GROSS_JOINT_LINE} of {REGISTERED_PANELS:,} sealed panels, per-null counts printed with no line)"
)
NONE_SENTENCE = "printed, held to the no-figure line only"
NOT_RUN_SENTENCE = "not run in this kind"
ARM_SENTENCE = (
    "The arm's mean net is printed with no line, together with a count of panels in which its sign differs from its "
    "delay-0 line's."
)


def _fmt(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None or math.isnan(value) else f"{value:.{digits}f}"


def _fmt_value(value: float | int | None) -> str:
    """A count as an integer, a figure or a mean with four digits, None as n/a. No count is printed with a sign."""
    if value is None:
        return "n/a"
    return str(value) if isinstance(value, int) else _fmt(value, 4)


def _level_sentence(sealed: bool) -> str:
    text = (
        f"Level-checked (each null alone in at most {LINES[LEVELS[0]]} of {REGISTERED_PANELS:,} panels at {LEVELS[0]} "
        f"and in at most {LINES[LEVELS[1]]} at {LEVELS[1]}"
    )
    if sealed:
        text += f", both nulls together at {LEVELS[0]} in at most {JOINT_LINE}"
    return text + ")"


def _applied_lines(rows: Sequence[dict[str, Any]], sealed: bool) -> list[str]:
    """Under a table: which lines apply to which rows."""
    ids: dict[str, list[str]] = {}
    for row in rows:
        ids.setdefault(row["scope"], []).append(row["calLine"])
    sentence = {
        "level": _level_sentence(sealed),
        "gross": GROSS_SENTENCE,
        "none": NONE_SENTENCE,
        "notRun": NOT_RUN_SENTENCE,
    }
    out = [f"- {', '.join(ids[scope])}: {sentence[scope]}" for scope in sentence if scope in ids]
    if "level" in ids or "gross" in ids:
        out.append(
            f"- Every line that is run is also held to at most {NO_FIGURE_LINE} of {REGISTERED_PANELS:,} panels "
            "without a figure."
        )
    return out


def _row_cells(row: dict[str, Any]) -> list[str]:
    head = [row["calLine"], str(row["n"]), row["scope"]]
    if row["scope"] == "notRun":
        return head + ["n/a"] * 8
    boot, sign = row["counts"][NULL_NAMES["bootstrap"]], row["counts"][NULL_NAMES["sign"]]
    figures = [
        boot[f"{LEVELS[0]}"],
        boot[f"{LEVELS[1]}"],
        sign[f"{LEVELS[0]}"],
        sign[f"{LEVELS[1]}"],
        row["bothAt001"],
        row["noFigure"],
    ]
    return head + [str(x) for x in figures] + [_fmt(row["statMean"]), str(row["panelsBelowN"])]


def _check_table(rows: Sequence[dict[str, Any]], line_name: str) -> list[str]:
    out = [
        f"| Part | Block | Kind | Shape | Line | Check | Null | Level | Count or mean | {line_name} | Reason |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: | :--- |",
    ]
    for f in rows:
        level = "n/a" if f["level"] is None else str(f["level"])
        out.append(
            f"| {f['part']} | {f['block']} | {f['kind']} | {f['shape']} | {f['calLine']} | {f['check']} "
            f"| {f['null']} | {level} | {_fmt_value(f['count'])} | {_fmt_value(f['line'])} "
            f"| {', '.join(f['reasons'])} |"
        )
    out.append("")
    return out


def _identity_lines(result: dict[str, Any]) -> list[str]:
    texts: dict[tuple[str, str], list[str]] = {}
    for part in PARTS:
        name, sha = result["designTexts"][part]
        texts.setdefault((name, sha), []).append(part)
    env = result["environment"]
    return [
        f"# {result['banner']}",
        "",
        f"Mode: {result['mode']}. Panels per kind and shape: {result['panels']}. Draws per null: {result['draws']}.",
        "",
        "Seeds: " + ", ".join(f"{part} {result['seeds'][part]}" for part in PARTS) + ".",
        "",
        f"Commit: {result['commit']}",
        "",
        f"Design hash: {result['designHash']}",
        "",
        f"Code digest: {result['codeDigest']}",
        "",
        "Environment: " + ", ".join(f"{key} {env[key]}" for key in calibrate_x1.ENVIRONMENT_KEYS),
        "",
        "| Design text | sha256 | Parts |",
        "| :--- | :--- | :--- |",
        *(f"| {name} | {sha} | {', '.join(parts)} |" for (name, sha), parts in texts.items()),
        "",
    ]


def _verdict_lines(result: dict[str, Any]) -> list[str]:
    total = result["checks"]["total"]
    if result["mode"] == "registered":
        text = f"Verdict: {result['verdict']}. {len(result['failedChecks'])} of {total} checks fail their lines."
    elif result["mode"] == "trial":
        text = f"Trial of {result['panels']} panels: no verdict."
    else:
        text = "Test run: no verdict."
    kinds = " | ".join(CHECK_TYPES)
    lines = [
        text,
        "",
        f"| Part | {kinds} | All |",
        "| :--- | " + " | ".join("---:" for _ in CHECK_TYPES) + " | ---: |",
    ]
    for part in PARTS:
        counts = result["checks"]["counts"][part]
        cells = [str(counts[kind]) for kind in CHECK_TYPES] + [str(sum(counts.values()))]
        lines.append(f"| {part} | " + " | ".join(cells) + " |")
    lines += ["", f"Checks in all: {total}.", ""]
    return lines


def _trial_section(result: dict[str, Any]) -> list[str]:
    trial = result["trial"]
    lines = [
        "## Trial figure",
        "",
        "The chance that the registered run fails at the pooled rates of this trial, for the designs the owner's "
        f"question names. The threshold is {TRIAL_FIGURE_THRESHOLD}, held against the point figure of the three parts.",
        "",
        "| Design | Point | Low | High |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for label in TRIAL_DESIGNS:
        row = trial["figure"][label]
        lines.append(f"| {label} | {_fmt(row['point'], 5)} | {_fmt(row['low'], 5)} | {_fmt(row['high'], 5)} |")
    lines += ["", "The figure of each part alone:", ""]
    lines += ["| Part | Point | Low | High |", "| :--- | ---: | ---: | ---: |"]
    for part in PARTS:
        row = trial["perPart"][part]
        lines.append(f"| {part} | {_fmt(row['point'], 5)} | {_fmt(row['low'], 5)} | {_fmt(row['high'], 5)} |")
    lines += [
        "",
        "Pooled rates of each part and group:",
        "",
        "| Part | Group | Checks | Rejections | Rate | Standard error | Rate used | Largest single count | Its line |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]
    for row in trial["rates"]:
        big = row["largest"]
        lines.append(
            f"| {row['part']} | {row['group']} | {row['checks']} | {row['rejections']} | {_fmt(row['rate'], 5)} "
            f"| {_fmt(row['standardError'], 5)} | {_fmt(row['used'], 5)} | {big['count']} "
            f"| {big['calLine']}, {big['kind']}, {big['shape']}, {big['null']} |"
        )
    lines += ["", "Triggers that send a question to the owner:", ""]
    if trial["triggers"]:
        lines += [
            "| Trigger | Part | Block | Line | Kind | Shape | Group | Value | Threshold | Reason |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | ---: | ---: | :--- |",
        ]
        for t in trial["triggers"]:
            lines.append(
                f"| {t['trigger']} | {t['part'] or 'n/a'} | {t['block'] or 'n/a'} | {t['calLine'] or 'n/a'} "
                f"| {t['kind'] or 'n/a'} | {t['shape'] or 'n/a'} | {t['group'] or 'n/a'} | {_fmt_value(t['value'])} "
                f"| {_fmt_value(t['threshold'])} | {t['reason'] or 'n/a'} |"
            )
    else:
        lines.append("None.")
    lines += ["", "Checks that are stated:", ""]
    if trial["stated"]:
        lines += [
            "| Part | Block | Line | Kind | Shape | Group | Value | Threshold |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | ---: | ---: |",
        ]
        for t in trial["stated"]:
            lines.append(
                f"| {t['part']} | {t['block']} | {t['calLine']} | {t['kind']} | {t['shape']} | {t['group'] or 'n/a'} "
                f"| {_fmt_value(t['value'])} | {_fmt_value(t['threshold'])} |"
            )
    else:
        lines.append("None.")
    lines += ["", "A question goes to the owner: " + ("yes." if trial["question"] else "no."), ""]
    if trial["options"]:
        lines += ["Options:", "", *(f"- {option}" for option in trial["options"]), ""]
    lines += [trial["note"], "", TRIAL_FIGURE_NOTE, ""]
    return lines


def _block_sections(result: dict[str, Any]) -> list[str]:
    lines = ["## Blocks", ""]
    if result["mode"] != "registered":
        lines += [
            f"The lines named under the tables are the registered lines for {REGISTERED_PANELS:,} panels. This run "
            f"counts {result['panels']} panels per kind and shape and marks against lines scaled to that count.",
            "",
        ]
    head = (
        f"| Line | n | Scope | Bootstrap {LEVELS[0]} | Bootstrap {LEVELS[1]} | Sign {LEVELS[0]} | Sign {LEVELS[1]} "
        f"| Both at {LEVELS[0]} | No figure | Mean tested t | Panels below n |"
    )
    rule = "| :--- | ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    for part in PARTS:
        lines += [f"### Part {part}", ""]
        for block in BLOCKS:
            if BLOCK_OF[block].part != part:
                continue
            for combo in result["blocks"][block]["combos"]:
                lines += [f"#### {block}, {combo['kind']}, {combo['shape']}", "", head, rule]
                lines += [f"| {' | '.join(_row_cells(row))} |" for row in combo["lines"]]
                lines += ["", *_applied_lines(combo["lines"], combo["shape"] == "sealed"), ""]
    return lines


def _arm_section(result: dict[str, Any]) -> list[str]:
    lines = ["## The delay arm", "", ARM_SENTENCE, ""]
    for block, combos in result["arm"]["blocks"].items():
        lines += [
            f"### {block}",
            "",
            "| Kind | Shape | Line | Mean of the line | Mean of the arm | Panels with both | Sign differs |",
            "| :--- | :--- | :--- | ---: | ---: | ---: | ---: |",
        ]
        for combo in combos:
            for row in combo["lines"]:
                lines.append(
                    f"| {combo['kind']} | {combo['shape']} | {row['calLine']} | {_fmt(row['lineMean'], 5)} "
                    f"| {_fmt(row['armMean'], 5)} | {row['panelsWithBoth']} | {row['signDiffers']} |"
                )
        lines.append("")
    return lines


def render_markdown(result: dict[str, Any]) -> str:
    """The report, in plain markdown: the identity of the run, the verdict and the counts of checks, the failed checks
    (or the checks above their scaled line), the trial figure in a trial, the lines of every block, the delay arm,
    the limits and the hashed files."""
    registered = result["mode"] == "registered"
    marked = result["failedChecks"] if registered else result["aboveScaledLine"]
    lines = _identity_lines(result) + _verdict_lines(result)
    lines += ["## Failed checks" if registered else "## Checks above the scaled line", ""]
    if marked:
        lines += _check_table(marked, "Line" if registered else "Scaled line")
    else:
        lines += ["None.", ""]
    if result["mode"] == "trial":
        lines += _trial_section(result)
    lines += _block_sections(result) + _arm_section(result)
    lines += ["## Limits", "", LIMITS_TEXT, "", "## Hashed files", "", "| File | sha256 |", "| :--- | :--- |"]
    lines += [f"| {name} | {result['fileSha256'][name]} |" for name in HASHED_FILES]
    lines += ["", HASHED_FILES_SENTENCE, ""]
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


# 16. Timing and the command line

TIMING_PROCESSES = 6
_TIMING_HEAD = (
    "timing on the timing seed shared by the three parts (the panels of one index are the same draws in each part, "
    "which changes no second), panels per kind and shape: "
)


# CHOICE: a copy of `calibrate_xs2._peak_memory_mb` (itself a copy of `calibrate_c1m._peak_memory_mb`): the peak
# resident memory of this process in MB (bytes on macOS, KB on Linux).
def _peak_memory_mb() -> float:
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale


def timing_lines(panels: int) -> list[str]:
    """Run `panels` panels of each kind and shape of the three parts on the timing seed and describe seconds and memory
    only: no count, no p value, no mean. Each part-kind-shape pair is timed from outside the call. The projection is for
    the registered design (`REGISTERED_PANELS` panels of each pair) and for the trial (`TRIAL_PANELS`)."""
    if not (_is_plain_int(panels) and panels >= 1):
        raise CalibrationError("--panels must be a positive integer")
    lines = [f"{_TIMING_HEAD}{panels}"]
    seconds = 0.0
    for part, block, call in (("x1", "x1", panel_x1), ("c1m", "c1m-A", panel_c1m), ("xs2", "xs2", panel_xs2)):
        for k, kind in enumerate(BLOCK_OF[block].kinds):
            for s, shape in enumerate(SHAPES):
                began = time.perf_counter()
                for p in range(panels):
                    call(Purpose.TIMING, k, s, p, REGISTERED_DRAWS)
                per_panel = (time.perf_counter() - began) / panels
                seconds += per_panel
                lines.append(f"{part} {kind} {shape}: {per_panel:.2f} s per panel")
    core_hours = seconds * REGISTERED_PANELS / 3600.0
    trial_hours = seconds * TRIAL_PANELS / 3600.0
    lines.append(f"peak memory: {_peak_memory_mb():.0f} MB in this process")
    lines.append(f"projected core-hours of the registered design: {core_hours:.1f} core-hours")
    lines.append(f"projected core-hours of the trial: {trial_hours:.1f} core-hours")
    lines.append(
        f"projected hours of the registered design on {TIMING_PROCESSES} processes: "
        f"{core_hours / TIMING_PROCESSES:.1f} hours"
    )
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_k1")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="compute the panels of one shard")
    run.add_argument("--mode", choices=("registered", "trial"), required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--shard", default=None, help="<i>/<n>, required in the registered mode, 0/1 in the trial mode")
    merge_parser = sub.add_parser("merge", help="merge the shards of a directory")
    merge_parser.add_argument("--out", required=True)
    timing = sub.add_parser("timing", help="print seconds per panel and memory, no count")
    timing.add_argument("--panels", type=int, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            if args.mode == "registered" and args.shard is None:
                raise CalibrationError("--shard <i>/<n> is required in the registered mode")
            index, count = calibrate_x1.parse_shard_spec(args.shard) if args.shard is not None else (0, 1)
            purpose = Purpose.REGISTERED if args.mode == "registered" else Purpose.TRIAL
            path = run_shard(args.out, purpose, index, count)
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
