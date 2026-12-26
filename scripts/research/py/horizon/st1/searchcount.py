"""Step A signal counter over ten coins, account replay, threshold picker, and append-only try log.

WHAT IT DOES
- `count`: reads the ten `COINS` on `LOOK` (2023-01 look-back, 2023-02..2024-03 active, up to end - 3600 s) side by
  side day by day in a single pass, calling `features(day)` once per coin-day and `cross_coin` once per day.
  Keeps only the six flat arrays needed by step A's account (`s`, coin, side, strength, chance, valid). Appends
  one JSONL line per setting (with `"hold_s": [3600, 600]`) for ideas 1 to 7 before reading the first trade, and
  for idea 8 sources (at the one `k` their source idea picked) before their account runs, picks `k` for each idea
  by section 6 rules 1, 4, 5, and 6 (running, logging, and printing `8-4` only if source 1 drops out), and writes
  only the exact step A lines of the exact rules of the search.
- `example`: runs the same counting, logging, and printing path on deterministic made-up trades (seed 68100,
  ten coins, 35 days with 31 days of look-back) and prefixes every output line with `EXAMPLE `.
- `example-picks`: runs the same counting, logging, and printing path on hand-laid signal lists with no random
  draw so that every kind of pick is seen once, and prefixes every output line with `EXAMPLE `. Opens no trade
  file and no funding file.
- `time`: runs all ten coins for one active month of `LOOK` side by side through reading, `features`,
  `cross_coin`, and signals, and writes wall seconds and highest memory (`resource.getrusage`) only.

GUARDS
- `LOOK` only. There is no option for `CHECK`.
- No file of 2024-04 or later is opened, for trades or for funding.
- Refuses to start if `--log` ends in a broken or cut line, is a symlink or non-regular file, or lies inside
  `--data` or `--funding`.
- Nothing is written to standard output except the step A lines (or timing line for `time`), and no progress is
  written to standard error.
- Exit codes: 0 done, 2 refused with one line on standard error, 1 anything else.
"""

import argparse
import array
import hashlib
import itertools
import re
import resource
import sys
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

import numpy as np

from horizon.st1 import searchdata, searchfunding, searchsignals
from horizon.st1.aggtrades import DESIGN_FIRST_MS, ReduceError
from horizon.st1.fillorders import ChunkArrays, CoverageError, StreamError
from horizon.st1.fillrun import RefusalError as LogRefusalError
from horizon.st1.fillrun import append_jsonl_event, read_jsonl_log
from horizon.st1.searchdata import (
    DAY_MS,
    DAY_S,
    LOOK,
    WARM_MS,
    Day,
    Part,
    PartClosedError,
    days,
    days_from_chunks,
)
from horizon.st1.searchfunding import FundingError, load_funding_hashes, read_funding
from horizon.st1.searchsignals import (
    IDEA8_STAND_IN,
    IDEAS,
    SIDE_BUY,
    FundingHistory,
    OnHoldError,
    cross_coin,
    features,
    fill_chance,
    posting_valid,
    signals,
)

COINS: tuple[str, ...] = (
    "AAVEUSDT",
    "ADAUSDT",
    "BNBUSDT",
    "BTCUSDT",
    "DOGEUSDT",
    "ETHUSDT",
    "NEARUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ZECUSDT",
)
COIN_LABELS: tuple[str, ...] = tuple(sym[:-4] for sym in COINS)
COIN_INDEX: dict[str, int] = {sym: idx for idx, sym in enumerate(COINS)}

ACTIVE_IDEAS: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7, 8)
IDEA_PRINT_ORDER: tuple[str, ...] = ("1", "2", "3", "4", "5", "6", "7", "8-5", "8-1")
_MAIN_IDEA_LABELS: tuple[str, ...] = ("1", "2", "3", "4", "5", "6", "7")

HOLD_S_LONG = 3_600
HOLD_S_SHORT = 600
PICK_MIN_EXPECTED = 120.0
DROP_MIN_EXPECTED = 100.0
LAST_LOOK_MONTH = "2024-03"

EXAMPLE_SEED = 68100
EXAMPLE_WARM_DAYS = 31
EXAMPLE_ACTIVE_DAYS = 4
EXAMPLE_COMMIT = "example"

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_COMMIT_RE = re.compile(r"[0-9a-f]{7,40}", re.ASCII)
_MONTH_RE = re.compile(r"(\d{4})-(0[1-9]|1[0-2])", re.ASCII)


def _utc_s(year: int, month: int, day: int = 1) -> int:
    delta = datetime(year, month, day, tzinfo=UTC) - _EPOCH_UTC
    return delta.days * DAY_S + delta.seconds


def _build_months() -> tuple[tuple[str, ...], tuple[tuple[int, int], ...]]:
    labels: list[str] = []
    bounds: list[tuple[int, int]] = []
    year, month = 2023, 2
    while (year, month) <= (2024, 3):
        labels.append(f"{year:04d}-{month:02d}")
        start_s = _utc_s(year, month, 1)
        if month == 12:
            ny, nm = year + 1, 1
        else:
            ny, nm = year, month + 1
        end_s = _utc_s(ny, nm, 1)
        bounds.append((start_s, end_s))
        year, month = ny, nm
    return tuple(labels), tuple(bounds)


MONTHS, _MONTH_BOUNDS_S = _build_months()
_MONTH_STARTS_ARR = np.array([b[0] for b in _MONTH_BOUNDS_S], dtype=np.int64)
N_MONTHS = len(MONTHS)
N_COINS = len(COINS)

LOOK_FIRST_S = LOOK.first_ms // 1000
LOOK_END_S = LOOK.end_ms // 1000
LOOK_LAST_S = LOOK_END_S - HOLD_S_LONG

SIDE_CODE_BUY = 0
SIDE_CODE_SELL = 1


class RefusalError(Exception):
    """Raised when CLI input, paths, log state, or data fail a step A guard (exit code 2)."""


@dataclass(frozen=True, slots=True)
class SignalArrays:
    """Compact flat arrays holding only what step A's account needs for one setting."""

    s: np.ndarray
    coin: np.ndarray
    side: np.ndarray
    strength: np.ndarray
    chance: np.ndarray
    valid: np.ndarray


@dataclass(frozen=True, slots=True)
class Count:
    """Step A account counts for one `(idea, k, choice, hold_s)` run."""

    signals: int
    no_order: int
    skipped: int
    orders: int
    buys: int
    sells: int
    coin_orders: tuple[int, ...]
    month_signals: tuple[int, ...]
    month_orders: tuple[int, ...]
    month_expected: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ThresholdCounts:
    """Per-setting 14-month expected trades at 60 and 10 minutes for one threshold `k`."""

    at_3600: tuple[tuple[float, ...], ...]
    at_600: tuple[tuple[float, ...], ...]


