"""Information-only table of filled and missed orders over LOOK, without modifying step B.

WHAT IT DOES
- `measure`: computes `touched`, `late`, `before`, `after_5`, and `after_60` (in bp) for one rested order on a
  `Tape`, using one common clock `C = 1000 * (s + 1 + T)` and `Q(t)` at `tape.last_before(t + 1)`.
- `play`: calls `searchlook.run_accounts` once across all settings to replay and measure every laid order, then
  calls `searchlook.run_accounts` once per setting on the kept (result-stripped) outcomes so the account rules
  remain in one place only.
- `figures`: counts filled, missed, each missed kind, touched, gap, and late orders; computes group means over
  non-late orders (requiring at least 100 by default) and the UTC-day-clustered difference and error.
- `missed`: validates CLI arguments, paths, picks, and `counts.json` before opening any trade or funding file,
  appends one start line to `--starts` (never touching the log of tries), replays `LOOK`, compares all eight
  counts of every setting against `counts.json` (exit 3 and `<out>/counts-differ.json` on any mismatch), and
  prints the complete `STEP M` table only after every line is built.
- `example`: runs `searchlook.run_example` for its made-up `counts.json`, then runs this module against it with
  `min_orders=1` and prefix `EXAMPLE `.

GUARDS
- `LOOK` only. `searchlook._check_look_part` guards every entry that takes a part.
- No trade result (`result_bp`), exit price (`Exit.price`), funding (`funding_bp`), or `ahead` flag (`Exit.ahead`)
  is kept, stored, printed, or named in any error message.
- No random number is drawn anywhere in this module.
- Refuses existing `--out`, `<out>.partial`, and `--starts`; never modifies or deletes them.
- Exit codes: 0 done, 2 refused, 3 counts differ, 75 stopped by `--stop-at`, 1 anything else.
"""

import hashlib
import io
import json
import math
import os
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from horizon.st1.aggtrades import DESIGN_FIRST_MS, ReduceError
from horizon.st1.fillorders import CoverageError, StreamError
from horizon.st1.fillrun import RefusalError as LogRefusalError
from horizon.st1.fillrun import append_jsonl_event
from horizon.st1.searchcount import (
    COINS,
    EXAMPLE_ACTIVE_DAYS,
    EXAMPLE_COMMIT,
    EXAMPLE_WARM_DAYS,
    LAST_LOOK_MONTH,
    N_COINS,
    RefusalError,
    _example_coin_chunks,
    _example_funding,
    _fmt_k,
)
from horizon.st1.searchdata import DAY_MS, DAY_S, LOOK, WARM_MS, Part, PartClosedError, days_from_chunks
from horizon.st1.searchfunding import FundingError, load_funding_hashes, read_funding
from horizon.st1.searchlook import (
    COUNTS_FILENAME,
    EXAMPLE_PREFIX,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_STOPPED,
    MAIN_IDEAS,
    LookSignals,
    OrderOutcome,
    ReplayShortError,
    Setting,
    SettingCounts,
    Window,
    _check_look_part,
    _check_out_dir_fresh,
    _fsync_dir,
    _header_part_label,
    _last_frame_location,
    _module_sha256s,
    _parse_stop_at,
    _part_months,
    _replay_one_order,
    _StrictParser,
    _utc_now,
    _validate_commit,
    _validate_sha256,
    _write_all_bytes,
    _write_stderr_line,
    collect,
    collect_from_iterators,
    month_mus,
    read_picks,
    run_accounts,
    settings,
)
from horizon.st1.searchlook import run_example as look_run_example
from horizon.st1.searchreplay import ONE_HOUR_MS, Exit, Order, Rest, Tape, TapeShortError
from horizon.st1.searchsignals import IDEA8_STAND_IN, FundingHistory, OnHoldError

FIVE_MIN_MS = 300_000
MIN_MEAN_ORDERS = 100
EXIT_COUNTS_DIFFER = 3
COUNTS_DIFFER_FILENAME = "counts-differ.json"

VALID_REST_KINDS: tuple[str, ...] = ("filled", "ran_out", "refused", "taken_back", "gap")
COUNT_FIELDS: tuple[str, ...] = (
    "signals",
    "no_order",
    "skipped",
    "refused",
    "taken_back",
    "gap",
    "ran_out",
    "filled",
)

_OrderKey = tuple[int, bool, int, float, int, float, float, float | None]
_IdeaOrderKey = tuple[int, bool, int, float, int, float | None]


@dataclass(frozen=True, slots=True)
class Measured:
    """Price moves and flags for one rested order (T 2.5, T 3.1 to T 3.6)."""

    kind: str
    touched: bool
    late: bool
    before: float
    after_5: float
    after_60: float


@dataclass(frozen=True, slots=True)
class PlayedOrder:
    """One order laid by an account with its `Measured` outcome (no target, stop, or trade result)."""

    coin_idx: int
    is_buy: bool
    s: int
    price: float
    rest_s: int
    take_back: float | None
    measured: Measured


@dataclass(frozen=True, slots=True)
class GroupFigures:
    """Counts, non-late means, differences, and UTC-day errors for one table line group."""

    filled: int
    missed: int
    ran_out: int
    refused: int
    taken_back: int
    touched: int
    gap: int
    late: int
    filled_before: float | None
    filled_after_5: float | None
    filled_after_60: float | None
    missed_before: float | None
    missed_after_5: float | None
    missed_after_60: float | None
    ran_out_before: float | None
    ran_out_after_60: float | None
    refused_before: float | None
    refused_after_60: float | None
    taken_back_before: float | None
    taken_back_after_60: float | None
    touched_before: float | None
    touched_after_60: float | None
    diff_5: float | None
    error_5: float | None
    diff_60: float | None
    error_60: float | None


