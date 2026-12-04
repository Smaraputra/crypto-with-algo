"""The declaration and the grid generator of study C1m. SANDBOX, exploration, no claim.

The axes are the constants of the grid tables of the study brief (`briefs/C1m-carry-positioning-draft5.md`, section "The
grid" and "Fixing after Stage 0"). One JSON holds them with the counts, the three seeds, the stale lags of every book
line, the hash of the committed list of pairs, the input rule's outcome, the exclusion record, the dataset fingerprints
and the code digest, and its sha256 is written into the handover before anything is scored. Nothing here scores a cell
or reads a bar.

    python -m sandbox.c1m_declaration --classes FILE --fingerprint NAME=HEX ... --code-digest HEX --out FILE
        [--constants-source PATH]

The hash also covers the `parameters` block: the values the study uses (the book's candidate floor and null settings,
the fee and tails, the metrics and percentile rules), so that changing any of them changes the hash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from sandbox import book
from sandbox.x1_universe import CONSTANTS_SOURCE, HAND_EXCLUDED, Classes, load_classes

# 1. The grid constants

BOOK_SIGNALS = ("fdelta", "basis", "bchg", "doi", "oipx", "lsrTop", "lsrGlobal", "taker")
# The signals of family B1 and B2's change forms: their score is a difference of two windows, so the stale lag steps by
# twice the window (D14).
DOUBLE_WINDOW_SIGNALS = ("fdelta", "bchg")
BOOK_LOOKBACKS = (1, 7, 30)
DIRECTIONS = ("mom", "rev")
HOLDS = (1, 7, 28)
UNIVERSES = (30, 100)
WEIGHTS = ("q5", "rk")
DELAYS = (0, 1)

SINGLE_SIGNALS = ("fund", "basis", "doi", "oipx", "lsrTop", "lsrGlobal", "taker")
SINGLE_LOOKBACKS = (1, 7)
LEVELS = (80, 90)
SINGLE_DIRECTIONS = ("follow", "fade")

# The carrier cell of the engine: `book.Cell` refuses every signal name but its own four, so a C1m book runs as a cell
# of signal `placebo` with C1m's own score matrix.
CARRIER_SIGNAL = "placebo"
STALE_LAG_MAX_WINDOW = 30
STALE_LAG_STEPS = 3

# Distinct from every seed of "Seeds in use" of the brief: the scan 20261202, the X1 calibration 20261203, E2's 20261204
# and 20261205, X1's 20261206 to 20261208 and T1's 20261220 to 20261222 and 20261230 (20261209 is retired unused).
MODULE_SEED = 20261211
SIGN_SEED = 20261212
# Named here and used only by the registered calibration (build brief 31f).
CALIBRATION_SEED = 20261210
# CHOICE: the other seeds of the brief's "Seeds in use", kept as a constant so that a refusal and a test catch a
# collision. 20261230 is the T1 seed the build brief names beside 20261220 to 20261222.
SEEDS_IN_USE = (
    20261202,
    20261203,
    20261204,
    20261205,
    20261206,
    20261207,
    20261208,
    20261220,
    20261221,
    20261222,
    20261230,
)

BASELINE_FLAT_ID = "c1m-baseline-flat"
SINGLE_BASELINE_ID = "c1m1-baseline"
EQW_ID_FORM = "c1m-eqw-H{H}-U{U}"

# The counts of "The grid", each asserted against the generator.
N_BOOK_CELLS = 576
N_SINGLE_CELLS = 56
N_CELLS = 632
N_TRIAL_LINES = 1264
N_CONTROLS = 8
N_CHARGED = 1272

# CHOICE: the five pulls Stage 1 reads (brief, "Data"): `um-1d`, `um-funding`, `um-metrics`, `spot-1d`, and `um-1h` for
# the open time of the first and last bar of the ten signal coins (the funding-gap reference bars of the single-coin
# cells). A fingerprint is required for exactly these five (rule C11: no other pull is read).
FINGERPRINT_NAMES = ("spot-1d", "um-1d", "um-1h", "um-funding", "um-metrics")

# The committed list of pairs, byte for byte as the script `checks/c1m_pairs.py` wrote it (commit `b342aaf8`).
PAIRS_PATH = Path(__file__).with_name("c1m_pairs.json")
PAIRS_RELATIVE = "scripts/research/py/sandbox/c1m_pairs.json"
PAIRS_SHA256 = "bf0771fed408ded48aec5d72470abb7b7d289f2710f8515a79c90499acff213c"

# 2. The values the study uses, hashed with the declaration

# The fee and the tail are the defaults of `book.cost_of_side` (a test pins that). The rest is stated by the brief.
FEE = 0.0005
TAIL_BPS = 50.0
VIEW_TAIL_BPS = (10.0, 25.0)
NULL_RESAMPLES = 2000
SIGN_DRAWS = 2000
NULL_MEAN_BLOCK = 5.0
# Metrics: 288 five-minute rows a day, at least 80% of an L-day window with a positive ratio, the 1 hour margin and the
# 1 hour maximum age of the open interest row.
METRICS_ROWS_PER_DAY = 288
METRICS_MIN_SHARE = 0.8
METRICS_LAG_HOURS = 1
METRICS_MAX_AGE_HOURS = 1
# The percentile band of the single-coin cells: the previous 365 daily values, at least 250 finite.
PERCENTILE_WINDOW = 365
PERCENTILE_MIN_FINITE = 250
# A day with |ln(perp / (m times spot))| above ln 2 has no basis.
BASIS_BOUND = math.log(2)
# `book` names these: they are read from there (and refused if absent), not copied.
BOOK_PARAMETER_NAMES = (
    ("minCandidates", "MIN_CANDIDATES"),
    ("lamLags", "LAM_LAGS"),
    ("signBlockDays", "SIGN_BLOCK_DAYS"),
    ("minTestedDays", "MIN_STAT_DAYS"),
)

# 3. The outcome of the input rule ("Fixing after Stage 0", point 1), written as the brief writes it
INPUT_RULE = {
    "minSymbols": 30,
    "monthFrom": "2022-07",
    "monthTo": "2024-12",
    "months": 30,
    "minDaysInMonth": 20,
}
INPUT_MINIMA = {
    "funding": 138,
    "spot1d": 138,
    "openInterest": 135,
    "topTraderPositionRatio": 135,
    "globalAccountRatio": 135,
    "takerLongShortRatio": 135,
}
INPUTS_KEPT = 15

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

__all__ = [
    "BASELINE_FLAT_ID",
    "BASIS_BOUND",
    "BOOK_LOOKBACKS",
    "BOOK_SIGNALS",
    "CALIBRATION_SEED",
    "CARRIER_SIGNAL",
    "DELAYS",
    "DIRECTIONS",
    "DOUBLE_WINDOW_SIGNALS",
    "EQW_ID_FORM",
    "FEE",
    "FINGERPRINT_NAMES",
    "HOLDS",
    "INPUTS_KEPT",
    "INPUT_MINIMA",
    "INPUT_RULE",
    "LEVELS",
    "METRICS_LAG_HOURS",
    "METRICS_MAX_AGE_HOURS",
    "METRICS_MIN_SHARE",
    "METRICS_ROWS_PER_DAY",
    "MODULE_SEED",
    "NULL_MEAN_BLOCK",
    "NULL_RESAMPLES",
    "N_BOOK_CELLS",
    "N_CELLS",
    "N_CHARGED",
    "N_CONTROLS",
    "N_SINGLE_CELLS",
    "N_TRIAL_LINES",
    "PAIRS_PATH",
    "PAIRS_SHA256",
    "PERCENTILE_MIN_FINITE",
    "PERCENTILE_WINDOW",
    "SEEDS_IN_USE",
    "SIGN_DRAWS",
    "SIGN_SEED",
    "SINGLE_BASELINE_ID",
    "SINGLE_DIRECTIONS",
    "SINGLE_LOOKBACKS",
    "SINGLE_SIGNALS",
    "TAIL_BPS",
    "UNIVERSES",
    "VIEW_TAIL_BPS",
    "WEIGHTS",
    "C1mCell",
    "C1mSingleCell",
    "Declaration",
    "DeclarationError",
    "build_declaration",
    "carrier",
    "cell_id",
    "control_ids",
    "declaration_hash",
    "declaration_json",
    "expand_book_cells",
    "expand_single_cells",
    "line_id",
    "pairs_sha256",
    "parameters",
    "single_cell_id",
    "stale_lag_values",
    "stale_lags",
    "trial_lines",
]


class DeclarationError(ValueError):
    """The declaration is refused."""


# 4. The cells


def _check_int_axis(name: str, value: object, axis: Sequence[int]) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value not in axis:
        raise ValueError(f"{name} must be one of {tuple(axis)}")


@dataclass(frozen=True)
class C1mCell:
    """One book cell with its own signal name. `carrier` makes the `book.Cell` the engine calls `book.run_book` with."""

    signal: str
    L: int
    direction: str
    H: int
    U: int
    weights: str
    delay: int

    def __post_init__(self) -> None:
        if self.signal not in BOOK_SIGNALS:
            raise ValueError(f"signal must be one of {BOOK_SIGNALS}")
        _check_int_axis("L", self.L, BOOK_LOOKBACKS)
        if self.direction not in DIRECTIONS:
            raise ValueError(f"direction must be one of {DIRECTIONS}")
        _check_int_axis("H", self.H, HOLDS)
        _check_int_axis("U", self.U, UNIVERSES)
        if self.weights not in WEIGHTS:
            raise ValueError(f"weights must be one of {WEIGHTS}")
        _check_int_axis("delay", self.delay, DELAYS)


@dataclass(frozen=True)
class C1mSingleCell:
    """One single-coin cell on the ten signal coins: a state rule on the coin's own signal."""

    signal: str
    L: int
    q: int
    direction: str
    delay: int

    def __post_init__(self) -> None:
        if self.signal not in SINGLE_SIGNALS:
            raise ValueError(f"signal must be one of {SINGLE_SIGNALS}")
        _check_int_axis("L", self.L, SINGLE_LOOKBACKS)
        _check_int_axis("q", self.q, LEVELS)
        if self.direction not in SINGLE_DIRECTIONS:
            raise ValueError(f"direction must be one of {SINGLE_DIRECTIONS}")
        _check_int_axis("delay", self.delay, DELAYS)