@dataclass(frozen=True, slots=True)
class Pick:
    """Picked threshold `k` and second value `next_k` for one idea, or `dropped=True`.

    `best_at_10m` is the largest, over the settings that rule 5 asks, of a setting's
    fewest expected trades in a month with the account taken for 10 minutes.
    """

    idea: str
    k: float | None
    next_k: float | None
    dropped: bool
    best_at_10m: float


@dataclass(frozen=True, slots=True)
class SettingSpec:
    """One setting to log and count, plus the deduplicated signal-generation group it reads from."""

    idea_label: str
    idea_num: int
    setting_no: int
    k: float
    choice: tuple[Any, ...]
    group_key: tuple[Any, ...]
    rep_choice: tuple[Any, ...]


def empty_signal_arrays() -> SignalArrays:
    """Return an empty `SignalArrays` with the canonical dtypes."""
    return SignalArrays(
        s=np.empty(0, dtype=np.int64),
        coin=np.empty(0, dtype=np.int8),
        side=np.empty(0, dtype=np.int8),
        strength=np.empty(0, dtype=np.float64),
        chance=np.empty(0, dtype=np.float64),
        valid=np.empty(0, dtype=np.bool_),
    )


def _fmt_k(k: float) -> str:
    return f"{k:g}"


def _idea_thresholds(idea: int | str) -> tuple[str, tuple[float, ...]]:
    key = str(idea)
    if key == "8-5":
        return "8-5", IDEAS[5].thresholds
    if key == "8-1":
        return "8-1", IDEAS[1].thresholds
    if key == f"8-{IDEA8_STAND_IN}":
        return f"8-{IDEA8_STAND_IN}", IDEAS[IDEA8_STAND_IN].thresholds
    if key in _MAIN_IDEA_LABELS:
        num = int(key)
        if IDEAS[num].on_hold:
            raise OnHoldError(f"Idea {key} is on hold")
        return key, IDEAS[num].thresholds
    raise ValueError(f"Unknown idea label: {idea!r}")


def setting_specs() -> tuple[SettingSpec, ...]:
    """Enumerate all active settings (plus idea 8 stand-in source) in section 4 order (last choice changing fastest).

    Settings whose account-relevant signal fields (`s`, coin, side, strength, chance, valid) cannot
    differ share one `group_key` and one `rep_choice`:
    - Idea 3 (touch): `m` only sets target; stop D >= 20 bp rounded away always passes section 2 rule 1.
    - Idea 4 (touch): `target` and `stop` only set levels; fixed/D bp stop >= 20 bp always passes rule 1.
    - Idea 7 (touch): `m` only sets target; stop D >= 20 bp rounded away always passes rule 1.
    - Idea 8 sources 1 and 4 (touch): `target` and `stop` only set levels; fixed bp stop >= 30 bp always passes rule 1.
    - Idea 8 source 5 (laid with fixed `override_bp`): `target` and `stop` are not checked in `_idea5_truth`
      and do not alter order price, `rest_s`, `strength`, or `x_bp` in `_build_idea5_signal`.
    Ideas 1, 2, 5, and 6 cannot be collapsed because their level choices affect target/stop/20-bp checks in truth.
    """
    specs: list[SettingSpec] = []
    for idea_num in (1, 2, 3, 4, 5, 6, 7):
        idea_obj = IDEAS[idea_num]
        if idea_obj.on_hold:
            continue
        label = str(idea_num)
        choice_grid = list(itertools.product(*(vals for _name, vals in idea_obj.choices)))
        for k in idea_obj.thresholds:
            for s_idx, choice in enumerate(choice_grid, start=1):
                if idea_num == 3:
                    w = int(choice[0])
                    gkey: tuple[Any, ...] = (3, k, w)
                    rep: tuple[Any, ...] = (w, 1.0)
                elif idea_num == 4:
                    gkey = (4, k)
                    rep = (30, 30)
                elif idea_num == 7:
                    p = float(choice[0])
                    gkey = (7, k, p)
                    rep = (p, 1.0)
                else:
                    gkey = (idea_num, k, *choice)
                    rep = choice
                specs.append(
                    SettingSpec(
                        idea_label=label,
                        idea_num=idea_num,
                        setting_no=s_idx,
                        k=k,
                        choice=choice,
                        group_key=gkey,
                        rep_choice=rep,
                    )
                )

    for source in (5, 1, IDEA8_STAND_IN):
        src_obj = IDEAS[source]
        if src_obj.on_hold:
            continue
        label = f"8-{source}"
        targets = IDEAS[8].choices[1][1]
        stops = IDEAS[8].choices[2][1]
        pair_grid = list(itertools.product(targets, stops))
        for k in src_obj.thresholds:
            for s_idx, (target_bp, stop_bp) in enumerate(pair_grid, start=1):
                choice = (source, target_bp, stop_bp)
                gkey = (8, source, k)
                rep = (source, 100, 30)
                specs.append(
                    SettingSpec(
                        idea_label=label,
                        idea_num=8,
                        setting_no=s_idx,
                        k=k,
                        choice=choice,
                        group_key=gkey,
                        rep_choice=rep,
                    )
                )
    return tuple(specs)


def _unique_groups(specs: Sequence[SettingSpec]) -> tuple[tuple[tuple[Any, ...], int, float, tuple[Any, ...]], ...]:
    seen: dict[tuple[Any, ...], tuple[int, float, tuple[Any, ...]]] = {}
    for sp in specs:
        if sp.group_key not in seen:
            seen[sp.group_key] = (sp.idea_num, sp.k, sp.rep_choice)
    return tuple((gkey, info[0], info[1], info[2]) for gkey, info in seen.items())


def _validate_signals(sig: SignalArrays, hold_s: int) -> int:
    if isinstance(hold_s, bool) or not isinstance(hold_s, int) or hold_s <= 0:
        raise ValueError(f"hold_s must be a positive integer, got {hold_s!r}")
    n = len(sig.s)
    if (
        len(sig.coin) != n
        or len(sig.side) != n
        or len(sig.strength) != n
        or len(sig.chance) != n
        or len(sig.valid) != n
    ):
        raise ValueError("All SignalArrays fields must have equal length")
    if n == 0:
        return 0
    if not np.all(np.isfinite(sig.strength)):
        raise ValueError("Signal strength values must be finite")
    if not np.all(np.isfinite(sig.chance)) or np.any((sig.chance < 0.0) | (sig.chance > 1.0)):
        raise ValueError("Signal fill chances must lie in [0, 1]")
    if sig.valid.dtype != np.bool_:
        raise ValueError(f"Signal valid array must have bool dtype, got {sig.valid.dtype}")
    if np.any((sig.coin < 0) | (sig.coin >= N_COINS)):
        raise ValueError(f"Signal coin indices must lie in [0, {N_COINS})")
    if np.any((sig.side != SIDE_CODE_BUY) & (sig.side != SIDE_CODE_SELL)):
        raise ValueError("Signal side codes must be 0 (buy) or 1 (sell)")
    return n


