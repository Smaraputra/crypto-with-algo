"""The declaration of study SH1: entries, exits, delays, ids, counts, seeds. SANDBOX, exploration, no claim.

The axes are the constants of the grid of the study brief (`briefs/SH1-short-holds-draft8.md`, sections "The grid" and
"Rules of one cell") and of brief 57a, rulings D1 to D4. Every count is computed from the tuples below and is never
typed as a result. The flow constants of the taker-buy quantiles are declared here too. Nothing here scores a cell,
reads a bar or reads a file. The hashed declaration object of the run (fingerprints, code digest, JSON) is not built
here: the study's own brief builds it.

`sh1_signals` imports this module, never the reverse.
"""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import NamedTuple

from sandbox import t1_cells, t1_declaration

STUDY_KEY = "sh1_short_holds"
HELD_KEY = "sh1_short_holds_unrun"
TIMEFRAME = "5m"
SIZE = "f"
BASELINE_ID = "sh1-baseline-5m"
DELAYS = (0, 1)

# The 13 entry ids in the order of the grid table. The last four are the flow entries, which T1 does not have.
PRICE_ENTRIES = ("tsm3", "tsm12", "tsm48", "don12", "don48", "don288", "zs48-2", "zs48-3", "zs288-2")
FLOW_ENTRIES = ("tb1c", "tb12c", "tb1f", "tb12f")
ENTRIES = PRICE_ENTRIES + FLOW_ENTRIES

# The 11 exit ids. A time stop is `time = h` bars of the table, the other six are T1's own exits.
TIME_STOP_BARS = MappingProxyType({"t1": 1, "t3": 3, "t12": 12, "t24": 24, "t48": 48})
TIME_EXITS = tuple(TIME_STOP_BARS)
DYNAMIC_EXITS = ("sig", "tr2", "tr4", "s2tp4", "s2sig", "s2t40")
EXITS = TIME_EXITS + DYNAMIC_EXITS

# Ruling D3: the five seeds reserved by the coordinator on 2026-12-15, and the draw counts of the nulls.
REGISTERED_NULL_SEED = 20270261
SIGN_NULL_SEED = 20270262
SHIFT_VIEW_SEED = 20270263
CAUSAL_CASES_SEED = 20270264
TIMING_SEED = 515191
N_NULL_DRAWS = 200
N_SHIFT_OFFSETS = 200

# Study brief, "The grid": the quantiles of the taker-buy share b over its 2,016 bars before the bar (seven days of
# 5-minute bars), at least 1,008 of them defined, at the levels 0.1, 0.5 and 0.9 (`numpy.quantile`, linear default).
FLOW_WINDOW = 2016
FLOW_MIN_DEFINED = 1008
FLOW_LEVELS = (0.1, 0.5, 0.9)

FAMILIES = ("tsm", "don", "zs", "tb")
# Study brief, "Rules of one cell": a constant of the family, not T1's `flips`, which refuses a `tb` id.
FLIPPING_FAMILIES = ("tsm", "don")

_TSM_RE = re.compile(r"^tsm([1-9][0-9]*)$")
_DON_RE = re.compile(r"^don([1-9][0-9]*)$")
_ZS_RE = re.compile(r"^zs([1-9][0-9]*)-([1-9][0-9]*)$")
_TB_RE = re.compile(r"^tb([1-9][0-9]*)([cf])$")
_RECORD_ID = re.compile(t1_declaration.RECORD_ID_PATTERN)