def cell_id(cell: C1mCell) -> str:
    """`c1m-<signal>-L<L>-<direction>-H<H>-U<U>-<weights>-d<delay>`."""
    return f"c1m-{cell.signal}-L{cell.L}-{cell.direction}-H{cell.H}-U{cell.U}-{cell.weights}-d{cell.delay}"


def single_cell_id(cell: C1mSingleCell) -> str:
    """`c1m1-<signal>-L<L>-q<q>-<direction>-d<delay>`."""
    return f"c1m1-{cell.signal}-L{cell.L}-q{cell.q}-{cell.direction}-d{cell.delay}"


def line_id(line: C1mCell | C1mSingleCell) -> str:
    """The id of a charged line of either kind."""
    if isinstance(line, C1mCell):
        return cell_id(line)
    if isinstance(line, C1mSingleCell):
        return single_cell_id(line)
    raise TypeError("a line is a C1mCell or a C1mSingleCell")


def expand_book_cells() -> tuple[C1mCell, ...]:
    """The 576 delay-0 book cells, in the order signal, L, direction, H, U, weights as the table reads."""
    return tuple(
        C1mCell(signal, L, direction, H, U, weights, 0)
        for signal in BOOK_SIGNALS
        for L in BOOK_LOOKBACKS
        for direction in DIRECTIONS
        for H in HOLDS
        for U in UNIVERSES
        for weights in WEIGHTS
    )


