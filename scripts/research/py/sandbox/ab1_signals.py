"""SANDBOX, exploration, no claim. AB1's signals: failed pushes beyond an n-bar extreme (price only, with an absorption
condition, with an exhaustion condition) and break-and-retest entries, each as a `t1_signals.EntryState` that T1's
unchanged cell engine runs.

The study brief says what the signals are ("The signals", `briefs/AB1-absorption-and-retest-draft4.md`, and rulings 9
and 20 of `AB1-rulings-of-the-lead.md`); the build brief is `build-briefs/37b-ab1-signals-draft1.md`. In short:

- `HH[t]` and `LL[t]` are the highest high and the lowest low of the n bars before t, defined for `t >= n`.
- A failed push up at t has `high[t] > HH[t]` and `close[t] < HH[t]`, a failed push down has `low[t] < LL[t]` and
  `close[t] > LL[t]`. A bar that is both is no event. An event needs `t >= n` and a finite unit. A short follows an up
  event and a long follows a down event.
- The flow measures of an event (s, r, g) come from the bar's 48-bucket profile (`ab1_profile`). The flow condition of
  an event compares its measure with the measures of every earlier event of every coin given, by a cut-off in open time
  that depends on no coin order: an event of a bar that opens at `T_t` or later is never in the reference set of an
  event at `T_t`.
- The retest takes T1's own fresh Donchian breaks and waits up to 12 bars for a bar that touches the broken level and
  closes back beyond it.

Nothing here reads a file, a return or a bar after the one it decides for, of any coin. The only look past a bar is the
retest, which reads at most 12 bars after a break and puts its trigger AT the retest bar. Cost per call, with m bars of
one coin and E the events of all coins that have the measure defined: `events` is O(m + E_coin * 48), `flow_flags` is
O(E log E) comparisons plus the list insertions of the sorted container (a memory move of at most E pointers per
event), `retest_triggers` is O(m + B * 12) with B the fresh breaks, and `entry_states` is the sum of these over the
coins given.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right, insort
from collections.abc import Mapping
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from sandbox import ab1_profile, t1_signals

LOOKBACKS = (20, 55)
ENTRY_IDS = ("fp20", "fp55", "abs20", "abs55", "exh20", "exh55", "rt20", "rt55")
M_REFERENCE = 30
RETEST_WINDOW = 12

__all__ = [
    "ENTRY_IDS",
    "LOOKBACKS",
    "M_REFERENCE",
    "RETEST_WINDOW",
    "CoinEvents",
    "FlowFlags",
    "SignalBars",
    "entry_states",
    "events",
    "flow_flags",
    "retest_triggers",
]

_MEASURES = ("abs", "exh")
_ID_RE = re.compile(r"^(fp|abs|exh|rt)([1-9][0-9]*)$")


@dataclass(frozen=True, eq=False)
class SignalBars:
    """One coin and one timeframe, bars in order.

    `open_time` is an int64 array of strictly increasing open times in milliseconds, `unit` is `t1_signals.unit(high,
    low, close)` (NaN where undefined). `volume` and `taker` are the `(n, 48)` profile arrays of `ab1_profile` (NaN rows
    where the bar is not flow-usable) and `usable` the `(n,)` bool flag, all three None for price-only use.
    """

    open_time: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    unit: np.ndarray
    volume: np.ndarray | None
    taker: np.ndarray | None
    usable: np.ndarray | None


@dataclass(frozen=True, eq=False)
class CoinEvents:
    """The failed pushes of one coin after the unit mask, and the flow measures of each.

    `up` and `down` are the events (bool), `level` is `HH` at an up event and `LL` at a down event (NaN elsewhere), and
    `s`, `r` and `g` are the beyond share, the relative aggression and the poke share (NaN where undefined).
    """

    up: np.ndarray
    down: np.ndarray
    level: np.ndarray
    s: np.ndarray
    r: np.ndarray
    g: np.ndarray


@dataclass(frozen=True, eq=False)
class FlowFlags:
    """The flow condition per bar of one coin: `holds` (bool) and `n_ref`, the count of reference values at the event
    (int64, -1 where the bar is no event with the measure defined)."""

    holds: np.ndarray
    n_ref: np.ndarray


class _Checked(NamedTuple):
    time: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    unit: np.ndarray
    volume: np.ndarray | None
    taker: np.ndarray | None
    usable: np.ndarray | None


# 1. Validation


def _check_n(n: object) -> int:
    if isinstance(n, bool) or not isinstance(n, int | np.integer) or n < 1:
        raise ValueError("n must be a positive integer")
    return int(n)


def _check_step(step_ms: object) -> int:
    if isinstance(step_ms, bool) or not isinstance(step_ms, int | np.integer) or step_ms < 1:
        raise ValueError("step_ms must be a positive integer")
    return int(step_ms)


def _series(values: object, name: str, length: int) -> np.ndarray:
    """`values` as a 1-D float64 array of the given length, or a ValueError that quotes no value."""
    try:
        array = np.asarray(values, dtype=np.float64)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must hold numbers") from None
    if array.ndim != 1:
        raise ValueError(f"{name} must be 1-D")
    if array.shape[0] != length:
        raise ValueError(f"{name} must have the length of open_time")
    return array


def _checked(coin: object) -> _Checked:
    """The arrays of one `SignalBars`, validated. Raises a ValueError that quotes no value.

    # CHOICE: high, low and close must be finite and positive with `high >= low` (the logarithms and the Donchian
    # windows need that), but `close` is not required to lie inside `[low, high]`: a failed push that did not would
    # make `ab1_profile.beyond_many` refuse the level, loudly, and the surrogate bars are rebuilt from ratios.
    """
    if not isinstance(coin, SignalBars):
        raise ValueError("a coin must be a SignalBars")
    time = np.asarray(coin.open_time)
    if time.ndim != 1 or time.dtype.kind not in "iu":
        raise ValueError("open_time must be a 1-D integer array")
    time = time.astype(np.int64, copy=False)
    m = time.shape[0]
    if m > 1 and not (np.diff(time) > 0).all():
        raise ValueError("open_time must be strictly increasing")
    high = _series(coin.high, "high", m)
    low = _series(coin.low, "low", m)
    close = _series(coin.close, "close", m)
    unit = _series(coin.unit, "unit", m)
    with np.errstate(invalid="ignore"):
        sound = np.isfinite(high) & np.isfinite(low) & np.isfinite(close) & (low > 0.0) & (close > 0.0) & (high >= low)
    if not sound.all():
        raise ValueError("high, low and close must be finite and positive, with high at least low")
    given = [coin.volume is not None, coin.taker is not None, coin.usable is not None]
    if any(given) and not all(given):
        raise ValueError("volume, taker and usable must be given together, or all None")
    if not any(given):
        return _Checked(time, high, low, close, unit, None, None, None)
    try:
        volume = np.asarray(coin.volume, dtype=np.float64)
        taker = np.asarray(coin.taker, dtype=np.float64)
    except (TypeError, ValueError):
        raise ValueError("volume and taker must hold numbers") from None
    if volume.shape != (m, ab1_profile.K) or taker.shape != (m, ab1_profile.K):
        raise ValueError("volume and taker must have shape (n, 48)")
    usable = np.asarray(coin.usable)
    if usable.dtype != np.bool_ or usable.shape != (m,):
        raise ValueError("usable must be a bool array of the length of open_time")
    return _Checked(time, high, low, close, unit, volume, taker, usable)


# 2. Levels, states and failed pushes


def _levels(high: np.ndarray, low: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """`HH` and `LL` of every bar: the highest high and the lowest low of the n bars before it, NaN for `t < n`. The
    window convention of `t1_signals.entry_state` for `don<n>`."""
    m = high.shape[0]
    hh = np.full(m, np.nan, dtype=np.float64)
    ll = np.full(m, np.nan, dtype=np.float64)
    if m > n:
        hh[n:] = sliding_window_view(high, n).max(axis=1)[: m - n]
        ll[n:] = sliding_window_view(low, n).min(axis=1)[: m - n]
    return hh, ll


def _masked_state(defined: np.ndarray, long: np.ndarray, short: np.ndarray, unit: np.ndarray) -> t1_signals.EntryState:
    """An `EntryState` with the given conditions, no signal exit, masked by `t1_signals.with_unit`."""
    no_exit = np.zeros(defined.shape, dtype=bool)
    first = int(np.argmax(defined)) if defined.any() else None
    raw = t1_signals.EntryState(defined, long & defined, short & defined, no_exit, no_exit.copy(), first)
    return t1_signals.with_unit(raw, unit)


def _defined(m: int, n: int) -> np.ndarray:
    defined = np.zeros(m, dtype=bool)
    defined[n:] = True
    return defined


def _events_from(bars: _Checked, n: int, *, flow: bool) -> CoinEvents:
    """`events` on checked arrays. With `flow` False the three measures are all NaN, whatever the profile."""
    high, low, close = bars.high, bars.low, bars.close
    m = close.shape[0]
    hh, ll = _levels(high, low, n)
    up_raw = np.zeros(m, dtype=bool)
    down_raw = np.zeros(m, dtype=bool)
    if m > n:
        up_raw[n:] = (high[n:] > hh[n:]) & (close[n:] < hh[n:])
        down_raw[n:] = (low[n:] < ll[n:]) & (close[n:] > ll[n:])
    both = up_raw & down_raw
    state = _masked_state(_defined(m, n), down_raw & ~both, up_raw & ~both, bars.unit)
    up, down = state.short, state.long

    level = np.full(m, np.nan, dtype=np.float64)
    level[up] = hh[up]
    level[down] = ll[down]
    s = np.full(m, np.nan, dtype=np.float64)
    r = np.full(m, np.nan, dtype=np.float64)
    g = np.full(m, np.nan, dtype=np.float64)
    if flow and bars.volume is not None and bars.taker is not None and bars.usable is not None:
        for side, mask in (("up", up), ("down", down)):
            idx = np.flatnonzero(mask & bars.usable)
            if idx.size:
                s[idx], r[idx], g[idx] = _measures(
                    bars.volume[idx], bars.taker[idx], bars.low[idx], bars.high[idx], level[idx], side
                )
    return CoinEvents(up=up, down=down, level=level, s=s, r=r, g=g)


def _measures(
    vol: np.ndarray, tak: np.ndarray, low: np.ndarray, high: np.ndarray, x: np.ndarray, side: str
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """`(s, r, g)` of the usable events of one side: `vol` and `tak` are their `(m, 48)` profiles, `low`, `high` and
    `x` their bar's low and high and the level, `side` "up" or "down". The definitions are those of the build brief,
    item 4. A measure that is not defined is NaN. The rest of the bar (`vr`, `br`) is read by a second `beyond_many` on
    the other side of the same level, not by subtraction from the row totals, because a subtraction of two sums taken
    in different orders leaves rounding noise where the true value is 0 (lead's instruction of 2026-12-13).

    # CHOICE: `ab1_profile.beyond_many` raises when the log range of a bar is too narrow for 48 buckets. That is not
    # caught here: a bar of a real or a rebuilt series has a range far above it, and a silent NaN would hide a defect.
    # CHOICE: `g` needs only prices, so it is defined on every flow-usable event, also where the volume is 0 and `s`
    # and `r` are not.
    """
    total_v = vol.sum(axis=1)
    other_side = "down" if side == "up" else "up"
    vb, bb = ab1_profile.beyond_many(vol, tak, low, high, x, side)
    vr, br = ab1_profile.beyond_many(vol, tak, low, high, x, other_side)
    ln_h, ln_l, ln_x = np.log(high), np.log(low), np.log(x)
    with np.errstate(divide="ignore", invalid="ignore"):
        s = np.where(total_v > 0.0, vb / total_v, np.nan)
        if side == "up":
            ab, ar = bb / vb, br / vr
            g = (ln_h - ln_x) / (ln_h - ln_l)
        else:
            # The down event counts taker-sell volume (volume minus taker-buy volume) in place of taker-buy volume.
            ab, ar = (vb - bb) / vb, (vr - br) / vr
            g = (ln_x - ln_l) / (ln_h - ln_l)
        defined = (total_v > 0.0) & (vb > 0.0) & (vr > 0.0)
        r = np.where(defined, ab - ar, np.nan)
    return s, r, g


def events(coin: SignalBars, n: int) -> CoinEvents:
    """The failed pushes of one coin at lookback n, after the unit mask, with the flow measures of each that is on a
    flow-usable bar (all NaN on a bar that is not, and when the coin has no profile).

    Up at t: `high[t] > HH[t]` and `close[t] < HH[t]`. Down at t: `low[t] < LL[t]` and `close[t] > LL[t]`. A bar that
    is both is no event, a close exactly at the level is no failed push, and an event needs `t >= n` and a finite unit.
    Point in time: the values at bar t read bars 0 to t only. SANDBOX, exploration, no claim.

    # CHOICE: n may be any positive integer, not only `LOOKBACKS`, so that tests can use windows short enough to check
    # by hand (the same convention as `t1_signals.parse_entry`).
    """
    return _events_from(_checked(coin), _check_n(n), flow=True)


# 3. The reference set and the flow condition


def flow_flags(
    all_events: Mapping[str, CoinEvents],
    open_times: Mapping[str, np.ndarray],
    step_ms: int,
    measure: str,
) -> dict[str, FlowFlags]:
    """The flow condition of every event of every coin, `measure` "abs" (the measure r, top third) or "exh" (the
    measure s, bottom third). SANDBOX, exploration, no claim.

    The reference set of an event at open time `T_t` is the value of the measure of every event (up and down pooled) of
    any coin, with the measure defined, at a bar whose open time `T_e` has `T_e + step_ms <= T_t`. With `n_ref` the
    count of those values, the condition holds when `n_ref >= M_REFERENCE`, the event's own measure is defined, and, in
    integers and strictly, `3 * (reference values below the own value) > 2 * n_ref` for "abs" or
    `3 * (reference values above the own value) > 2 * n_ref` for "exh". An equal value is neither below nor above.
    The result does not depend on the order of the coins. `holds` is False and `n_ref` is -1 at a bar that is no event
    with the measure defined.

    Cost: one sort of the E events by open time, then one pass that inserts each event into a sorted list once its
    cut-off is reached and ranks it by bisection.
    """
    if measure not in _MEASURES:
        raise ValueError('measure must be "abs" or "exh"')
    step = _check_step(step_ms)
    if not isinstance(all_events, Mapping) or not isinstance(open_times, Mapping) or set(all_events) != set(open_times):
        raise ValueError("all_events and open_times must be mappings with the same coins")
    names = list(all_events)
    time_parts: list[np.ndarray] = []
    value_parts: list[np.ndarray] = []
    index_parts: list[np.ndarray] = []
    lengths: dict[str, int] = {}
    for name in names:
        ev = all_events[name]
        if not isinstance(ev, CoinEvents):
            raise ValueError("every entry of all_events must be a CoinEvents")
        time = np.asarray(open_times[name])
        if time.ndim != 1 or time.dtype.kind not in "iu":
            raise ValueError("every open_times entry must be a 1-D integer array")
        m = time.shape[0]
        lengths[name] = m
        up, down = np.asarray(ev.up), np.asarray(ev.down)
        if up.dtype != np.bool_ or down.dtype != np.bool_ or up.shape != (m,) or down.shape != (m,):
            raise ValueError("up and down must be bool arrays of the length of open_times")
        values = _series(ev.r if measure == "abs" else ev.s, "the measure", m)
        with np.errstate(invalid="ignore"):
            idx = np.flatnonzero((up | down) & np.isfinite(values))
        time_parts.append(time[idx].astype(np.int64, copy=False))
        value_parts.append(values[idx])
        index_parts.append(idx)

    total = int(sum(part.shape[0] for part in time_parts))
    times = np.concatenate(time_parts) if total else np.empty(0, dtype=np.int64)
    values_all = np.concatenate(value_parts) if total else np.empty(0, dtype=np.float64)
    order = np.argsort(times, kind="stable")
    t_list = times[order].tolist()
    v_list = values_all[order].tolist()

    reference: list[float] = []
    inserted = 0
    counts = [0] * total
    holds_sorted = [False] * total
    for q in range(total):
        limit = t_list[q] - step
        while inserted < total and t_list[inserted] <= limit:
            insort(reference, v_list[inserted])
            inserted += 1
        count = len(reference)
        counts[q] = count
        if count >= M_REFERENCE:
            value = v_list[q]
            if measure == "abs":
                holds_sorted[q] = 3 * bisect_left(reference, value) > 2 * count
            else:
                holds_sorted[q] = 3 * (count - bisect_right(reference, value)) > 2 * count

    counts_flat = np.empty(total, dtype=np.int64)
    holds_flat = np.zeros(total, dtype=bool)
    counts_flat[order] = np.asarray(counts, dtype=np.int64)
    holds_flat[order] = np.asarray(holds_sorted, dtype=bool)

    out: dict[str, FlowFlags] = {}
    start = 0
    for name, idx in zip(names, index_parts, strict=True):
        stop = start + idx.shape[0]
        holds = np.zeros(lengths[name], dtype=bool)
        n_ref = np.full(lengths[name], -1, dtype=np.int64)
        holds[idx] = holds_flat[start:stop]
        n_ref[idx] = counts_flat[start:stop]
        out[name] = FlowFlags(holds=holds, n_ref=n_ref)
        start = stop
    return out


# 4. The retest


def _retest_side(
    breaks: np.ndarray, level: np.ndarray, close: np.ndarray, edge: np.ndarray, *, long_side: bool
) -> tuple[np.ndarray, np.ndarray]:
    """The setups of one side: the start bars (a subset of `breaks`) and the trigger bars (bool, one per bar).

    `edge` is the low for the long side and the high for the short side. A setup at a break s0 has the level
    `level[s0]` and the window s0 + 1 to s0 + 12, cut by the end of the series. Its end bar is the first bar of the
    window that closes at or beyond the level on the wrong side (void, no trigger) or that touches the level and closes
    back on the right side (trigger), else s0 + 12, or the last bar of the series if the window is cut. A break before
    the end bar is ignored, a break at the end bar or later starts a new setup.
    """
    m = close.shape[0]
    starts: list[int] = []
    trigger = np.zeros(m, dtype=bool)
    end = -1
    for b in breaks.tolist():
        if b < end:
            continue
        starts.append(b)
        lv = float(level[b])
        stop = min(b + RETEST_WINDOW, m - 1)
        end = stop
        if stop > b:
            window_close = close[b + 1 : stop + 1]
            window_edge = edge[b + 1 : stop + 1]
            if long_side:
                void = window_close <= lv
                touch = (window_edge <= lv) & (window_close > lv)
            else:
                void = window_close >= lv
                touch = (window_edge >= lv) & (window_close < lv)
            hit = void | touch
            if hit.any():
                k = int(np.argmax(hit))
                end = b + 1 + k
                if touch[k]:
                    trigger[end] = True
    return np.asarray(starts, dtype=np.int64), trigger


def _retest_from(bars: _Checked, n: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Setup starts and triggers of both sides: `(starts_long, starts_short, trigger_long, trigger_short)`, the
    triggers before the tie rule."""
    state = t1_signals.with_unit(t1_signals.entry_state(f"don{n}", bars.high, bars.low, bars.close), bars.unit)
    fresh_long, fresh_short = t1_signals.fresh(state)
    hh, ll = _levels(bars.high, bars.low, n)
    starts_long, trigger_long = _retest_side(np.flatnonzero(fresh_long), hh, bars.close, bars.low, long_side=True)
    starts_short, trigger_short = _retest_side(np.flatnonzero(fresh_short), ll, bars.close, bars.high, long_side=False)
    return starts_long, starts_short, trigger_long, trigger_short


def _retest_setups(coin: SignalBars, n: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """`(starts_long, starts_short, trigger_long, trigger_short)`: the bars where a retest setup starts, per side, and
    the trigger arrays of `retest_triggers`. Exposed for the tests of the break set."""
    return _retest_from(_checked(coin), _check_n(n))


def retest_triggers(coin: SignalBars, n: int) -> tuple[np.ndarray, np.ndarray]:
    """The retest triggers `(long, short)` of one coin at lookback n, before the tie rule. SANDBOX, exploration, no
    claim.

    A break at s0 is a fresh trigger of T1's own `don<n>` state after `t1_signals.with_unit`
    (`t1_signals.fresh`), the level is `HH[s0]` (long side) or `LL[s0]` (short side), and the setup follows the rule of
    `_retest_side`. The long trigger is the first bar j of the window, before any void, with `low[j] <= level` and
    `close[j] > level`. The short side is the exact mirror (`high[j] >= level` and `close[j] < level`, void at a close
    at or above the level). The two sides are independent and a trigger depends on the bars only, never on a position.
    Cost: one pass over the fresh breaks, at most 12 bars looked at per break.
    """
    _, _, long, short = _retest_from(_checked(coin), _check_n(n))
    return long, short


# 5. The entry point of the study


def entry_states(entry_id: str, coins: Mapping[str, SignalBars], step_ms: int) -> dict[str, t1_signals.EntryState]:
    """The `t1_signals.EntryState` of every coin given for one entry id: `fp<n>`, `abs<n>`, `exh<n>` or `rt<n>`.
    SANDBOX, exploration, no claim.

    `long` and `short` are the one-bar triggers (the engine takes them as `fresh_long` and `fresh_short` directly,
    `t1_signals.fresh` is not applied to them), `exit_long` and `exit_short` are all False, and the state is masked by
    `t1_signals.with_unit`. A bar with both a long and a short trigger has neither. `abs` and `exh` need a profile on
    every coin, and every coin given feeds the reference set, so the caller passes all ten coins. `fp` and `rt` need no
    profile. A short follows an up event and a long a down event of a failed push, a long follows an up break and a
    short a down break of the retest.

    # CHOICE: any id `<kind><n>` with a positive integer n is accepted, not only `ENTRY_IDS`, so that tests can use
    # windows short enough to check by hand (the convention of `t1_signals.parse_entry`). The declaration of the study
    # lists the eight ids and nothing else.
    """
    match = _ID_RE.fullmatch(entry_id) if isinstance(entry_id, str) else None
    if match is None:
        raise ValueError("unknown entry id")
    kind, n = match.group(1), int(match.group(2))
    step = _check_step(step_ms)
    if not isinstance(coins, Mapping) or len(coins) == 0:
        raise ValueError("coins must be a non-empty mapping of SignalBars")
    checked = {name: _checked(coin) for name, coin in coins.items()}
    if kind in _MEASURES and any(bars.volume is None for bars in checked.values()):
        raise ValueError("abs and exh need a profile on every coin")

    longs: dict[str, np.ndarray] = {}
    shorts: dict[str, np.ndarray] = {}
    if kind == "rt":
        for name, bars in checked.items():
            _, _, longs[name], shorts[name] = _retest_from(bars, n)
    else:
        found = {name: _events_from(bars, n, flow=kind in _MEASURES) for name, bars in checked.items()}
        if kind == "fp":
            holds = {name: np.ones(ev.up.shape, dtype=bool) for name, ev in found.items()}
        else:
            flags = flow_flags(found, {name: bars.time for name, bars in checked.items()}, step, kind)
            holds = {name: flags[name].holds for name in found}
        for name, ev in found.items():
            longs[name] = ev.down & holds[name]
            shorts[name] = ev.up & holds[name]

    states: dict[str, t1_signals.EntryState] = {}
    for name, bars in checked.items():
        long, short = longs[name], shorts[name]
        both = long & short
        states[name] = _masked_state(_defined(bars.close.shape[0], n), long & ~both, short & ~both, bars.unit)
    return states