__all__ = [
    "BASELINE_ID",
    "CAUSAL_CASES_SEED",
    "DELAYS",
    "DYNAMIC_EXITS",
    "ENTRIES",
    "EXITS",
    "FAMILIES",
    "FLIPPING_FAMILIES",
    "FLOW_ENTRIES",
    "FLOW_LEVELS",
    "FLOW_MIN_DEFINED",
    "FLOW_WINDOW",
    "HELD_KEY",
    "N_NULL_DRAWS",
    "N_SHIFT_OFFSETS",
    "PRICE_ENTRIES",
    "REGISTERED_NULL_SEED",
    "SHIFT_VIEW_SEED",
    "SIGN_NULL_SEED",
    "SIZE",
    "STUDY_KEY",
    "TIMEFRAME",
    "TIMING_SEED",
    "TIME_EXITS",
    "TIME_STOP_BARS",
    "CellParts",
    "DeclarationError",
    "EntryParts",
    "cell_count",
    "cell_id",
    "charged",
    "exit_rule",
    "family",
    "flips",
    "held_lines",
    "lines",
    "parse_cell_id",
    "parse_entry",
    "run_count",
]


class DeclarationError(ValueError):
    """The declaration is refused: an id, a delay or a flag that is not of the grid.

    # CHOICE: a subclass of ValueError, so that callers and tests can catch either.
    """


class CellParts(NamedTuple):
    """The three parts of a cell id: the entry id, the exit id and the delay (0 or 1).

    # CHOICE: a NamedTuple, so that `parse_cell_id` returns "the three parts" and they can also be read by name.
    """

    entry: str
    exit: str
    delay: int


class EntryParts(NamedTuple):
    """A parsed entry id: the family, its numeric parameters and, for `tb`, the variant (`c` or `f`, else empty).

    `tsm<k>` has (k,), `don<n>` has (n,), `zs<m>-<k>` has (m, k) and `tb<k>c` or `tb<k>f` has (k,).
    """

    family: str
    params: tuple[int, ...]
    variant: str


# 1. Entries and families


def parse_entry(entry_id: str) -> EntryParts:
    """Parse an entry id of the four grammars. Anything else is refused with a DeclarationError.

    # CHOICE: any well-formed id is accepted, not only the 13 declared ones, so that the unit tests can run the same
    # code with windows short enough to check by hand. T1's `ma` and `rsi` ids are not of these grammars: refused.
    """
    if not isinstance(entry_id, str):
        raise DeclarationError("an entry id must be a string")
    if match := _TSM_RE.fullmatch(entry_id):
        return EntryParts("tsm", (int(match.group(1)),), "")
    if match := _DON_RE.fullmatch(entry_id):
        return EntryParts("don", (int(match.group(1)),), "")
    if match := _ZS_RE.fullmatch(entry_id):
        window, level = int(match.group(1)), int(match.group(2))
        # CHOICE: a window of at least 2, as T1's `parse_entry` has it (a window of 1 has no standard deviation).
        if window < 2:
            raise DeclarationError("a zs id needs a window of at least 2")
        return EntryParts("zs", (window, level), "")
    if match := _TB_RE.fullmatch(entry_id):
        return EntryParts("tb", (int(match.group(1)),), match.group(2))
    raise DeclarationError(f"not an entry id of SH1: {entry_id!r}")


def family(entry_id: str) -> str:
    """The family of an entry id: one of `tsm`, `don`, `zs`, `tb`."""
    return parse_entry(entry_id).family


def flips(entry_id: str) -> bool:
    """Whether the signal exit of the entry flips the trade: True for `tsm` and `don`, False for `zs` and `tb`."""
    return family(entry_id) in FLIPPING_FAMILIES


# 2. Exits


def exit_rule(exit_id: str) -> t1_cells.ExitRule:
    """The `ExitRule` of one of the 11 exit ids. Anything else (T1's `t10` and `t40` included) is refused.

    A time stop is built directly with only `time` set, because T1's `exit_rule` knows T1's two time stops only. The
    six dynamic exits are T1's own, from `t1_cells.exit_rule`, unchanged.
    """
    if not isinstance(exit_id, str) or exit_id not in EXITS:
        raise DeclarationError(f"not an exit id of SH1: {exit_id!r}")
    if exit_id in TIME_STOP_BARS:
        return t1_cells.ExitRule(stop=None, target=None, trail=None, time=TIME_STOP_BARS[exit_id], signal=False)
    return t1_cells.exit_rule(exit_id)