def expand_single_cells() -> tuple[C1mSingleCell, ...]:
    """The 56 delay-0 single-coin cells, in the order signal, L, q, direction."""
    return tuple(
        C1mSingleCell(signal, L, q, direction, 0)
        for signal in SINGLE_SIGNALS
        for L in SINGLE_LOOKBACKS
        for q in LEVELS
        for direction in SINGLE_DIRECTIONS
    )


def trial_lines() -> tuple[C1mCell | C1mSingleCell, ...]:
    """The 1,264 charged lines of kind trial: every cell at delay 0, then every cell at delay 1 in the same order.

    # CHOICE: a line is the cell object, which carries its own delay (as X1's `trial_lines`), and the order is the 576
    # book cells, then the 56 single-coin cells, at delay 0, then the same 632 at delay 1.
    """
    base: tuple[C1mCell | C1mSingleCell, ...] = (*expand_book_cells(), *expand_single_cells())
    delayed: list[C1mCell | C1mSingleCell] = []
    for cell in base:
        if isinstance(cell, C1mCell):
            delayed.append(C1mCell(cell.signal, cell.L, cell.direction, cell.H, cell.U, cell.weights, 1))
        else:
            delayed.append(C1mSingleCell(cell.signal, cell.L, cell.q, cell.direction, 1))
    return (*base, *delayed)