def _move_bp(is_buy: bool, start_px: float, end_px: float, denom: float) -> float:
    if is_buy:
        return float(10_000.0 * (end_px - start_px) / denom)
    return float(10_000.0 * (start_px - end_px) / denom)


def _normalize_take_back(value: float | None) -> float | None:
    if value is None:
        return None
    val = float(value)
    return None if math.isnan(val) else val


def _order_key(coin_idx: int, order: Order) -> _OrderKey:
    return (
        coin_idx,
        order.is_buy,
        order.s,
        order.price,
        order.rest_s,
        order.target,
        order.stop,
        _normalize_take_back(order.take_back),
    )


def _idea_order_key(order: PlayedOrder) -> _IdeaOrderKey:
    return (
        order.coin_idx,
        order.is_buy,
        order.s,
        order.price,
        order.rest_s,
        _normalize_take_back(order.take_back),
    )


def _same_float(a: float, b: float) -> bool:
    if math.isnan(a) and math.isnan(b):
        return True
    return a == b


def _same_measured(a: Measured, b: Measured) -> bool:
    return (
        a.kind == b.kind
        and a.touched == b.touched
        and a.late == b.late
        and _same_float(a.before, b.before)
        and _same_float(a.after_5, b.after_5)
        and _same_float(a.after_60, b.after_60)
    )


def _is_touched(tape: Tape, order: Order, rest_result: Rest) -> bool:
    if rest_result.kind not in ("ran_out", "taken_back"):
        return False
    active_ms = 1_000 * (order.s + 1)
    inclusive = rest_result.kind == "ran_out"
    i0, i1 = tape.slice_bounds(active_ms, rest_result.end_ms, inclusive=inclusive)
    if i0 >= i1:
        return False
    crossed = ~tape.buyer_crossed[i0:i1] if order.is_buy else tape.buyer_crossed[i0:i1]
    return bool(np.any(crossed & (tape.price[i0:i1] == order.price)))


def measure(tape: Tape, order: Order, rest_result: Rest, part_end_ms: int) -> Measured:
    """Measure one rested order on `tape` under common clock `C = 1000 * (s + 1 + T)` (T 2.5, T 3)."""
    kind = rest_result.kind
    if kind not in VALID_REST_KINDS:
        raise ValueError(f"Unknown rest outcome kind: {kind!r}")
    if kind == "gap":
        return Measured(
            kind="gap",
            touched=False,
            late=False,
            before=math.nan,
            after_5=math.nan,
            after_60=math.nan,
        )

    touched = _is_touched(tape, order, rest_result)
    c_ms = 1_000 * (order.s + 1 + order.rest_s)
    if c_ms + ONE_HOUR_MS >= part_end_ms:
        return Measured(
            kind=kind,
            touched=touched,
            late=True,
            before=math.nan,
            after_5=math.nan,
            after_60=math.nan,
        )

    q_c = float(tape.price[tape.last_before(c_ms + 1)])
    q_5 = float(tape.price[tape.last_before(c_ms + FIVE_MIN_MS + 1)])
    q_60 = float(tape.price[tape.last_before(c_ms + ONE_HOUR_MS + 1)])
    entry_px = float(order.price)
    return Measured(
        kind=kind,
        touched=touched,
        late=False,
        before=_move_bp(order.is_buy, entry_px, q_c, entry_px),
        after_5=_move_bp(order.is_buy, q_c, q_5, q_c),
        after_60=_move_bp(order.is_buy, q_c, q_60, q_c),
    )


def _strip_outcome(outcome: OrderOutcome) -> OrderOutcome:
    """Keep only fields needed by `searchlook.run_accounts`, dropping exit price, funding, result, and ahead."""
    if outcome.rest.kind != "filled":
        return outcome
    if outcome.plain_exit is None or outcome.no_rise_exit is None or outcome.mu is None:
        raise ValueError("Filled OrderOutcome requires plain_exit, no_rise_exit, and mu")
    plain_stripped = Exit(
        kind=outcome.plain_exit.kind,
        price=math.nan,
        resting=outcome.plain_exit.resting,
        end_ms=outcome.plain_exit.end_ms,
        funding_bp=math.nan,
        result_bp=math.nan,
        ahead=None,
    )
    nr_stripped = Exit(
        kind=outcome.no_rise_exit.kind,
        price=math.nan,
        resting=outcome.no_rise_exit.resting,
        end_ms=outcome.no_rise_exit.end_ms,
        funding_bp=math.nan,
        result_bp=math.nan,
        ahead=None,
    )
    return OrderOutcome(
        rest=outcome.rest,
        plain_exit=plain_stripped,
        no_rise_exit=nr_stripped,
        mu=outcome.mu,
    )


def _lookup(
    kept: Mapping[_OrderKey, tuple[OrderOutcome, Measured]],
    noted: list[PlayedOrder],
) -> Callable[[int, Order], OrderOutcome]:
    def lookup_order(coin_idx: int, order: Order) -> OrderOutcome:
        key = _order_key(coin_idx, order)
        found = kept.get(key)
        if found is None:
            raise RuntimeError(f"Order missing from first pass for coin index {coin_idx} s {order.s}")
        stripped_outcome, measured = found
        noted.append(
            PlayedOrder(
                coin_idx=coin_idx,
                is_buy=order.is_buy,
                s=order.s,
                price=order.price,
                rest_s=order.rest_s,
                take_back=_normalize_take_back(order.take_back),
                measured=measured,
            )
        )
        return stripped_outcome

    return lookup_order


