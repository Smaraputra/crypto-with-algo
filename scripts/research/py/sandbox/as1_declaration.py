"""The declaration and the grid generator of study AS1. SANDBOX, exploration, no claim.

The axes are the constants of the grid of the study brief (`briefs/AS1-activity-states-draft7.md`). One JSON holds them
with the counts, the three hashed seeds, the stale lags of every trial line, the outcome of the Stage 0 input rule, the
exclusion record, the two pull fingerprints, the record of the study brief and the code digest, and its sha256 is
written into the handover before anything is scored. Nothing here scores a cell or reads a bar, a funding settlement or
a price: the module reads two small JSON files (the classes file and the return-free Stage 0 verdict file) and nothing
else.

    python -m sandbox.as1_declaration --classes FILE --input-rule FILE
        --fingerprint NAME=HEX ... --code-digest HEX --out FILE [--constants-source PATH]

The hash also covers the `parameters` block: the values the study uses (the book's candidate floor and null settings,
the fee and tails, the reference window, the rule constants of Stage 0), so that changing any of them changes the hash.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from sandbox import book, k1_seeds
from sandbox.x1_universe import CONSTANTS_SOURCE, HAND_EXCLUDED, Classes, load_classes

if TYPE_CHECKING:
    from sandbox.checks import as1_activity_coverage as stage0


def _stage0() -> Any:
    """Stage 0's module (`sandbox.checks.as1_activity_coverage`), imported on use and not at the top of this module.

    That module imports `sandbox.scan` (through `sandbox.checks.c1m_coverage`, for the gaps and flags of the funding
    data), and the scan imports the declaration modules for the cells of its registry. Imported at the top, the three
    modules form a cycle and none of them can be imported. Every use of Stage 0 here is inside a function.
    """
    return importlib.import_module("sandbox.checks.as1_activity_coverage")


# 1. The grid constants

# CHOICE: hyphens like XS2's `xs2-flow-activity`, while the registry key is `PLANNED_KEY`.
STUDY_ID = "as1-activity-states"
LABEL = "SANDBOX, exploration, no claim"
SIGNALS = ("avol", "ats", "vret")
# The lookbacks L of each signal (study brief "Families"): 5 + 5 + 3 = 13 signal and lookback pairs.
LOOKBACKS_BY_SIGNAL: Mapping[str, tuple[int, ...]] = MappingProxyType(
    {
        "avol": (1, 3, 7, 14, 30),
        "ats": (1, 3, 7, 14, 30),
        "vret": (7, 14, 30),
    }
)
DIRECTIONS = ("mom", "rev")
HOLDS = (1, 7, 28)
UNIVERSES = (30, 50, 100)
WEIGHTS = ("q5",)
DELAYS = (0, 1)
# A cell with U = 100 and H = 1 does not exist.
EXCLUDED_UNIVERSE = 100
EXCLUDED_HOLD = 1

# The carrier cell of the engine: `book.Cell` refuses every signal name but its own four, so an AS1 line runs as a cell
# of signal `res` with S = 0 and L equal to the signal's L. The carrier's signal sets the stale lags only (the engine
# adds its beta window to them for `res`). No score of the carrier is ever computed or used: the cells part of the build
# (62e) proves that with a test.
CARRIER_SIGNAL = "res"
# The reference window of all three signals. It equals the 60 days that `book.stale_lags` adds for `res`
# (`book.BETA_DAYS`), and the declaration refuses when the two differ.
REFERENCE_WINDOW_DAYS = 60
# Every L is at most 30, so every line has three lags.
STALE_LAG_STEPS = 3
STALE_LAG_MAX_WINDOW = 30

BASELINE_FLAT_ID = "as1-baseline-flat"
EQW_ID_FORM = "as1-eqw-H{H}-U{U}"
ID_FORM = "as1-<signal>-L<L>-<direction>-H<H>-U<U>-<weights>-d<delay>"

# The three seeds that are hashed (study brief, "The registered calibration").
CALIBRATION_SEED = 20270301
MODULE_SEED = 20270302
SIGN_SEED = 20270303
# Named here for the calibration, study and view parts, checked for collision, not hashed (ruling 3). The registered
# calibration draws its view panels with the view seed (`calibrate_as1`), the study brief itself defines no draw for
# it.
CALIBRATION_TIMING_SEED = 20270304
STUDY_TIMING_SEED = 20270305
VIEW_SEED = 20270306
TRIAL_SEED = 49001
# Any seed literal a test passes to code that could draw is at least this.
TEST_SEED_FLOOR = 49100
OWN_SEEDS = (
    CALIBRATION_SEED,
    MODULE_SEED,
    SIGN_SEED,
    CALIBRATION_TIMING_SEED,
    STUDY_TIMING_SEED,
    VIEW_SEED,
    TRIAL_SEED,
)

# The planned count, held in `STUDIES["as1_activity_states"].planned_cells` since build brief 62g, never lowered.
PLANNED_KEY = "as1_activity_states"
PLANNED_CHARGED = 425

# 2. The seeds of others

# The seeds that later studies and checks hold, written out, which `k1_seeds.RESERVED_SEEDS` lacks.
LATER_STUDY_SEEDS = (
    20270201,
    20270202,
    20270203,
    515171,  # K1 family-size design
    20270211,
    20270212,
    20270213,
    20270214,  # AB1
    515181,
    515182,
    515183,  # AB1 timing and smoke
    20270221,  # K13
    20270231,
    20270232,  # DR1
    20270241,
    20270242,
    20270243,
    20270244,  # LK1
    20270251,
    20270252,  # DR2
    20270261,
    20270262,
    20270263,
    20270264,
    515191,  # SH1
    20270271,
    20270272,  # PZ1
    20270281,
    20270282,
    20270283,  # A6.5 check
    20270291,
    20270292,
    20270293,
    20270294,
    20270295,
    20270296,  # PM1
)
SEEDS_IN_USE = (*k1_seeds.RESERVED_SEEDS, *LATER_STUDY_SEEDS)
# CHOICE: one half-open block that stands for the thousand-wide trial blocks the project lists as taken (35,000s to
# 48,000s). It is a conservative superset: it also covers the 36,000s, which the list does not name, and a seed refused
# there costs nothing (ruling 4).
RESERVED_BLOCK = (35000, 49000)


def seed_is_reserved(seed: object) -> bool:
    """True for a plain `int` (not a `bool`) that is in `SEEDS_IN_USE` or inside the half-open `RESERVED_BLOCK`."""
    if not isinstance(seed, int) or isinstance(seed, bool):
        return False
    return seed in SEEDS_IN_USE or RESERVED_BLOCK[0] <= seed < RESERVED_BLOCK[1]


# 3. The values the study uses, hashed with the declaration

# The fee and the tail are the defaults of `book.cost_of_side` (a test pins that), the rest is the value of the
# declarations of X1, C1m and XS2.
FEE = 0.0005
TAIL_BPS = 50.0
VIEW_TAIL_BPS = (10.0, 25.0)
NULL_RESAMPLES = 2000
SIGN_DRAWS = 2000
NULL_MEAN_BLOCK = 5.0
# `book` names these: they are read from there (and refused if absent), not copied.
BOOK_PARAMETER_NAMES = (
    ("minCandidates", "MIN_CANDIDATES"),
    ("lamLags", "LAM_LAGS"),
    ("signBlockDays", "SIGN_BLOCK_DAYS"),
    ("minTestedDays", "MIN_STAT_DAYS"),
)

# The two pulls Stage 1 reads, and no others (rule C11).
FINGERPRINT_NAMES = ("um-1d", "um-funding")
# The SHA256SUMS hash of the `um-1d` pull that X1, XS2 and C1m read (ruling 8, revised by gate note 10). The declaration
# refuses an `um-1d` fingerprint that differs. It does not claim that Stage 0 read the same pull.
UM_1D_FINGERPRINT = "0f922c45de697f90ed644cd119bd34a9c2a77faf2f7404608341bf86e3431b8f"
# The study brief, draft 7, approved by the owner 2026-12-19. Copied from the build brief, never checked against a file.
BRIEF_SHA256 = "26b4407f9767cdef36ef9ad49a251b3bc3793e233d0281f706df47d37e5fc290"

# The counts of "Counts and arithmetic". With p = 13 signal and lookback pairs: combinations 18 p, excluded 2 p, cells
# 16 p, trial lines 32 p, controls 9, charged 32 p + 9. `Declaration` refuses unless the counts equal this constant AND
# the counts the generator produces.
COUNTS: Mapping[str, int] = MappingProxyType(
    {
        "pairs": 13,
        "combinations": 234,
        "excluded": 26,
        "cells": 208,
        "trialLines": 416,
        "controls": 9,
        "charged": 425,
        "planned": 425,
        "unrun": 0,
    }
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_INPUT_RULE_KEYS = ("marking", "schema", "inputs", "monthly", "signals")
_INPUT_RULE_INPUT_KEYS = ("monthlyBySymbolSha256", "coverageSha256", "classesSha256")
_INPUT_RULE_MONTH_KEYS = ("month", "symbolsWithBars", "avolInput", "atsInput", "vretInput")
_INPUT_COUNT_KEYS = ("avolInput", "atsInput", "vretInput")
_VERDICT_KEYS = ("enters", "reason", "firstMonth", "masked")
_DECLARATION_KEYS = (
    "study",
    "label",
    "axes",
    "counts",
    "staleLags",
    "parameters",
    "seeds",
    "inputRule",
    "effective",
    "exclusion",
    "fingerprints",
    "record",
    "codeDigest",
)

__all__ = [
    "BASELINE_FLAT_ID",
    "BOOK_PARAMETER_NAMES",
    "BRIEF_SHA256",
    "CALIBRATION_SEED",
    "CALIBRATION_TIMING_SEED",
    "CARRIER_SIGNAL",
    "COUNTS",
    "DELAYS",
    "DIRECTIONS",
    "EQW_ID_FORM",
    "EXCLUDED_HOLD",
    "EXCLUDED_UNIVERSE",
    "FEE",
    "FINGERPRINT_NAMES",
    "HOLDS",
    "ID_FORM",
    "LABEL",
    "LATER_STUDY_SEEDS",
    "LOOKBACKS_BY_SIGNAL",
    "MODULE_SEED",
    "NULL_MEAN_BLOCK",
    "NULL_RESAMPLES",
    "OWN_SEEDS",
    "PLANNED_CHARGED",
    "PLANNED_KEY",
    "REFERENCE_WINDOW_DAYS",
    "RESERVED_BLOCK",
    "SEEDS_IN_USE",
    "SIGNALS",
    "SIGN_DRAWS",
    "SIGN_SEED",
    "STALE_LAG_MAX_WINDOW",
    "STALE_LAG_STEPS",
    "STAGE0_PINS",
    "STUDY_ID",
    "STUDY_TIMING_SEED",
    "TAIL_BPS",
    "TEST_SEED_FLOOR",
    "TRIAL_SEED",
    "UM_1D_FINGERPRINT",
    "UNIVERSES",
    "VIEW_SEED",
    "VIEW_TAIL_BPS",
    "WEIGHTS",
    "AS1Cell",
    "Declaration",
    "DeclarationError",
    "InputRuleVerdict",
    "SignalVerdict",
    "Stage0Pins",
    "build_declaration",
    "build_parser",
    "carrier",
    "control_ids",
    "declaration_hash",
    "declaration_json",
    "declared_kept",
    "declared_windows",
    "derive_kept",
    "effective_windows",
    "expand_cells",
    "line_id",
    "load_input_rule",
    "main",
    "parameters",
    "read_declaration",
    "registry_ids",
    "seed_is_reserved",
    "stale_lag_values",
    "stale_lags",
    "trial_lines",
    "warmup_days",
]


class DeclarationError(ValueError):
    """The declaration, or a file it reads, is refused. A message names fields and counts, never a value of a file."""


def _hex64(value: object, what: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise DeclarationError(f"{what} must be 64 lowercase hex characters")
    return value


# 4. The pinned hashes of Stage 0


@dataclass(frozen=True)
class Stage0Pins:
    """The four pinned hashes: the verdict file of Stage 0 and the three files its `inputs` block names.

    They are copied from the build brief and never checked against a file by this module.
    """

    input_rule_file: str
    coverage: str
    monthly_by_symbol: str
    classes: str

    def __post_init__(self) -> None:
        for name in ("input_rule_file", "coverage", "monthly_by_symbol", "classes"):
            _hex64(getattr(self, name), f"pin {name}")


STAGE0_PINS = Stage0Pins(
    input_rule_file="02fb18b860c21530b8197ae20e75bd7eff345861af649efe40aa1a887e88f63c",
    coverage="699e771cddb75ce66521195b80d540a0bda2943d730916075dbd82e7e8a64092",
    monthly_by_symbol="cf6e751000c72832db4dac9587791779d3b1078f1eb2ec556db609995dd8c1b9",
    classes="99bc64f1ec0148080ab1e91a7045d0c1b1340ff4bb4b6f43d6c8b0c7cbf993f8",
)


# 5. The cells, ids, lines and controls


def _check_int_axis(name: str, value: object, axis: Sequence[int]) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value not in axis:
        raise ValueError(f"{name} must be one of {tuple(axis)}")


@dataclass(frozen=True)
class AS1Cell:
    """One cell (or, with `delay` 1, one delayed line) of the AS1 grid on the signal `signal`."""

    signal: str
    L: int
    direction: str
    H: int
    U: int
    weights: str
    delay: int

    def __post_init__(self) -> None:
        if self.signal not in SIGNALS:
            raise ValueError(f"signal must be one of {SIGNALS}")
        _check_int_axis("L", self.L, LOOKBACKS_BY_SIGNAL[self.signal])
        if self.direction not in DIRECTIONS:
            raise ValueError(f"direction must be one of {DIRECTIONS}")
        _check_int_axis("H", self.H, HOLDS)
        _check_int_axis("U", self.U, UNIVERSES)
        if self.weights not in WEIGHTS:
            raise ValueError(f"weights must be one of {WEIGHTS}")
        _check_int_axis("delay", self.delay, DELAYS)
        # CHOICE: the excluded combination is refused at construction, so that a cell that cannot exist is never built
        # and no later step can score it.
        if self.U == EXCLUDED_UNIVERSE and self.H == EXCLUDED_HOLD:
            raise ValueError(f"the combination U = {EXCLUDED_UNIVERSE} with H = {EXCLUDED_HOLD} is excluded")


def line_id(cell: AS1Cell) -> str:
    """`as1-<signal>-L<L>-<direction>-H<H>-U<U>-<weights>-d<delay>`, the only id function of AS1."""
    return f"as1-{cell.signal}-L{cell.L}-{cell.direction}-H{cell.H}-U{cell.U}-{cell.weights}-d{cell.delay}"


def _kept_in_order(signals: Sequence[str]) -> tuple[str, ...]:
    if isinstance(signals, str):
        raise ValueError("signals must be a sequence of signal names")
    names = list(signals)
    if any(name not in SIGNALS for name in names):
        raise ValueError(f"signal must be one of {SIGNALS}")
    if not names:
        raise ValueError("at least one signal is required")
    if len(set(names)) != len(names):
        raise ValueError("a signal is named twice")
    return tuple(name for name in SIGNALS if name in names)


def _pairs(kept: Sequence[str]) -> tuple[tuple[str, int], ...]:
    return tuple((signal, L) for signal in kept for L in LOOKBACKS_BY_SIGNAL[signal])


def expand_cells(signals: Sequence[str] = SIGNALS) -> tuple[AS1Cell, ...]:
    """The delay-0 cells of the given signals, in the order signal, L, direction, H, U, weights, less the excluded."""
    kept = _kept_in_order(signals)
    return tuple(
        AS1Cell(signal, L, direction, H, U, weights, 0)
        for signal in kept
        for L in LOOKBACKS_BY_SIGNAL[signal]
        for direction in DIRECTIONS
        for H in HOLDS
        for U in UNIVERSES
        for weights in WEIGHTS
        if not (U == EXCLUDED_UNIVERSE and H == EXCLUDED_HOLD)
    )


def trial_lines(signals: Sequence[str] = SIGNALS) -> tuple[AS1Cell, ...]:
    """The charged trial lines: every cell at delay 0, then the same cells at delay 1 in the same order."""
    base = expand_cells(signals)
    delayed = tuple(AS1Cell(c.signal, c.L, c.direction, c.H, c.U, c.weights, 1) for c in base)
    return (*base, *delayed)


def control_ids() -> tuple[str, ...]:
    """The nine controls: the equal-weight ids by universe (outer) and hold (inner) less the excluded one, then flat."""
    eqw = tuple(
        EQW_ID_FORM.format(H=H, U=U)
        for U in UNIVERSES
        for H in HOLDS
        if not (U == EXCLUDED_UNIVERSE and H == EXCLUDED_HOLD)
    )
    return (*eqw, BASELINE_FLAT_ID)


def registry_ids(signals: Sequence[str] = SIGNALS) -> tuple[str, ...]:
    """The ids the scan's registry must charge: every trial line (delay 0, then delay 1), the eight equal-weight
    controls and the flat baseline counted once. With all three signals 208 + 208 + 8 + 1 = 425."""
    return (*(line_id(cell) for cell in trial_lines(signals)), *control_ids())


# 6. The carrier, the stale lags and the warm-up


def carrier(cell: AS1Cell) -> book.Cell:
    """The `book.Cell` the engine runs the line with: signal `res`, S = 0, L the signal's own L, the other fields of the
    cell.

    The carrier's signal sets the stale lags only. No score of the carrier is ever computed or used (the cells part of
    the build proves that). It does not depend on the signal, so an `avol`, an `ats` and a `vret` cell with equal other
    fields have equal carriers. That is why no structure of AS1 is keyed by the id the engine gives a carrier: every key
    is the AS1 line id.
    """
    return book.Cell(CARRIER_SIGNAL, cell.L, 0, cell.direction, cell.H, cell.U, cell.weights, cell.delay)


def stale_lags(cell: AS1Cell) -> tuple[int, ...]:
    """The stale lags of a line as `book.stale_lags` returns them for its carrier (the engine adds its beta window)."""
    return book.stale_lags(carrier(cell))


def stale_lag_values(cell: AS1Cell) -> tuple[int, ...]:
    """The same lags written out independently: with k = L + H + delay + 1 + the reference window they are
    (k, k + L, k + 2 L) for L at most 30 and (k) for a longer window."""
    k = cell.L + cell.H + cell.delay + 1 + REFERENCE_WINDOW_DAYS
    if cell.L > STALE_LAG_MAX_WINDOW:
        return (k,)
    return tuple(k + step * cell.L for step in range(STALE_LAG_STEPS))


def warmup_days(cell: AS1Cell) -> int:
    """The days before the first scored day that a line needs: the longest stale lag, plus the window, plus the
    reference window, less one.

    The first scored day needs the L-day window and the reference window, so the first score row is at index
    L + reference window - 1, and the longest stale lag follows it. A declared bound: the preflight prints each cell's
    own start.
    """
    return max(stale_lags(cell)) + cell.L + REFERENCE_WINDOW_DAYS - 1


def _max_warmup() -> dict[str, int]:
    lines = trial_lines(SIGNALS)
    return {
        "delay0": max(warmup_days(cell) for cell in lines if cell.delay == 0),
        "delay1": max(warmup_days(cell) for cell in lines if cell.delay == 1),
    }


def _min_warmup() -> dict[str, int]:
    lines = trial_lines(SIGNALS)
    return {
        "delay0": min(warmup_days(cell) for cell in lines if cell.delay == 0),
        "delay1": min(warmup_days(cell) for cell in lines if cell.delay == 1),
    }


def _stale_lags_by_id(kept: Sequence[str]) -> dict[str, list[int]]:
    return {line_id(cell): list(stale_lags(cell)) for cell in trial_lines(kept)}


def _check_line_ids(kept: Sequence[str]) -> None:
    cells = trial_lines(kept)
    ids = [*(line_id(cell) for cell in cells), *control_ids()]
    if len(set(ids)) != len(ids):
        raise DeclarationError("the line ids of the trial lines and the controls are not distinct")
    # The one place that uses the engine's own id function: no line id may equal the id of a carrier.
    if {book.cell_id(carrier(cell)) for cell in cells} & set(ids):
        raise DeclarationError("a line id equals the id of a carrier")


# 7. The counts


def _generated_counts(kept: Sequence[str]) -> dict[str, int]:
    n_pairs = len(_pairs(kept))
    combinations = n_pairs * len(DIRECTIONS) * len(HOLDS) * len(UNIVERSES) * len(WEIGHTS)
    cells = len(expand_cells(kept))
    lines = len(trial_lines(kept))
    controls = len(control_ids())
    charged = lines + controls
    return {
        "pairs": n_pairs,
        "combinations": combinations,
        "excluded": combinations - cells,
        "cells": cells,
        "trialLines": lines,
        "controls": controls,
        "charged": charged,
        "planned": PLANNED_CHARGED,
        "unrun": PLANNED_CHARGED - charged,
    }


# 8. The verdict file of Stage 0


@dataclass(frozen=True)
class SignalVerdict:
    """The verdict of the input rule for one signal, as the verdict file holds it."""

    enters: bool
    reason: str | None
    first_month: str | None
    masked: tuple[str, ...]


@dataclass(frozen=True)
class InputRuleVerdict:
    """The Stage 0 verdict file, validated and re-derived from its own monthly table."""

    file_sha256: str
    coverage_sha256: str
    monthly_by_symbol_sha256: str
    classes_sha256: str
    signals: Mapping[str, SignalVerdict]


# CHOICE: the two hooks are written in this module with private names, because the matching hooks of the classes
# module are private there and cannot be imported.
def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise DeclarationError("a JSON object has a duplicate key")
        out[key] = value
    return out


def _reject_constant(name: str) -> Any:
    raise DeclarationError("a JSON file holds a constant that is not valid JSON")


def _parse_json(raw: bytes, what: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeclarationError(f"{what} is not valid JSON ({type(exc).__name__})") from exc


def _read_verified(path: str | Path, expected_sha256: str, what: str) -> tuple[str, Any]:
    """The file's bytes are read once and hashed, and refused before parsing when the hash is not the expected one."""
    _hex64(expected_sha256, f"the expected hash of {what}")
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise DeclarationError(f"{what} differs from the expected hash")
    return digest, _parse_json(raw, what)


