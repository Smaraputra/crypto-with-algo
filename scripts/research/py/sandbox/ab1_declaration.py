"""The declaration and the grid generator of study AB1. SANDBOX, exploration, no claim.

The axes are the constants of the grid of the study brief (`briefs/AB1-absorption-and-retest-draft4.md`, sections "The
signals" and "Exits and the count"). One JSON holds them with the exit table, the signal constants, the counts, the
seven seeds, the dataset fingerprints, the hashes of the final brief and of the Stage 0 record, and the code digest, and
its sha256 is written into the handover before anything is scored. Nothing here scores a cell, reads a bar or draws a
number.

    python -m sandbox.ab1_declaration --fingerprint NAME=HEX ... --code-digest HEX --out FILE

The command prints the sha256 of the declaration and the four counts, nothing else.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from sandbox import ab1_profile, ab1_signals, k1_seeds, t1_declaration

TIMEFRAMES = ("1h", "4h", "1d")
# The family of an entry id, from the letters that start the id.
FAMILIES = MappingProxyType({"fp": "failed_push", "abs": "absorption", "exh": "exhaustion", "rt": "retest"})
# The 4 exit ids, each with the very parameters of T1's exit of the same id (built from T1's table, not retyped).
EXITS: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {exit_id: t1_declaration.EXITS[exit_id] for exit_id in ("t10", "tr2", "s2tp4", "s2t40")}
)
SIZES = ("f",)
DELAYS = (0, 1)

# The seven seeds of AB1. A seed is declared here and is passed to nothing that draws.
MODULE_SEED = 20270211  # the block shuffle of the registered study run
SIGN_SEED = 20270212  # the sign flip of the registered study run
CALIBRATION_SEED = 20270213  # the registered calibration
CASE_SEED = 20270214  # the synthetic frames of the study's causal cases
STUDY_TIMING_SEED = 515181  # the study's timing run
CALIBRATION_TIMING_SEED = 515182  # the calibration's timing run
CALIBRATION_SMOKE_SEED = 515183  # the calibration's smoke run
OWN_SEEDS = (
    MODULE_SEED,
    SIGN_SEED,
    CALIBRATION_SEED,
    CASE_SEED,
    STUDY_TIMING_SEED,
    CALIBRATION_TIMING_SEED,
    CALIBRATION_SMOKE_SEED,
)
# Reserved by the K1 family-size design and in no module yet.
FAMILY_SIZE_SEEDS = (20270201, 20270202, 20270203, 515171)
SEEDS_OF_OTHERS = k1_seeds.RESERVED_SEEDS + FAMILY_SIZE_SEEDS

BASELINE_ID_FORM = "ab1-baseline-{tf}"
# The record id pattern of the runner (`runner.py`), copied because the runner's constant is private. A test reads the
# runner's source and checks that this text is the one it compiles.
RECORD_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"
# CHOICE: the five pulls the declaration fingerprints, all required, none else: the bars (1h, 1d and the minutes of the
# intrabar profile), the funding and the repaired export laid over the bars.
FINGERPRINT_NAMES = ("um-1h", "um-1d", "um-1m", "um-funding", "research-p3c")
# The key of AB1's count in `sandbox/scan.py` (this module does not import `scan`).
PLANNED_KEY = "ab1_absorption_retest"

N_CELLS = 96
N_TRIAL_LINES = 192
N_CONTROLS = 3
N_CHARGED = 195

# The records of the study: the final brief, the Stage 0 record and its verdict. Stage 0 removed no entry (ruling 28 of
# the lead), so the grid above is the whole grid of the brief.
BRIEF_SHA256 = "fc7282f09def56d1f992e02d6cab3edabb4c5503f5c835aa022d428ee600ed94"
STAGE0_SHA256 = "ae1085f20e0d3700429099884f3166379ee6d4a134f2d1789d9905de80da11c7"
STAGE0_VERDICT_SHA256 = "f46d8407e65779f674a291cf9a7ce20aaaa0d2c39a64364a588e98bc5d4e3aec"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_RECORD_ID = re.compile(RECORD_ID_PATTERN)
_LETTERS = re.compile(r"^[a-z]+")

__all__ = [
    "BASELINE_ID_FORM",
    "BRIEF_SHA256",
    "CALIBRATION_SEED",
    "CALIBRATION_SMOKE_SEED",
    "CALIBRATION_TIMING_SEED",
    "CASE_SEED",
    "DELAYS",
    "ENTRIES",
    "EXITS",
    "FAMILIES",
    "FAMILY_SIZE_SEEDS",
    "FINGERPRINT_NAMES",
    "MODULE_SEED",
    "N_CELLS",
    "N_CHARGED",
    "N_CONTROLS",
    "N_TRIAL_LINES",
    "OWN_SEEDS",
    "PLANNED_KEY",
    "RECORD_ID_PATTERN",
    "SEEDS_OF_OTHERS",
    "SIGN_SEED",
    "SIZES",
    "STAGE0_SHA256",
    "STAGE0_VERDICT_SHA256",
    "STUDY_TIMING_SEED",
    "TIMEFRAMES",
    "Cell",
    "Declaration",
    "DeclarationError",
    "build_declaration",
    "cell_id",
    "control_ids",
    "declaration_hash",
    "declaration_json",
    "entries_from_ids",
    "expand_cells",
    "parse_cell_id",
    "refuse_reserved",
    "trial_lines",
]


class DeclarationError(ValueError):
    """The declaration is refused."""


def _hex64(value: object, what: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise DeclarationError(f"{what} must be 64 lowercase hex characters")
    return value


def entries_from_ids(ids: Iterable[str]) -> tuple[tuple[str, str], ...]:
    """The (id, family) pairs of the entry ids in the order given. An id whose letters are not in `FAMILIES` raises."""
    out: list[tuple[str, str]] = []
    for entry_id in ids:
        found = _LETTERS.match(entry_id) if isinstance(entry_id, str) else None
        if found is None or found.group(0) not in FAMILIES:
            raise DeclarationError(f"the entry id {entry_id!r} has no family in the table")
        out.append((entry_id, FAMILIES[found.group(0)]))
    return tuple(out)


# The 8 entry ids with their families, from the ids of `ab1_signals` (a test pins the ids and families).
ENTRIES = entries_from_ids(ab1_signals.ENTRY_IDS)

# Import-time checks: an AB1 seed that repeats or is reserved elsewhere stops the import with `k1_seeds.SeedError`, and
# a record hash that is not 64 lowercase hex characters stops it with `DeclarationError`.
k1_seeds.check_seed_table(OWN_SEEDS, SEEDS_OF_OTHERS)
_hex64(BRIEF_SHA256, "BRIEF_SHA256")
_hex64(STAGE0_SHA256, "STAGE0_SHA256")
_hex64(STAGE0_VERDICT_SHA256, "STAGE0_VERDICT_SHA256")


def refuse_reserved(seed: object, *, allow: Iterable[object] = ()) -> None:
    """Raise `k1_seeds.SeedError` when `seed` is not a plain int (a bool is refused), or is a seed of AB1 or one
    reserved elsewhere and is not in `allow`. Any other integer passes."""
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise k1_seeds.SeedError("the seed is not a plain int")
    if seed in (*OWN_SEEDS, *SEEDS_OF_OTHERS) and seed not in tuple(allow):
        raise k1_seeds.SeedError(f"seed {seed} is reserved by AB1 or by another study and may not be used here")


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
    """The record id `ab1-<entry>-<exit>-<tf>-<size>-d<delay>`, for example `ab1-abs20-s2tp4-4h-f-d0`."""
    text = f"ab1-{cell.entry}-{cell.exit}-{cell.timeframe}-{cell.size}-d{cell.delay}"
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
        rf"^ab1-(?P<entry>{_alternatives([e for e, _ in ENTRIES])})"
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
    """The 96 delay-0 cells, in the order timeframes, entries, exits (size f).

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
    """The 192 charged lines of kind trial: every cell at delay 0, then every cell at delay 1 in the same order."""
    base = expand_cells()
    return base + tuple(Cell(c.entry, c.exit, c.timeframe, c.size, 1) for c in base)


