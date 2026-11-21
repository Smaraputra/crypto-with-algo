"""Ingest and feature store for horizon-f1 (rule 1, rule 2, rule 3, rule 5)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from horizon.f1 import data, features, gate, grid, lock

__all__ = [
    "CARRY_PRINT_MS",
    "Carry",
    "DayGrids",
    "block_path",
    "carry_of",
    "day_features",
    "ingest",
    "load_block",
    "load_decisions",
    "load_reason",
    "make_provider",
    "read_day",
    "save_features",
    "trade_grids",
]

CARRY_PRINT_MS = 30_000
assert CARRY_PRINT_MS == max(*lock.FLOW_WINDOWS_MS, lock.LIQ_WINDOW_MS)


@dataclass
class DayGrids:
    """One UTC day of the three streams, per coin of lock.COINS."""

    day: dt.date
    lighter: dict[str, grid.VenueGrid]
    binance: dict[str, grid.VenueGrid]
    prints: dict[str, data.PrintRows]


@dataclass
class Carry:
    """What the next day needs of a day, per coin."""

    day: dt.date
    lighter: dict[str, grid.VenueGrid]
    binance: dict[str, grid.VenueGrid]
    prints: dict[str, data.PrintRows]


def read_day(
    tape: Path,
    day: dt.date,
    expect: Mapping[str, str],
    log: data.ReadLog,
) -> DayGrids:
    """data.read_quote_day(tape, day, "lighter-100ms", log, expect), the same for "binance-100ms",
    data.read_print_day(tape, day, log, expect), then grid.build_grid(rows[coin], day) for each coin and venue.
    The duplicates of each grid are added to log.counts["duplicate_ticks"].
    """
    lighter_rows = data.read_quote_day(tape, day, "lighter-100ms", log, expect)
    binance_rows = data.read_quote_day(tape, day, "binance-100ms", log, expect)
    prints = data.read_print_day(tape, day, log, expect)

    lighter: dict[str, grid.VenueGrid] = {}
    binance: dict[str, grid.VenueGrid] = {}

    for coin in lock.COINS:
        lg = grid.build_grid(lighter_rows[coin], day)
        log.counts["duplicate_ticks"] += lg.duplicates
        lighter[coin] = lg

        bg = grid.build_grid(binance_rows[coin], day)
        log.counts["duplicate_ticks"] += bg.duplicates
        binance[coin] = bg

    return DayGrids(
        day=day,
        lighter=lighter,
        binance=binance,
        prints=prints,
    )


def carry_of(grids: DayGrids) -> Carry:
    """What the next day needs of a day, per coin."""
    day_end = data.day_start_ms(grids.day) + lock.DAY_MS
    cutoff = day_end - CARRY_PRINT_MS

    # grid.tail returns views of the day's arrays; grid.concat copies them, so the day's grids can be freed
    lighter: dict[str, grid.VenueGrid] = {
        coin: grid.concat([grid.tail(grids.lighter[coin], features.PRE_TICKS)]) for coin in lock.COINS
    }
    binance: dict[str, grid.VenueGrid] = {
        coin: grid.concat([grid.tail(grids.binance[coin], features.PRE_TICKS)]) for coin in lock.COINS
    }
    prints: dict[str, data.PrintRows] = {}
    for coin in lock.COINS:
        p = grids.prints[coin]
        mask = p.t >= cutoff
        prints[coin] = data.PrintRows(
            t=p.t[mask],
            recv=p.recv[mask],
            usd=p.usd[mask],
            buy=p.buy[mask],
            liq=p.liq[mask],
            trade=p.trade[mask],
            fee_class=p.fee_class[mask],
        )

    return Carry(
        day=grids.day,
        lighter=lighter,
        binance=binance,
        prints=prints,
    )


def day_features(
    grids: DayGrids,
    carry: Carry | None,
    gap_lines: list[dict],
    log: data.ReadLog,
) -> dict[str, features.DayFeatures]:
    """For each coin: gap_mask = data.gap_seconds(data.gap_spans(gap_lines, coin, log), grids.day);
    inp = features.make_inputs(grids.day, lighter, binance, prints, gap_mask, prev_lighter, prev_binance,
    prev_prints) with the prev_* of `carry` (all None when carry is None); features.compute_day(inp).
    Guards (ValueError): carry is None unless grids.day == lock.READ_FIRST_DATE; when carry is given, carry.day must
    be the day before grids.day.
    """
    if grids.day == lock.READ_FIRST_DATE:
        if carry is not None:
            raise ValueError(f"carry must be None on lock.READ_FIRST_DATE ({lock.READ_FIRST_DATE})")
    else:
        if carry is None:
            raise ValueError(f"carry is required for day {grids.day}")
        if carry.day != grids.day - dt.timedelta(days=1):
            raise ValueError(f"carry.day ({carry.day}) must be the day before grids.day ({grids.day})")

    out: dict[str, features.DayFeatures] = {}
    for coin in lock.COINS:
        spans = data.gap_spans(gap_lines, coin, log)
        gap_mask = data.gap_seconds(spans, grids.day)

        if carry is None:
            prev_lighter = None
            prev_binance = None
            prev_prints = None
        else:
            prev_lighter = carry.lighter[coin]
            prev_binance = carry.binance[coin]
            prev_prints = carry.prints[coin]

        inp = features.make_inputs(
            grids.day,
            grids.lighter[coin],
            grids.binance[coin],
            grids.prints[coin],
            gap_mask,
            prev_lighter,
            prev_binance,
            prev_prints,
        )
        out[coin] = features.compute_day(inp)

    return out


def block_path(work: Path, day: dt.date, coin: str) -> Path:
    """work / "features" / f"{day.isoformat()}_{coin}.npz"."""
    return Path(work) / "features" / f"{day.isoformat()}_{coin}.npz"


def save_features(work: Path, feats: features.DayFeatures, coin: str) -> None:
    """np.savez (NOT compressed) at block_path, created with parents, with the arrays x, y, usable, lighter_ok,
    binance_ok, st, spread, reason. Written to a temporary name in the same folder and renamed, so a partly
    written file is never read. An existing file is a ValueError (a block is written once).
    """
    path = block_path(work, feats.day, coin)
    if path.exists():
        raise ValueError(f"block file already exists: {path}")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".tmp_{path.name}"
    try:
        np.savez(
            tmp_path,
            x=feats.x,
            y=feats.y,
            usable=feats.usable,
            lighter_ok=feats.lighter_ok,
            binance_ok=feats.binance_ok,
            st=feats.st,
            spread=feats.spread,
            reason=feats.reason,
        )
        tmp_path.replace(path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def load_block(work: Path, day: dt.date, coin: str) -> gate.CoinDay:
    """x, y, usable, lighter_ok, binance_ok of the file."""
    path = block_path(work, day, coin)
    with np.load(path) as data_file:
        return gate.CoinDay(
            x=data_file["x"],
            y=data_file["y"],
            usable=data_file["usable"],
            lighter_ok=data_file["lighter_ok"],
            binance_ok=data_file["binance_ok"],
        )


def load_decisions(
    work: Path,
    day: dt.date,
    coin: str,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(st, spread, usable) of the file."""
    path = block_path(work, day, coin)
    with np.load(path) as data_file:
        return (data_file["st"], data_file["spread"], data_file["usable"])


