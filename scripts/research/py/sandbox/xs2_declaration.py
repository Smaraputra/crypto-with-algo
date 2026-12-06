"""The declaration and the grid generator of study XS2. SANDBOX, exploration, no claim.

The axes are the constants of the grid of the study brief (`briefs/XS2-flow-activity-draft4.md`). One JSON holds them
with the counts, the three hashed seeds, the stale lags of every trial line, the outcome of the Stage 0 input rule and
of the return-free price test of `clv`, the exclusion record, the two pull fingerprints and the code digest, and its
sha256 is written into the handover before anything is scored. Nothing here scores a cell or reads a bar, a funding
settlement or a price: the module reads three small JSON files (the classes file and two return-free verdict files)
and nothing else.

    python -m sandbox.xs2_declaration --classes FILE --input-rule FILE --price-test FILE --price-test-sha256 HEX
        --fingerprint NAME=HEX ... --code-digest HEX --out FILE [--constants-source PATH]

The hash also covers the `parameters` block: the values the study uses (the book's candidate floor and null settings,
the fee and tails, the rule constants of Stage 0), so that changing any of them changes the hash.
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

from sandbox import book
from sandbox.x1_universe import CONSTANTS_SOURCE, HAND_EXCLUDED, Classes, load_classes

if TYPE_CHECKING:
    from sandbox.checks import xs2_flow_coverage as stage0


def _stage0() -> Any:
    """Stage 0's module (`sandbox.checks.xs2_flow_coverage`), imported on use and not at the top of this module.

    That module imports `sandbox.scan` (through `sandbox.checks.c1m_coverage`, for the gaps and flags of the funding
    data), and the scan imports this module for the cells of its registry. Imported at the top, the three modules
    form a cycle and none of them can be imported. Every use of Stage 0 here is inside a function.
    """
    return importlib.import_module("sandbox.checks.xs2_flow_coverage")


# 1. The grid constants

STUDY_ID = "xs2-flow-activity"
LABEL = "SANDBOX, exploration, no claim"
SIGNALS = ("tbi", "clv")
LOOKBACKS = (1, 3, 7, 14, 30)
DIRECTIONS = ("mom", "rev")
HOLDS = (1, 7, 28)
UNIVERSES = (30, 50, 100)
WEIGHTS = ("q5",)
DELAYS = (0, 1)
# A cell with U = 100 and H = 1 does not exist.
EXCLUDED_UNIVERSE = 100
EXCLUDED_HOLD = 1

# The carrier cell of the engine: `book.Cell` refuses every signal name but its own four, so an XS2 line runs as a cell
# of signal `placebo` with XS2's own score matrix.
CARRIER_SIGNAL = "placebo"
# Every L is at most 30, so every line has three lags.
STALE_LAG_STEPS = 3
STALE_LAG_MAX_WINDOW = 30

BASELINE_FLAT_ID = "xs2-baseline-flat"
EQW_ID_FORM = "xs2-eqw-H{H}-U{U}"
ID_FORM = "xs2-<signal>-L<L>-<direction>-H<H>-U<U>-<weights>-d<delay>"

# The three seeds that are hashed (study brief, "The book", seeds paragraph).
CALIBRATION_SEED = 20270111
MODULE_SEED = 20270112
SIGN_SEED = 20270113
# Named here for the later calibration and trial parts, checked for collision, not hashed (ruling A43).
TIMING_SEED = 20270114
TRIAL_SEED = 60341

# The planned count held in `PLANNED_BRIEFS["xs2_flow_activity"]`, never lowered (ruling A12).
PLANNED_KEY = "xs2_flow_activity"
PLANNED_CHARGED = 329

# CHOICE: every seed the study brief lists as taken or in use. This is a superset of `c1m_declaration.SEEDS_IN_USE`
# (which lacks 20261201, 20261209 and the C1m seeds 20261211 to 20261213). The refusal is the same: a seed of the
# declaration that is in the tuple. The K1 entries (20270125 to 20270129, 60351, 60353) are fixed in K1 brief draft 8
# (`briefs/K1-combinations-draft8.md`): calibration 20270125, module 20270126, sign 20270127, calibration timing
# 20270128, the C1m part's registered seed 20270129, trial seeds 60351 (X1 part) and 60353 (C1m part). The same brief
# names the study timing seeds 515153 and 515154 (ruling A57 and the gate's edit B3), which are in the tuple too.
SEEDS_IN_USE = (
    *range(20261201, 20261214),
    20261220,
    20261221,
    20261222,
    20261230,
    515151,
    515152,
    515153,
    515154,
    515160,
    515161,
    5150707,
    424242,
    20260904,
    777,
    778,
    779,
    60331,
    *range(20270125, 20270130),
    60351,
    60353,
)

# 2. The values the study uses, hashed with the declaration

# The fee and the tail are the defaults of `book.cost_of_side` (a test pins that), the rest is the value of X1's and
# C1m's declarations.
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

# The schema of the verdict file of the clv price test (written by build part 32c).
PRICE_TEST_SCHEMA = "xs2-clv-price-test-1"

# The counts of "Counts and arithmetic" by kept signals. With p pairs: combinations 18 p, excluded 2 p, cells 16 p,
# trial lines 32 p, controls 9, charged 32 p + 9. `Declaration` refuses unless the counts equal the row AND the counts
# the generator produces.
COUNTS_BY_KEPT: Mapping[tuple[str, ...], Mapping[str, int]] = MappingProxyType(
    {
        ("tbi", "clv"): MappingProxyType(
            {
                "pairs": 10,
                "combinations": 180,
                "excluded": 20,
                "cells": 160,
                "trialLines": 320,
                "controls": 9,
                "charged": 329,
                "planned": 329,
                "unrun": 0,
            }
        ),
        ("clv",): MappingProxyType(
            {
                "pairs": 5,
                "combinations": 90,
                "excluded": 10,
                "cells": 80,
                "trialLines": 160,
                "controls": 9,
                "charged": 169,
                "planned": 329,
                "unrun": 160,
            }
        ),
        ("tbi",): MappingProxyType(
            {
                "pairs": 5,
                "combinations": 90,
                "excluded": 10,
                "cells": 80,
                "trialLines": 160,
                "controls": 9,
                "charged": 169,
                "planned": 329,
                "unrun": 160,
            }
        ),
    }
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_INPUT_RULE_KEYS = ("marking", "schema", "inputs", "field9", "monthly", "signals")
_INPUT_RULE_INPUT_KEYS = ("monthlyBySymbolSha256", "coverageSha256", "classesSha256")
_FIELD9_KEYS = ("notConfirming", "barRows", "confirmed")
_INPUT_RULE_MONTH_KEYS = ("month", "symbolsWithBars", "tbiInput", "clvInput")
_PRICE_KEYS = ("marking", "schema", "inputs", "counts", "monthly", "verdict")
_PRICE_INPUT_KEYS = ("barsFingerprint", "classesSha256")
_PRICE_COUNT_KEYS = (
    "includedSymbols",
    "symbolsWithAnyBar",
    "barDays",
    "closeOutsideRange",
    "flatRangeDays",
    "symbolsWithAnyOutside",
)
_PRICE_MONTH_KEYS = ("month", "symbolsWithBars", "clvInput")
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
    "priceTest",
    "effective",
    "exclusion",
    "fingerprints",
    "codeDigest",
)

__all__ = [
    "BASELINE_FLAT_ID",
    "BOOK_PARAMETER_NAMES",
    "CALIBRATION_SEED",
    "CARRIER_SIGNAL",
    "COUNTS_BY_KEPT",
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
    "LOOKBACKS",
    "MODULE_SEED",
    "NULL_MEAN_BLOCK",
    "NULL_RESAMPLES",
    "PLANNED_CHARGED",
    "PLANNED_KEY",
    "PRICE_TEST_SCHEMA",
    "SEEDS_IN_USE",
    "SIGNALS",
    "SIGN_DRAWS",
    "SIGN_SEED",
    "STALE_LAG_MAX_WINDOW",
    "STALE_LAG_STEPS",
    "STAGE0_PINS",
    "STUDY_ID",
    "TAIL_BPS",
    "TIMING_SEED",
    "TRIAL_SEED",
    "UNIVERSES",
    "VIEW_TAIL_BPS",
    "WEIGHTS",
    "Declaration",
    "DeclarationError",
    "InputRuleVerdict",
    "PriceTestVerdict",
    "SignalVerdict",
    "Stage0Pins",
    "XS2Cell",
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
    "load_price_test",
    "main",
    "parameters",
    "read_declaration",
    "registry_ids",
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


# 3. The pinned hashes of Stage 0 (ruling A39)


@dataclass(frozen=True)
class Stage0Pins:
    """The four hashes of ruling A39: the verdict file of Stage 0 and the three files its `inputs` block names.

    They are copied from the text of the ruling and never checked against a file by this module.
    """

    input_rule_file: str
    coverage: str
    monthly_by_symbol: str
    classes: str

    def __post_init__(self) -> None:
        for name in ("input_rule_file", "coverage", "monthly_by_symbol", "classes"):
            _hex64(getattr(self, name), f"pin {name}")


STAGE0_PINS = Stage0Pins(
    input_rule_file="edb015c9bda3c559022f86990fad9806331979bd2ec140b13a94d66eaa673dc4",
    coverage="3fcf31d2540230890500d8317bccc2edbb58a92a3666819449bc477f400cd883",
    monthly_by_symbol="f9631ad302e2674af54a8034d1b766d1da69e4c92d98ed5a09caecd032552ec9",
    classes="99bc64f1ec0148080ab1e91a7045d0c1b1340ff4bb4b6f43d6c8b0c7cbf993f8",
)


# 4. The cells, ids, lines and controls


def _check_int_axis(name: str, value: object, axis: Sequence[int]) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value not in axis:
        raise ValueError(f"{name} must be one of {tuple(axis)}")


@dataclass(frozen=True)
class XS2Cell:
    """One cell (or, with `delay` 1, one delayed line) of the XS2 grid on the signal `signal`."""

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
        _check_int_axis("L", self.L, LOOKBACKS)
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


def line_id(cell: XS2Cell) -> str:
    """`xs2-<signal>-L<L>-<direction>-H<H>-U<U>-<weights>-d<delay>`, the only id function of XS2 (ruling A45)."""
    return f"xs2-{cell.signal}-L{cell.L}-{cell.direction}-H{cell.H}-U{cell.U}-{cell.weights}-d{cell.delay}"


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
    return tuple((signal, L) for signal in kept for L in LOOKBACKS)


def expand_cells(signals: Sequence[str] = SIGNALS) -> tuple[XS2Cell, ...]:
    """The delay-0 cells of the given signals, in the order signal, L, direction, H, U, weights, less the excluded."""
    kept = _kept_in_order(signals)
    return tuple(
        XS2Cell(signal, L, direction, H, U, weights, 0)
        for signal in kept
        for L in LOOKBACKS
        for direction in DIRECTIONS
        for H in HOLDS
        for U in UNIVERSES
        for weights in WEIGHTS
        if not (U == EXCLUDED_UNIVERSE and H == EXCLUDED_HOLD)
    )


def trial_lines(signals: Sequence[str] = SIGNALS) -> tuple[XS2Cell, ...]:
    """The charged trial lines: every cell at delay 0, then the same cells at delay 1 in the same order."""
    base = expand_cells(signals)
    delayed = tuple(XS2Cell(c.signal, c.L, c.direction, c.H, c.U, c.weights, 1) for c in base)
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
    controls and the flat baseline counted once. With both signals 160 + 160 + 8 + 1 = 329."""
    return (*(line_id(cell) for cell in trial_lines(signals)), *control_ids())