def control_ids() -> tuple[str, ...]:
    """The 3 baseline control lines, one per timeframe: `ab1-baseline-1h`, `ab1-baseline-4h`, `ab1-baseline-1d`."""
    return tuple(BASELINE_ID_FORM.format(tf=tf) for tf in TIMEFRAMES)


def _generated_counts() -> dict[str, int]:
    cells = len(expand_cells())
    lines = len(trial_lines())
    controls = len(control_ids())
    return {"cells": cells, "trialLines": lines, "controls": controls, "charged": lines + controls}


def _counts() -> dict[str, int]:
    return {"cells": N_CELLS, "trialLines": N_TRIAL_LINES, "controls": N_CONTROLS, "charged": N_CHARGED}


# 2. The declaration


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
    case_seed: int
    study_timing_seed: int
    calibration_timing_seed: int
    calibration_smoke_seed: int
    counts: Mapping[str, int]
    fingerprints: Mapping[str, str]
    code_digest: str

    def __post_init__(self) -> None:
        for name, value, declared in (
            ("module_seed", self.module_seed, MODULE_SEED),
            ("sign_seed", self.sign_seed, SIGN_SEED),
            ("calibration_seed", self.calibration_seed, CALIBRATION_SEED),
            ("case_seed", self.case_seed, CASE_SEED),
            ("study_timing_seed", self.study_timing_seed, STUDY_TIMING_SEED),
            ("calibration_timing_seed", self.calibration_timing_seed, CALIBRATION_TIMING_SEED),
            ("calibration_smoke_seed", self.calibration_smoke_seed, CALIBRATION_SMOKE_SEED),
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
            "study": "ab1-absorption-retest",
            "label": "SANDBOX, exploration, no claim",
            "axes": {
                "timeframes": list(TIMEFRAMES),
                "entries": [{"id": entry, "family": family} for entry, family in ENTRIES],
                "exits": _plain(EXITS),
                "sizes": list(SIZES),
                "delays": list(DELAYS),
                "baselineIdForm": BASELINE_ID_FORM,
                "recordIdPattern": RECORD_ID_PATTERN,
                "signal": {
                    "lookbacks": list(ab1_signals.LOOKBACKS),
                    "referenceMin": ab1_signals.M_REFERENCE,
                    "retestWindow": ab1_signals.RETEST_WINDOW,
                    "buckets": ab1_profile.K,
                },
            },
            "counts": dict(self.counts),
            "seeds": {
                "module": self.module_seed,
                "sign": self.sign_seed,
                "calibration": self.calibration_seed,
                "case": self.case_seed,
                "studyTiming": self.study_timing_seed,
                "calibrationTiming": self.calibration_timing_seed,
                "calibrationSmoke": self.calibration_smoke_seed,
            },
            "record": {"brief": BRIEF_SHA256, "stage0": STAGE0_SHA256, "stage0Verdict": STAGE0_VERDICT_SHA256},
            "fingerprints": dict(self.fingerprints),
            "codeDigest": self.code_digest,
        }


def build_declaration(fingerprints: Mapping[str, str], code_digest: str) -> Declaration:
    """The declaration of the grid for the pulls' fingerprints and the module's code digest."""
    return Declaration(
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        calibration_seed=CALIBRATION_SEED,
        case_seed=CASE_SEED,
        study_timing_seed=STUDY_TIMING_SEED,
        calibration_timing_seed=CALIBRATION_TIMING_SEED,
        calibration_smoke_seed=CALIBRATION_SMOKE_SEED,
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
    parser = argparse.ArgumentParser(prog="python -m sandbox.ab1_declaration")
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