def load_reason(work: Path, day: dt.date, coin: str) -> np.ndarray:
    """reason of the file."""
    path = block_path(work, day, coin)
    with np.load(path) as data_file:
        return data_file["reason"]


def make_provider(work: Path) -> gate.Provider:
    """lambda day, coin: load_block(work, day, coin)."""
    target = Path(work)
    return lambda day, coin: load_block(target, day, coin)


def ingest(
    tape: Path,
    expect: Mapping[str, str],
    gap_lines: list[dict],
    work: Path,
    log: data.ReadLog,
    on_day: Callable[[DayGrids, dict[str, features.DayFeatures]], None] | None = None,
    days: Sequence[dt.date] | None = None,
) -> None:
    """For each day of `days` (default data.span_dates(); a given list must be consecutive span dates starting at
    lock.READ_FIRST_DATE, otherwise ValueError), in date order: grids = read_day(...); feats = day_features(grids,
    carry, gap_lines, log) with carry None on the first day; save_features for each coin; on_day(grids, feats) when
    given (the hook for the descriptive numbers that need the grids); carry = carry_of(grids); drop the grids.
    """
    if days is None:
        run_days = data.span_dates()
    else:
        if len(days) == 0:
            raise ValueError("days cannot be empty")
        if days[0] != lock.READ_FIRST_DATE:
            raise ValueError(f"days must start at lock.READ_FIRST_DATE ({lock.READ_FIRST_DATE})")
        for i in range(1, len(days)):
            if days[i] != days[i - 1] + dt.timedelta(days=1):
                raise ValueError(f"days must be consecutive span dates: {days[i - 1]} followed by {days[i]}")
        if days[-1] > lock.HARD_LAST_DATE:
            raise ValueError(f"day {days[-1]} exceeds lock.HARD_LAST_DATE ({lock.HARD_LAST_DATE})")
        run_days = days

    carry: Carry | None = None
    for day in run_days:
        grids = read_day(tape, day, expect, log)
        feats = day_features(grids, carry, gap_lines, log)
        for coin in lock.COINS:
            save_features(work, feats[coin], coin)
        if on_day is not None:
            on_day(grids, feats)
        carry = carry_of(grids)
        del grids


