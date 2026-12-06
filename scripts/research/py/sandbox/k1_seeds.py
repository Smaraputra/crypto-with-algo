"""K1 seeds, the seeds reserved by other studies and the grammar of a K1 line id. SANDBOX, exploration, no claim.

K1 (the combinations module, study brief draft 8 with its XS2 addendum) scores no new signal: a K1 line is the
equal-weight average, with a fixed divisor, of the stored daily series of the delay-0 book cells of one module,
signal and direction. This file holds the ten seeds K1 owns, the literal list of every seed that another study or check
has reserved, the refusal of a reserved seed, the module names and the id of a K1 line. It imports nothing but the
standard library, builds no random generator and passes a seed to no function but its own `check_seed_table`.

The rule every later K1 file keeps (gate note N1 of the addendum) binds the seven calibration seeds only:
`CALIBRATION_SEED_X1`, `CALIBRATION_SEED_C1M`, `CALIBRATION_SEED_XS2`, `CALIBRATION_TIMING_SEED`, `TRIAL_SEED_X1`,
`TRIAL_SEED_C1M` and `TRIAL_SEED_XS2`. A generator is built from one of them only with one of the listed keys of the
calibration's draw order, `[seed, k, s, p]`, `[seed, k, s, p, 1, f]` or `[seed, k, s, p, 2, a, b]`, and never as a bare
`default_rng(seed)` or with a shorter list. The reason is that numpy mixes an entropy list shorter than four words as
if zeros filled it, so such a generator would repeat the main generator of kind 0, shape 0, panel 0 of that seed. The
rule does not bind `MODULE_SEED`, `SIGN_SEED` and `STUDY_TIMING_SEED`, with which no calibration key starts: the
study's build brief fixes their generators (the per-line generator `book.cell_rng(MODULE_SEED, line_id)`, the shared
sign draws as `x1_cells.sign_matrix` builds them from `[seed]`, and the runner's look-ahead check, which builds
`default_rng(context.seed)` from the config's seed). This file itself builds none.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

__all__ = [
    "BASELINE_ID",
    "CALIBRATION_SEED_C1M",
    "CALIBRATION_SEED_X1",
    "CALIBRATION_SEED_XS2",
    "CALIBRATION_TIMING_SEED",
    "DELAYS",
    "DIRECTIONS",
    "MODULES",
    "MODULE_SEED",
    "OWN_SEEDS",
    "RESERVED_SEEDS",
    "SEEDS_OF_OTHERS",
    "SIGN_SEED",
    "STUDY_TIMING_SEED",
    "TRIAL_SEED_C1M",
    "TRIAL_SEED_X1",
    "TRIAL_SEED_XS2",
    "SeedError",
    "check_seed_table",
    "line_id",
    "parse_line_id",
    "refuse_reserved",
]

# 1. The seeds K1 owns

CALIBRATION_SEED_X1 = 20270125
MODULE_SEED = 20270126
SIGN_SEED = 20270127
CALIBRATION_TIMING_SEED = 20270128
CALIBRATION_SEED_C1M = 20270129
CALIBRATION_SEED_XS2 = 20270131
TRIAL_SEED_X1 = 60351
TRIAL_SEED_C1M = 60353
TRIAL_SEED_XS2 = 60355
STUDY_TIMING_SEED = 515154

OWN_SEEDS = (
    CALIBRATION_SEED_X1,
    MODULE_SEED,
    SIGN_SEED,
    CALIBRATION_TIMING_SEED,
    CALIBRATION_SEED_C1M,
    CALIBRATION_SEED_XS2,
    TRIAL_SEED_X1,
    TRIAL_SEED_C1M,
    TRIAL_SEED_XS2,
    STUDY_TIMING_SEED,
)

# 2. The seeds another study or check has reserved, written out (no import, no computation from another module)

# CHOICE: the scope is every seed that the non-test code of the `sandbox` package or a sandbox brief uses for a study,
# a calibration, a trial, a timing command or a check, as brief 33a section 5.1 lists them. The seeds of the `r4`
# package are not in it and none of them equals a K1 seed. 20260905 and 20260906 are the C1m look-ahead checks'
# `CAUSAL_SEED + 1` and `+ 2`, and 4117 is XS2's `CAUSAL_SEED`.
SEEDS_OF_OTHERS = (
    *range(20261201, 20261214),
    20261220,
    20261221,
    20261222,
    20261230,
    20270111,
    20270112,
    20270113,
    20270114,
    515151,
    515152,
    515153,
    515155,
    515156,
    515157,
    515160,
    515161,
    5150707,
    424242,
    20260904,
    20260905,
    20260906,
    4117,
    777,
    778,
    779,
    60331,
    60341,
)

RESERVED_SEEDS = OWN_SEEDS + SEEDS_OF_OTHERS


class SeedError(ValueError):
    """A seed table that is inconsistent, or a seed that is reserved or not a plain int."""


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_seed_table(own: Iterable[object], others: Iterable[object]) -> None:
    """Refuse a repeated value in either table, a value shared by the two, or an entry that is not a plain int."""
    own_values = tuple(own)
    other_values = tuple(others)
    for entry in (*own_values, *other_values):
        if not _is_plain_int(entry):
            raise SeedError("a seed table entry is not a plain int")
    if len(set(own_values)) != len(own_values):
        raise SeedError("the own seeds repeat a value")
    if len(set(other_values)) != len(other_values):
        raise SeedError("the seeds of others repeat a value")
    if set(own_values) & set(other_values):
        raise SeedError("the own seeds and the seeds of others share a value")


def refuse_reserved(seed: object, *, allow: Iterable[object] = ()) -> None:
    """Raise `SeedError` when `seed` is not a plain int, or is reserved and not in `allow`. Any other integer passes."""
    if not _is_plain_int(seed):
        raise SeedError("the seed is not a plain int")
    if seed in RESERVED_SEEDS and seed not in tuple(allow):
        raise SeedError(f"seed {seed} is reserved by a registered run or by K1 and may not be used here")


check_seed_table(OWN_SEEDS, SEEDS_OF_OTHERS)

# 3. Modules and the grammar of a line id

MODULES = ("x1", "c1m", "xs2")
DIRECTIONS = ("mom", "rev")
DELAYS = (0, 1)
BASELINE_ID = "k1-baseline-flat"

# CHOICE: the signal grammar is spelled with explicit ASCII ranges and matched with `fullmatch`, so a non-ASCII letter,
# a trailing newline and a hyphen are all refused. `parse_line_id` also checks that `line_id` writes back the same text.
_SIGNAL = r"[A-Za-z][A-Za-z0-9]*"
_ID_PATTERN = re.compile(rf"k1-fam-({'|'.join(MODULES)})-({_SIGNAL})-({'|'.join(DIRECTIONS)})-d([01])")
_SIGNAL_PATTERN = re.compile(_SIGNAL)


def line_id(module: object, signal: object, direction: object, delay: object) -> str:
    """`k1-fam-<module>-<signal>-<direction>-d<delay>`, for example `k1-fam-x1-ret-mom-d0`."""
    if not isinstance(module, str) or module not in MODULES:
        raise ValueError("module must be one of the K1 modules")
    if not isinstance(direction, str) or direction not in DIRECTIONS:
        raise ValueError("direction must be one of the directions")
    if not _is_plain_int(delay) or delay not in DELAYS:
        raise ValueError("delay must be a plain int, 0 or 1")
    if not isinstance(signal, str) or _SIGNAL_PATTERN.fullmatch(signal) is None:
        raise ValueError("signal must be ASCII letters and digits and start with a letter")
    return f"k1-fam-{module}-{signal}-{direction}-d{delay}"


def parse_line_id(text: object) -> tuple[str, str, str, int]:
    """The inverse of `line_id`: (module, signal, direction, delay). `ValueError` for any other text."""
    if not isinstance(text, str):
        raise ValueError("a line id must be a string")
    found = _ID_PATTERN.fullmatch(text)
    if found is None:
        raise ValueError("not a K1 line id")
    module, signal, direction, delay = found.group(1), found.group(2), found.group(3), int(found.group(4))
    if line_id(module, signal, direction, delay) != text:
        raise ValueError("not a K1 line id")
    return module, signal, direction, delay