def control_ids() -> tuple[str, ...]:
    """The 8 control lines: the equal-weight long per universe and holding (6), the flat book, the single-coin baseline.

    # CHOICE: the form of an equal-weight id is the pattern of X1's `x1-ew-H<H>-U<U>` with the prefix `c1m-eqw-`
    # (the build brief's wording), which no cell id (`c1m-<signal>-L...`) can equal.
    """
    eqw = tuple(EQW_ID_FORM.format(H=H, U=U) for U in UNIVERSES for H in HOLDS)
    return (*eqw, BASELINE_FLAT_ID, SINGLE_BASELINE_ID)


# 5. The stale lags (D14)


def stale_lag_values(cell: C1mCell) -> tuple[int, ...]:
    """The stale lags of a book line, from the rule of D14 written out here.

    With Lc = 2 L for `fdelta` and `bchg` and Lc = L otherwise and k = Lc + H + delay + 1, the lags are (k, k + Lc,
    k + 2 Lc) when Lc is at most 30 and (k) when it is more.
    """
    Lc = 2 * cell.L if cell.signal in DOUBLE_WINDOW_SIGNALS else cell.L
    k = Lc + cell.H + cell.delay + 1
    if Lc > STALE_LAG_MAX_WINDOW:
        return (k,)
    return tuple(k + step * Lc for step in range(STALE_LAG_STEPS))


def carrier(cell: C1mCell) -> book.Cell:
    """The `book.Cell` the engine runs the cell with: signal `placebo`, S = 0 and L = Lc.

    So `book.stale_lags` gives exactly the lags of D14 (its k is L + S + H + delay + 1 and its step is L + S).
    """
    Lc = 2 * cell.L if cell.signal in DOUBLE_WINDOW_SIGNALS else cell.L
    return book.Cell(CARRIER_SIGNAL, Lc, 0, cell.direction, cell.H, cell.U, cell.weights, cell.delay)


def stale_lags(cell: C1mCell) -> tuple[int, ...]:
    """The stale lags of a book line as `book.stale_lags` returns them for its carrier (the brief's table values plus
    H + delay)."""
    return book.stale_lags(carrier(cell))


def _stale_lags_by_id() -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for line in trial_lines():
        if isinstance(line, C1mCell):
            out[cell_id(line)] = list(stale_lags(line))
    return out