# 5. The carrier and the stale lags


def carrier(cell: XS2Cell) -> book.Cell:
    """The `book.Cell` the engine runs the line with: signal `placebo`, S = 0, the other fields of the cell.

    It does not depend on the signal, so a `tbi` and a `clv` cell with equal other fields have equal carriers. That is
    why no structure of XS2 is keyed by the carrier's id: every key is the XS2 line id.
    """
    return book.Cell(CARRIER_SIGNAL, cell.L, 0, cell.direction, cell.H, cell.U, cell.weights, cell.delay)


def stale_lags(cell: XS2Cell) -> tuple[int, ...]:
    """The stale lags of a line as `book.stale_lags` returns them for its carrier."""
    return book.stale_lags(carrier(cell))


def stale_lag_values(cell: XS2Cell) -> tuple[int, ...]:
    """The same lags written out independently: with k = L + H + delay + 1 they are (k, k + L, k + 2 L) for L at most 30
    and (k) for a longer window."""
    k = cell.L + cell.H + cell.delay + 1
    if cell.L > STALE_LAG_MAX_WINDOW:
        return (k,)
    return tuple(k + step * cell.L for step in range(STALE_LAG_STEPS))


def warmup_days(cell: XS2Cell) -> int:
    """The days before the first scored day that a line needs: the longest stale lag plus the window less one."""
    return max(stale_lags(cell)) + cell.L - 1