def run_account(sig: SignalArrays, hold_s: int) -> Count:
    """Apply section 2 rules 3 to 5 in order and return step A counts.

    At one second `s`:
    - Rule 3: signals without a valid posting are counted as `no_order`.
    - Rule 4: if the account is busy (`s < busy_until_s`), remaining valid signals are `skipped`.
    - Rule 5: if free, the highest strength wins, then coin A to Z, then buy before sell; others are `skipped`.
    An accepted order holds the account for `[s, s + hold_s)`.
    """
    n = _validate_signals(sig, hold_s)
    if n == 0:
        return Count(
            signals=0,
            no_order=0,
            skipped=0,
            orders=0,
            buys=0,
            sells=0,
            coin_orders=(0,) * N_COINS,
            month_signals=(0,) * N_MONTHS,
            month_orders=(0,) * N_MONTHS,
            month_expected=(0.0,) * N_MONTHS,
        )

    order = np.lexsort((sig.side, sig.coin, -sig.strength, sig.s))
    s_sorted = sig.s[order]
    coin_sorted = sig.coin[order]
    side_sorted = sig.side[order]
    chance_sorted = sig.chance[order]
    valid_sorted = sig.valid[order]

    first_s = int(s_sorted[0])
    last_s = int(s_sorted[-1])
    if first_s < LOOK_FIRST_S or last_s >= LOOK_END_S:
        raise ValueError(f"Signal second outside 2023-02..2024-03: [{first_s}, {last_s}]")

    m_idx = np.searchsorted(_MONTH_STARTS_ARR, s_sorted, side="right") - 1
    month_signals_arr = np.bincount(m_idx, minlength=N_MONTHS).astype(np.int64, copy=False)

    no_order = 0
    skipped = 0
    orders = 0
    buys = 0
    sells = 0
    coin_orders = [0] * N_COINS
    month_orders = [0] * N_MONTHS
    month_expected = [0.0] * N_MONTHS
    busy_until_s = -1

    s_list = s_sorted.tolist()
    c_list = coin_sorted.tolist()
    side_list = side_sorted.tolist()
    ch_list = chance_sorted.tolist()
    val_list = valid_sorted.tolist()
    m_list = m_idx.tolist()

    for i in range(n):
        if not val_list[i]:
            no_order += 1
            continue
        cur_s = s_list[i]
        if cur_s < busy_until_s:
            skipped += 1
            continue
        busy_until_s = cur_s + hold_s
        orders += 1
        if side_list[i] == SIDE_CODE_BUY:
            buys += 1
        else:
            sells += 1
        coin_orders[c_list[i]] += 1
        mo = m_list[i]
        month_orders[mo] += 1
        month_expected[mo] += ch_list[i]

    return Count(
        signals=n,
        no_order=no_order,
        skipped=skipped,
        orders=orders,
        buys=buys,
        sells=sells,
        coin_orders=tuple(coin_orders),
        month_signals=tuple(int(v) for v in month_signals_arr),
        month_orders=tuple(month_orders),
        month_expected=tuple(month_expected),
    )


def expected_by_month(count: Count) -> tuple[float, ...]:
    """Return the 14 monthly expected trade totals (2023-02 to 2024-03)."""
    if len(count.month_expected) != N_MONTHS:
        raise ValueError(f"Expected {N_MONTHS} monthly values, got {len(count.month_expected)}")
    return count.month_expected


def _validate_threshold_table(
    ks: tuple[float, ...], table: Mapping[float, ThresholdCounts], idea_name: str
) -> tuple[dict[float, tuple[float, ...]], dict[float, float]]:
    min_3600: dict[float, tuple[float, ...]] = {}
    best_600: dict[float, float] = {}
    for k in ks:
        if k not in table:
            raise ValueError(f"Missing threshold k={k!r} for idea {idea_name}")
        entry = table[k]
        if not entry.at_3600 or not entry.at_600:
            raise ValueError(f"Empty setting list for idea {idea_name} k={k!r}")
        for label, rows in (("at_3600", entry.at_3600), ("at_600", entry.at_600)):
            for row in rows:
                if len(row) != N_MONTHS:
                    raise ValueError(
                        f"Expected {N_MONTHS} months in {label} for idea {idea_name} k={k!r}, got {len(row)}"
                    )
        min_3600[k] = tuple(min(row[m] for row in entry.at_3600) for m in range(N_MONTHS))
        # Rule 5 asks each setting by itself: its own fewest month, then the best setting.
        best_600[k] = max(min(row) for row in entry.at_600)
    return min_3600, best_600


def _asked_ks(ks: tuple[float, ...], min_3600: Mapping[float, tuple[float, ...]]) -> tuple[float, float]:
    """Return the `k` of rule 4 and the second `k` of section 4, the two that step B would run."""
    # Rule 4: the rarest k with at least 120 expected trades in every month at every setting, else the most frequent.
    picked_idx = 0
    for idx in range(len(ks) - 1, -1, -1):
        if min(min_3600[ks[idx]]) >= PICK_MIN_EXPECTED:
            picked_idx = idx
            break
    next_idx = picked_idx - 1 if picked_idx > 0 else 1
    return ks[picked_idx], ks[next_idx]


def pick(
    idea: int | str,
    table: Mapping[float, ThresholdCounts],
    *,
    source_dropped: bool = False,
    picked_k: float | None = None,
) -> Pick:
    """Apply section 6 rules 1, 4, 5, and 6 and choose `k` (and `next_k` for ideas 1 to 7)."""
    idea_name, ks = _idea_thresholds(idea)

    if idea_name.startswith("8-"):
        if source_dropped and picked_k is None:
            return Pick(idea=idea_name, k=None, next_k=None, dropped=True, best_at_10m=0.0)
        if picked_k is None:
            if len(table) != 1:
                raise ValueError(f"Idea {idea_name} requires picked_k when table has {len(table)} thresholds")
            target_k = next(iter(table))
        else:
            target_k = picked_k
        if target_k not in ks:
            raise ValueError(f"Invalid picked_k={target_k!r} for idea {idea_name}; allowed {ks!r}")
        _min_3600, best_600 = _validate_threshold_table((target_k,), table, idea_name)
        best_at_10m = best_600[target_k]
        if source_dropped or best_at_10m < DROP_MIN_EXPECTED:
            return Pick(
                idea=idea_name,
                k=None,
                next_k=None,
                dropped=True,
                best_at_10m=best_at_10m,
            )
        return Pick(
            idea=idea_name,
            k=target_k,
            next_k=None,
            dropped=False,
            best_at_10m=best_at_10m,
        )

    min_3600, best_600 = _validate_threshold_table(ks, table, idea_name)
    rule4_k, next_k = _asked_ks(ks, min_3600)

    # Rule 5: only the two k that step B would run, and one good setting is enough.
    best_at_10m = max(best_600[rule4_k], best_600[next_k])
    if source_dropped or best_at_10m < DROP_MIN_EXPECTED:
        return Pick(idea=idea_name, k=None, next_k=None, dropped=True, best_at_10m=best_at_10m)
    return Pick(idea=idea_name, k=rule4_k, next_k=next_k, dropped=False, best_at_10m=best_at_10m)


