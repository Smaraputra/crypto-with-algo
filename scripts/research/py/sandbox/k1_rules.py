"""The K1 family book, a fixed-divisor average of daily columns. SANDBOX, exploration, no claim.

A K1 line is the equal-weight average of the stored daily series of the delay-0 book cells of one module, signal and
direction. `family_line` turns the daily columns of the n declared cells of a family into the columns of the family
line with a FIXED divisor n: a cell with no figure stays in the divisor and contributes zero on every day, and a cell
contributes zero before its own first day. The registered calibration and the study both call it, so it is small on
purpose and both will bind it by its sha256. `arm_line` is the same average for the delay arm, on the days of the
delay-0 line. The file reads no file and no network, prints nothing, holds no seed and builds no random generator.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from sandbox import book

__all__ = [
    "TOL",
    "Component",
    "Line",
    "RuleError",
    "arm_line",
    "check_component",
    "component_of_series",
    "family_line",
    "figure_rule",
]

TOL = 1e-12

_COLUMNS = ("gross", "cost", "funding", "net_ex_funding", "net")


class RuleError(ValueError):
    """A component, a grid length or an argument that the family book refuses. The message shows no value."""


@dataclass(frozen=True, eq=False)
class Component:
    """One cell's daily columns from its first day `start` (an index of the day grid) to the last day of the grid."""

    start: int
    gross: np.ndarray
    cost: np.ndarray
    funding: np.ndarray
    net_ex_funding: np.ndarray
    net: np.ndarray
    tested_gross: np.ndarray | None
    tested_net: np.ndarray | None


@dataclass(frozen=True, eq=False)
class Line:
    """A family line from day `start` to the last day of the grid. `n` is the fixed divisor (the declared cells of the
    family), `with_figure` the number of them that contributed."""

    n: int
    with_figure: int
    start: int
    gross: np.ndarray
    cost: np.ndarray
    funding: np.ndarray
    net_ex_funding: np.ndarray
    net: np.ndarray
    tested_gross: np.ndarray | None
    tested_funding: np.ndarray | None
    tested_net: np.ndarray | None


def figure_rule(tested_net: np.ndarray | None) -> bool:
    """X1's rule for a line with a figure: at least `book.MIN_STAT_DAYS` days and a tested t that is not NaN."""
    if tested_net is None or len(tested_net) < book.MIN_STAT_DAYS:
        return False
    return not math.isnan(book.t_stat(tested_net))


def component_of_series(series: book.Series) -> Component:
    """The fields of a `book.Series` of the same names, copying nothing and checking nothing."""
    return Component(
        start=series.start,
        gross=series.gross,
        cost=series.cost,
        funding=series.funding,
        net_ex_funding=series.net_ex_funding,
        net=series.net,
        tested_gross=series.tested_gross,
        tested_net=series.tested_net,
    )


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_index(value: object) -> bool:
    """A Python int or a numpy integer, never a bool."""
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _check_array(name: str, arr: object, length: int) -> None:
    if not isinstance(arr, np.ndarray) or arr.dtype != np.float64 or arr.ndim != 1:
        raise RuleError(f"{name} must be a 1-D float64 array")
    if arr.shape[0] != length:
        raise RuleError(f"{name} must hold one value per day from its start to the end of the grid")
    if not np.isfinite(arr).all():
        raise RuleError(f"{name} must hold finite values only")


def check_component(component: Component, t_len: int) -> None:
    """Refuse a component that is not a well-formed set of daily columns on a grid of `t_len` days."""
    # CHOICE: the brief gives `t_len` no rule for `check_component` itself. It takes the plain int of `family_line`
    # (a bool and a numpy integer are refused) but allows 0, because only `family_line` demands at least 1.
    if not _is_plain_int(t_len) or t_len < 0:
        raise RuleError("t_len must be a non-negative plain int")
    # CHOICE: a value that is not a `Component` is refused here with a `RuleError` too (the brief lists the checks of
    # a component's fields only).
    if not isinstance(component, Component):
        raise RuleError("component must be a Component")
    if not _is_index(component.start) or not 0 <= component.start <= t_len:
        raise RuleError("start must be an int between 0 and the number of days")
    length = t_len - int(component.start)
    for name in _COLUMNS:
        _check_array(name, getattr(component, name), length)
    if (component.tested_gross is None) != (component.tested_net is None):
        raise RuleError("tested_gross and tested_net must both be given or both be None")
    if component.tested_gross is not None:
        _check_array("tested_gross", component.tested_gross, length)
        _check_array("tested_net", component.tested_net, length)
    if np.max(np.abs(component.net_ex_funding - (component.gross - component.cost)), initial=0.0) > TOL:
        raise RuleError("net_ex_funding breaks the book identity gross less cost")
    if np.max(np.abs(component.net - (component.gross - component.cost - component.funding)), initial=0.0) > TOL:
        raise RuleError("net breaks the book identity gross less cost less funding")