def _expect_keys(value: object, keys: Sequence[str], what: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise DeclarationError(f"{what} must be an object with exactly the keys {list(keys)}")
    return value


def _count(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DeclarationError(f"{what} must be a non-negative integer")
    return value


def _month_name(value: object, what: str) -> str:
    if not isinstance(value, str) or value not in _stage0().MONTHS:
        raise DeclarationError(f"{what} must be a month of the 60 months of Stage 0")
    return value


def _parse_verdict(value: object, what: str) -> SignalVerdict:
    body = _expect_keys(value, _VERDICT_KEYS, what)
    enters, reason, first, masked = body["enters"], body["reason"], body["firstMonth"], body["masked"]
    if not isinstance(enters, bool):
        raise DeclarationError(f"{what}.enters must be a bool")
    if reason is not None and not isinstance(reason, str):
        raise DeclarationError(f"{what}.reason must be a string or null")
    first_month = None if first is None else _month_name(first, f"{what}.firstMonth")
    if not isinstance(masked, list):
        raise DeclarationError(f"{what}.masked must be a list")
    names = [_month_name(m, f"{what}.masked") for m in masked]
    if names != sorted(set(names)):
        raise DeclarationError(f"{what}.masked must list months in ascending order, once each")
    if enters:
        if reason is not None:
            raise DeclarationError(f"{what}: an entering signal has a reason")
        if first_month is None or first_month > _stage0().LATEST_FIRST_MONTH:
            raise DeclarationError(f"{what}: an entering signal needs a first month at or before the latest allowed")
    elif reason is None:
        raise DeclarationError(f"{what}: a leaving signal needs a reason")
    return SignalVerdict(enters, reason, first_month, tuple(names))


def _parse_monthly(value: object, keys: Sequence[str], what: str) -> list[dict[str, Any]]:
    months = _stage0().MONTHS
    if not isinstance(value, list) or len(value) != len(months):
        raise DeclarationError(f"{what}.monthly must be a list of {len(months)} rows")
    rows: list[dict[str, Any]] = []
    for row, month in zip(value, months, strict=True):
        body = _expect_keys(row, keys, f"{what}.monthly row")
        if body["month"] != month:
            raise DeclarationError(f"{what}.monthly months must equal the 60 months of Stage 0 in order")
        for key in keys[1:]:
            _count(body[key], f"{what}.monthly {key}")
        rows.append(body)
    return rows


def _check_monthly_relations(rows: Sequence[Mapping[str, Any]], what: str) -> None:
    """The three relations that hold by the construction of Stage 0's counts. A message names the relation and no
    value. CHOICE: the order is relation 1 over every row, then relation 2 over every row, then relation 3, and the
    first failing relation in that order is the refusal."""
    for row in rows:
        if any(row[key] > row["symbolsWithBars"] for key in _INPUT_COUNT_KEYS):
            raise DeclarationError(f"{what}: a monthly input count is above the symbols with bars")
    for row in rows:
        if row["avolInput"] != row["vretInput"]:
            raise DeclarationError(f"{what}: a monthly avolInput differs from vretInput")
    for row in rows:
        if row["atsInput"] > row["avolInput"]:
            raise DeclarationError(f"{what}: a monthly atsInput is above avolInput")


def _matches(rule: stage0.SignalRule, verdict: SignalVerdict) -> bool:
    return (
        rule.enters == verdict.enters
        and rule.reason == verdict.reason
        and rule.first_month == verdict.first_month
        and tuple(rule.masked) == verdict.masked
    )


def load_input_rule(path: str | Path, *, pins: Stage0Pins = STAGE0_PINS) -> InputRuleVerdict:
    """Read the Stage 0 verdict file `input_rule.json`, refusing it unless it is the pinned file and consistent.

    The bytes are hashed against `pins.input_rule_file` before parsing. After the structure is checked, the verdict is
    re-derived from the file's own monthly table with `stage0.apply_input_rule`, so a hand-edited verdict and a change
    of the Stage 0 rule are both caught.
    """
    what = "the input rule file"
    digest, data = _read_verified(path, pins.input_rule_file, what)
    body = _expect_keys(data, _INPUT_RULE_KEYS, what)
    if body["marking"] != _stage0().MARKING:
        raise DeclarationError(f"{what}: marking is not the Stage 0 marking")
    if body["schema"] != _stage0().SCHEMA:
        raise DeclarationError(f"{what}: schema is not the Stage 0 schema")
    inputs = _expect_keys(body["inputs"], _INPUT_RULE_INPUT_KEYS, f"{what}.inputs")
    for key in _INPUT_RULE_INPUT_KEYS:
        _hex64(inputs[key], f"{what}.inputs.{key}")
    for key, pinned in (
        ("coverageSha256", pins.coverage),
        ("monthlyBySymbolSha256", pins.monthly_by_symbol),
        ("classesSha256", pins.classes),
    ):
        if inputs[key] != pinned:
            raise DeclarationError(f"{what}: inputs.{key} differs from its pin")
    rows = _parse_monthly(body["monthly"], _INPUT_RULE_MONTH_KEYS, what)
    _check_monthly_relations(rows, what)
    signals_body = _expect_keys(body["signals"], _stage0().SIGNALS, f"{what}.signals")
    verdicts = {
        signal: _parse_verdict(signals_body[signal], f"{what}.signals.{signal}") for signal in _stage0().SIGNALS
    }
    counts = [
        _stage0().MonthCounts(
            row["month"],
            row["symbolsWithBars"],
            {"avol": row["avolInput"], "ats": row["atsInput"], "vret": row["vretInput"]},
        )
        for row in rows
    ]
    derived = _stage0().apply_input_rule(counts)
    for signal in _stage0().SIGNALS:
        if not _matches(derived[signal], verdicts[signal]):
            raise DeclarationError(f"{what}: the verdict of {signal} differs from its own monthly table")
    return InputRuleVerdict(
        file_sha256=digest,
        coverage_sha256=inputs["coverageSha256"],
        monthly_by_symbol_sha256=inputs["monthlyBySymbolSha256"],
        classes_sha256=inputs["classesSha256"],
        signals=MappingProxyType(verdicts),
    )


# 9. Combining


def derive_kept(rule: InputRuleVerdict) -> tuple[str, ...]:
    """The signals that enter Stage 1, in `SIGNALS` order. When none enters, AS1 is closed unrun and no declaration
    exists."""
    kept = tuple(signal for signal in SIGNALS if rule.signals[signal].enters)
    if not kept:
        raise DeclarationError("AS1 is closed unrun: no signal enters Stage 1")
    return kept


def effective_windows(rule: InputRuleVerdict) -> dict[str, tuple[str, tuple[str, ...]]]:
    """For each kept signal its first month and masked months, taken from the Stage 0 verdict of that signal and
    nowhere else."""
    out: dict[str, tuple[str, tuple[str, ...]]] = {}
    for signal in derive_kept(rule):
        verdict = rule.signals[signal]
        if verdict.first_month is None:
            raise DeclarationError(f"the signal {signal} enters without a first month")
        out[signal] = (verdict.first_month, verdict.masked)
    return out


# 10. The declaration


def parameters() -> dict[str, Any]:
    """The values the study uses, read at call time. A `book` name that is absent or not an integer is refused."""
    out: dict[str, Any] = {}
    for key, name in BOOK_PARAMETER_NAMES:
        value = getattr(book, name, None)
        if isinstance(value, bool) or not isinstance(value, int):
            raise DeclarationError(f"book.{name} is absent or not an integer")
        out[key] = value
    out.update(
        {
            "fee": FEE,
            "tailBps": TAIL_BPS,
            "viewTailBps": list(VIEW_TAIL_BPS),
            "nullResamples": NULL_RESAMPLES,
            "signDraws": SIGN_DRAWS,
            "nullMeanBlock": NULL_MEAN_BLOCK,
            "controlIdForm": EQW_ID_FORM,
            "staleLagMaxWindow": STALE_LAG_MAX_WINDOW,
            "staleLagSteps": STALE_LAG_STEPS,
            "referenceWindowDays": REFERENCE_WINDOW_DAYS,
            "maxWarmupDays": _max_warmup(),
            "minWarmupDays": _min_warmup(),
            "inputRule": {
                "barDaysMin": _stage0().BAR_DAYS_MIN,
                "maxUnusableDays": _stage0().MAX_UNUSABLE_DAYS,
                "minSymbols": _stage0().MIN_SYMBOLS,
                "sharePercent": _stage0().SHARE_PERCENT,
                "latestFirstMonth": _stage0().LATEST_FIRST_MONTH,
            },
            "plannedKey": PLANNED_KEY,
            "plannedCharged": PLANNED_CHARGED,
        }
    )
    return out


def _verdict_mapping(verdict: SignalVerdict) -> dict[str, Any]:
    return {
        "enters": verdict.enters,
        "reason": verdict.reason,
        "firstMonth": verdict.first_month,
        "masked": list(verdict.masked),
    }


@dataclass(frozen=True, eq=False)
class Declaration:
    """The declaration: the axes (constants of this module), counts, seeds, the verdict of Stage 0, the exclusion
    record, the fingerprints and the code digest.

    `fingerprints` maps a pull name to the sha256 of that pull's `SHA256SUMS`. `code_digest` is a sha256 given in, not
    computed here. Construction refuses a seed or a count that differs from the constants and the generator, a kept set
    that differs from the verdict or is not all three signals, files made with another classes file, a missing or
    unexpected fingerprint and an `um-1d` fingerprint that is not the pinned pull.
    """

    module_seed: int
    sign_seed: int
    calibration_seed: int
    kept: tuple[str, ...]
    counts: Mapping[str, int]
    input_rule: InputRuleVerdict
    classes_sha256: str
    exchange_info_sha256: str
    constants_source: str
    constants_source_sha256: str
    fingerprints: Mapping[str, str]
    code_digest: str

    def __post_init__(self) -> None:
        for name, value, expected in (
            ("module_seed", self.module_seed, MODULE_SEED),
            ("sign_seed", self.sign_seed, SIGN_SEED),
            ("calibration_seed", self.calibration_seed, CALIBRATION_SEED),
        ):
            if type(value) is not int or value != expected:
                raise DeclarationError(f"{name} differs from the declared seed")
        # The tuple is built from the current module globals, never from the import-time `OWN_SEEDS`.
        own = (
            CALIBRATION_SEED,
            MODULE_SEED,
            SIGN_SEED,
            CALIBRATION_TIMING_SEED,
            STUDY_TIMING_SEED,
            VIEW_SEED,
            TRIAL_SEED,
        )
        if len(set(own)) != len(own) or any(seed_is_reserved(seed) for seed in own):
            raise DeclarationError("a seed of the declaration is also a seed in use or repeats another own seed")
        if REFERENCE_WINDOW_DAYS != book.BETA_DAYS:
            raise DeclarationError("the reference window differs from the beta window of the engine")
        if not isinstance(self.input_rule, InputRuleVerdict):
            raise DeclarationError("the verdict must be a loaded verdict file")
        for name in ("file_sha256", "coverage_sha256", "monthly_by_symbol_sha256", "classes_sha256"):
            _hex64(getattr(self.input_rule, name), f"input_rule.{name}")
        if tuple(self.kept) != derive_kept(self.input_rule):
            raise DeclarationError("kept differs from the signals the verdict lets enter")
        if tuple(self.kept) != SIGNALS:
            raise DeclarationError("AS1 needs all three signals to enter Stage 1")
        effective_windows(self.input_rule)
        kept = tuple(self.kept)
        if any(type(value) is not int for value in dict(self.counts).values()):
            raise DeclarationError("counts must be integers")
        if dict(self.counts) != dict(COUNTS):
            raise DeclarationError("counts differ from the declared counts")
        if _generated_counts(kept) != dict(self.counts):
            raise DeclarationError("the grid generator disagrees with the declared counts")
        _check_line_ids(kept)
        _hex64(self.classes_sha256, "classes_sha256")
        _hex64(self.exchange_info_sha256, "exchange_info_sha256")
        _hex64(self.constants_source_sha256, "constants_source_sha256")
        _hex64(self.code_digest, "code_digest")
        if self.classes_sha256 != self.input_rule.classes_sha256:
            raise DeclarationError("classes_sha256 differs from the classes file of the verdict file")
        if self.constants_source != CONSTANTS_SOURCE:
            raise DeclarationError("constants_source differs from the committed source")
        missing = [n for n in FINGERPRINT_NAMES if n not in self.fingerprints]
        if missing:
            raise DeclarationError(f"missing fingerprints {missing}")
        extra = sorted(set(self.fingerprints) - set(FINGERPRINT_NAMES))
        if extra:
            raise DeclarationError(f"unexpected fingerprints {extra}")
        for name in FINGERPRINT_NAMES:
            _hex64(self.fingerprints[name], f"fingerprint {name}")
        if self.fingerprints["um-1d"] != UM_1D_FINGERPRINT:
            raise DeclarationError("the um-1d fingerprint is not the pinned pull")
        object.__setattr__(self, "kept", kept)
        object.__setattr__(self, "counts", MappingProxyType(dict(self.counts)))
        object.__setattr__(self, "fingerprints", MappingProxyType(dict(self.fingerprints)))

    def as_mapping(self) -> dict[str, Any]:
        """Everything that is hashed, as plain JSON types."""
        rule = self.input_rule
        windows = effective_windows(rule)
        return {
            "study": STUDY_ID,
            "label": LABEL,
            "axes": {
                "signals": list(SIGNALS),
                "keptSignals": list(self.kept),
                "lookbacksBySignal": {signal: list(LOOKBACKS_BY_SIGNAL[signal]) for signal in SIGNALS},
                "directions": list(DIRECTIONS),
                "holds": list(HOLDS),
                "universes": list(UNIVERSES),
                "weights": list(WEIGHTS),
                "delays": list(DELAYS),
                "excluded": {"universe": EXCLUDED_UNIVERSE, "hold": EXCLUDED_HOLD},
                "carrierSignal": CARRIER_SIGNAL,
                "baselineFlatId": BASELINE_FLAT_ID,
                "eqwIdForm": EQW_ID_FORM,
                "idForm": ID_FORM,
                "pairs": [[signal, L] for signal, L in _pairs(self.kept)],
                "controls": list(control_ids()),
            },
            "counts": dict(self.counts),
            "staleLags": _stale_lags_by_id(self.kept),
            "parameters": parameters(),
            "seeds": {
                "module": self.module_seed,
                "sign": self.sign_seed,
                "calibration": self.calibration_seed,
            },
            "inputRule": {
                "schema": _stage0().SCHEMA,
                "fileSha256": rule.file_sha256,
                "coverageSha256": rule.coverage_sha256,
                "monthlyBySymbolSha256": rule.monthly_by_symbol_sha256,
                "classesSha256": rule.classes_sha256,
                "signals": {signal: _verdict_mapping(rule.signals[signal]) for signal in _stage0().SIGNALS},
            },
            "effective": {
                signal: {"firstMonth": first, "masked": list(masked)} for signal, (first, masked) in windows.items()
            },
            "exclusion": {
                "handExcluded": list(HAND_EXCLUDED),
                "classesSha256": self.classes_sha256,
                "exchangeInfoSha256": self.exchange_info_sha256,
                "constantsSource": self.constants_source,
                "constantsSourceSha256": self.constants_source_sha256,
            },
            "fingerprints": dict(self.fingerprints),
            "record": {"studyBriefSha256": BRIEF_SHA256},
            "codeDigest": self.code_digest,
        }


def build_declaration(
    classes: Classes,
    rule: InputRuleVerdict,
    fingerprints: Mapping[str, str],
    code_digest: str,
    *,
    pins: Stage0Pins = STAGE0_PINS,
) -> Declaration:
    """The declaration for a classes file, the verdict, the pulls' fingerprints and the module's code digest.

    It refuses a classes file whose hash is not `pins.classes`, and a verdict that does not let all three signals
    enter. `code_digest` is given in, not computed here: the lead computes `calibrate_x1.code_digest()` at the run
    commit and passes it in, so the digest covers this module. The study module must rebuild the declaration at run
    time (re-read the classes file and `input_rule.json` by its pin, pass `calibrate_x1.code_digest()` computed in the
    run) and refuse the run unless `declaration_hash` equals the declared hash. This module does not build that check.
    """
    if classes.file_sha256 != pins.classes:
        raise DeclarationError("the classes file differs from the pinned classes file")
    kept = derive_kept(rule)
    if kept != SIGNALS:
        raise DeclarationError("AS1 needs all three signals to enter Stage 1")
    return Declaration(
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        calibration_seed=CALIBRATION_SEED,
        kept=kept,
        counts=COUNTS,
        input_rule=rule,
        classes_sha256=classes.file_sha256,
        exchange_info_sha256=classes.exchange_info_sha256,
        constants_source=classes.constants_source,
        constants_source_sha256=classes.constants_source_sha256,
        fingerprints=dict(fingerprints),
        code_digest=code_digest,
    )


def declaration_json(declaration: Declaration) -> str:
    """The canonical JSON: sorted keys, no spaces, `allow_nan=False`."""
    return json.dumps(declaration.as_mapping(), sort_keys=True, separators=(",", ":"), allow_nan=False)


def declaration_hash(declaration: Declaration) -> str:
    """The sha256 of `declaration_json`."""
    return hashlib.sha256(declaration_json(declaration).encode("utf-8")).hexdigest()


# 11. Reading a declaration back


def read_declaration(path: str | Path, expected_sha256: str) -> dict[str, Any]:
    """Read a declaration file, refusing it before parsing unless its sha256 is `expected_sha256`."""
    what = "the declaration file"
    _, data = _read_verified(path, expected_sha256, what)
    body = _expect_keys(data, _DECLARATION_KEYS, what)
    if body["study"] != STUDY_ID:
        raise DeclarationError(f"{what}: study is not {STUDY_ID}")
    return body


def declared_kept(mapping: Mapping[str, Any]) -> tuple[str, ...]:
    """The kept signals of a read declaration: `axes.keptSignals`, non-empty, names of `SIGNALS` in `SIGNALS` order."""
    axes = mapping.get("axes") if isinstance(mapping, Mapping) else None
    kept = axes.get("keptSignals") if isinstance(axes, Mapping) else None
    if not isinstance(kept, (list, tuple)) or not kept:
        raise DeclarationError("axes.keptSignals must be a non-empty list")
    if any(not isinstance(name, str) or name not in SIGNALS for name in kept):
        raise DeclarationError(f"axes.keptSignals must name signals of {SIGNALS}")
    if list(kept) != [name for name in SIGNALS if name in kept]:
        raise DeclarationError("axes.keptSignals must list each signal once, in the order of the signals")
    return tuple(kept)


def declared_windows(mapping: Mapping[str, Any]) -> dict[str, tuple[str, tuple[str, ...]]]:
    """The window of each kept signal of a read declaration: its first month and its masked months."""
    kept = declared_kept(mapping)
    effective = mapping.get("effective")
    if not isinstance(effective, Mapping) or set(effective) != set(kept):
        raise DeclarationError("effective must have exactly the kept signals")
    out: dict[str, tuple[str, tuple[str, ...]]] = {}
    for signal in kept:
        entry = _expect_keys(effective[signal], ("firstMonth", "masked"), f"effective.{signal}")
        first = _month_name(entry["firstMonth"], f"effective.{signal}.firstMonth")
        if first > _stage0().LATEST_FIRST_MONTH:
            raise DeclarationError(f"effective.{signal}.firstMonth is later than the latest allowed first month")
        masked = entry["masked"]
        if not isinstance(masked, list):
            raise DeclarationError(f"effective.{signal}.masked must be a list")
        names = [_month_name(m, f"effective.{signal}.masked") for m in masked]
        if names != sorted(set(names)) or any(m >= first for m in names):
            raise DeclarationError(f"effective.{signal}.masked must be ascending months below the first month")
        out[signal] = (first, tuple(names))
    return out


# 12. Command line


def _parse_fingerprints(items: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        name, sep, value = item.partition("=")
        if not sep or not name:
            raise DeclarationError("--fingerprint must read NAME=HEX")
        if name in out:
            raise DeclarationError(f"fingerprint {name} given twice")
        out[name] = value
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.as1_declaration")
    parser.add_argument("--classes", required=True)
    parser.add_argument("--input-rule", required=True)
    parser.add_argument("--fingerprint", action="append", default=[], metavar="NAME=HEX")
    # CHOICE: the module's code digest is a required option, because the brief makes it a field "given in".
    parser.add_argument("--code-digest", required=True)
    parser.add_argument("--out", required=True)
    # CHOICE: optional, because the hash of the constants source is already in the classes file. When given, the file's
    # sha256 must equal the classes file's `constantsSourceSha256` (as the declarations of X1, C1m and XS2 do).
    parser.add_argument("--constants-source", default=None, metavar="PATH")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        classes = load_classes(args.classes)
        if args.constants_source is not None:
            source_hash = hashlib.sha256(Path(args.constants_source).read_bytes()).hexdigest()
            if source_hash != classes.constants_source_sha256:
                raise DeclarationError("the constants source differs from the one the classes file was made with")
        rule = load_input_rule(args.input_rule)
        declaration = build_declaration(classes, rule, _parse_fingerprints(args.fingerprint), args.code_digest)
        text = declaration_json(declaration)
        windows = effective_windows(rule)
        # CHOICE: the declaration file is created exclusively and only after the declaration is built and serialised,
        # so a refusal leaves none and an existing file is never overwritten.
        with Path(args.out).open("x", encoding="utf-8", newline="") as handle:
            handle.write(text)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    counts = declaration.counts
    written = hashlib.sha256(text.encode("utf-8")).hexdigest()
    lines = [f"sha256 {written}", f"signals {','.join(declaration.kept)}"]
    lines += [f"first_month {signal} {windows[signal][0]}" for signal in declaration.kept]
    lines += [f"masked_months {signal} {len(windows[signal][1])}" for signal in declaration.kept]
    lines += [
        f"pairs {counts['pairs']}",
        f"cells {counts['cells']}",
        f"trial_lines {counts['trialLines']}",
        f"controls {counts['controls']}",
        f"charged {counts['charged']}",
        f"planned {counts['planned']}",
        f"unrun {counts['unrun']}",
    ]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