class _SignalBuffer:
    """Compact growable typed buffers for one signal group (no `Signal` objects retained)."""

    __slots__ = ("s", "coin", "side", "strength", "chance", "valid")

    def __init__(self) -> None:
        self.s = array.array("q")
        self.coin = array.array("b")
        self.side = array.array("b")
        self.strength = array.array("d")
        self.chance = array.array("d")
        self.valid = array.array("B")

    def append(self, s: int, coin_idx: int, side_code: int, strength: float, chance: float, is_valid: bool) -> None:
        self.s.append(s)
        self.coin.append(coin_idx)
        self.side.append(side_code)
        self.strength.append(strength)
        self.chance.append(chance)
        self.valid.append(1 if is_valid else 0)

    def freeze(self) -> SignalArrays:
        if not self.s:
            return empty_signal_arrays()
        return SignalArrays(
            s=np.frombuffer(self.s, dtype=np.int64).copy(),
            coin=np.frombuffer(self.coin, dtype=np.int8).copy(),
            side=np.frombuffer(self.side, dtype=np.int8).copy(),
            strength=np.frombuffer(self.strength, dtype=np.float64).copy(),
            chance=np.frombuffer(self.chance, dtype=np.float64).copy(),
            valid=np.frombuffer(self.valid, dtype=np.bool_).copy(),
        )


def _iter_parallel_days(day_iters: Sequence[Iterator[Day]]) -> Iterator[list[Day]]:
    """Yield aligned ten-coin lists of `Day`, refusing mismatched days or uneven stream lengths."""
    if len(day_iters) != N_COINS:
        raise ValueError(f"Expected {N_COINS} coin iterators, got {len(day_iters)}")
    while True:
        cur_days: list[Day] = []
        stopped: list[str] = []
        for symbol, it in zip(COINS, day_iters, strict=True):
            nxt = next(it, None)
            if nxt is None:
                stopped.append(symbol)
            else:
                cur_days.append(nxt)
        if stopped:
            if len(stopped) == N_COINS:
                break
            raise RefusalError(f"Coin day streams ended at different times; ended early: {stopped}")
        ref_start = cur_days[0].start_s
        ref_base = cur_days[0].base_s
        for symbol, d in zip(COINS, cur_days, strict=True):
            if d.symbol != symbol or d.start_s != ref_start or d.base_s != ref_base:
                raise RefusalError(
                    f"Mismatched day across coins: expected {COINS[0]} ({ref_base}, {ref_start}), "
                    f"got {d.symbol} ({d.base_s}, {d.start_s})"
                )
        yield cur_days


def _process_parallel_days(
    day_iters: Sequence[Iterator[Day]],
    fundings: Sequence[FundingHistory],
    groups: Sequence[tuple[tuple[Any, ...], int, float, tuple[Any, ...]]],
    buffers: Mapping[tuple[Any, ...], _SignalBuffer],
    active_first_s: int,
    active_end_s: int,
) -> None:
    """Read all ten coins side by side, calling `features` once per coin-day and `cross_coin` once per day."""
    if len(fundings) != N_COINS:
        raise ValueError(f"Expected {N_COINS} funding histories, got {len(fundings)}")
    for cur_days in _iter_parallel_days(day_iters):
        day_start_s = cur_days[0].start_s
        if day_start_s < active_first_s:
            continue
        if day_start_s >= active_end_s:
            break
        day_feats = [features(d) for d in cur_days]
        xc = cross_coin(list(zip(cur_days, day_feats, strict=True)))
        for coin_idx, (day, feats) in enumerate(zip(cur_days, day_feats, strict=True)):
            funding = fundings[coin_idx]
            valid_cache: dict[int, bool] = {}
            for gkey, idea_num, k_val, rep_choice in groups:
                if idea_num == 7:
                    others: Any = funding
                elif idea_num in (1, 2) or (idea_num == 8 and rep_choice[0] == 1):
                    others = xc
                else:
                    others = None
                sigs = signals(day, idea_num, k_val, rep_choice, others=others, feats=feats)
                if not sigs:
                    continue
                buf = buffers[gkey]
                for sig in sigs:
                    sec = sig.s
                    if sec < active_first_s or sec >= active_end_s:
                        continue
                    is_valid = valid_cache.get(sec)
                    if is_valid is None:
                        is_valid = posting_valid(day, sec)
                        valid_cache[sec] = is_valid
                    side_code = SIDE_CODE_BUY if sig.side == SIDE_BUY else SIDE_CODE_SELL
                    chance = fill_chance(sig, day)
                    buf.append(sec, coin_idx, side_code, sig.strength, chance, is_valid)


def _collect_from_files(
    data_dir: Path,
    funding_dir: Path,
    funding_hashes: Mapping[str, str],
    specs: Sequence[SettingSpec],
) -> dict[tuple[Any, ...], SignalArrays]:
    """Perform the single side-by-side reading of all ten coins on `LOOK`."""
    groups = _unique_groups(specs)
    buffers = {gkey: _SignalBuffer() for gkey, _num, _k, _rep in groups}
    fundings = [read_funding(funding_dir, symbol, LAST_LOOK_MONTH, funding_hashes) for symbol in COINS]
    day_iters = [days(data_dir / symbol, symbol, LOOK) for symbol in COINS]
    _process_parallel_days(day_iters, fundings, groups, buffers, LOOK_FIRST_S, LOOK_LAST_S)
    return {gkey: buf.freeze() for gkey, buf in buffers.items()}