def _max_warmup() -> dict[str, int]:
    lines = trial_lines(SIGNALS)
    return {
        "delay0": max(warmup_days(cell) for cell in lines if cell.delay == 0),
        "delay1": max(warmup_days(cell) for cell in lines if cell.delay == 1),
    }


def _stale_lags_by_id(kept: Sequence[str]) -> dict[str, list[int]]:
    return {line_id(cell): list(stale_lags(cell)) for cell in trial_lines(kept)}


def _check_line_ids(kept: Sequence[str]) -> None:
    cells = trial_lines(kept)
    ids = [*(line_id(cell) for cell in cells), *control_ids()]
    if len(set(ids)) != len(ids):
        raise DeclarationError("the line ids of the trial lines and the controls are not distinct")
    # The one place that uses the carrier's own id function: no line id may equal one.
    if {book.cell_id(carrier(cell)) for cell in cells} & set(ids):
        raise DeclarationError("a line id equals the id of a carrier")


# 6. The counts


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


# 7. The two verdict files


@dataclass(frozen=True)
class SignalVerdict:
    """The verdict of the input rule for one signal, as a verdict file holds it."""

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
    not_confirming: int
    bar_rows: int
    confirmed: bool
    signals: Mapping[str, SignalVerdict]


@dataclass(frozen=True)
class PriceTestVerdict:
    """The verdict file of the clv price test, validated and re-derived from its own monthly table."""

    file_sha256: str
    bars_fingerprint: str
    classes_sha256: str
    counts: Mapping[str, int]
    monthly: tuple[tuple[str, int, int], ...]
    verdict: SignalVerdict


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
    field9 = _expect_keys(body["field9"], _FIELD9_KEYS, f"{what}.field9")
    not_confirming = _count(field9["notConfirming"], f"{what}.field9.notConfirming")
    bar_rows = _count(field9["barRows"], f"{what}.field9.barRows")
    if not isinstance(field9["confirmed"], bool):
        raise DeclarationError(f"{what}.field9.confirmed must be a bool")
    rows = _parse_monthly(body["monthly"], _INPUT_RULE_MONTH_KEYS, what)
    for row in rows:
        if row["tbiInput"] > row["symbolsWithBars"] or row["clvInput"] > row["symbolsWithBars"]:
            raise DeclarationError(f"{what}: a monthly input count is above the symbols with bars")
    signals_body = _expect_keys(body["signals"], _stage0().SIGNALS, f"{what}.signals")
    verdicts = {
        signal: _parse_verdict(signals_body[signal], f"{what}.signals.{signal}") for signal in _stage0().SIGNALS
    }
    counts = [
        _stage0().MonthCounts(row["month"], row["symbolsWithBars"], {"tbi": row["tbiInput"], "clv": row["clvInput"]})
        for row in rows
    ]
    derived = _stage0().apply_input_rule(counts, not_confirming, bar_rows)
    for signal in _stage0().SIGNALS:
        if not _matches(derived[signal], verdicts[signal]):
            raise DeclarationError(f"{what}: the verdict of {signal} differs from its own monthly table")
    if field9["confirmed"] != _stage0().field9_confirmed(not_confirming, bar_rows):
        raise DeclarationError(f"{what}: field9.confirmed differs from its own counts")
    return InputRuleVerdict(
        file_sha256=digest,
        coverage_sha256=inputs["coverageSha256"],
        monthly_by_symbol_sha256=inputs["monthlyBySymbolSha256"],
        classes_sha256=inputs["classesSha256"],
        not_confirming=not_confirming,
        bar_rows=bar_rows,
        confirmed=field9["confirmed"],
        signals=MappingProxyType(verdicts),
    )


