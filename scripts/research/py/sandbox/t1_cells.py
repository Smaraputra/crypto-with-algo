"""The cell engine of study T1: one entry, one exit, one delay arm on one coin. SANDBOX, exploration, no claim.

A cell is a pure function of one coin's bars and of the entry signals computed from them (`t1_signals`). This module
reads no file, no pull and no network. The specification is `briefs/T1-time-series-exits-draft4.md`, "Rules of one
cell", and build brief 30b, which lists the order of events inside a bar. In short, for a bar j:

    A. opening fills at O[j]: a pending signal exit, a time stop, then a pending entry
    B. intrabar checks of a position open during bar j: gap through the stop, stop, trailing stop, target
    C. a position still open holds bar j, from O[j] to O[j + 1] (to C[n - 1] on the last bar)
    D. signals at the close of j: schedule a signal exit, then act on a fresh trigger only when the cell is flat

Two implementations follow the same text and must agree on every array and every column:

* `reference_run_cell` loops over bars. It is the specification in code and is written for clarity.
* `run_cell` loops over TRADES. For a trade it finds the first bar of each exit with numpy on a window (a trailing level
  from `np.maximum.accumulate`, the first signal-exit bar from the sorted indices of the exit condition, the next fresh
  trigger by `np.searchsorted`). A trade that ends in a few bars costs a few operations. Complexity: O(n) to allocate
  the outputs, then O(T log m + W) in all, with T the number of trades, m the number of triggers and W the total length
  of the windows scanned. A window is read in chunks of 64, 128, 256 bars and so on up to the earliest open-based exit
  or the end, and a trade stops reading at its first touch, so W is at most twice the total holding plus 64 per trade.

Every price relative is stored per bar (`CellRun.rel`), so the log return is `side * ln(rel)` and the simple return of
rule C4 is the one-line wrapper `simple_returns` (a test undoes it and reproduces the log figure).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from sandbox import t1_declaration, t1_signals

KIND_TIME = "time"
KIND_SIGNAL = "signal"
KIND_STOP = "stop"
KIND_TARGET = "target"
KIND_TRAIL = "trail"
KIND_END = "end"
EXIT_KINDS = (KIND_TIME, KIND_SIGNAL, KIND_STOP, KIND_TARGET, KIND_TRAIL, KIND_END)

TRADE_COLUMNS = (
    "sign",
    "signalIdx",
    "entryIdx",
    "exitIdx",
    "entryPrice",
    "exitPrice",
    "unit",
    "exitKind",
    "intrabar",
    "stopLevel",
    "targetLevel",
    "exitSignalIdx",
    "markedOpen",
    "carried",
)
_TRADE_DTYPES = {
    "sign": np.int8,
    "signalIdx": np.int64,
    "entryIdx": np.int64,
    "exitIdx": np.int64,
    "entryPrice": np.float64,
    "exitPrice": np.float64,
    "unit": np.float64,
    "exitKind": object,
    "intrabar": np.bool_,
    "stopLevel": np.float64,
    "targetLevel": np.float64,
    "exitSignalIdx": np.int64,
    "markedOpen": np.bool_,
    "carried": np.bool_,
}

# CHOICE: the first window a trade reads is 64 bars and each next one doubles, so that a trade that ends in a few bars
# reads a few and a long one reads at most twice its holding. It changes no result.
FIRST_CHUNK = 64

__all__ = [
    "EXIT_KINDS",
    "FIRST_CHUNK",
    "KIND_END",
    "KIND_SIGNAL",
    "KIND_STOP",
    "KIND_TARGET",
    "KIND_TIME",
    "KIND_TRAIL",
    "TRADE_COLUMNS",
    "CellRun",
    "ExitRule",
    "exit_rule",
    "flips",
    "log_returns",
    "reference_run_cell",
    "run_cell",
    "simple_returns",
]


# 1. The exit rules and the families


@dataclass(frozen=True)
class ExitRule:
    """One of the exits of the declaration: one or two components, the first to occur ends the trade.

    `stop`, `target` and `trail` are distances in units of `u` (long: stop `P0 - stop * u`, target `P0 + target * u`),
    `time` is a time stop in bars and `signal` says whether the signal exit is a component.
    """

    stop: float | None
    target: float | None
    trail: float | None
    time: int | None
    signal: bool

    def __post_init__(self) -> None:
        for name in ("stop", "target", "trail"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0
            ):
                raise ValueError(f"{name} must be None or a finite number of at least 0")
        if self.time is not None and (isinstance(self.time, bool) or not isinstance(self.time, int) or self.time < 1):
            raise ValueError("time must be None or an integer of at least 1")
        if not isinstance(self.signal, bool):
            raise ValueError("signal must be a bool")
        parts = [self.stop is not None, self.target is not None, self.trail is not None]
        parts += [self.time is not None, self.signal]
        if not 1 <= sum(parts) <= 2:
            raise ValueError("an exit rule has one or two components")
        if self.stop is not None and self.trail is not None:
            raise ValueError("a stop and a trailing stop do not go together")
        if self.signal and self.time is not None:
            raise ValueError("a signal exit and a time stop do not go together")


def exit_rule(exit_id: str) -> ExitRule:
    """The rule of one of the 8 declared exit ids, from the declaration's exit table. Unknown ids are refused."""
    if not isinstance(exit_id, str) or exit_id not in t1_declaration.EXITS:
        raise ValueError(f"unknown exit id {exit_id!r}")
    row = t1_declaration.EXITS[exit_id]

    def number(value: object) -> float | None:
        return None if value is None else float(value)  # type: ignore[arg-type]

    time_bars = row["timeBars"]
    return ExitRule(
        stop=number(row["stop"]),
        target=number(row["target"]),
        trail=number(row["trail"]),
        time=None if time_bars is None else int(time_bars),
        signal="signal" in str(row["kind"]).split("+"),
    )