# 6. The counts


def _generated_counts() -> dict[str, int]:
    book_cells = expand_book_cells()
    single_cells = expand_single_cells()
    return {
        "bookCells": len(book_cells),
        "singleCells": len(single_cells),
        "cells": len(book_cells) + len(single_cells),
        "trialLines": len(trial_lines()),
        "controls": len(control_ids()),
        "charged": len(trial_lines()) + len(control_ids()),
    }


def _counts() -> dict[str, int]:
    return {
        "bookCells": N_BOOK_CELLS,
        "singleCells": N_SINGLE_CELLS,
        "cells": N_CELLS,
        "trialLines": N_TRIAL_LINES,
        "controls": N_CONTROLS,
        "charged": N_CHARGED,
    }


# 7. The declaration


def parameters() -> dict[str, Any]:
    """The values the study uses, read at call time. A `book` name that is absent is refused."""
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
            "metricsRowsPerDay": METRICS_ROWS_PER_DAY,
            "metricsMinShare": METRICS_MIN_SHARE,
            "metricsLagHours": METRICS_LAG_HOURS,
            "metricsMaxAgeHours": METRICS_MAX_AGE_HOURS,
            "percentileWindow": PERCENTILE_WINDOW,
            "percentileMinFinite": PERCENTILE_MIN_FINITE,
            "basisBound": BASIS_BOUND,
            "fundingWindowsDays": sorted({*BOOK_LOOKBACKS, *SINGLE_LOOKBACKS}),
            "staleLagMaxWindow": STALE_LAG_MAX_WINDOW,
            "staleLagSteps": STALE_LAG_STEPS,
        }
    )
    return out


def pairs_sha256(path: Path | None = None) -> str:
    """The sha256 of the committed list of pairs (by default the file next to this module)."""
    return hashlib.sha256((PAIRS_PATH if path is None else path).read_bytes()).hexdigest()