def load_price_test(path: str | Path, expected_sha256: str) -> PriceTestVerdict:
    """Read the verdict file of the clv price test, refusing it unless its hash is `expected_sha256` and it is sound.

    The expected hash is given in because the file is written by build part 32c after this module is built. The
    verdict is re-derived from the file's own monthly table: `stage0.apply_input_rule` with the `clv` input in both
    signal slots and the filler field 9 counts (0, 1), which do not touch the `clv` outcome.
    """
    what = "the price test file"
    digest, data = _read_verified(path, expected_sha256, what)
    body = _expect_keys(data, _PRICE_KEYS, what)
    if body["marking"] != _stage0().MARKING:
        raise DeclarationError(f"{what}: marking is not the Stage 0 marking")
    if body["schema"] != PRICE_TEST_SCHEMA:
        raise DeclarationError(f"{what}: schema is not the price test schema")
    inputs = _expect_keys(body["inputs"], _PRICE_INPUT_KEYS, f"{what}.inputs")
    bars_fingerprint = _hex64(inputs["barsFingerprint"], f"{what}.inputs.barsFingerprint")
    classes_sha256 = _hex64(inputs["classesSha256"], f"{what}.inputs.classesSha256")
    counts_body = _expect_keys(body["counts"], _PRICE_COUNT_KEYS, f"{what}.counts")
    counts = {key: _count(counts_body[key], f"{what}.counts.{key}") for key in _PRICE_COUNT_KEYS}
    rows = _parse_monthly(body["monthly"], _PRICE_MONTH_KEYS, what)
    for row in rows:
        if row["clvInput"] > row["symbolsWithBars"]:
            raise DeclarationError(f"{what}: a monthly input count is above the symbols with bars")
    # The relations that hold by the construction of part 32c's counts (ruling A72). A message names the relation, never
    # a value of the file.
    if counts["symbolsWithAnyOutside"] > counts["symbolsWithAnyBar"]:
        raise DeclarationError(f"{what}: counts.symbolsWithAnyOutside must not be above counts.symbolsWithAnyBar")
    if counts["symbolsWithAnyBar"] > counts["includedSymbols"]:
        raise DeclarationError(f"{what}: counts.symbolsWithAnyBar must not be above counts.includedSymbols")
    if counts["closeOutsideRange"] + counts["flatRangeDays"] > counts["barDays"]:
        raise DeclarationError(f"{what}: counts.closeOutsideRange plus counts.flatRangeDays must not be above barDays")
    if (counts["symbolsWithAnyOutside"] == 0) != (counts["closeOutsideRange"] == 0):
        raise DeclarationError(
            f"{what}: counts.symbolsWithAnyOutside and counts.closeOutsideRange must be zero together"
        )
    if any(row["symbolsWithBars"] > counts["symbolsWithAnyBar"] for row in rows):
        raise DeclarationError(f"{what}: a monthly symbolsWithBars must not be above counts.symbolsWithAnyBar")
    verdict = _parse_verdict(body["verdict"], f"{what}.verdict")
    month_counts = [
        _stage0().MonthCounts(row["month"], row["symbolsWithBars"], {"tbi": row["clvInput"], "clv": row["clvInput"]})
        for row in rows
    ]
    if not _matches(_stage0().apply_input_rule(month_counts, 0, 1)["clv"], verdict):
        raise DeclarationError(f"{what}: the verdict differs from its own monthly table")
    return PriceTestVerdict(
        file_sha256=digest,
        bars_fingerprint=bars_fingerprint,
        classes_sha256=classes_sha256,
        counts=MappingProxyType(counts),
        monthly=tuple((row["month"], row["symbolsWithBars"], row["clvInput"]) for row in rows),
        verdict=verdict,
    )