def _example_coin_chunks(coin_idx: int, warm_start_ms: int, total_days: int) -> Iterator[ChunkArrays]:
    """Generate deterministic made-up trade chunks for one coin in `example` mode (seed 68100)."""
    rng = np.random.default_rng([EXAMPLE_SEED, coin_idx])
    ticks = 10_000 + coin_idx * 500
    next_id = 1

    for d_idx in range(total_days):
        day_start_ms = warm_start_ms + d_idx * DAY_MS
        if d_idx < EXAMPLE_WARM_DAYS - 7:
            step_ms = 120_000
        elif d_idx < EXAMPLE_WARM_DAYS:
            step_ms = 30_000
        else:
            step_ms = 5_000
        n = DAY_MS // step_ms
        offsets = np.arange(n, dtype=np.int64) * step_ms
        jitter = rng.integers(0, step_ms, size=n, dtype=np.int64)
        t_ms = day_start_ms + offsets + jitter
        ids = np.arange(next_id, next_id + n, dtype=np.int64)
        next_id += n

        delta = rng.integers(-2, 3, size=n, dtype=np.int64)
        burst = rng.random(n) < 0.01
        if np.any(burst):
            delta[burst] += rng.integers(-15, 16, size=int(np.count_nonzero(burst)), dtype=np.int64)
        walk = ticks + np.cumsum(delta)
        walk = np.maximum(walk, 100)
        ticks = int(walk[-1])

        buyer_maker = rng.integers(0, 2, size=n, dtype=np.bool_)
        px_ticks = np.where(buyer_maker, np.maximum(walk - 1, 100), walk)
        price = np.round(px_ticks.astype(np.float64) * 0.01, 2)
        qty = np.round(rng.uniform(0.5, 5.0, size=n), 3)
        yield (ids, t_ms, price, qty, buyer_maker)


def _example_funding(coin_idx: int, warm_start_ms: int, end_ms: int) -> FundingHistory:
    rng = np.random.default_rng([EXAMPLE_SEED, coin_idx, 1])
    step_ms = 8 * 3_600 * 1_000
    times = np.arange(warm_start_ms, end_ms, step_ms, dtype=np.int64)
    rates = np.round(rng.normal(0.0001, 0.0003, size=len(times)), 6)
    rates = np.where(rates == 0.0, 0.00001, rates)
    return FundingHistory(times_ms=times, rates=rates)