def flips(entry_id: str) -> bool:
    """Whether the signal exit of the entry family flips: cross, Donchian and sign yes, z-score and RSI no."""
    return t1_signals.parse_entry(entry_id).kind in ("ma", "don", "tsm")


# 2. The result


@dataclass
class CellRun:
    """The result of one cell on one coin. All arrays have one value per bar.

    `held` is True where a trade holds the bar, `side` is +1 or -1 there and 0 elsewhere, `rel` is `P_end / P_start`
    on held bars and 1.0 elsewhere, `cost` is `cost_per_side` times the fills on the bar, `position_at_open` is the side
    held right after the opening fills of the bar and before its intrabar checks (it is the real position on every
    bar, also before `score_from`), and `dropped_entries` counts the entries whose fill bar does not exist.
    """

    trades: pd.DataFrame
    held: np.ndarray
    side: np.ndarray
    rel: np.ndarray
    cost: np.ndarray
    position_at_open: np.ndarray
    dropped_entries: int


def log_returns(run: CellRun) -> np.ndarray:
    """The gross log return of every bar: `side * ln(rel)`, 0 on a bar that no trade holds."""
    return run.side * np.log(run.rel)


def simple_returns(run: CellRun) -> np.ndarray:
    """The gross simple return of every bar: `side * (rel - 1)`. This is the one change rule C4a allows."""
    return run.side * (run.rel - 1.0)


# 3. Inputs


@dataclass(frozen=True, eq=False)
class _Inputs:
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    unit: np.ndarray
    exit_long: np.ndarray
    exit_short: np.ndarray
    fresh_long: np.ndarray
    fresh_short: np.ndarray
    rule: ExitRule
    delay: int
    cost: float
    score_from: int
    flip: bool

    @property
    def n(self) -> int:
        return len(self.open)