# 8. Combining the two verdicts


def derive_kept(rule: InputRuleVerdict, price: PriceTestVerdict) -> tuple[str, ...]:
    """The signals that enter Stage 1, in `SIGNALS` order: `tbi` if Stage 0 says so, `clv` only if Stage 0 and the price
    test both say so. When none enters, XS2 is closed unrun and no declaration exists."""
    kept = tuple(
        signal for signal in SIGNALS if rule.signals[signal].enters and (signal != "clv" or price.verdict.enters)
    )
    if not kept:
        raise DeclarationError("XS2 is closed unrun: no signal enters Stage 1")
    return kept


def effective_windows(rule: InputRuleVerdict, price: PriceTestVerdict) -> dict[str, tuple[str, tuple[str, ...]]]:
    """For each kept signal its first month and masked months.

    CHOICE (ruling A44): `tbi` takes those of Stage 0. `clv` takes those of the price test, because its day-level test
    is the stricter one (it adds low at most close at most high to "a bar"), and part 32c's masks use exactly these
    months.
    """
    out: dict[str, tuple[str, tuple[str, ...]]] = {}
    for signal in derive_kept(rule, price):
        verdict = price.verdict if signal == "clv" else rule.signals[signal]
        if verdict.first_month is None:
            raise DeclarationError(f"the signal {signal} enters without a first month")
        stage0_first = rule.signals[signal].first_month
        # Ruling A73: the price test is the stricter of the two, as a checked fact. The masked lists are not compared.
        if signal == "clv" and stage0_first is not None and verdict.first_month < stage0_first:
            raise DeclarationError(
                f"the price test first month of clv ({verdict.first_month}) is earlier than the first month of "
                f"Stage 0 ({stage0_first})"
            )
        out[signal] = (verdict.first_month, verdict.masked)
    return out