def _collect_example(specs: Sequence[SettingSpec]) -> dict[tuple[Any, ...], SignalArrays]:
    """Perform the single side-by-side reading over made-up trades (seed 68100, 35 days with 31 look-back)."""
    warm_start_ms = DESIGN_FIRST_MS
    first_ms = warm_start_ms + EXAMPLE_WARM_DAYS * DAY_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    end_ms = warm_start_ms + total_days * DAY_MS
    active_first_s = first_ms // 1000
    active_end_s = (end_ms // 1000) - HOLD_S_LONG

    groups = _unique_groups(specs)
    buffers = {gkey: _SignalBuffer() for gkey, _num, _k, _rep in groups}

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
    _process_parallel_days(day_iters, fundings, groups, buffers, active_first_s, active_end_s)
    return {gkey: buf.freeze() for gkey, buf in buffers.items()}


_EXAMPLE_PICKS_BASE: dict[str, tuple[int, ...]] = {
    "1": (200, 180, 170, 160, 150),
    "2": (150, 140, 130, 120, 110),
    "3": (400, 350, 300, 250, 200),
    "4": (400, 300, 200, 100, 50),
    "5": (500, 400, 165, 164, 50),
    "6": (100, 80, 60, 40, 140),
    "7": (400, 300, 200, 200, 100),
    "8-5": (300, 300, 300, 300, 300),
    "8-1": (300, 300, 300, 300, 300),
    "8-4": (250, 250, 250, 250, 250),
}


def _build_example_pick_list(per_month_counts: Sequence[int]) -> SignalArrays:
    """Build deterministic hand-laid `SignalArrays` for `example-picks` (no random draw)."""
    if len(per_month_counts) != N_MONTHS:
        raise ValueError(f"Expected {N_MONTHS} monthly counts, got {len(per_month_counts)}")
    buf = _SignalBuffer()
    for m_idx, count in enumerate(per_month_counts):
        if count < 0 or count > 600:
            raise ValueError(f"example-picks count must be in [0, 600], got {count}")
        start_s = _MONTH_BOUNDS_S[m_idx][0]
        for j in range(count):
            sec = start_s + j * HOLD_S_LONG + 1_800
            coin_idx = j % N_COINS
            side_code = SIDE_CODE_BUY if j % 2 == 0 else SIDE_CODE_SELL
            buf.append(sec, coin_idx, side_code, 1.0, 0.73, True)
    return buf.freeze()


def _collect_example_picks(specs: Sequence[SettingSpec]) -> dict[tuple[Any, ...], SignalArrays]:
    """Build the hand-laid signal groups for `example-picks` (no random draw)."""
    m_2023_06 = MONTHS.index("2023-06")
    m_2023_09 = MONTHS.index("2023-09")
    m_2024_02 = MONTHS.index("2024-02")
    cache: dict[tuple[int, ...], SignalArrays] = {}
    out: dict[tuple[Any, ...], SignalArrays] = {}
    for sp in specs:
        if sp.group_key in out:
            continue
        _name, ks = _idea_thresholds(sp.idea_label)
        k_idx = ks.index(sp.k)
        base_n = _EXAMPLE_PICKS_BASE[sp.idea_label][k_idx]
        month_counts = [base_n] * N_MONTHS
        if sp.idea_label == "1":
            month_counts[m_2023_06] = 136 if k_idx == 0 else 130
        elif sp.idea_label == "2" and sp.setting_no == 2:
            month_counts[m_2023_09] = base_n - 10
        elif sp.idea_label == "7" and k_idx in (2, 3):
            month_counts[m_2024_02] = 164
        key = tuple(month_counts)
        arr = cache.get(key)
        if arr is None:
            arr = _build_example_pick_list(key)
            cache[key] = arr
        out[sp.group_key] = arr
    return out


def _module_sha256s() -> dict[str, str]:
    modules = {
        "searchdata": searchdata,
        "searchsignals": searchsignals,
        "searchfunding": searchfunding,
        "searchcount": sys.modules[__name__],
    }
    hashes: dict[str, str] = {}
    for name, mod in modules.items():
        mod_file = getattr(mod, "__file__", None)
        if mod_file is None:
            raise RefusalError(f"Cannot locate source file for module {name}")
        path = Path(mod_file)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise RefusalError(f"{path}: cannot read module source for sha256: {exc}") from exc
        hashes[name] = hashlib.sha256(data).hexdigest()
    return hashes


def _prepare_log(
    log_path: Path,
    *,
    forbidden_dirs: Sequence[Path] = (),
) -> int:
    """Validate log path location and tail integrity; return the next running number."""
    if log_path.is_symlink():
        raise RefusalError(f"{log_path}: log path must not be a symlink")
    if log_path.exists() and not log_path.is_file():
        raise RefusalError(f"{log_path}: log path is not a regular file")
    if not log_path.parent.is_dir():
        raise RefusalError(f"{log_path.parent}: log parent directory does not exist")

    resolved_log = log_path.resolve()
    for folder in forbidden_dirs:
        resolved_dir = folder.resolve()
        if resolved_log.is_relative_to(resolved_dir):
            raise RefusalError(f"{log_path}: log file must not lie inside {folder}")

    try:
        state = read_jsonl_log(log_path, allow_truncated_tail=False)
    except LogRefusalError as exc:
        raise RefusalError(f"{log_path}: {exc}") from exc
    except OSError as exc:
        raise RefusalError(f"{log_path}: cannot read log file: {exc}") from exc

    if not state.events:
        return 1
    max_num = 0
    for event in state.events:
        num = event.get("number")
        if isinstance(num, bool) or not isinstance(num, int) or num <= 0:
            raise RefusalError(f"{log_path}: existing log event missing positive integer 'number'")
        if num > max_num:
            max_num = num
    return max_num + 1


def _median_sorted(values: Sequence[float]) -> float:
    sv = sorted(values)
    n = len(sv)
    mid = n // 2
    if n % 2 == 1:
        return sv[mid]
    return 0.5 * (sv[mid - 1] + sv[mid])


def _format_idea_k_block(
    idea_label: str,
    k_val: float,
    entries_3600: Sequence[tuple[int, Count]],
    entries_600: Sequence[tuple[int, Count]],
) -> list[str]:
    k_s = _fmt_k(k_val)
    # Worst single setting: fewest total expected trades over all 14 months, ties by lower setting number.
    worst_setting_no, worst_cnt = min(entries_3600, key=lambda item: (sum(item[1].month_expected), item[0]))
    _ = worst_setting_no

    lines: list[str] = []
    for m_idx, month in enumerate(MONTHS):
        _m_sno, m_cnt = min(entries_3600, key=lambda item: (item[1].month_expected[m_idx], item[0]))
        lines.append(
            f"A {idea_label} {k_s} {month} signals {m_cnt.month_signals[m_idx]} "
            f"orders {m_cnt.month_orders[m_idx]} expected {m_cnt.month_expected[m_idx]:.1f}"
        )
    lines.append(
        f"A-ALL {idea_label} {k_s} signals {worst_cnt.signals} no-order {worst_cnt.no_order} "
        f"skipped {worst_cnt.skipped} orders {worst_cnt.orders} buys {worst_cnt.buys} sells {worst_cnt.sells}"
    )
    coin_parts = " ".join(f"{lbl} {cnt}" for lbl, cnt in zip(COIN_LABELS, worst_cnt.coin_orders, strict=True))
    lines.append(f"A-COINS {idea_label} {k_s} {coin_parts}")

    # A-SUM gives per-month minimums at 60 minutes (rule 4) and the best setting at 10 minutes (rule 5).
    min_3600 = [min(cnt.month_expected[m] for _sno, cnt in entries_3600) for m in range(N_MONTHS)]
    fewest = min(min_3600)
    middle = _median_sorted(min_3600)
    most = max(min_3600)
    best_10m = max(min(cnt.month_expected) for _sno, cnt in entries_600)
    lines.append(
        f"A-SUM {idea_label} {k_s} fewest {fewest:.1f} middle {middle:.1f} "
        f"most {most:.1f} best setting at 10 minutes {best_10m:.1f}"
    )
    return lines


def _format_output_lines(
    code_commit: str,
    counts_3600: Mapping[tuple[str, float], list[tuple[int, Count]]],
    counts_600: Mapping[tuple[str, float], list[tuple[int, Count]]],
    picks: Mapping[str, Pick],
) -> list[str]:
    lines: list[str] = [f"STEP A code {code_commit} part LOOK 2023-02 to 2024-03"]

    for idea_label in _MAIN_IDEA_LABELS:
        _name, ks = _idea_thresholds(idea_label)
        for k_val in ks:
            lines.extend(
                _format_idea_k_block(
                    idea_label,
                    k_val,
                    counts_3600[(idea_label, k_val)],
                    counts_600[(idea_label, k_val)],
                )
            )
        p = picks[idea_label]
        if p.dropped:
            min_3600 = {
                k_val: tuple(
                    min(cnt.month_expected[m] for _sno, cnt in counts_3600[(idea_label, k_val)])
                    for m in range(N_MONTHS)
                )
                for k_val in ks
            }
            asked = set(_asked_ks(ks, min_3600))
            for k_val in ks:
                if k_val in asked:
                    continue
                k_s = _fmt_k(k_val)
                for sno, cnt in sorted(counts_600[(idea_label, k_val)], key=lambda item: item[0]):
                    fewest_s = min(cnt.month_expected)
                    if fewest_s >= DROP_MIN_EXPECTED:
                        lines.append(f"A-OTHER {idea_label} {k_s} setting {sno} fewest at 10 minutes {fewest_s:.1f}")
            lines.append(f"A-PICK {idea_label} DROPPED")
        else:
            assert p.k is not None and p.next_k is not None
            lines.append(f"A-PICK {idea_label} k {_fmt_k(p.k)} next {_fmt_k(p.next_k)}")

    source_labels = ["5", "1"]
    stand_in_label = str(IDEA8_STAND_IN)
    if f"8-{stand_in_label}" in picks:
        source_labels.append(stand_in_label)

    for source_label in source_labels:
        idea_label = f"8-{source_label}"
        src_pick = picks[source_label]
        p = picks[idea_label]
        if not src_pick.dropped:
            assert src_pick.k is not None
            k_val = src_pick.k
            lines.extend(
                _format_idea_k_block(
                    idea_label,
                    k_val,
                    counts_3600[(idea_label, k_val)],
                    counts_600[(idea_label, k_val)],
                )
            )
        if p.dropped:
            lines.append(f"A-PICK {idea_label} DROPPED")
        else:
            assert p.k is not None
            lines.append(f"A-PICK {idea_label} k {_fmt_k(p.k)}")

    lines.append("STEP_A_DONE 0")
    return lines


def _write_count_lines(lines: Sequence[str], *, stdout: Any = None, prefix: str = "") -> None:
    """Write the step A output lines and nothing else (sole `print` call in the module)."""
    stream = sys.stdout if stdout is None else stdout
    for line in lines:
        print(f"{prefix}{line}", file=stream, flush=True)


def _log_spec_list(
    specs: Sequence[SettingSpec],
    log_path: Path,
    seq: int,
    code_commit: str,
    part_name: str,
    module_hashes: Mapping[str, str],
) -> int:
    for sp in specs:
        event: dict[str, Any] = {
            "event": "count",
            "number": seq,
            "time": datetime.now(UTC).isoformat(),
            "commit": code_commit,
            "code_sha256": dict(module_hashes),
            "idea": sp.idea_label,
            "k": sp.k,
            "choice": list(sp.choice),
            "hold_s": [HOLD_S_LONG, HOLD_S_SHORT],
            "part": part_name,
            "mark": "A",
        }
        append_jsonl_event(log_path, event)
        seq += 1
    return seq


def _run_accounts_for_specs(
    specs: Sequence[SettingSpec],
    signal_groups: Mapping[tuple[Any, ...], SignalArrays],
    counts_3600: dict[tuple[str, float], list[tuple[int, Count]]],
    counts_600: dict[tuple[str, float], list[tuple[int, Count]]],
) -> None:
    for sp in specs:
        sig_arr = signal_groups[sp.group_key]
        for hold_s in (HOLD_S_LONG, HOLD_S_SHORT):
            cnt = run_account(sig_arr, hold_s)
            target = counts_3600 if hold_s == HOLD_S_LONG else counts_600
            target.setdefault((sp.idea_label, sp.k), []).append((sp.setting_no, cnt))


def _pick_from_counts(
    idea_label: str,
    counts_3600: Mapping[tuple[str, float], list[tuple[int, Count]]],
    counts_600: Mapping[tuple[str, float], list[tuple[int, Count]]],
    *,
    picked_k: float | None = None,
    source_dropped: bool = False,
) -> Pick:
    if picked_k is not None:
        ks: tuple[float, ...] = (picked_k,)
    else:
        _name, ks = _idea_thresholds(idea_label)
    table = {
        k_val: ThresholdCounts(
            at_3600=tuple(expected_by_month(cnt) for _sno, cnt in counts_3600[(idea_label, k_val)]),
            at_600=tuple(expected_by_month(cnt) for _sno, cnt in counts_600[(idea_label, k_val)]),
        )
        for k_val in ks
    }
    return pick(idea_label, table, source_dropped=source_dropped, picked_k=picked_k)


def _execute_counts_and_log(
    specs: Sequence[SettingSpec],
    signal_groups: Mapping[tuple[Any, ...], SignalArrays],
    log_path: Path,
    next_seq: int,
    code_commit: str,
    part_name: str,
    *,
    module_hashes: Mapping[str, str] | None = None,
    main_already_logged: bool = False,
) -> tuple[list[str], dict[str, Pick]]:
    hashes = _module_sha256s() if module_hashes is None else module_hashes
    counts_3600: dict[tuple[str, float], list[tuple[int, Count]]] = {}
    counts_600: dict[tuple[str, float], list[tuple[int, Count]]] = {}

    main_specs = [sp for sp in specs if sp.idea_num != 8]
    seq = next_seq
    if not main_already_logged:
        seq = _log_spec_list(main_specs, log_path, seq, code_commit, part_name, hashes)
    _run_accounts_for_specs(main_specs, signal_groups, counts_3600, counts_600)

    picks: dict[str, Pick] = {}
    for idea_label in _MAIN_IDEA_LABELS:
        picks[idea_label] = _pick_from_counts(idea_label, counts_3600, counts_600)

    for source_label in ("5", "1"):
        idea_label = f"8-{source_label}"
        src_pick = picks[source_label]
        if src_pick.dropped:
            picks[idea_label] = Pick(idea=idea_label, k=None, next_k=None, dropped=True, best_at_10m=0.0)
            continue
        assert src_pick.k is not None
        src_specs = [sp for sp in specs if sp.idea_label == idea_label and sp.k == src_pick.k]
        seq = _log_spec_list(src_specs, log_path, seq, code_commit, part_name, hashes)
        _run_accounts_for_specs(src_specs, signal_groups, counts_3600, counts_600)
        picks[idea_label] = _pick_from_counts(
            idea_label,
            counts_3600,
            counts_600,
            picked_k=src_pick.k,
            source_dropped=False,
        )

    # Section 6 item 6: run, log, and print source 4 (stand-in) only if source 1 dropped out for either reason.
    stand_in_label = str(IDEA8_STAND_IN)
    idea8_stand_in_label = f"8-{stand_in_label}"
    if picks["8-1"].dropped:
        si_pick = picks[stand_in_label]
        if si_pick.dropped:
            picks[idea8_stand_in_label] = Pick(
                idea=idea8_stand_in_label, k=None, next_k=None, dropped=True, best_at_10m=0.0
            )
        else:
            assert si_pick.k is not None
            si_specs = [sp for sp in specs if sp.idea_label == idea8_stand_in_label and sp.k == si_pick.k]
            seq = _log_spec_list(si_specs, log_path, seq, code_commit, part_name, hashes)
            _run_accounts_for_specs(si_specs, signal_groups, counts_3600, counts_600)
            picks[idea8_stand_in_label] = _pick_from_counts(
                idea8_stand_in_label,
                counts_3600,
                counts_600,
                picked_k=si_pick.k,
                source_dropped=False,
            )

    lines = _format_output_lines(code_commit, counts_3600, counts_600, picks)
    return lines, picks


def run_count(
    *,
    data_dir: Path,
    funding_dir: Path,
    funding_list: Path,
    log_path: Path,
    code_commit: str,
    stdout: Any = None,
) -> tuple[list[str], dict[str, Pick]]:
    """Execute step A `count` on `LOOK` for all ten coins."""
    if not _COMMIT_RE.fullmatch(code_commit):
        raise RefusalError(f"Invalid --code-commit value {code_commit!r} (expected 7..40 lowercase hex chars)")
    if not data_dir.is_dir():
        raise RefusalError(f"{data_dir}: data directory does not exist")
    if not funding_dir.is_dir():
        raise RefusalError(f"{funding_dir}: funding directory does not exist")
    next_seq = _prepare_log(log_path, forbidden_dirs=(data_dir, funding_dir))
    funding_hashes = load_funding_hashes(funding_list)
    module_hashes = _module_sha256s()
    specs = setting_specs()
    main_specs = [sp for sp in specs if sp.idea_num != 8]
    next_seq = _log_spec_list(main_specs, log_path, next_seq, code_commit, "LOOK", module_hashes)
    signal_groups = _collect_from_files(data_dir, funding_dir, funding_hashes, specs)
    lines, picks = _execute_counts_and_log(
        specs,
        signal_groups,
        log_path,
        next_seq,
        code_commit,
        "LOOK",
        module_hashes=module_hashes,
        main_already_logged=True,
    )
    _write_count_lines(lines, stdout=stdout)
    return lines, picks


def run_example(*, log_path: Path, stdout: Any = None) -> tuple[list[str], dict[str, Pick]]:
    """Execute step A on made-up trades (seed 68100, ten coins, 35 days with 31 look-back)."""
    next_seq = _prepare_log(log_path)
    module_hashes = _module_sha256s()
    specs = setting_specs()
    main_specs = [sp for sp in specs if sp.idea_num != 8]
    next_seq = _log_spec_list(main_specs, log_path, next_seq, EXAMPLE_COMMIT, "EXAMPLE", module_hashes)
    signal_groups = _collect_example(specs)
    lines, picks = _execute_counts_and_log(
        specs,
        signal_groups,
        log_path,
        next_seq,
        EXAMPLE_COMMIT,
        "EXAMPLE",
        module_hashes=module_hashes,
        main_already_logged=True,
    )
    _write_count_lines(lines, stdout=stdout, prefix="EXAMPLE ")
    return lines, picks


def run_example_picks(*, log_path: Path, stdout: Any = None) -> tuple[list[str], dict[str, Pick]]:
    """Execute step A on hand-laid signal lists covering every kind of pick (no random draw)."""
    next_seq = _prepare_log(log_path)
    module_hashes = _module_sha256s()
    specs = setting_specs()
    main_specs = [sp for sp in specs if sp.idea_num != 8]
    next_seq = _log_spec_list(main_specs, log_path, next_seq, EXAMPLE_COMMIT, "EXAMPLE", module_hashes)
    signal_groups = _collect_example_picks(specs)
    lines, picks = _execute_counts_and_log(
        specs,
        signal_groups,
        log_path,
        next_seq,
        EXAMPLE_COMMIT,
        "EXAMPLE",
        module_hashes=module_hashes,
        main_already_logged=True,
    )
    _write_count_lines(lines, stdout=stdout, prefix="EXAMPLE ")
    return lines, picks


def run_time(
    *,
    data_dir: Path,
    funding_dir: Path,
    funding_list: Path,
    month: str,
    stdout: Any = None,
) -> tuple[float, int]:
    """Time reading, `features`, `cross_coin`, and signals for all ten coins and one active month of `LOOK`."""
    if month not in MONTHS:
        match = _MONTH_RE.fullmatch(month)
        if match is None:
            raise RefusalError(f"Invalid --month value {month!r} (expected YYYY-MM in 2023-02..2024-03)")
        raise RefusalError(f"Month {month!r} is outside LOOK active months 2023-02..2024-03")
    if not data_dir.is_dir():
        raise RefusalError(f"{data_dir}: data directory does not exist")
    if not funding_dir.is_dir():
        raise RefusalError(f"{funding_dir}: funding directory does not exist")

    m_pos = MONTHS.index(month)
    start_s, end_s = _MONTH_BOUNDS_S[m_pos]
    first_ms = start_s * 1000
    end_ms = end_s * 1000
    active_end_s = min(end_s, LOOK_LAST_S)
    part = Part(name=f"LOOK-{month}", first_ms=first_ms, end_ms=end_ms, warm_ms=WARM_MS)

    funding_hashes = load_funding_hashes(funding_list)
    specs = setting_specs()
    groups = _unique_groups(specs)

    t0 = time.perf_counter()
    fundings = [read_funding(funding_dir, symbol, month, funding_hashes) for symbol in COINS]
    day_iters = [days(data_dir / symbol, symbol, part) for symbol in COINS]
    for cur_days in _iter_parallel_days(day_iters):
        day_start_s = cur_days[0].start_s
        if day_start_s < start_s:
            continue
        if day_start_s >= active_end_s:
            break
        day_feats = [features(d) for d in cur_days]
        xc = cross_coin(list(zip(cur_days, day_feats, strict=True)))
        for coin_idx, (day, feats) in enumerate(zip(cur_days, day_feats, strict=True)):
            funding = fundings[coin_idx]
            for _gkey, idea_num, k_val, rep_choice in groups:
                if idea_num == 7:
                    others: Any = funding
                elif idea_num in (1, 2) or (idea_num == 8 and rep_choice[0] == 1):
                    others = xc
                else:
                    others = None
                _sigs = signals(day, idea_num, k_val, rep_choice, others=others, feats=feats)
    elapsed = time.perf_counter() - t0
    rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    unit = "bytes" if sys.platform == "darwin" else "kib"
    out = sys.stdout if stdout is None else stdout
    out.write(f"seconds {elapsed:.3f} maxrss {rss} {unit}\n")
    out.flush()
    return elapsed, rss


class _StrictParser(argparse.ArgumentParser):
    """ArgumentParser that raises `RefusalError` so errors print one line and exit 2."""

    def error(self, message: str) -> NoReturn:
        raise RefusalError(message)


def _build_parser() -> _StrictParser:
    parser = _StrictParser(prog="searchcount", add_help=True)
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_StrictParser)

    p_count = sub.add_parser("count", add_help=True)
    p_count.add_argument("--data", type=Path, required=True)
    p_count.add_argument("--funding", type=Path, required=True)
    p_count.add_argument("--funding-list", type=Path, required=True)
    p_count.add_argument("--log", type=Path, required=True)
    p_count.add_argument("--code-commit", type=str, required=True)

    p_example = sub.add_parser("example", add_help=True)
    p_example.add_argument("--log", type=Path, required=True)

    p_example_picks = sub.add_parser("example-picks", add_help=True)
    p_example_picks.add_argument("--log", type=Path, required=True)

    p_time = sub.add_parser("time", add_help=True)
    p_time.add_argument("--data", type=Path, required=True)
    p_time.add_argument("--funding", type=Path, required=True)
    p_time.add_argument("--funding-list", type=Path, required=True)
    p_time.add_argument("--month", type=str, required=True)
    return parser