def _prices(values: object, name: str) -> np.ndarray:
    try:
        arr = np.asarray(values, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if arr.ndim != 1 or len(arr) == 0:
        raise ValueError(f"{name} must be a non-empty 1-D array")
    if not (np.isfinite(arr) & (arr > 0.0)).all():
        raise ValueError(f"{name} must be finite and greater than 0")
    return arr


def _flags(values: object, name: str, n: int) -> np.ndarray:
    arr = np.asarray(values)
    if arr.dtype != np.bool_ or arr.shape != (n,):
        raise ValueError(f"{name} must be a bool array of the length of the bars")
    return arr


def _whole(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _prepare(
    open_: object,
    high: object,
    low: object,
    close: object,
    unit: object,
    state: t1_signals.EntryState,
    fresh_long: object,
    fresh_short: object,
    rule: ExitRule,
    delay: object,
    cost_per_side: object,
    score_from: object,
    flip: object,
) -> _Inputs:
    o, h, lo, c = (_prices(v, nm) for v, nm in ((open_, "open"), (high, "high"), (low, "low"), (close, "close")))
    n = len(o)
    if not len(h) == len(lo) == len(c) == n:
        raise ValueError("open, high, low and close must have the same length")
    # CHOICE: a bar whose range does not hold its own open and close is refused, not repaired: the exit logic reads the
    # range and silently wrong ranges would give silently wrong exits.
    if (h < lo).any() or (h < np.maximum(o, c)).any() or (lo > np.minimum(o, c)).any():
        raise ValueError("a bar has a high below its low, its open or its close, or a low above them")
    try:
        u = np.asarray(unit, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError("unit must be numeric") from exc
    if u.shape != (n,):
        raise ValueError("unit must be a 1-D array of the length of the bars")
    with np.errstate(invalid="ignore"):
        if (u < 0.0).any():
            raise ValueError("unit must not be negative")
    if not isinstance(state, t1_signals.EntryState):
        raise ValueError("state must be an EntryState")
    exit_long = _flags(state.exit_long, "state.exit_long", n)
    exit_short = _flags(state.exit_short, "state.exit_short", n)
    fl = _flags(fresh_long, "fresh_long", n)
    fs = _flags(fresh_short, "fresh_short", n)
    if (fl & fs).any():
        raise ValueError("fresh_long and fresh_short are both true on one bar")
    if ((fl | fs) & ~np.isfinite(u)).any():
        raise ValueError("a fresh trigger on a bar with no finite unit (apply t1_signals.with_unit first)")
    if not isinstance(rule, ExitRule):
        raise ValueError("rule must be an ExitRule")
    if not _whole(delay) or delay not in (0, 1):
        raise ValueError("delay must be 0 or 1")
    if (
        isinstance(cost_per_side, (bool, np.bool_))
        or not isinstance(cost_per_side, (int, float, np.integer, np.floating))
        or not math.isfinite(cost_per_side)
        or cost_per_side < 0.0
    ):
        raise ValueError("cost_per_side must be a finite number of at least 0")
    if not _whole(score_from) or not 0 <= int(score_from) < n:  # type: ignore[call-overload]
        raise ValueError("score_from must be an integer from 0 to the last bar")
    if not isinstance(flip, (bool, np.bool_)):
        raise ValueError("flip must be a bool")
    return _Inputs(
        o,
        h,
        lo,
        c,
        u,
        exit_long,
        exit_short,
        fl,
        fs,
        rule,
        int(delay),  # type: ignore[call-overload]
        float(cost_per_side),  # type: ignore[arg-type]
        int(score_from),  # type: ignore[call-overload]
        bool(flip),
    )


def _trades_frame(rows: list[tuple]) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=list(TRADE_COLUMNS))
    for name, dtype in _TRADE_DTYPES.items():
        frame[name] = frame[name].astype(dtype)
    return frame


def _result(
    p: _Inputs,
    rows: list[tuple],
    held: np.ndarray,
    side: np.ndarray,
    rel: np.ndarray,
    cost: np.ndarray,
    position_at_open: np.ndarray,
    dropped: int,
) -> CellRun:
    return CellRun(
        trades=_trades_frame(rows),
        held=held,
        side=side,
        rel=rel,
        cost=cost,
        position_at_open=position_at_open,
        dropped_entries=dropped,
    )


# 4. The reference loop, bar by bar


class _Pos:
    """An open position of the reference loop."""

    __slots__ = ("best", "carried", "entry", "last_trail", "p0", "sig_idx", "sign", "stop", "target", "u")

    def __init__(self, sign: int, sig_idx: int, entry: int, p0: float, u: float, rule: ExitRule) -> None:
        self.sign = sign
        self.sig_idx = sig_idx
        self.entry = entry
        self.p0 = p0
        self.u = u
        self.stop = None if rule.stop is None else p0 - sign * (rule.stop * u)
        self.target = None if rule.target is None else p0 + sign * (rule.target * u)
        # The best price since the entry for the trailing level: the highest high of a long, the lowest low of a short,
        # through the previous bar. It starts at P0.
        self.best = p0
        self.last_trail = math.nan
        self.carried = False


def reference_run_cell(
    open_: object,
    high: object,
    low: object,
    close: object,
    unit: object,
    state: t1_signals.EntryState,
    fresh_long: object,
    fresh_short: object,
    rule: ExitRule,
    delay: object,
    cost_per_side: object,
    score_from: object = 0,
    *,
    flip: object,
) -> CellRun:
    """The plain bar-by-bar loop of one cell, the specification in code. `run_cell` must equal it.

    The arguments are those of `run_cell`. `state` is the `EntryState` after `t1_signals.with_unit(state, unit)`,
    `fresh_long` and `fresh_short` come from `t1_signals.fresh(state)`, `flip` says whether the entry family's signal
    exit flips (`flips(entry_id)`). Weight is always 1.

    # CHOICE: a signal exit that is already pending is not scheduled again on a later bar (with a delay of one bar the
    # exit condition is still true on the bar between the signal and its fill). The first schedule stands.
    # CHOICE: the end of the data closes a trade after the signals of the last bar are read, so that a signal exit or a
    # flip on the last bar is seen (its fill bar does not exist, the exit is not made, a flip entry is dropped and
    # counted).
    # CHOICE: an entry whose fill bar does not exist is dropped and counted, and it still counts as pending, so a later
    # trigger on the bar between the signal and the missing fill bar is ignored and not counted a second time.
    # CHOICE: a trade that exits at the open of `score_from` (or before it) holds no bar of the span: it is not in the
    # trades frame and charges nothing, its exit cost included.
    """
    p = _prepare(
        open_, high, low, close, unit, state, fresh_long, fresh_short, rule, delay, cost_per_side, score_from, flip
    )
    n, d, k, cps = p.n, p.delay, p.score_from, p.cost
    o, h, lo, c, u = (a.tolist() for a in (p.open, p.high, p.low, p.close, p.unit))
    fl, fs = p.fresh_long.tolist(), p.fresh_short.tolist()
    xl, xs = p.exit_long.tolist(), p.exit_short.tolist()
    held = [False] * n
    side = [0] * n
    rel = [1.0] * n
    cost = [0.0] * n
    at_open = [0] * n
    rows: list[tuple] = []
    dropped = 0
    pos: _Pos | None = None
    pend_exit: int | None = None
    pend_entry: tuple[int, int, int] | None = None  # fill bar, sign, signal bar

    def hold(j: int, p_end: float) -> None:
        if j >= k:
            assert pos is not None
            held[j] = True
            side[j] = pos.sign
            rel[j] = p_end / o[j]

    def close_pos(j: int, kind: str, price: float, intrabar: bool, last_held: int) -> None:
        nonlocal pos, pend_exit
        ps = pos
        assert ps is not None
        if ps.entry >= k or last_held >= k:
            if kind != KIND_END:
                cost[j] += cps
            stop_level = ps.last_trail if rule.trail is not None else (math.nan if ps.stop is None else ps.stop)
            target_level = math.nan if ps.target is None else ps.target
            rows.append(
                (
                    ps.sign,
                    ps.sig_idx,
                    ps.entry,
                    j,
                    ps.p0,
                    price,
                    ps.u,
                    kind,
                    intrabar,
                    stop_level,
                    target_level,
                    j - 1 - d if kind == KIND_SIGNAL else -1,
                    kind == KIND_END,
                    ps.carried,
                )
            )
        pos = None
        pend_exit = None

    for j in range(n):
        # A. Opening fills at O[j].
        if pos is not None and pend_exit == j:
            close_pos(j, KIND_SIGNAL, o[j], False, j - 1)
        if pos is not None and rule.time is not None and pos.entry + rule.time == j:
            close_pos(j, KIND_TIME, o[j], False, j - 1)
        if pend_entry is not None and pend_entry[0] == j:
            if pos is not None:
                raise RuntimeError("a position is open at the fill bar of an entry")
            _, sign, sig_idx = pend_entry
            pos = _Pos(sign, sig_idx, j, o[j], u[sig_idx], rule)
            pend_entry = None
            if j >= k:
                cost[j] += cps
        at_open[j] = 0 if pos is None else pos.sign
        if j == k and pos is not None and pos.entry < k:
            pos.carried = True
            cost[j] += cps

        # B. Intrabar checks of a position open during bar j.
        if pos is not None:
            sgn = pos.sign
            level: float | None = None
            level_kind = KIND_STOP
            if rule.stop is not None:
                level = pos.stop
            elif rule.trail is not None:
                level = pos.best - sgn * (rule.trail * pos.u)
                pos.last_trail = level
                level_kind = KIND_TRAIL
            adverse = lo[j] if sgn == 1 else h[j]
            favourable = h[j] if sgn == 1 else lo[j]
            price: float | None = None
            kind = level_kind
            if level is not None:
                gap = j > pos.entry and (o[j] <= level if sgn == 1 else o[j] >= level)
                touched = adverse <= level if sgn == 1 else adverse >= level
                if gap:
                    price = o[j]
                elif touched:
                    price = level
            if price is None and pos.target is not None:
                beyond = favourable > pos.target if sgn == 1 else favourable < pos.target
                if beyond:
                    price = pos.target
                    kind = KIND_TARGET
            if price is not None:
                hold(j, price)
                close_pos(j, kind, price, True, j)

        # C. A position still open holds bar j.
        if pos is not None:
            hold(j, o[j + 1] if j + 1 < n else c[j])

        # D. Signals at the close of bar j.
        scheduled_now = False
        if rule.signal and pos is not None and pend_exit is None:
            condition = xl[j] if pos.sign == 1 else xs[j]
            if condition:
                pend_exit = j + 1 + d
                scheduled_now = True
        if fl[j] or fs[j]:
            q = 1 if fl[j] else -1
            fill = j + 1 + d
            take = False
            if pos is None and pend_entry is None:
                take = True
            elif pos is not None and scheduled_now and p.flip and q == -pos.sign and pend_entry is None:
                take = True
            if take:
                if fill >= n:
                    dropped += 1
                pend_entry = (fill, q, j)
        if j == n - 1 and pos is not None:
            close_pos(j, KIND_END, c[j], False, j)
            # The position after the end is gone, nothing else is read.

        # The trailing extreme moves to include bar j for the next bar.
        if pos is not None:
            pos.best = max(pos.best, h[j]) if pos.sign == 1 else min(pos.best, lo[j])

    return _result(
        p,
        rows,
        np.array(held, dtype=np.bool_),
        np.array(side, dtype=np.int8),
        np.array(rel, dtype=np.float64),
        np.array(cost, dtype=np.float64),
        np.array(at_open, dtype=np.int8),
        dropped,
    )


# 5. The fast version, trade by trade


def _next_trigger(p: _Inputs, triggers: np.ndarray, from_bar: int) -> tuple[int, int] | None:
    i = int(np.searchsorted(triggers, from_bar, side="left"))
    if i >= len(triggers):
        return None
    bar = int(triggers[i])
    return bar, 1 if p.fresh_long[bar] else -1


def _first_touch(
    p: _Inputs, sgn: int, entry: int, last_bar: int, p0: float, u0: float
) -> tuple[int, float, str] | None:
    """The first bar from `entry` to `last_bar` with an intrabar exit, as (bar, fill price, kind), or None.

    Reads the window in chunks of doubling size and stops at the first touch. The tests are those of the reference
    loop: a gap through the stop or trailing level fills at the open, a touched stop or trailing level fills at its
    level, a target only when the bar trades beyond it and then at its level, and the stop wins a tie.
    """
    rule = p.rule
    if rule.stop is None and rule.target is None and rule.trail is None:
        return None
    stop_level = None if rule.stop is None else p0 - sgn * (rule.stop * u0)
    target_level = None if rule.target is None else p0 + sgn * (rule.target * u0)
    adverse_all = p.low if sgn == 1 else p.high
    favourable_all = p.high if sgn == 1 else p.low
    best = p0
    lo_bar = entry
    size = FIRST_CHUNK
    while lo_bar <= last_bar:
        hi_bar = min(lo_bar + size - 1, last_bar)
        window = slice(lo_bar, hi_bar + 1)
        favourable = favourable_all[window]
        level: float | np.ndarray | None = stop_level
        if rule.trail is not None:
            ahead = np.empty(hi_bar - lo_bar + 1, dtype=np.float64)
            ahead[0] = best
            if len(ahead) > 1:
                running = np.maximum if sgn == 1 else np.minimum
                ahead[1:] = running(best, running.accumulate(favourable[:-1]))
            level = ahead - sgn * (rule.trail * u0)
        stop_event = None
        if level is not None:
            opens = p.open[window]
            gap = opens <= level if sgn == 1 else opens >= level
            if lo_bar == entry:
                gap[0] = False
            adverse = adverse_all[window]
            touched = adverse <= level if sgn == 1 else adverse >= level
            stop_event = gap | touched
        target_event = None
        if target_level is not None:
            target_event = favourable > target_level if sgn == 1 else favourable < target_level
        if stop_event is not None and target_event is not None:
            event = stop_event | target_event
        else:
            event = stop_event if stop_event is not None else target_event
        assert event is not None
        i = int(np.argmax(event))
        if event[i]:
            bar = lo_bar + i
            if stop_event is not None and stop_event[i]:
                kind = KIND_TRAIL if rule.trail is not None else KIND_STOP
                level_i = float(level[i]) if isinstance(level, np.ndarray) else float(level)  # type: ignore[arg-type]
                return bar, (float(p.open[bar]) if gap[i] else level_i), kind
            assert target_level is not None
            return bar, target_level, KIND_TARGET
        if rule.trail is not None:
            best = max(best, float(favourable.max())) if sgn == 1 else min(best, float(favourable.min()))
        lo_bar = hi_bar + 1
        size *= 2
    return None


def run_cell(
    open_: object,
    high: object,
    low: object,
    close: object,
    unit: object,
    state: t1_signals.EntryState,
    fresh_long: object,
    fresh_short: object,
    rule: ExitRule,
    delay: object,
    cost_per_side: object,
    score_from: object = 0,
    *,
    flip: object,
) -> CellRun:
    """Score one cell, trade by trade. It equals `reference_run_cell` on every array and every column.

    `open_`, `high`, `low`, `close` are the bars of one coin and one timeframe in bar order (all finite and positive),
    `unit` the ATR `u` per bar, `state` the entry state AFTER `t1_signals.with_unit(state, unit)`, `fresh_long` and
    `fresh_short` its fresh triggers (`t1_signals.fresh`), `rule` the exit (`exit_rule`), `delay` 0 or 1,
    `cost_per_side` the cost of a fill as a log return, `score_from` the first bar from which `held`, `side`, `rel`
    and `cost` count
    (indicators, positions and pending orders before it come from the real bars), and `flip` whether the entry
    family's signal exit flips (`flips(entry_id)`). Weight is always 1.

    A trade open at `score_from` keeps its levels and time stop, is marked `carried`, is counted from the open of bar
    `score_from` and is charged its entry cost there. That is the first exception to the span part of a full run
    equalling the run with `score_from` at the span start: the full run charged that entry at its own, earlier bar.

    The second exception: a trade that exits at the open of bar `score_from` (or before it) is dropped together with
    its exit cost, so the span part of a full run differs from the run with `score_from` at the span start by that exit
    cost. The test `test_a_trade_that_exits_at_the_open_of_score_from_is_not_counted` is the proof. A sealed lock that
    uses `score_from` must state both exceptions. Complexity: see the module docstring.
    """
    p = _prepare(
        open_, high, low, close, unit, state, fresh_long, fresh_short, rule, delay, cost_per_side, score_from, flip
    )
    n, d, k, cps = p.n, p.delay, p.score_from, p.cost
    o, c = p.open, p.close
    held = np.zeros(n, dtype=np.bool_)
    side = np.zeros(n, dtype=np.int8)
    rel = np.ones(n, dtype=np.float64)
    cost = np.zeros(n, dtype=np.float64)
    at_open = np.zeros(n, dtype=np.int8)
    rows: list[tuple] = []
    dropped = 0
    triggers = np.flatnonzero(p.fresh_long | p.fresh_short)
    exit_bars = {1: np.flatnonzero(p.exit_long), -1: np.flatnonzero(p.exit_short)} if rule.signal else {}

    entry = _next_trigger(p, triggers, 0)
    while entry is not None:
        s, q = entry
        e = s + 1 + d
        if e >= n:
            dropped += 1
            break
        p0 = float(o[e])
        u0 = float(p.unit[s])

        # The open-based exits: the first bar where the exit condition holds, and the time stop.
        j_sig = None
        sig_fill = None
        if rule.signal:
            bars = exit_bars[q]
            i = int(np.searchsorted(bars, e, side="left"))
            if i < len(bars):
                j_sig = int(bars[i])
                sig_fill = j_sig + 1 + d
        time_fill = None if rule.time is None else e + rule.time
        open_exit = None
        open_kind = ""
        if sig_fill is not None and sig_fill <= n - 1:
            open_exit, open_kind = sig_fill, KIND_SIGNAL
        if time_fill is not None and time_fill <= n - 1 and (open_exit is None or time_fill < open_exit):
            open_exit, open_kind = time_fill, KIND_TIME
        last_bar = n - 1 if open_exit is None else open_exit - 1

        # The intrabar exits before the open-based one.
        touch = _first_touch(p, q, e, last_bar, p0, u0)
        if touch is not None:
            exit_bar, exit_price, kind = touch
            last_held = exit_bar
            intrabar = True
            open_after = exit_bar - 1
        elif open_exit is not None:
            exit_bar, exit_price, kind = open_exit, float(o[open_exit]), open_kind
            last_held = exit_bar - 1
            intrabar = False
            open_after = exit_bar - 1
        else:
            exit_bar, exit_price, kind = n - 1, float(c[n - 1]), KIND_END
            last_held = n - 1
            intrabar = False
            open_after = n - 1

        # A signal exit is scheduled on the first bar of the condition at which the position is open at the close.
        flip_entry = None
        if j_sig is not None and j_sig <= open_after and p.flip:
            opposite = p.fresh_short if q == 1 else p.fresh_long
            if opposite[j_sig]:
                flip_entry = (j_sig, -q)

        # The trade's rows and arrays, from bar `first` on.
        at_open[e : last_held + 1] = q
        if e >= k or last_held >= k:
            first = max(e, k)
            held[first : last_held + 1] = True
            side[first : last_held + 1] = q
            if intrabar or kind == KIND_END:
                if last_held > first:
                    rel[first:last_held] = o[first + 1 : last_held + 1] / o[first:last_held]
                rel[last_held] = exit_price / o[last_held]
            else:
                rel[first : last_held + 1] = o[first + 1 : last_held + 2] / o[first : last_held + 1]
            carried = e < k
            cost[max(e, k)] += cps
            if kind != KIND_END:
                cost[exit_bar] += cps
            if rule.stop is not None:
                stop_level = p0 - q * (rule.stop * u0)
            elif rule.trail is not None:
                if last_held > e:
                    ext = float(p.high[e:last_held].max()) if q == 1 else float(p.low[e:last_held].min())
                    best = max(p0, ext) if q == 1 else min(p0, ext)
                else:
                    best = p0
                stop_level = best - q * (rule.trail * u0)
            else:
                stop_level = math.nan
            target_level = math.nan if rule.target is None else p0 + q * (rule.target * u0)
            rows.append(
                (
                    q,
                    s,
                    e,
                    exit_bar,
                    p0,
                    exit_price,
                    u0,
                    kind,
                    intrabar,
                    stop_level,
                    target_level,
                    exit_bar - 1 - d if kind == KIND_SIGNAL else -1,
                    kind == KIND_END,
                    carried,
                )
            )

        # The next entry: a flip at the fill bar of the exit, else the next fresh trigger once the cell is flat.
        if flip_entry is not None:
            entry = flip_entry
        elif kind == KIND_END:
            entry = None
        else:
            entry = _next_trigger(p, triggers, exit_bar)

    return _result(p, rows, held, side, rel, cost, at_open, dropped)
