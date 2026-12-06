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
"""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

import numpy as np

from sandbox import book, calibrate_c1m, calibrate_x1, calibrate_xs2, k1_rules, k1_seeds, synth

__all__ = [
    "BANNER",
    "BLOCKS",
    "BLOCK_OF",
    "CHECKS",
    "CHECK_COUNTS",
    "CHECK_TYPES",
    "DESIGN_TEXTS",
    "DRAW_ORDER",
    "GROSS_JOINT_LINE",
    "JOINT_LINE",
    "JOINT_NAME",
    "LEVELS",
    "LINES",
    "LINES_OF",
    "MEAN_BLOCK",
    "MEAN_T_BOUND",
    "MEAN_T_NAME",
    "NO_FIGURE_LINE",
    "NO_FIGURE_NAME",
    "NULLS",
    "NULL_NAMES",
    "N_CHECKS",
    "N_LINES",
    "PARTS",
    "PLACEBO",
    "REGISTERED_DRAWS",
    "REGISTERED_PANELS",
    "RULINGS",
    "SEALED_INDEX",
    "SHAPES",
    "STUDY",
    "TEST_SEED",
    "TOLERANCE",
    "TRIAL_BANNER",
    "TRIAL_PANELS",
    "Block",
    "BlockResult",
    "BlockSeries",
    "CalLine",
    "CalibrationError",
    "Check",
    "Purpose",
    "arm_components",
    "arm_sign_differs",
    "block_figures",
    "c1m_block_series",
    "check_value",
    "checks_above_lines",
    "design",
    "design_hash",
    "failed_checks",
    "family_components",
    "own_book",
    "panel_c1m",
    "panel_x1",
    "panel_xs2",
    "run_line_nulls",
    "scope_of",
    "seed_of",
    "summarize_block",
    "verdict_of",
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