# 3. Ids and counts


def _is_delay(delay: object) -> bool:
    return isinstance(delay, int) and not isinstance(delay, bool) and delay in DELAYS


def cell_id(entry: str, exit_id: str, delay: int) -> str:
    """The record id `sh1-<entry>-<exit>-5m-f-d<delay>`, for example `sh1-zs48-2-t12-5m-f-d0`.

    An entry, exit or delay that is not declared is refused, and so is a text that fails the runner's record id pattern.
    """
    if not isinstance(entry, str) or entry not in ENTRIES:
        raise DeclarationError(f"not an entry of SH1: {entry!r}")
    if not isinstance(exit_id, str) or exit_id not in EXITS:
        raise DeclarationError(f"not an exit of SH1: {exit_id!r}")
    if not _is_delay(delay):
        raise DeclarationError("the delay must be 0 or 1")
    text = f"sh1-{entry}-{exit_id}-{TIMEFRAME}-{SIZE}-d{delay}"
    if not _RECORD_ID.fullmatch(text):
        raise DeclarationError("the cell id does not match the record id pattern")
    return text


def _alternatives(values: tuple[str, ...]) -> str:
    return "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True))


_CELL_RE = re.compile(
    rf"^sh1-(?P<entry>{_alternatives(ENTRIES)})-(?P<exit>{_alternatives(EXITS)})"
    rf"-{re.escape(TIMEFRAME)}-{re.escape(SIZE)}-d(?P<delay>0|1)$"
)


def parse_cell_id(text: str) -> CellParts:
    """The (entry, exit, delay) of a declared cell id. Anything that does not round trip is refused."""
    if not isinstance(text, str):
        raise DeclarationError("a cell id must be a string")
    match = _CELL_RE.fullmatch(text)
    if match is None:
        raise DeclarationError("not a cell id of SH1")
    parts = CellParts(match["entry"], match["exit"], int(match["delay"]))
    if cell_id(parts.entry, parts.exit, parts.delay) != text:
        raise DeclarationError("the cell id does not round trip")
    return parts


def _entries(flow_run: bool) -> tuple[str, ...]:
    # CHOICE: `flow_run` must be a real bool (1 or "yes" is refused), because a wrong flag would change a count of N.
    if not isinstance(flow_run, bool):
        raise DeclarationError("flow_run must be a bool")
    return ENTRIES if flow_run else PRICE_ENTRIES


def _line_ids(entries: tuple[str, ...]) -> tuple[str, ...]:
    # The entry is the outermost loop, then the exit, then the delay innermost (ruling D1).
    return tuple(cell_id(entry, exit_id, delay) for entry in entries for exit_id in EXITS for delay in DELAYS)


def cell_count(flow_run: bool = True) -> int:
    """The delay-0 cells: entries times exits, 143 with the flow entries and 99 without them.

    # CHOICE: the brief names the count of cells but no function for it, so this one is added.
    """
    return len(_entries(flow_run)) * len(EXITS)


def lines(flow_run: bool) -> tuple[str, ...]:
    """The trial line ids that run, in order, without the baseline: 286 with the flow entries, 198 without them."""
    return _line_ids(_entries(flow_run))


def held_lines(flow_run: bool) -> tuple[str, ...]:
    """The 88 flow line ids when `flow_run` is False (counted under `HELD_KEY`), an empty tuple when it is True."""
    _entries(flow_run)
    return () if flow_run else _line_ids(FLOW_ENTRIES)


def run_count(flow_run: bool) -> int:
    """The lines that run plus the one baseline: 287 or 199, the module's `planned_cells` for Amendment 5."""
    return len(lines(flow_run)) + 1


def charged() -> int:
    """The charged tests: every line of the full grid plus the baseline, 287 whatever Stage 0 decides.

    The 88 flow lines stay counted under `HELD_KEY` when the flow entries are not run (study brief, "The grid").
    """
    return len(lines(True)) + 1