# CHOICE: `components` must be a `Sequence` that is not a str or bytes (the brief says "a sequence"), so a lone
# `Component` or an iterator is refused with a `RuleError` and is not read as one entry.
def _entries(components: Sequence[Component | None]) -> tuple[Component | None, ...]:
    if isinstance(components, (str, bytes)) or not isinstance(components, Sequence):
        raise RuleError("components must be a sequence")
    return tuple(components)


def family_line(components: Sequence[Component | None], *, t_len: int, start: int | None = None) -> Line | None:
    """The family line of n cells with the fixed divisor n, or None when no cell has a figure.

    `components` holds one entry per declared cell in the declared order, a `Component` or None (a cell with no figure,
    which stays in the divisor and contributes zero). The line starts on the smallest `start` of the components, or on
    `start` when given (the delay arm). For each column the components are added in the given order onto zeros, each on
    the slice of its own days, and the whole array is divided ONCE by n.
    """
    # CHOICE: the refusals are raised in this order: the sequence, n, `t_len`, `start`, the entry types, each component,
    # then a mix of tested arrays. The brief fixes the refusals and not their order.
    entries = _entries(components)
    n = len(entries)
    if n < 1:
        raise RuleError("a family needs at least one declared cell")
    if not _is_plain_int(t_len) or t_len < 1:
        raise RuleError("t_len must be a plain int of at least 1")
    if start is not None and (not _is_index(start) or not 0 <= start <= t_len):
        raise RuleError("start must be an int between 0 and the number of days")
    for entry in entries:
        if entry is not None and not isinstance(entry, Component):
            raise RuleError("an entry must be a Component or None")
    present = [entry for entry in entries if entry is not None]
    for entry in present:
        check_component(entry, t_len)
    if not present:
        return None
    with_tested = [entry.tested_gross is not None for entry in present]
    if any(with_tested) and not all(with_tested):
        raise RuleError("components with and without tested arrays cannot be mixed")
    has_tested = all(with_tested)

    line_start = int(min(entry.start for entry in present)) if start is None else int(start)
    size = t_len - line_start
    out = {name: np.zeros(size) for name in _COLUMNS}
    tested_gross = np.zeros(size) if has_tested else None
    tested_funding = np.zeros(size) if has_tested else None
    tested_net = np.zeros(size) if has_tested else None
    for entry in present:
        first = int(entry.start)
        skip = max(0, line_start - first)
        dest = max(0, first - line_start)
        for name in _COLUMNS:
            out[name][dest:] += getattr(entry, name)[skip:]
        if has_tested:
            assert tested_gross is not None and tested_funding is not None and tested_net is not None
            assert entry.tested_gross is not None and entry.tested_net is not None
            cell_gross = entry.tested_gross[skip:]
            cell_net = entry.tested_net[skip:]
            tested_gross[dest:] += cell_gross
            tested_net[dest:] += cell_net
            tested_funding[dest:] += cell_gross - entry.cost[skip:] - cell_net
    return Line(
        n=n,
        with_figure=len(present),
        start=line_start,
        gross=out["gross"] / n,
        cost=out["cost"] / n,
        funding=out["funding"] / n,
        net_ex_funding=out["net_ex_funding"] / n,
        net=out["net"] / n,
        tested_gross=None if tested_gross is None else tested_gross / n,
        tested_funding=None if tested_funding is None else tested_funding / n,
        tested_net=None if tested_net is None else tested_net / n,
    )


def arm_line(components: Sequence[Component | None], *, t_len: int, line: Line | None) -> Line | None:
    """The delay arm of a delay-0 family line: the same average on the days of `line`.

    `components` are the delay-1 components of the same cells in the same order. A component contributes its columns on
    the days of its own series that are days of the arm and zero on the others, and the rows it has before the arm's
    first day are dropped. `t_len` must be the grid length of `line`, so an arm on another day grid is refused.
    """
    if line is None:
        return None
    entries = _entries(components)
    if len(entries) != line.n:
        raise RuleError("the arm needs one entry per cell of its delay-0 line")
    if not _is_plain_int(t_len) or len(line.gross) != t_len - line.start:
        raise RuleError("the arm needs the day grid of its delay-0 line")
    return family_line(entries, t_len=t_len, start=line.start)