def _one_line(text: str) -> str:
    joined = " ".join(text.splitlines())
    return "".join(ch if ch.isprintable() and ch.isascii() else "?" for ch in joined)


def _write_stderr_line(line: str, stderr: Any) -> None:
    stream = sys.stderr if stderr is None else stderr
    stream.write(f"{_one_line(line)}\n")
    stream.flush()


def main(
    argv: Iterable[str] | None = None,
    *,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    """Command-line entry point for `count`, `example`, `example-picks`, and `time`."""
    parser = _build_parser()
    cmd = "searchcount"
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        cmd = str(args.command)
        if cmd == "count":
            run_count(
                data_dir=args.data,
                funding_dir=args.funding,
                funding_list=args.funding_list,
                log_path=args.log,
                code_commit=args.code_commit,
                stdout=stdout,
            )
            return 0
        if cmd == "example":
            run_example(log_path=args.log, stdout=stdout)
            return 0
        if cmd == "example-picks":
            run_example_picks(log_path=args.log, stdout=stdout)
            return 0
        if cmd == "time":
            run_time(
                data_dir=args.data,
                funding_dir=args.funding,
                funding_list=args.funding_list,
                month=args.month,
                stdout=stdout,
            )
            return 0
        raise RefusalError(f"Unknown command {cmd!r}")
    except (
        RefusalError,
        FundingError,
        CoverageError,
        StreamError,
        ReduceError,
        PartClosedError,
        OnHoldError,
        ValueError,
    ) as exc:
        _write_stderr_line(f"{cmd}: refused: {exc}", stderr)
        return 2
    except Exception as exc:
        _write_stderr_line(f"{cmd}: error: {type(exc).__name__}", stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