# 9. The declaration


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
            "maxWarmupDays": _max_warmup(),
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
    """The declaration: the axes (constants of this module), counts, seeds, the two verdicts, exclusion record and
    fingerprints.

    `fingerprints` maps a pull name to the sha256 of that pull's `SHA256SUMS`. `code_digest` is a sha256 given in, not
    computed here. Construction refuses a seed or a count that differs from the constants and the generator, a kept set
    that differs from the verdicts, files made with another classes file, a missing or unexpected fingerprint and an
    `um-1d` fingerprint that differs from the price test's.
    """

    module_seed: int
    sign_seed: int
    calibration_seed: int
    kept: tuple[str, ...]
    counts: Mapping[str, int]
    input_rule: InputRuleVerdict
    price_test: PriceTestVerdict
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
        own = (CALIBRATION_SEED, MODULE_SEED, SIGN_SEED, TIMING_SEED, TRIAL_SEED)
        if len(set(own)) != len(own) or set(own) & set(SEEDS_IN_USE):
            raise DeclarationError("a seed of the declaration is also a seed in use or repeats another own seed")
        if not isinstance(self.input_rule, InputRuleVerdict) or not isinstance(self.price_test, PriceTestVerdict):
            raise DeclarationError("the two verdicts must be loaded verdict files")
        for name in ("file_sha256", "coverage_sha256", "monthly_by_symbol_sha256", "classes_sha256"):
            _hex64(getattr(self.input_rule, name), f"input_rule.{name}")
        for name in ("file_sha256", "bars_fingerprint", "classes_sha256"):
            _hex64(getattr(self.price_test, name), f"price_test.{name}")
        if tuple(self.kept) != derive_kept(self.input_rule, self.price_test):
            raise DeclarationError("kept differs from the signals the two verdicts let enter")
        effective_windows(self.input_rule, self.price_test)
        kept = tuple(self.kept)
        if any(type(value) is not int for value in dict(self.counts).values()):
            raise DeclarationError("counts must be integers")
        if dict(self.counts) != dict(COUNTS_BY_KEPT[kept]):
            raise DeclarationError("counts differ from the table of counts for the kept signals")
        if _generated_counts(kept) != dict(self.counts):
            raise DeclarationError("the grid generator disagrees with the declared counts")
        _check_line_ids(kept)
        _hex64(self.classes_sha256, "classes_sha256")
        _hex64(self.exchange_info_sha256, "exchange_info_sha256")
        _hex64(self.constants_source_sha256, "constants_source_sha256")
        _hex64(self.code_digest, "code_digest")
        if (
            self.classes_sha256 != self.input_rule.classes_sha256
            or self.classes_sha256 != self.price_test.classes_sha256
        ):
            raise DeclarationError("classes_sha256 differs from the classes file of a verdict file")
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
        if self.fingerprints["um-1d"] != self.price_test.bars_fingerprint:
            raise DeclarationError("fingerprint um-1d differs from the bars fingerprint of the price test")
        object.__setattr__(self, "kept", kept)
        object.__setattr__(self, "counts", MappingProxyType(dict(self.counts)))
        object.__setattr__(self, "fingerprints", MappingProxyType(dict(self.fingerprints)))

    def as_mapping(self) -> dict[str, Any]:
        """Everything that is hashed, as plain JSON types."""
        rule, price = self.input_rule, self.price_test
        windows = effective_windows(rule, price)
        return {
            "study": STUDY_ID,
            "label": LABEL,
            "axes": {
                "signals": list(SIGNALS),
                "keptSignals": list(self.kept),
                "lookbacks": list(LOOKBACKS),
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
                "field9": {
                    "notConfirming": rule.not_confirming,
                    "barRows": rule.bar_rows,
                    "confirmed": rule.confirmed,
                },
                "signals": {signal: _verdict_mapping(rule.signals[signal]) for signal in _stage0().SIGNALS},
            },
            "priceTest": {
                "schema": PRICE_TEST_SCHEMA,
                "fileSha256": price.file_sha256,
                "barsFingerprint": price.bars_fingerprint,
                "classesSha256": price.classes_sha256,
                "counts": dict(price.counts),
                "verdict": _verdict_mapping(price.verdict),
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
            "codeDigest": self.code_digest,
        }


def build_declaration(
    classes: Classes,
    rule: InputRuleVerdict,
    price: PriceTestVerdict,
    fingerprints: Mapping[str, str],
    code_digest: str,
    *,
    pins: Stage0Pins = STAGE0_PINS,
) -> Declaration:
    """The declaration for a classes file, the two verdicts, the pulls' fingerprints and the module's code digest.

    It refuses a classes file whose hash is not `pins.classes`. `code_digest` is given in, not computed here: the lead
    computes `calibrate_x1.code_digest()` at the run commit and passes it in, so the digest covers this module. The
    study module must rebuild the declaration at run time (re-read the classes file, `input_rule.json` by its pin and
    the price test file by the hash recorded in handover 64, pass `calibrate_x1.code_digest()` computed in the run) and
    refuse the run unless `declaration_hash` equals the declared hash. This module does not build that check.
    """
    if classes.file_sha256 != pins.classes:
        raise DeclarationError("the classes file differs from the pinned classes file")
    kept = derive_kept(rule, price)
    return Declaration(
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        calibration_seed=CALIBRATION_SEED,
        kept=kept,
        counts=COUNTS_BY_KEPT[kept],
        input_rule=rule,
        price_test=price,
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


# 10. Reading a declaration back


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


# 11. Command line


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
    parser = argparse.ArgumentParser(prog="python -m sandbox.xs2_declaration")
    parser.add_argument("--classes", required=True)
    parser.add_argument("--input-rule", required=True)
    parser.add_argument("--price-test", required=True)
    parser.add_argument("--price-test-sha256", required=True)
    parser.add_argument("--fingerprint", action="append", default=[], metavar="NAME=HEX")
    # CHOICE: the module's code digest is a required option, because the brief makes it a field "given in".
    parser.add_argument("--code-digest", required=True)
    parser.add_argument("--out", required=True)
    # CHOICE: optional, because the hash of the constants source is already in the classes file. When given, the file's
    # sha256 must equal the classes file's `constantsSourceSha256` (as the declarations of X1 and C1m do).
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
        price = load_price_test(args.price_test, args.price_test_sha256)
        declaration = build_declaration(classes, rule, price, _parse_fingerprints(args.fingerprint), args.code_digest)
        text = declaration_json(declaration)
        windows = effective_windows(rule, price)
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