def play(
    settings_list: Sequence[Setting],
    signal_map: Mapping[tuple[int, int], LookSignals],
    part: Part,
    windows: Sequence[Window],
    fundings: Sequence[FundingHistory],
    mus: np.ndarray,
    stop_at: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
) -> tuple[dict[tuple[int, int], SettingCounts], dict[tuple[int, int], tuple[PlayedOrder, ...]], bool]:
    """Replay all settings once via `run_accounts`, then re-assign orders per setting with no trade reads."""
    _check_look_part(part)
    if len(windows) != N_COINS or len(fundings) != N_COINS:
        raise ValueError(f"Expected {N_COINS} windows and fundings")
    whole_months = _part_months(part)
    month_starts_ms = np.array([m[1] for m in whole_months], dtype=np.int64)
    expected_cols = len(whole_months) if whole_months else 1
    if mus.shape != (N_COINS, expected_cols):
        raise ValueError(f"mus shape {mus.shape} does not match expected ({N_COINS}, {expected_cols})")

    kept: dict[_OrderKey, tuple[OrderOutcome, Measured]] = {}
    last_day_by_coin: dict[int, int] = {}

    def record_order(coin_idx: int, order: Order) -> OrderOutcome:
        key = _order_key(coin_idx, order)
        existing = kept.get(key)
        if existing is not None:
            return existing[0]
        win = windows[coin_idx]
        day_start_ms = (order.s // DAY_S) * DAY_MS
        if last_day_by_coin.get(coin_idx) != day_start_ms:
            win.advance_to(day_start_ms)
            last_day_by_coin[coin_idx] = day_start_ms
        raw_outcome = _replay_one_order(
            win,
            fundings[coin_idx],
            mus,
            whole_months,
            month_starts_ms,
            coin_idx,
            order,
        )
        while True:
            try:
                measured = measure(win.tape, order, raw_outcome.rest, part.end_ms)
                break
            except TapeShortError as exc:
                if not win.grow():
                    raise ReplayShortError(f"coin {win.symbol} s {order.s}: {exc}") from exc
        stripped = _strip_outcome(raw_outcome)
        kept[key] = (stripped, measured)
        return stripped

    counts_all, _tables_all, stopped = run_accounts(
        settings_list,
        signal_map,
        part,
        run_order=record_order,
        stop_at=stop_at,
        clock=clock,
    )
    if stopped:
        return {}, {}, True

    orders_by_setting: dict[tuple[int, int], tuple[PlayedOrder, ...]] = {}
    for st in settings_list:
        skey = (st.idea, st.number)
        noted: list[PlayedOrder] = []

        counts_one, _tables_one, stopped_one = run_accounts(
            [st],
            {skey: signal_map[skey]},
            part,
            run_order=_lookup(kept, noted),
        )
        if stopped_one:
            raise RuntimeError(f"Unexpected stop during order assignment for idea {st.idea} setting {st.number}")
        if counts_one[skey] != counts_all[skey]:
            raise RuntimeError(f"Counts mismatch between passes for idea {st.idea} setting {st.number}")
        cnt = counts_one[skey]
        expected_orders = cnt.refused + cnt.taken_back + cnt.gap + cnt.ran_out + cnt.filled
        if len(noted) != expected_orders:
            raise RuntimeError(
                f"Noted order count mismatch for idea {st.idea} setting {st.number}: {len(noted)} != {expected_orders}"
            )
        orders_by_setting[skey] = tuple(noted)

    return counts_all, orders_by_setting, False


def _group_means(
    items: Sequence[PlayedOrder],
    min_orders: int,
) -> tuple[float | None, float | None, float | None]:
    if len(items) < min_orders:
        return None, None, None
    before_arr = np.array([o.measured.before for o in items], dtype=np.float64)
    a5_arr = np.array([o.measured.after_5 for o in items], dtype=np.float64)
    a60_arr = np.array([o.measured.after_60 for o in items], dtype=np.float64)
    return float(np.mean(before_arr)), float(np.mean(a5_arr)), float(np.mean(a60_arr))


def _diff_and_error(
    filled_nl: Sequence[PlayedOrder],
    missed_nl: Sequence[PlayedOrder],
    part: Part,
    attr: str,
    n_days: int,
) -> tuple[float, float]:
    n_f = len(filled_nl)
    n_m = len(missed_nl)
    sum_f = np.zeros(n_days, dtype=np.float64)
    cnt_f = np.zeros(n_days, dtype=np.int64)
    sum_m = np.zeros(n_days, dtype=np.float64)
    cnt_m = np.zeros(n_days, dtype=np.int64)

    for order in filled_nl:
        d = (order.s * 1_000 - part.first_ms) // DAY_MS
        if d < 0 or d >= n_days:
            raise ValueError(f"Order second {order.s} falls outside part {part.name!r}")
        sum_f[d] += float(getattr(order.measured, attr))
        cnt_f[d] += 1

    for order in missed_nl:
        d = (order.s * 1_000 - part.first_ms) // DAY_MS
        if d < 0 or d >= n_days:
            raise ValueError(f"Order second {order.s} falls outside part {part.name!r}")
        sum_m[d] += float(getattr(order.measured, attr))
        cnt_m[d] += 1

    f_mean = float(np.sum(sum_f)) / float(n_f)
    m_mean = float(np.sum(sum_m)) / float(n_m)
    diff = m_mean - f_mean
    z = (sum_m - m_mean * cnt_m) / float(n_m) - (sum_f - f_mean * cnt_f) / float(n_f)
    err = math.sqrt((float(n_days) / float(n_days - 1)) * float(np.sum(z * z)))
    return diff, err


def figures(
    orders: Sequence[PlayedOrder],
    part: Part,
    *,
    min_orders: int = MIN_MEAN_ORDERS,
) -> GroupFigures:
    """Compute counts, non-late means, differences, and UTC-day errors for one group of orders."""
    _check_look_part(part)
    if isinstance(min_orders, bool) or not isinstance(min_orders, int) or min_orders < 1:
        raise ValueError(f"min_orders must be a positive int, got {min_orders!r}")
    n_days = (part.end_ms - part.first_ms) // DAY_MS
    if n_days < 2:
        raise ValueError(f"Part {part.name!r} has {n_days} days, need at least 2 for day error")

    filled_all: list[PlayedOrder] = []
    missed_all: list[PlayedOrder] = []
    ran_out_all: list[PlayedOrder] = []
    refused_all: list[PlayedOrder] = []
    taken_back_all: list[PlayedOrder] = []
    touched_all: list[PlayedOrder] = []
    gap_count = 0
    late_count = 0

    for order in orders:
        m = order.measured
        kind = m.kind
        if kind == "gap":
            gap_count += 1
            continue
        if kind == "filled":
            filled_all.append(order)
        elif kind == "ran_out":
            missed_all.append(order)
            ran_out_all.append(order)
        elif kind == "refused":
            missed_all.append(order)
            refused_all.append(order)
        elif kind == "taken_back":
            missed_all.append(order)
            taken_back_all.append(order)
        else:
            raise ValueError(f"Unknown measured kind: {kind!r}")
        if m.touched:
            touched_all.append(order)
        if m.late:
            late_count += 1

    filled_nl = [o for o in filled_all if not o.measured.late]
    missed_nl = [o for o in missed_all if not o.measured.late]
    ran_out_nl = [o for o in ran_out_all if not o.measured.late]
    refused_nl = [o for o in refused_all if not o.measured.late]
    taken_back_nl = [o for o in taken_back_all if not o.measured.late]
    touched_nl = [o for o in touched_all if not o.measured.late]

    f_bef, f_a5, f_a60 = _group_means(filled_nl, min_orders)
    m_bef, m_a5, m_a60 = _group_means(missed_nl, min_orders)
    ro_bef, _ro_a5, ro_a60 = _group_means(ran_out_nl, min_orders)
    rf_bef, _rf_a5, rf_a60 = _group_means(refused_nl, min_orders)
    tb_bef, _tb_a5, tb_a60 = _group_means(taken_back_nl, min_orders)
    to_bef, _to_a5, to_a60 = _group_means(touched_nl, min_orders)

    if len(filled_nl) >= min_orders and len(missed_nl) >= min_orders:
        diff_5, err_5 = _diff_and_error(filled_nl, missed_nl, part, "after_5", n_days)
        diff_60, err_60 = _diff_and_error(filled_nl, missed_nl, part, "after_60", n_days)
    else:
        diff_5 = None
        err_5 = None
        diff_60 = None
        err_60 = None

    return GroupFigures(
        filled=len(filled_all),
        missed=len(missed_all),
        ran_out=len(ran_out_all),
        refused=len(refused_all),
        taken_back=len(taken_back_all),
        touched=len(touched_all),
        gap=gap_count,
        late=late_count,
        filled_before=f_bef,
        filled_after_5=f_a5,
        filled_after_60=f_a60,
        missed_before=m_bef,
        missed_after_5=m_a5,
        missed_after_60=m_a60,
        ran_out_before=ro_bef,
        ran_out_after_60=ro_a60,
        refused_before=rf_bef,
        refused_after_60=rf_a60,
        taken_back_before=tb_bef,
        taken_back_after_60=tb_a60,
        touched_before=to_bef,
        touched_after_60=to_a60,
        diff_5=diff_5,
        error_5=err_5,
        diff_60=diff_60,
        error_60=err_60,
    )


def _dedup_idea_orders(orders_list: Sequence[PlayedOrder]) -> tuple[PlayedOrder, ...]:
    seen: dict[_IdeaOrderKey, PlayedOrder] = {}
    for order in orders_list:
        key = _idea_order_key(order)
        existing = seen.get(key)
        if existing is None:
            seen[key] = order
        elif not _same_measured(existing.measured, order.measured):
            raise RuntimeError(
                f"Conflicting Measured values for shared order at coin index {order.coin_idx} s {order.s}"
            )
    return tuple(seen.values())


def _fmt_bp(val: float | None) -> str:
    if val is None:
        return "few"
    text = f"{val:.2f}"
    return "0.00" if text == "-0.00" else text


def _group_lines(
    idea_label: str,
    slot: str,
    figs: GroupFigures,
    *,
    k: float | None = None,
    name: str | None = None,
) -> list[str]:
    if slot == "all":
        head = f"M {idea_label} all"
    else:
        assert k is not None and name is not None
        head = f"M {idea_label} {slot} k {_fmt_k(k)} {name}"
    return [
        (
            f"{head} filled {figs.filled} "
            f"before {_fmt_bp(figs.filled_before)} "
            f"after-5 {_fmt_bp(figs.filled_after_5)} "
            f"after-60 {_fmt_bp(figs.filled_after_60)}"
        ),
        (
            f"M-MISSED {idea_label} {slot} orders {figs.missed} "
            f"before {_fmt_bp(figs.missed_before)} "
            f"after-5 {_fmt_bp(figs.missed_after_5)} "
            f"after-60 {_fmt_bp(figs.missed_after_60)}"
        ),
        (
            f"M-DIFF {idea_label} {slot} "
            f"after-5 {_fmt_bp(figs.diff_5)} error {_fmt_bp(figs.error_5)} "
            f"after-60 {_fmt_bp(figs.diff_60)} error {_fmt_bp(figs.error_60)}"
        ),
        (
            f"M-KINDS {idea_label} {slot} "
            f"ran-out {figs.ran_out} {_fmt_bp(figs.ran_out_before)} {_fmt_bp(figs.ran_out_after_60)} "
            f"refused {figs.refused} {_fmt_bp(figs.refused_before)} {_fmt_bp(figs.refused_after_60)} "
            f"taken-back {figs.taken_back} {_fmt_bp(figs.taken_back_before)} {_fmt_bp(figs.taken_back_after_60)} "
            f"touched {figs.touched} {_fmt_bp(figs.touched_before)} {_fmt_bp(figs.touched_after_60)} "
            f"gap {figs.gap} late {figs.late}"
        ),
    ]


def table_lines(
    settings_list: Sequence[Setting],
    orders_map: Mapping[tuple[int, int], Sequence[PlayedOrder]],
    counts_sha256: str,
    code_commit: str,
    part: Part,
    *,
    min_orders: int = MIN_MEAN_ORDERS,
) -> list[str]:
    """Build all `STEP M` output lines before printing anything."""
    _check_look_part(part)
    by_idea: dict[int, list[Setting]] = {}
    for st in settings_list:
        by_idea.setdefault(st.idea, []).append(st)

    lines: list[str] = [f"STEP M code {code_commit} part {_header_part_label(part)} counts {counts_sha256}"]

    for idea_no in MAIN_IDEAS:
        idea_settings = sorted(by_idea.get(idea_no, ()), key=lambda st: st.number)
        if not idea_settings:
            lines.append(f"M-DROPPED {idea_no}")
            continue
        combined: list[PlayedOrder] = []
        idea_label = str(idea_no)
        for st in idea_settings:
            st_orders = orders_map[(st.idea, st.number)]
            combined.extend(st_orders)
            figs = figures(st_orders, part, min_orders=min_orders)
            lines.extend(_group_lines(idea_label, str(st.number), figs, k=st.k, name=st.name))
        all_orders = _dedup_idea_orders(combined)
        all_figs = figures(all_orders, part, min_orders=min_orders)
        lines.extend(_group_lines(idea_label, "all", all_figs))

    settings8 = sorted(by_idea.get(8, ()), key=lambda st: st.number)
    present_sources: list[int] = []
    by_source: dict[int, list[PlayedOrder]] = {}
    for st in settings8:
        src_no = int(st.choice[0])
        if src_no not in present_sources:
            present_sources.append(src_no)
        st_orders = orders_map[(st.idea, st.number)]
        by_source.setdefault(src_no, []).extend(st_orders)
        figs = figures(st_orders, part, min_orders=min_orders)
        lines.extend(_group_lines("8", str(st.number), figs, k=st.k, name=st.name))

    dropped_sources: list[int] = []
    if 5 not in present_sources:
        dropped_sources.append(5)
    if 1 not in present_sources:
        dropped_sources.append(1)
        if IDEA8_STAND_IN not in present_sources:
            dropped_sources.append(IDEA8_STAND_IN)

    for src_no in present_sources:
        src_orders = _dedup_idea_orders(by_source[src_no])
        src_figs = figures(src_orders, part, min_orders=min_orders)
        lines.extend(_group_lines(f"8-{src_no}", "all", src_figs))

    for src_no in dropped_sources:
        lines.append(f"M-DROPPED 8-{src_no}")

    lines.append("STEP_M_DONE 0")
    return lines


def _self_sha256() -> str:
    mod = sys.modules[__name__]
    mod_file = getattr(mod, "__file__", None)
    if mod_file is None:
        raise RefusalError("Cannot locate source file for module searchmissed")
    path = Path(mod_file)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise RefusalError(f"{path}: cannot read module source for sha256: {exc}") from exc
    return hashlib.sha256(data).hexdigest()


def _check_starts_fresh(starts_path: Path, *, forbidden_dirs: Sequence[Path] = ()) -> None:
    if starts_path.is_symlink() or starts_path.exists():
        raise RefusalError(f"{starts_path}: starts file already exists")
    if not starts_path.parent.is_dir():
        raise RefusalError(f"{starts_path.parent}: starts parent directory does not exist")
    resolved_starts = starts_path.resolve()
    for folder in forbidden_dirs:
        if resolved_starts.is_relative_to(folder.resolve()):
            raise RefusalError(f"{starts_path}: starts file must not lie inside {folder}")


def _write_starts(
    starts_path: Path,
    *,
    commit: str,
    code_sha256: Mapping[str, str],
    picks_sha256: str,
    counts_sha256: str,
    part_name: str,
    settings_list: Sequence[Setting],
    clock: Callable[[], datetime] | None = None,
) -> None:
    now_fn = _utc_now if clock is None else clock
    event: dict[str, Any] = {
        "event": "missed",
        "time": now_fn().isoformat(),
        "commit": commit,
        "code_sha256": dict(sorted(code_sha256.items())),
        "picks_sha256": picks_sha256,
        "counts_sha256": counts_sha256,
        "part": part_name,
        "settings": [
            {
                "idea": st.idea,
                "number": st.number,
                "k": st.k,
                "choice": list(st.choice),
            }
            for st in settings_list
        ],
    }
    append_jsonl_event(starts_path, event)


def _is_nonneg_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def _same_choice_val(raw: Any, exp: Any) -> bool:
    if isinstance(raw, bool) or isinstance(exp, bool):
        return False
    if isinstance(exp, str):
        return isinstance(raw, str) and raw == exp
    if isinstance(exp, int):
        return isinstance(raw, int) and raw == exp
    if isinstance(exp, float):
        return isinstance(raw, (int, float)) and math.isfinite(float(raw)) and float(raw) == exp
    return False


def _read_and_check_counts(
    counts_path: Path,
    counts_sha256: str,
    part: Part,
    picks_sha256: str,
    step_b_hashes: Mapping[str, str],
    expected_settings: Sequence[Setting],
) -> dict[tuple[int, int], dict[str, int]]:
    _check_look_part(part)
    p = Path(counts_path)
    if p.is_symlink() or not p.is_file():
        raise RefusalError(f"{p}: counts file is missing or not a regular file")
    try:
        raw_bytes = p.read_bytes()
    except OSError as exc:
        raise RefusalError(f"{p}: cannot read counts file: {exc}") from exc
    if hashlib.sha256(raw_bytes).hexdigest() != counts_sha256:
        raise RefusalError(f"{p}: counts.json sha256 mismatch")

    try:
        counts_obj = json.loads(raw_bytes.decode("ascii"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError(f"{p}: invalid JSON in counts.json") from exc
    if not isinstance(counts_obj, dict):
        raise RefusalError(f"{p}: counts.json must be a JSON object")

    for req_key in ("part", "first_ms", "end_ms", "picks_sha256", "code_sha256", "settings"):
        if req_key not in counts_obj:
            raise RefusalError(f"{p}: missing key {req_key}")

    c_part = counts_obj["part"]
    c_first = counts_obj["first_ms"]
    c_end = counts_obj["end_ms"]
    if not isinstance(c_part, str):
        raise RefusalError(f"{p}: part must be a string")
    if isinstance(c_first, bool) or not isinstance(c_first, int):
        raise RefusalError(f"{p}: first_ms must be an integer")
    if isinstance(c_end, bool) or not isinstance(c_end, int):
        raise RefusalError(f"{p}: end_ms must be an integer")

    _check_look_part(Part(name=c_part, first_ms=c_first, end_ms=c_end, warm_ms=WARM_MS))
    if c_part != part.name or c_first != part.first_ms or c_end != part.end_ms:
        raise RefusalError(f"{p}: counts.json part bounds do not match {part.name}")

    if counts_obj["picks_sha256"] != picks_sha256:
        raise RefusalError(f"{p}: counts.json picks_sha256 mismatch")

    c_hashes = counts_obj["code_sha256"]
    if not isinstance(c_hashes, dict) or dict(c_hashes) != dict(step_b_hashes):
        raise RefusalError(f"{p}: counts.json code_sha256 mismatch")

    entries = counts_obj["settings"]
    if not isinstance(entries, list) or len(entries) != len(expected_settings):
        raise RefusalError(f"{p}: counts.json settings do not match picks")

    expected_counts: dict[tuple[int, int], dict[str, int]] = {}
    for entry, st in zip(entries, expected_settings, strict=True):
        if not isinstance(entry, dict):
            raise RefusalError(f"{p}: invalid setting entry in counts.json")
        e_idea = entry.get("idea")
        e_num = entry.get("number")
        e_k = entry.get("k")
        e_choice = entry.get("choice")
        if isinstance(e_idea, bool) or not isinstance(e_idea, int) or e_idea != st.idea:
            raise RefusalError(f"{p}: setting idea mismatch in counts.json")
        if isinstance(e_num, bool) or not isinstance(e_num, int) or e_num != st.number:
            raise RefusalError(f"{p}: setting number mismatch in counts.json")
        if (
            isinstance(e_k, bool)
            or not isinstance(e_k, (int, float))
            or not math.isfinite(float(e_k))
            or float(e_k) != st.k
        ):
            raise RefusalError(f"{p}: setting k mismatch for idea {st.idea} setting {st.number}")
        if not isinstance(e_choice, list) or len(e_choice) != len(st.choice):
            raise RefusalError(f"{p}: setting choice mismatch for idea {st.idea} setting {st.number}")
        if not all(_same_choice_val(raw_c, exp_c) for raw_c, exp_c in zip(e_choice, st.choice, strict=True)):
            raise RefusalError(f"{p}: setting choice mismatch for idea {st.idea} setting {st.number}")

        cnt_row: dict[str, int] = {}
        for field_name in COUNT_FIELDS:
            val = entry.get(field_name)
            if not _is_nonneg_int(val):
                raise RefusalError(f"{p}: invalid count {field_name} for idea {st.idea} setting {st.number}")
            cnt_row[field_name] = int(val)
        expected_counts[(st.idea, st.number)] = cnt_row

    return expected_counts


def _counts_dict(cnt: SettingCounts) -> dict[str, int]:
    return {
        "signals": cnt.signals,
        "no_order": cnt.no_order,
        "skipped": cnt.skipped,
        "refused": cnt.refused,
        "taken_back": cnt.taken_back,
        "gap": cnt.gap,
        "ran_out": cnt.ran_out,
        "filled": cnt.filled,
    }


def _compare_counts(
    settings_list: Sequence[Setting],
    expected_counts: Mapping[tuple[int, int], Mapping[str, int]],
    actual_counts: Mapping[tuple[int, int], SettingCounts],
) -> tuple[int, list[dict[str, Any]]]:
    n_differ = 0
    entries: list[dict[str, Any]] = []
    for st in settings_list:
        skey = (st.idea, st.number)
        exp_dict = dict(expected_counts[skey])
        got_dict = _counts_dict(actual_counts[skey])
        differs = exp_dict != got_dict
        if differs:
            n_differ += 1
        entries.append(
            {
                "choice": list(st.choice),
                "differs": differs,
                "idea": st.idea,
                "k": st.k,
                "look": exp_dict,
                "missed": got_dict,
                "name": st.name,
                "number": st.number,
            }
        )
    return n_differ, entries


def _write_counts_differ(
    out_dir: Path,
    *,
    part_name: str,
    commit: str,
    counts_sha256: str,
    picks_sha256: str,
    n_differ: int,
    entries: Sequence[Mapping[str, Any]],
    forbidden_dirs: Sequence[Path] = (),
) -> None:
    partial_dir = _check_out_dir_fresh(out_dir, forbidden_dirs=forbidden_dirs)
    partial_dir.mkdir(mode=0o755, exist_ok=False)
    obj: dict[str, Any] = {
        "commit": commit,
        "counts_sha256": counts_sha256,
        "differ_count": n_differ,
        "part": part_name,
        "picks_sha256": picks_sha256,
        "settings": list(entries),
        "total_settings": len(entries),
    }
    payload = (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    _write_all_bytes(partial_dir / COUNTS_DIFFER_FILENAME, payload)
    _fsync_dir(partial_dir)
    os.rename(partial_dir, out_dir)
    _fsync_dir(out_dir.parent)


def _write_lines(lines: Sequence[str], *, stdout: Any = None, prefix: str = "") -> None:
    """Write output lines and nothing else (sole `print` call in the module)."""
    stream = sys.stdout if stdout is None else stdout
    for line in lines:
        print(f"{prefix}{line}", file=stream, flush=True)


def run_missed(
    *,
    data_dir: Path,
    funding_dir: Path,
    funding_list: Path,
    picks_path: Path,
    picks_hash: str,
    counts_path: Path,
    counts_hash: str,
    starts_path: Path,
    out_dir: Path,
    code_commit: str,
    stop_at: str | None = None,
    stdout: Any = None,
    stderr: Any = None,
    clock: Callable[[], datetime] | None = None,
) -> int:
    """Execute `missed` on `LOOK` following the exact refusal order of item 11."""
    commit = _validate_commit(code_commit)
    picks_sha = _validate_sha256(picks_hash, "picks sha256")
    counts_sha = _validate_sha256(counts_hash, "counts sha256")
    stop_dt = _parse_stop_at(stop_at)

    partial_dir = _check_out_dir_fresh(out_dir, forbidden_dirs=(data_dir, funding_dir))
    _check_starts_fresh(starts_path, forbidden_dirs=(data_dir, funding_dir, out_dir, partial_dir))

    picks = read_picks(picks_path, picks_sha, example=False)
    settings_list = settings(picks)
    step_b_hashes = _module_sha256s()
    expected_counts = _read_and_check_counts(
        counts_path,
        counts_sha,
        LOOK,
        picks_sha,
        step_b_hashes,
        settings_list,
    )

    if not data_dir.is_dir():
        raise RefusalError(f"{data_dir}: data directory does not exist")
    if not funding_dir.is_dir():
        raise RefusalError(f"{funding_dir}: funding directory does not exist")
    funding_hashes = load_funding_hashes(funding_list)

    starts_hashes = dict(step_b_hashes)
    starts_hashes["searchmissed"] = _self_sha256()
    _write_starts(
        starts_path,
        commit=commit,
        code_sha256=starts_hashes,
        picks_sha256=picks_sha,
        counts_sha256=counts_sha,
        part_name=LOOK.name,
        settings_list=settings_list,
        clock=clock,
    )

    fundings = [read_funding(funding_dir, symbol, LAST_LOOK_MONTH, funding_hashes) for symbol in COINS]
    collected = collect(data_dir, fundings, settings_list, LOOK, stop_at=stop_dt, clock=clock)
    if collected.stopped:
        return EXIT_STOPPED

    mus = month_mus(collected.hourly, LOOK)
    windows = [Window.from_files(data_dir / symbol, symbol, LOOK) for symbol in COINS]
    counts_map, orders_map, stopped = play(
        settings_list,
        collected.signals,
        LOOK,
        windows,
        fundings,
        mus,
        stop_at=stop_dt,
        clock=clock,
    )
    if stopped:
        return EXIT_STOPPED

    n_differ, differ_entries = _compare_counts(settings_list, expected_counts, counts_map)
    if n_differ > 0:
        _write_stderr_line(f"missed: counts differ in {n_differ} of {len(settings_list)} settings", stderr)
        try:
            _write_counts_differ(
                out_dir,
                part_name=LOOK.name,
                commit=commit,
                counts_sha256=counts_sha,
                picks_sha256=picks_sha,
                n_differ=n_differ,
                entries=differ_entries,
                forbidden_dirs=(data_dir, funding_dir),
            )
        except (OSError, RefusalError) as exc:
            _write_stderr_line(f"missed: counts-differ.json not written: {type(exc).__name__}", stderr)
        return EXIT_COUNTS_DIFFER

    lines = table_lines(settings_list, orders_map, counts_sha, commit, LOOK)
    _write_lines(lines, stdout=stdout)
    return EXIT_OK


def run_example(
    *,
    out_dir: Path,
    starts_path: Path,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    """Run `searchlook.run_example` for `counts.json`, then run this module against it with `min_orders=1`."""
    partial_dir = _check_out_dir_fresh(out_dir)
    _check_starts_fresh(starts_path, forbidden_dirs=(out_dir, partial_dir))

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_log = Path(tmp_dir) / "example-log.jsonl"
        counts_sha, settings_list = look_run_example(log_path=tmp_log, out_dir=out_dir, stdout=io.StringIO())

    counts_path = out_dir / COUNTS_FILENAME
    raw_bytes = counts_path.read_bytes()
    if hashlib.sha256(raw_bytes).hexdigest() != counts_sha:
        raise RefusalError(f"{counts_path}: example counts.json sha256 mismatch")
    counts_obj = json.loads(raw_bytes.decode("ascii"))
    picks_sha = str(counts_obj["picks_sha256"])

    warm_start_ms = DESIGN_FIRST_MS
    first_ms = warm_start_ms + EXAMPLE_WARM_DAYS * DAY_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    end_ms = warm_start_ms + total_days * DAY_MS
    part = Part(name="EXAMPLE", first_ms=first_ms, end_ms=end_ms, warm_ms=EXAMPLE_WARM_DAYS * DAY_MS)
    _check_look_part(part)

    step_b_hashes = _module_sha256s()
    expected_counts = _read_and_check_counts(
        counts_path,
        counts_sha,
        part,
        picks_sha,
        step_b_hashes,
        settings_list,
    )

    starts_hashes = dict(step_b_hashes)
    starts_hashes["searchmissed"] = _self_sha256()
    _write_starts(
        starts_path,
        commit=EXAMPLE_COMMIT,
        code_sha256=starts_hashes,
        picks_sha256=picks_sha,
        counts_sha256=counts_sha,
        part_name=part.name,
        settings_list=settings_list,
    )

    fundings = [_example_funding(coin_idx, warm_start_ms, end_ms) for coin_idx in range(N_COINS)]
    day_iters = [
        days_from_chunks(
            _example_coin_chunks(coin_idx, warm_start_ms, total_days),
            symbol=symbol,
            warm_start_ms=warm_start_ms,
            end_ms=end_ms,
        )
        for coin_idx, symbol in enumerate(COINS)
    ]
    collected = collect_from_iterators(day_iters, fundings, settings_list, part)
    mus = month_mus(collected.hourly, part)
    windows = [
        Window(
            _example_coin_chunks(coin_idx, warm_start_ms, total_days),
            symbol=symbol,
            first_ms=first_ms,
            part_end_ms=end_ms,
        )
        for coin_idx, symbol in enumerate(COINS)
    ]
    counts_map, orders_map, _stopped = play(
        settings_list,
        collected.signals,
        part,
        windows,
        fundings,
        mus,
    )

    n_differ, _differ_entries = _compare_counts(settings_list, expected_counts, counts_map)
    if n_differ > 0:
        _write_stderr_line(f"example: counts differ in {n_differ} of {len(settings_list)} settings", stderr)
        return EXIT_COUNTS_DIFFER

    lines = table_lines(settings_list, orders_map, counts_sha, EXAMPLE_COMMIT, part, min_orders=1)
    _write_lines(lines, stdout=stdout, prefix=EXAMPLE_PREFIX)
    return EXIT_OK


def _build_parser() -> _StrictParser:
    parser = _StrictParser(prog="searchmissed", add_help=True)
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_StrictParser)

    p_missed = sub.add_parser("missed", add_help=True)
    p_missed.add_argument("--data", type=Path, required=True)
    p_missed.add_argument("--funding", type=Path, required=True)
    p_missed.add_argument("--funding-list", type=Path, required=True)
    p_missed.add_argument("--picks", type=Path, required=True)
    p_missed.add_argument("--picks-hash", type=str, required=True)
    p_missed.add_argument("--counts", type=Path, required=True)
    p_missed.add_argument("--counts-hash", type=str, required=True)
    p_missed.add_argument("--starts", type=Path, required=True)
    p_missed.add_argument("--out", type=Path, required=True)
    p_missed.add_argument("--code-commit", type=str, required=True)
    p_missed.add_argument("--stop-at", type=str, default=None)

    p_example = sub.add_parser("example", add_help=True)
    p_example.add_argument("--out", type=Path, required=True)
    p_example.add_argument("--starts", type=Path, required=True)
    return parser


def main(
    argv: Iterable[str] | None = None,
    *,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    """Command-line entry point for `missed` and `example`."""
    parser = _build_parser()
    cmd = "searchmissed"
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        cmd = str(args.command)
        if cmd == "missed":
            return run_missed(
                data_dir=args.data,
                funding_dir=args.funding,
                funding_list=args.funding_list,
                picks_path=args.picks,
                picks_hash=args.picks_hash,
                counts_path=args.counts,
                counts_hash=args.counts_hash,
                starts_path=args.starts,
                out_dir=args.out,
                code_commit=args.code_commit,
                stop_at=args.stop_at,
                stdout=stdout,
                stderr=stderr,
            )
        if cmd == "example":
            return run_example(
                out_dir=args.out,
                starts_path=args.starts,
                stdout=stdout,
                stderr=stderr,
            )
        raise RefusalError(f"Unknown command {cmd!r}")
    except (
        RefusalError,
        LogRefusalError,
        FundingError,
        CoverageError,
        StreamError,
        ReduceError,
        PartClosedError,
        OnHoldError,
    ) as exc:
        _write_stderr_line(f"{cmd}: refused: {exc}", stderr)
        return EXIT_REFUSED
    except ReplayShortError as exc:
        _write_stderr_line(f"{cmd}: error: {exc}", stderr)
        return EXIT_ERROR
    except Exception as exc:
        loc = _last_frame_location(exc)
        if loc is None:
            _write_stderr_line(f"{cmd}: error: {type(exc).__name__}", stderr)
        else:
            _write_stderr_line(f"{cmd}: error: {type(exc).__name__} at {loc}", stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