def _read_lighter_day(
    tape: Path,
    day: dt.date,
    expect: Mapping[str, str],
    log: data.ReadLog,
) -> dict[str, grid.VenueGrid]:
    rows = data.read_quote_day(tape, day, "lighter-100ms", log, expect)
    out: dict[str, grid.VenueGrid] = {}
    for coin in lock.COINS:
        g = grid.build_grid(rows[coin], day)
        log.counts["duplicate_ticks"] += g.duplicates
        out[coin] = g
    return out


def trade_grids(
    tape: Path,
    expect: Mapping[str, str],
    log: data.ReadLog,
    days: Sequence[dt.date] | None = None,
) -> Iterator[tuple[dt.date, dict[str, grid.VenueGrid]]]:
    """For the trade pass (rule 6 needs the Lighter rows of a day and of the next day): yields, for each day of
    `days` (default data.span_dates(); any consecutive dates inside the span, otherwise ValueError) in date order,
    (day, {coin: g}) where g is grid.concat([that day's Lighter grid, the next day's Lighter grid]) (2 x N_TICKS
    ticks) when the next day is at or before lock.HARD_LAST_DATE, and that day's grid alone (N_TICKS ticks) for
    lock.HARD_LAST_DATE. Each day's "lighter-100ms" files are read ONCE (data.read_quote_day): the next day's grids
    are kept and become the current day's on the following step. Only the Lighter stream is read.
    """
    if days is None:
        run_days = data.span_dates()
    else:
        if len(days) == 0:
            raise ValueError("days cannot be empty")
        for i, d in enumerate(days):
            if not (lock.READ_FIRST_DATE <= d <= lock.HARD_LAST_DATE):
                raise ValueError(f"day {d} is outside span {lock.READ_FIRST_DATE}..{lock.HARD_LAST_DATE}")
            if i > 0 and d != days[i - 1] + dt.timedelta(days=1):
                raise ValueError(f"days must be consecutive dates: {days[i - 1]} followed by {d}")
        run_days = days

    def _iter() -> Iterator[tuple[dt.date, dict[str, grid.VenueGrid]]]:
        current_grids = _read_lighter_day(tape, run_days[0], expect, log)
        for d in run_days:
            next_day = d + dt.timedelta(days=1)
            if next_day <= lock.HARD_LAST_DATE:
                next_grids = _read_lighter_day(tape, next_day, expect, log)
                combined = {coin: grid.concat([current_grids[coin], next_grids[coin]]) for coin in lock.COINS}
                yield d, combined
                current_grids = next_grids
            else:
                yield d, current_grids

    return _iter()
