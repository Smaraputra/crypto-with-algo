"""The declaration and the grid generator of study X1. SANDBOX, exploration, no claim.

The axes are the constants of the grid table of the study brief (`briefs/X1-cross-section.md`, draft 6). One JSON
holds them with the counts, the two seeds, the exclusion record, the dataset fingerprints and the code digest, and its
sha256 is written into the handover before anything is scored. Nothing here scores a cell or reads a bar.

    python -m sandbox.x1_declaration --classes FILE --fingerprint NAME=HEX ... --code-digest HEX --out FILE
        [--constants-source PATH]

The hash also covers the `parameters` block: the values the study uses (the book's candidate floor and beta window, the
fee and tails, the null settings and the control id form), so that changing any of them changes the hash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from sandbox import book
from sandbox.x1_universe import CONSTANTS_SOURCE, HAND_EXCLUDED, Classes, load_classes

SIGNALS = ("ret", "res", "high")
LOOKBACKS = (1, 3, 7, 14, 30, 60, 90, 180)
SKIP_SHORT = 1
SKIP_LONG = 7
SKIP_SHORT_MAX_LOOKBACK = 14
DIRECTIONS = ("mom", "rev")
HOLDS = (1, 7, 28)
UNIVERSES = (30, 50, 100)
WEIGHTS = ("q5", "rk")
DELAYS = (0, 1)
# Distinct from the scan 20261202, the calibration 20261203 and E2's 20261204 and 20261205.
MODULE_SEED = 20261206
SIGN_SEED = 20261207
# The cells dropped from the product: U = 100, H = 1 and L at most 3.
DROP_UNIVERSE = 100
DROP_HOLD = 1
DROP_MAX_LOOKBACK = 3
BASELINE_FLAT_ID = "x1-baseline-flat"
# CHOICE: the two pulls the study reads, no others (rule C11), so a fingerprint is required for exactly these two.
FINGERPRINT_NAMES = ("um-1d", "um-funding")

# The values the study will use, hashed with the declaration. The fee and the tail are the defaults of
# `book.cost_of_side` (a test pins that), the rest is stated by the study brief ("Common quantities", "Registered
# null").
FEE = 0.0005
TAIL_BPS = 50.0
VIEW_TAIL_BPS = (10.0, 25.0)
NULL_RESAMPLES = 2000
# CHOICE: the sign-flip draws are their own constant, 2,000 as the brief's "Second null" says, so that a change of one
# count never hides behind the other.
SIGN_DRAWS = 2000
NULL_MEAN_BLOCK = 5.0
# `book` names these four: they are read from there (and refused if absent), not copied.
BOOK_PARAMETER_NAMES = (
    ("minCandidates", "MIN_CANDIDATES"),
    ("betaDays", "BETA_DAYS"),
    ("lamLags", "LAM_LAGS"),
    ("signBlockDays", "SIGN_BLOCK_DAYS"),
    ("minTestedDays", "MIN_STAT_DAYS"),
)
CONTROL_ID_FORM = "x1-ew-H{H}-U{U}"

N_COMBINATIONS = 1728
N_DROPPED = 48
N_CELLS = 1680
N_TRIAL_LINES = 3360
N_CONTROLS = 10

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

__all__ = [
    "BASELINE_FLAT_ID",
    "CONTROL_ID_FORM",
    "FEE",
    "NULL_MEAN_BLOCK",
    "NULL_RESAMPLES",
    "SIGN_DRAWS",
    "TAIL_BPS",
    "VIEW_TAIL_BPS",
    "DELAYS",
    "DIRECTIONS",
    "FINGERPRINT_NAMES",
    "HOLDS",
    "LOOKBACKS",
    "MODULE_SEED",
    "N_CELLS",
    "N_CONTROLS",
    "N_TRIAL_LINES",
    "SIGNALS",
    "SIGN_SEED",
    "UNIVERSES",
    "WEIGHTS",
    "Declaration",
    "DeclarationError",
    "build_declaration",
    "control_ids",
    "declaration_hash",
    "declaration_json",
    "expand_cells",
    "parameters",
    "skip_values",
    "trial_lines",
]


class DeclarationError(ValueError):
    """The declaration is refused."""


# 1. The grid


def skip_values(L: int) -> tuple[int, int]:
    """The two skips of a lookback: 0, and 1 for L up to 14 or 7 for L of 30 or more."""
    return (0, SKIP_SHORT if L <= SKIP_SHORT_MAX_LOOKBACK else SKIP_LONG)


def _dropped(L: int, H: int, U: int) -> bool:
    return U == DROP_UNIVERSE and H == DROP_HOLD and L <= DROP_MAX_LOOKBACK


def expand_cells() -> tuple[book.Cell, ...]:
    """The 1,680 delay-0 cells, in the order signals, L, skip, direction, H, U, weights (the 1,728 less the 48)."""
    cells: list[book.Cell] = []
    for signal in SIGNALS:
        for L in LOOKBACKS:
            for S in skip_values(L):
                for direction in DIRECTIONS:
                    for H in HOLDS:
                        for U in UNIVERSES:
                            if _dropped(L, H, U):
                                continue
                            for weights in WEIGHTS:
                                cells.append(book.Cell(signal, L, S, direction, H, U, weights, 0))
    return tuple(cells)


def trial_lines() -> tuple[book.Cell, ...]:
    """The 3,360 charged lines of kind trial: every cell at delay 0, then every cell at delay 1 in the same order.

    # CHOICE: a line is a `book.Cell`, which carries its own delay, so the (cell, delay) of the brief is one object.
    """
    base = expand_cells()
    return base + tuple(book.Cell(c.signal, c.L, c.S, c.direction, c.H, c.U, c.weights, 1) for c in base)


def control_ids() -> tuple[str, ...]:
    """The 10 control lines: the equal-weight long per universe and holding (9), then the flat baseline.

    # CHOICE: the form of an equal-weight id is `x1-ew-H<H>-U<U>`, which no cell id (`x1-<signal>-L...`) can equal.
    """
    ew = tuple(CONTROL_ID_FORM.format(H=H, U=U) for U in UNIVERSES for H in HOLDS)
    return (*ew, BASELINE_FLAT_ID)


def _generated_counts() -> dict[str, int]:
    combinations = (
        len(SIGNALS)
        * sum(len(skip_values(L)) for L in LOOKBACKS)
        * len(DIRECTIONS)
        * len(HOLDS)
        * len(UNIVERSES)
        * len(WEIGHTS)
    )
    cells = len(expand_cells())
    return {
        "combinations": combinations,
        "dropped": combinations - cells,
        "cells": cells,
        "trialLines": len(trial_lines()),
        "controls": len(control_ids()),
    }


def _counts() -> dict[str, int]:
    return {
        "combinations": N_COMBINATIONS,
        "dropped": N_DROPPED,
        "cells": N_CELLS,
        "trialLines": N_TRIAL_LINES,
        "controls": N_CONTROLS,
    }


# 2. The declaration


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
            "controlIdForm": CONTROL_ID_FORM,
        }
    )
    return out


def _hex64(value: object, what: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise DeclarationError(f"{what} must be 64 lowercase hex characters")
    return value


@dataclass(frozen=True, eq=False)
class Declaration:
    """The declaration: the axes (constants of this module), counts, seeds, exclusion record, fingerprints and code.

    `fingerprints` maps a pull name to the sha256 of that pull's `SHA256SUMS`. `code_digest` is a sha256 given in,
    not computed here. Construction refuses a missing fingerprint, a seed or a count that differs from the constants.
    """

    module_seed: int
    sign_seed: int
    counts: Mapping[str, int]
    classes_sha256: str
    exchange_info_sha256: str
    constants_source: str
    constants_source_sha256: str
    fingerprints: Mapping[str, str]
    code_digest: str

    def __post_init__(self) -> None:
        if self.module_seed != MODULE_SEED or isinstance(self.module_seed, bool):
            raise DeclarationError("module_seed differs from the declared seed")
        if self.sign_seed != SIGN_SEED or isinstance(self.sign_seed, bool):
            raise DeclarationError("sign_seed differs from the declared seed")
        if dict(self.counts) != _counts():
            raise DeclarationError("counts differ from the counts of the grid")
        if _generated_counts() != _counts():
            raise DeclarationError("the grid generator disagrees with the declared counts")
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
            "study": "x1-cross-section",
            "label": "SANDBOX, exploration, no claim",
            "axes": {
                "signals": list(SIGNALS),
                "lookbacks": list(LOOKBACKS),
                "skipShort": SKIP_SHORT,
                "skipLong": SKIP_LONG,
                "skipShortMaxLookback": SKIP_SHORT_MAX_LOOKBACK,
                "directions": list(DIRECTIONS),
                "holds": list(HOLDS),
                "universes": list(UNIVERSES),
                "weights": list(WEIGHTS),
                "delays": list(DELAYS),
                "dropRule": {"U": DROP_UNIVERSE, "H": DROP_HOLD, "LMax": DROP_MAX_LOOKBACK},
                "baselineFlatId": BASELINE_FLAT_ID,
            },
            "counts": dict(self.counts),
            "parameters": parameters(),
            "seeds": {"module": self.module_seed, "sign": self.sign_seed},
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


def build_declaration(classes: Classes, fingerprints: Mapping[str, str], code_digest: str) -> Declaration:
    """The declaration of the grid for a classes file, the pulls' fingerprints and the module's code digest."""
    return Declaration(
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        counts=_counts(),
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


# 3. Command line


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
    parser = argparse.ArgumentParser(prog="python -m sandbox.x1_declaration")
    parser.add_argument("--classes", required=True)
    parser.add_argument("--fingerprint", action="append", default=[], metavar="NAME=HEX")
    # CHOICE: the module's code digest is a required option, because the brief makes it a field "given in".
    parser.add_argument("--code-digest", required=True)
    parser.add_argument("--out", required=True)
    # CHOICE: optional, because the hash of the constants source is already in the classes file. When given, the file's
    # sha256 must equal the classes file's `constantsSourceSha256`.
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
        # CHOICE: the declaration file is created exclusively, an existing file is never overwritten.
        with Path(args.out).open("x", encoding="utf-8", newline="") as handle:
            handle.write(text)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"sha256 {declaration_hash(declaration)}")
    print(f"cells {N_CELLS}")
    print(f"trial_lines {N_TRIAL_LINES}")
    print(f"controls {N_CONTROLS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