def _hex64(value: object, what: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise DeclarationError(f"{what} must be 64 lowercase hex characters")
    return value


@dataclass(frozen=True, eq=False)
class Declaration:
    """The declaration: the axes (constants of this module), counts, seeds, pairs hash, exclusion record, fingerprints.

    `fingerprints` maps a pull name to the sha256 of that pull's `SHA256SUMS`. `code_digest` is a sha256 given in, not
    computed here. Construction refuses a missing fingerprint, a seed or a count that differs from the constants, and a
    list of pairs whose hash differs from the pinned one.
    """

    module_seed: int
    sign_seed: int
    calibration_seed: int
    counts: Mapping[str, int]
    pairs_sha256: str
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
            if isinstance(value, bool) or value != expected:
                raise DeclarationError(f"{name} differs from the declared seed")
        own = (MODULE_SEED, SIGN_SEED, CALIBRATION_SEED)
        if len(set(own)) != len(own) or set(own) & set(SEEDS_IN_USE):
            raise DeclarationError("a seed of the declaration is also a seed in use")
        if dict(self.counts) != _counts():
            raise DeclarationError("counts differ from the counts of the grid")
        if _generated_counts() != _counts():
            raise DeclarationError("the grid generator disagrees with the declared counts")
        if _hex64(self.pairs_sha256, "pairs_sha256") != PAIRS_SHA256:
            raise DeclarationError("the list of pairs differs from the committed list")
        _hex64(self.classes_sha256, "classes_sha256")
        _hex64(self.exchange_info_sha256, "exchange_info_sha256")
        _hex64(self.constants_source_sha256, "constants_source_sha256")
        if self.constants_source != CONSTANTS_SOURCE:
            raise DeclarationError("constants_source differs from the committed source")
        _hex64(self.code_digest, "code_digest")
        missing = [n for n in FINGERPRINT_NAMES if n not in self.fingerprints]
        if missing:
            raise DeclarationError(f"missing fingerprints {missing}")
        extra = sorted(set(self.fingerprints) - set(FINGERPRINT_NAMES))
        if extra:
            raise DeclarationError(f"unexpected fingerprints {extra}")
        for name in FINGERPRINT_NAMES:
            _hex64(self.fingerprints[name], f"fingerprint {name}")
        object.__setattr__(self, "counts", MappingProxyType(dict(self.counts)))
        object.__setattr__(self, "fingerprints", MappingProxyType(dict(self.fingerprints)))

    def as_mapping(self) -> dict[str, Any]:
        """Everything that is hashed, as plain JSON types."""
        return {
            "study": "c1m-carry-positioning",
            "label": "SANDBOX, exploration, no claim",
            "axes": {
                "bookSignals": list(BOOK_SIGNALS),
                "doubleWindowSignals": list(DOUBLE_WINDOW_SIGNALS),
                "bookLookbacks": list(BOOK_LOOKBACKS),
                "directions": list(DIRECTIONS),
                "holds": list(HOLDS),
                "universes": list(UNIVERSES),
                "weights": list(WEIGHTS),
                "delays": list(DELAYS),
                "singleSignals": list(SINGLE_SIGNALS),
                "singleLookbacks": list(SINGLE_LOOKBACKS),
                "levels": list(LEVELS),
                "singleDirections": list(SINGLE_DIRECTIONS),
                "carrierSignal": CARRIER_SIGNAL,
                "baselineFlatId": BASELINE_FLAT_ID,
                "singleBaselineId": SINGLE_BASELINE_ID,
            },
            "counts": dict(self.counts),
            "staleLags": _stale_lags_by_id(),
            "parameters": parameters(),
            "seeds": {
                "module": self.module_seed,
                "sign": self.sign_seed,
                "calibration": self.calibration_seed,
            },
            "pairs": {"file": PAIRS_RELATIVE, "sha256": self.pairs_sha256},
            "inputRule": {
                "rule": dict(INPUT_RULE),
                "minima": dict(INPUT_MINIMA),
                "booksKept": list(BOOK_SIGNALS),
                "singlesKept": list(SINGLE_SIGNALS),
                "inputsKept": INPUTS_KEPT,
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
    classes: Classes, fingerprints: Mapping[str, str], code_digest: str, *, pairs_path: Path | None = None
) -> Declaration:
    """The declaration for a classes file, the pulls' fingerprints and the module's code digest.

    The hash of the list of pairs is read from the committed file (or from `pairs_path`, which only a test passes).
    """
    return Declaration(
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        calibration_seed=CALIBRATION_SEED,
        counts=_counts(),
        pairs_sha256=pairs_sha256(pairs_path),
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


# 8. Command line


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
    parser = argparse.ArgumentParser(prog="python -m sandbox.c1m_declaration")
    parser.add_argument("--classes", required=True)
    parser.add_argument("--fingerprint", action="append", default=[], metavar="NAME=HEX")
    # CHOICE: the module's code digest is a required option, because the brief makes it a field "given in".
    parser.add_argument("--code-digest", required=True)
    parser.add_argument("--out", required=True)
    # CHOICE: optional, because the hash of the constants source is already in the classes file. When given, the file's
    # sha256 must equal the classes file's `constantsSourceSha256` (as X1's declaration does).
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
        declaration = build_declaration(classes, _parse_fingerprints(args.fingerprint), args.code_digest)
        text = declaration_json(declaration)
        # CHOICE: the declaration file is created exclusively, an existing file is never overwritten (as X1's).
        with Path(args.out).open("x", encoding="utf-8", newline="") as handle:
            handle.write(text)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"sha256 {declaration_hash(declaration)}")
    print(f"cells {N_CELLS}")
    print(f"trial_lines {N_TRIAL_LINES}")
    print(f"controls {N_CONTROLS}")
    print(f"charged {N_CHARGED}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
