"""The Lighter fill rule and fill search for horizon-f1 (rule 6)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from horizon.f1 import data, grid, lock, readings

__all__ = [
    "Fill",
    "KINDS",
    "SEARCH_TICKS",
    "can_fill",
    "fill_order",
    "move_by_spread",
    "row_price",
    "spread_bps",
]

SEARCH_TICKS: int = lock.FILL_SEARCH_MS // lock.TICK_MS
KINDS: tuple[str, ...] = ("fill", "moved", "fallback", "alone", "lost")


@dataclass(frozen=True)
class Fill:
    kind: str
    price: float
    idx: int
    mid: float
    sized: bool


def spread_bps(g: grid.VenueGrid, j: int) -> float:
    """The UNCLIPPED spread of row j in bps: 10,000 x (ask - bid) / ((bid + ask) / 2)."""
    bid = float(g.bid[j])
    ask = float(g.ask[j])
    mid = (bid + ask) / 2.0
    return 10_000.0 * (ask - bid) / mid


def can_fill(g: grid.VenueGrid, j: int, need_exch_ms: int) -> bool:
    """R6.3: 0 <= j < len(g), the row is present, its exch is not data.MISSING_TIME and exch >= need_exch_ms."""
    if not (0 <= j < len(g)):
        return False
    return bool(g.present[j] and g.exch[j] != data.MISSING_TIME and g.exch[j] >= need_exch_ms)


def row_price(g: grid.VenueGrid, j: int, buy: bool) -> tuple[float, bool]:
    """R6.6, the price a present row gives and whether the size rule applied. touched = ask for a buy, bid for a
    sell; size = ask_sz for a buy, bid_sz for a sell. When size * touched < lock.BET_USD (strict): if rt100 is
    finite and >= 0 the price is mid * (1 + rt100 / 20,000) for a buy and mid * (1 - rt100 / 20,000) for a sell;
    otherwise (rt100 NaN, infinite or negative) it is touched * (1 + spread / 10,000) for a buy and touched *
    (1 - spread / 10,000) for a sell, spread = spread_bps(g, j). Returns (price, True) then, and (touched, False)
    when the size is enough. ValueError when the row is not present."""
    if not (0 <= j < len(g)) or not g.present[j]:
        raise ValueError(f"row {j} is not present")

    if buy:
        touched = float(g.ask[j])
        size = float(g.ask_sz[j])
    else:
        touched = float(g.bid[j])
        size = float(g.bid_sz[j])

    if size * touched < lock.BET_USD:
        rt100 = float(g.rt100[j])
        if np.isfinite(rt100) and rt100 >= 0.0:
            mid = (float(g.bid[j]) + float(g.ask[j])) / 2.0
            if buy:
                price = mid * (1.0 + rt100 / 20_000.0)
            else:
                price = _no_price_floor(mid * (1.0 - rt100 / 20_000.0), mid)
        else:
            price = move_by_spread(g, j, touched, buy)
        return float(price), True

    return touched, False


def _no_price_floor(price: float, mid: float) -> float:
    """R6.12: a sell price at zero or below becomes readings.SELL_PRICE_FLOOR x mid. A positive price is kept."""
    return float(price) if price > 0.0 else float(readings.SELL_PRICE_FLOOR * mid)


def move_by_spread(g: grid.VenueGrid, j: int, price: float, buy: bool) -> float:
    """R6.5: price * (1 + spread_bps(g, j) / 10,000) for a buy,
    price * (1 - spread_bps(g, j) / 10,000) for a sell, never below readings.SELL_PRICE_FLOOR x the row's mid
    (R6.12).
    """
    spread = spread_bps(g, j)
    if buy:
        return float(price * (1.0 + spread / 10_000.0))
    mid = (float(g.bid[j]) + float(g.ask[j])) / 2.0
    return _no_price_floor(price * (1.0 - spread / 10_000.0), mid)


def _find_first_can_fill(g: grid.VenueGrid, a: int, b: int, need_exch_ms: int) -> int | None:
    start = max(0, a)
    end = min(b, len(g))
    if start >= end:
        return None
    mask = g.present[start:end] & (g.exch[start:end] >= need_exch_ms)
    if not np.any(mask):
        return None
    return start + int(np.argmax(mask))


def _pick_worse(
    later: tuple[float, float, bool],
    earlier: tuple[float, float, bool] | None,
    *,
    buy: bool,
) -> tuple[float, float, bool]:
    if earlier is None:
        return later
    later_price, _, _ = later
    earlier_price, _, _ = earlier
    if buy:
        if earlier_price > later_price:
            return earlier
        return later
    if earlier_price < later_price:
        return earlier
    return later


def fill_order(
    g: grid.VenueGrid,
    lp: np.ndarray,
    *,
    buy: bool,
    need_exch_ms: int,
    fill_idx: int,
    first_idx: int,
    day_end_idx: int,
    is_entry: bool,
) -> Fill:
    """THE ONE FILL RULE (rule 6, R6.4, R6.5, R6.7).
    g: the Lighter grid (any stretch of ticks; indices beyond len(g) - 1 do not exist).
    lp: grid.last_present(g.present), passed in so that it is computed once per grid.
    need_exch_ms: the earliest venue time at which the order can match (the caller adds the hold and latency to the
        sending instant): a row can fill when can_fill(g, j, need_exch_ms).
    fill_idx: the index of the fill tick T. first_idx: the index of t (entry) or of E (exit): the EARLIER ROW is the
        last present row with index in [first_idx, fill_idx), which is e = lp[fill_idx - 1] when fill_idx >= 1 and
        e >= first_idx, and none otherwise. It need not be able to fill.
    day_end_idx: the index of the first tick after the UTC day of T (rows at or after it are not "later in the same
        UTC day"). The search also stops at len(g).
    Cases, in order:
    (i)   can_fill(g, fill_idx): price, sized = row_price(g, fill_idx, buy).
          Fill("fill", price, fill_idx, mid, sized).
    (ii)  else the FIRST j with fill_idx < j <= fill_idx + SEARCH_TICKS and j < len(g) that can fill (day_end_idx
          is NOT applied in this case: the text limits (ii) to 2 seconds, not to the day): later = row_price(g,
          j, buy); when the earlier row e exists: earlier = row_price(g, e, buy) and the fill is the WORSE of the two
          prices (the higher for a buy, the lower for a sell; on an exact tie the later row supplies it); when no
          earlier row exists the later row alone. Fill("moved", price, j, mid of the supplying row, its sized).
    (iii) else the FIRST j with fill_idx + SEARCH_TICKS < j < min(day_end_idx, len(g)) that can fill: as (ii), but
          EACH candidate price is first moved against the trade by its own row's spread (move_by_spread with that
          row's index) and the worse of the two MOVED prices is the fill. Fill("fallback", ...), idx = j.
    (iv)  else: an entry is lost: Fill("lost", nan, -1, nan, False). An exit fills from the earlier row alone, its
          price moved by its own spread as in (iii): Fill("alone", price, fill_idx, mid of e, its sized). An exit
          without an earlier row cannot happen (the row at E is present): raise RuntimeError.
    Search for the first row that can fill with numpy on the slice (g.present[a:b] & (g.exch[a:b] >= need_exch_ms)),
    not with a Python loop over ticks. g.exch holds data.MISSING_TIME (-1) where there is no integer exch, which
    is below every need_exch_ms, so the comparison alone is enough there."""
    e: int | None = None
    if 1 <= fill_idx < len(lp):
        cand_e = int(lp[fill_idx - 1])
        if cand_e >= 0 and cand_e >= first_idx:
            e = cand_e
    elif fill_idx >= len(lp) and len(lp) > 0:
        cand_e = int(lp[-1])
        if cand_e >= 0 and cand_e >= first_idx:
            e = cand_e

    # Case (i)
    if can_fill(g, fill_idx, need_exch_ms):
        price, sized = row_price(g, fill_idx, buy)
        mid = (float(g.bid[fill_idx]) + float(g.ask[fill_idx])) / 2.0
        return Fill(kind="fill", price=price, idx=fill_idx, mid=mid, sized=sized)

    # Case (ii)
    j_moved = _find_first_can_fill(g, fill_idx + 1, fill_idx + SEARCH_TICKS + 1, need_exch_ms)
    if j_moved is not None:
        later_price, later_sized = row_price(g, j_moved, buy)
        later_mid = (float(g.bid[j_moved]) + float(g.ask[j_moved])) / 2.0
        cand_later = (later_price, later_mid, later_sized)

        cand_earlier: tuple[float, float, bool] | None = None
        if e is not None:
            earlier_price, earlier_sized = row_price(g, e, buy)
            earlier_mid = (float(g.bid[e]) + float(g.ask[e])) / 2.0
            cand_earlier = (earlier_price, earlier_mid, earlier_sized)

        price, mid, sized = _pick_worse(cand_later, cand_earlier, buy=buy)
        return Fill(kind="moved", price=price, idx=j_moved, mid=mid, sized=sized)

    # Case (iii)
    end_fallback = min(day_end_idx, len(g))
    j_fallback = _find_first_can_fill(g, fill_idx + SEARCH_TICKS + 1, end_fallback, need_exch_ms)
    if j_fallback is not None:
        later_raw, later_sized = row_price(g, j_fallback, buy)
        later_price = move_by_spread(g, j_fallback, later_raw, buy)
        later_mid = (float(g.bid[j_fallback]) + float(g.ask[j_fallback])) / 2.0
        cand_later = (later_price, later_mid, later_sized)

        cand_earlier: tuple[float, float, bool] | None = None
        if e is not None:
            earlier_raw, earlier_sized = row_price(g, e, buy)
            earlier_price = move_by_spread(g, e, earlier_raw, buy)
            earlier_mid = (float(g.bid[e]) + float(g.ask[e])) / 2.0
            cand_earlier = (earlier_price, earlier_mid, earlier_sized)

        price, mid, sized = _pick_worse(cand_later, cand_earlier, buy=buy)
        return Fill(kind="fallback", price=price, idx=j_fallback, mid=mid, sized=sized)

    # Case (iv)
    if is_entry:
        return Fill(kind="lost", price=np.nan, idx=-1, mid=np.nan, sized=False)

    if e is None:
        raise RuntimeError("exit order has no earlier row")

    earlier_raw, earlier_sized = row_price(g, e, buy)
    earlier_price = move_by_spread(g, e, earlier_raw, buy)
    earlier_mid = (float(g.bid[e]) + float(g.ask[e])) / 2.0
    return Fill(kind="alone", price=earlier_price, idx=fill_idx, mid=earlier_mid, sized=earlier_sized)
