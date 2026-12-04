"""The declaration and the grid generator of study T1. SANDBOX, exploration, no claim.

The axes are the constants of the grid of the study brief (`briefs/T1-time-series-exits-draft4.md`, section "The
grid"). One JSON holds them with the exit table, the counts, the three seeds, the dataset fingerprints and the code
digest, and its sha256 is written into the handover before anything is scored. Nothing here scores a cell or reads a
bar.

    python -m sandbox.t1_declaration --fingerprint NAME=HEX ... --code-digest HEX --out FILE

The command prints the sha256 of the declaration and the four counts, nothing else.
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

from sandbox import t1_signals

TIMEFRAMES = ("1h", "4h", "1d")
# The 14 entry ids with their families, from the one table of `t1_signals` (a test pins the ids and families).
ENTRIES = tuple(t1_signals.entry_ids_by_family().items())
# The 8 exit ids with their components and parameters (multiples of the unit `u`, and bars). `None` is "no such
# component". `kind` joins the component names.
EXITS: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "t10": MappingProxyType({"kind": "time", "stop": None, "target": None, "trail": None, "timeBars": 10}),
        "t40": MappingProxyType({"kind": "time", "stop": None, "target": None, "trail": None, "timeBars": 40}),
        "sig": MappingProxyType({"kind": "signal", "stop": None, "target": None, "trail": None, "timeBars": None}),
        "tr2": MappingProxyType({"kind": "trail", "stop": None, "target": None, "trail": 2, "timeBars": None}),
        "tr4": MappingProxyType({"kind": "trail", "stop": None, "target": None, "trail": 4, "timeBars": None}),
        "s2sig": MappingProxyType({"kind": "stop+signal", "stop": 2, "target": None, "trail": None, "timeBars": None}),
        "s2tp4": MappingProxyType({"kind": "stop+target", "stop": 2, "target": 4, "trail": None, "timeBars": None}),
        "s2t40": MappingProxyType({"kind": "stop+time", "stop": 2, "target": None, "trail": None, "timeBars": 40}),
    }
)
SIZES = ("f",)
DELAYS = (0, 1)
# Distinct from 20261201 to 20261208, C1m's 20261210 to 20261212, and the retired 20261209.
MODULE_SEED = 20261220
SIGN_SEED = 20261221
CALIBRATION_SEED = 20261222
BASELINE_ID_FORM = "t1-baseline-{tf}"
# The record id pattern of the runner (`runner.py`), copied because the runner's constant is private. A test reads the
# runner's source and checks that this text is the one it compiles.
RECORD_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"
# CHOICE: the four pulls the declaration fingerprints, all required, none else: the bars (1h and 1d), the funding and
# the repaired export laid over the bars.
FINGERPRINT_NAMES = ("um-1h", "um-1d", "um-funding", "research-p3c")

N_CELLS = 336
N_TRIAL_LINES = 672
N_CONTROLS = 3
N_CHARGED = 675

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_RECORD_ID = re.compile(RECORD_ID_PATTERN)

__all__ = [
    "BASELINE_ID_FORM",
    "CALIBRATION_SEED",
    "DELAYS",
    "ENTRIES",
    "EXITS",
    "FINGERPRINT_NAMES",
    "MODULE_SEED",
    "N_CELLS",
    "N_CHARGED",
    "N_CONTROLS",
    "N_TRIAL_LINES",
    "RECORD_ID_PATTERN",
    "SIGN_SEED",
    "SIZES",
    "TIMEFRAMES",
    "Cell",
    "Declaration",
    "DeclarationError",
    "build_declaration",
    "cell_id",
    "control_ids",
    "declaration_hash",
    "declaration_json",
    "expand_cells",
    "parse_cell_id",
    "trial_lines",
]


class DeclarationError(ValueError):
    """The declaration is refused."""


# 1. The grid


@dataclass(frozen=True)
class Cell:
    """One entry rule, one exit rule, one timeframe, one size and one delay arm."""

    entry: str
    exit: str
    timeframe: str
    size: str
    delay: int


def cell_id(cell: Cell) -> str:
    """The record id `t1-<entry>-<exit>-<tf>-<size>-d<delay>`, for example `t1-ma20-100-s2tp4-4h-f-d0`."""
    text = f"t1-{cell.entry}-{cell.exit}-{cell.timeframe}-{cell.size}-d{cell.delay}"
    if not _RECORD_ID.fullmatch(text):
        raise DeclarationError("the cell id does not match the record id pattern")
    return text


def _alternatives(values: Sequence[str]) -> str:
    return "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True))


def parse_cell_id(text: str) -> Cell:
    """The cell of an id. Anything that does not round trip through `cell_id` is refused with a DeclarationError."""
    if not isinstance(text, str):
        raise DeclarationError("a cell id must be a string")
    pattern = re.compile(
        rf"^t1-(?P<entry>{_alternatives([e for e, _ in ENTRIES])})"
        rf"-(?P<exit>{_alternatives(list(EXITS))})"
        rf"-(?P<tf>{_alternatives(TIMEFRAMES)})"
        rf"-(?P<size>{_alternatives(SIZES)})"
        rf"-d(?P<delay>0|1)$"
    )
    match = pattern.fullmatch(text)
    if match is None:
        raise DeclarationError("not a cell id of the grid")
    cell = Cell(match["entry"], match["exit"], match["tf"], match["size"], int(match["delay"]))
    if cell_id(cell) != text:
        raise DeclarationError("the cell id does not round trip")
    return cell


def expand_cells() -> tuple[Cell, ...]:
    """The 336 delay-0 cells, in the order timeframes, entries, exits (size f).

    # CHOICE: the timeframe is the outermost loop and the exit the innermost, as the brief lists them.
    """
    return tuple(
        Cell(entry, exit_id, tf, size, 0)
        for tf in TIMEFRAMES
        for entry, _family in ENTRIES
        for exit_id in EXITS
        for size in SIZES
    )


def trial_lines() -> tuple[Cell, ...]:
    """The 672 charged lines of kind trial: every cell at delay 0, then every cell at delay 1 in the same order."""
    base = expand_cells()
    return base + tuple(Cell(c.entry, c.exit, c.timeframe, c.size, 1) for c in base)


def control_ids() -> tuple[str, ...]:
    """The 3 baseline control lines, one per timeframe: `t1-baseline-1h`, `t1-baseline-4h`, `t1-baseline-1d`."""
    return tuple(BASELINE_ID_FORM.format(tf=tf) for tf in TIMEFRAMES)


def _generated_counts() -> dict[str, int]:
    cells = len(expand_cells())
    lines = len(trial_lines())
    controls = len(control_ids())
    return {"cells": cells, "trialLines": lines, "controls": controls, "charged": lines + controls}


def _counts() -> dict[str, int]:
    return {"cells": N_CELLS, "trialLines": N_TRIAL_LINES, "controls": N_CONTROLS, "charged": N_CHARGED}


# 2. The declaration


def _hex64(value: object, what: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise DeclarationError(f"{what} must be 64 lowercase hex characters")
    return value


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


@dataclass(frozen=True, eq=False)
class Declaration:
    """The declaration: the axes (constants of this module), counts, seeds, fingerprints and code digest.

    `fingerprints` maps a pull name to a sha256. `code_digest` is a sha256 given in, not computed here. Construction
    refuses a missing or extra fingerprint, a seed or a count that differs from the constants, and a malformed hex.
    """

    module_seed: int
    sign_seed: int
    calibration_seed: int
    counts: Mapping[str, int]
    fingerprints: Mapping[str, str]
    code_digest: str

    def __post_init__(self) -> None:
        for name, value, declared in (
            ("module_seed", self.module_seed, MODULE_SEED),
            ("sign_seed", self.sign_seed, SIGN_SEED),
            ("calibration_seed", self.calibration_seed, CALIBRATION_SEED),
        ):
            if isinstance(value, bool) or value != declared:
                raise DeclarationError(f"{name} differs from the declared seed")
        if dict(self.counts) != _counts():
            raise DeclarationError("counts differ from the counts of the grid")
        if _generated_counts() != _counts():
            raise DeclarationError("the grid generator disagrees with the declared counts")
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
            "study": "t1-time-series",
            "label": "SANDBOX, exploration, no claim",
            "axes": {
                "timeframes": list(TIMEFRAMES),
                "entries": [{"id": entry, "family": family} for entry, family in ENTRIES],
                "exits": _plain(EXITS),
                "sizes": list(SIZES),
                "delays": list(DELAYS),
                "baselineIdForm": BASELINE_ID_FORM,
                "recordIdPattern": RECORD_ID_PATTERN,
            },
            "counts": dict(self.counts),
            "seeds": {"module": self.module_seed, "sign": self.sign_seed, "calibration": self.calibration_seed},
            "fingerprints": dict(self.fingerprints),
            "codeDigest": self.code_digest,
        }


def build_declaration(fingerprints: Mapping[str, str], code_digest: str) -> Declaration:
    """The declaration of the grid for the pulls' fingerprints and the module's code digest."""
    return Declaration(
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        calibration_seed=CALIBRATION_SEED,
        counts=_counts(),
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
    parser = argparse.ArgumentParser(prog="python -m sandbox.t1_declaration")
    parser.add_argument("--fingerprint", action="append", default=[], metavar="NAME=HEX")
    # CHOICE: the options are checked in `main`, not by argparse, so that a missing one gives a one-line message that
    # names the field and exit 2, not argparse's usage text.
    parser.add_argument("--code-digest", default=None)
    parser.add_argument("--out", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.code_digest is None:
            raise DeclarationError("--code-digest is required")
        if args.out is None:
            raise DeclarationError("--out is required")
        declaration = build_declaration(_parse_fingerprints(args.fingerprint), args.code_digest)
        text = declaration_json(declaration)
        try:
            # CHOICE: the declaration file is created exclusively, an existing file is never overwritten.
            with Path(args.out).open("x", encoding="utf-8", newline="") as handle:
                handle.write(text)
        except OSError as exc:
            raise DeclarationError("--out cannot be created (it may exist)") from exc
    except DeclarationError as exc:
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
