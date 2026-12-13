"""Reader for the CM1 trade files and the taker orders built from them. SANDBOX, exploration, no claim.

`read_trades` turns one pulled aggregate-trade file into numeric arrays in the order of the aggregate trade id.
`taker_orders` joins consecutive rows of one time and one side into taker orders. Neither computes a walk, a size
group or a cost, and neither counts anything toward a trial.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from sandbox import quotes
from sandbox.bars import DAY_MS
from sandbox.quotes import FUTURES_TRADES, SPOT_TRADES, SampleError, SampleFile

_FUTURES_NAMES = (
    "agg_trade_id",
    "price",
    "quantity",
    "first_trade_id",
    "last_trade_id",
    "transact_time",
    "is_buyer_maker",
    "extra",
)
_SPOT_NAMES = (
    "agg_trade_id",
    "price",
    "quantity",
    "first_trade_id",
    "last_trade_id",
    "transact_time",
    "is_buyer_maker",
    "is_best_match",
    "extra",
)
_DTYPES: dict[str, Any] = {
    "agg_trade_id": "int64",
    "price": "float64",
    "quantity": "float64",
    "first_trade_id": "int64",
    "last_trade_id": "int64",
    "transact_time": "int64",
    "is_buyer_maker": object,
    "is_best_match": object,
    "extra": object,
}


@dataclass(frozen=True, eq=False)
class TradeRows:
    """The rows of one trade file in ascending order of aggregate trade id. `kept` marks the usable rows.

    `id_gaps` counts the places where an id is more than one above the id before it. A gap is counted and breaks
    no order: rows on both sides of it are still neighbours.
    """

    symbol: str
    day: str
    dataset: str
    opened: bool
    rows: int
    out_of_day_rows: int
    bad_rows: int
    unordered_rows: int
    id_gaps: int
    agg_id: np.ndarray
    price: np.ndarray
    quantity: np.ndarray
    time: np.ndarray
    buy: np.ndarray
    kept: np.ndarray


@dataclass(frozen=True, eq=False)
class Orders:
    """Taker orders in ascending order of first aggregate trade id."""

    symbol: str
    day: str
    dataset: str
    cuts: int
    broken: int
    first_id: np.ndarray
    time: np.ndarray
    side: np.ndarray
    fills: np.ndarray
    quantity: np.ndarray
    notional: np.ndarray
    first_price: np.ndarray
    vwap: np.ndarray


def _empty_trade_rows(file: SampleFile, opened: bool) -> TradeRows:
    return TradeRows(
        symbol=file.symbol,
        day=file.day,
        dataset=file.dataset,
        opened=opened,
        rows=0,
        out_of_day_rows=0,
        bad_rows=0,
        unordered_rows=0,
        id_gaps=0,
        agg_id=np.zeros(0, dtype=np.int64),
        price=np.zeros(0, dtype=np.float64),
        quantity=np.zeros(0, dtype=np.float64),
        time=np.zeros(0, dtype=np.int64),
        buy=np.zeros(0, dtype=bool),
        kept=np.zeros(0, dtype=bool),
    )


def _taker_buys(file: SampleFile, raw: np.ndarray) -> np.ndarray:
    """True where the taker bought. The side field is `true` (the buyer was the maker) or `false`, else refused."""
    text = np.char.lower(np.char.strip(raw.astype(str)))
    buyer_maker = text == "true"
    taker_buy = text == "false"
    if not (buyer_maker | taker_buy).all():
        raise SampleError(f"{file.key}: a side field is neither true nor false")
    return taker_buy


def read_trades(file: SampleFile, *, chunk_rows: int = quotes.CHUNK_ROWS) -> TradeRows:
    """Read one aggregate-trade file into arrays in the order of the aggregate trade id."""
    if file.dataset not in (FUTURES_TRADES, SPOT_TRADES):
        raise ValueError(f"read_trades needs a trade file, got {file.dataset}")
    quotes._check_chunk_rows(chunk_rows)
    if not quotes.gate_file(file):
        return _empty_trade_rows(file, opened=False)

    spot = file.dataset == SPOT_TRADES
    names = _SPOT_NAMES if spot else _FUTURES_NAMES
    required = ("is_best_match",) if spot else ()
    ids: list[np.ndarray] = []
    prices: list[np.ndarray] = []
    quantities: list[np.ndarray] = []
    times: list[np.ndarray] = []
    buys: list[np.ndarray] = []
    for arrays in quotes.read_chunks(file, names, _DTYPES, "transact_time", chunk_rows, required):
        buys.append(_taker_buys(file, arrays["is_buyer_maker"]))
        ids.append(arrays["agg_trade_id"])
        prices.append(arrays["price"])
        quantities.append(arrays["quantity"])
        times.append(arrays["transact_time"])
    if not ids:
        return _empty_trade_rows(file, opened=True)

    agg_id = np.concatenate(ids)
    price = np.concatenate(prices)
    quantity = np.concatenate(quantities)
    time = np.concatenate(times)
    buy = np.concatenate(buys)
    unordered = int(np.count_nonzero(agg_id[1:] < agg_id[:-1]))
    order = np.argsort(agg_id, kind="stable")
    agg_id, price, quantity, time, buy = agg_id[order], price[order], quantity[order], time[order], buy[order]
    if (agg_id[1:] == agg_id[:-1]).any():
        raise SampleError(f"{file.key}: an aggregate trade id occurs twice")

    day_start = quotes.day_start_ms(file.day)
    in_day = (time >= day_start) & (time < day_start + DAY_MS)
    usable = np.isfinite(price) & (price > 0) & np.isfinite(quantity) & (quantity > 0)
    return TradeRows(
        symbol=file.symbol,
        day=file.day,
        dataset=file.dataset,
        opened=True,
        rows=int(agg_id.shape[0]),
        out_of_day_rows=int(np.count_nonzero(~in_day)),
        bad_rows=int(np.count_nonzero(in_day & ~usable)),
        unordered_rows=unordered,
        id_gaps=int(np.count_nonzero(agg_id[1:] - agg_id[:-1] > 1)),
        agg_id=agg_id,
        price=price,
        quantity=quantity,
        time=time,
        buy=buy,
        kept=in_day & usable,
    )


def taker_orders(rows: TradeRows) -> Orders:
    """Join consecutive kept rows of one time and one side into orders, cut where a price is not strictly beyond.

    A row that is not kept belongs to no order and ends the run before it. That break is counted in `broken`, a cut
    of the price rule in `cuts`, and the natural end of a run (another time or another side) nowhere.
    """
    kept = rows.kept
    count = kept.shape[0]
    follows_kept = np.zeros(count, dtype=bool)
    follows_kept[1:] = kept[:-1]
    first_row = kept & ~follows_kept
    continues = kept & follows_kept
    broken = int(np.count_nonzero(first_row[1:]))

    changes = np.zeros(count, dtype=bool)
    changes[1:] = (rows.time[1:] != rows.time[:-1]) | (rows.buy[1:] != rows.buy[:-1])
    beyond = np.zeros(count, dtype=bool)
    beyond[1:] = np.where(rows.buy[1:], rows.price[1:] > rows.price[:-1], rows.price[1:] < rows.price[:-1])
    cut = continues & ~changes & ~beyond
    starts = first_row | (continues & changes) | cut

    live = np.flatnonzero(kept)
    run_starts = np.flatnonzero(starts[live])
    if run_starts.shape[0] == 0:
        return Orders(
            symbol=rows.symbol,
            day=rows.day,
            dataset=rows.dataset,
            cuts=int(np.count_nonzero(cut)),
            broken=broken,
            first_id=np.zeros(0, dtype=np.int64),
            time=np.zeros(0, dtype=np.int64),
            side=np.zeros(0, dtype=np.int8),
            fills=np.zeros(0, dtype=np.int64),
            quantity=np.zeros(0, dtype=np.float64),
            notional=np.zeros(0, dtype=np.float64),
            first_price=np.zeros(0, dtype=np.float64),
            vwap=np.zeros(0, dtype=np.float64),
        )
    price = rows.price[live]
    quantity = rows.quantity[live]
    quantity_sum = np.add.reduceat(quantity, run_starts)
    notional_sum = np.add.reduceat(price * quantity, run_starts)
    return Orders(
        symbol=rows.symbol,
        day=rows.day,
        dataset=rows.dataset,
        cuts=int(np.count_nonzero(cut)),
        broken=broken,
        first_id=rows.agg_id[live][run_starts],
        time=rows.time[live][run_starts],
        side=np.where(rows.buy[live][run_starts], 1, -1).astype(np.int8),
        fills=np.diff(np.append(run_starts, live.shape[0])).astype(np.int64),
        quantity=quantity_sum,
        notional=notional_sum,
        first_price=price[run_starts],
        vwap=notional_sum / quantity_sum,
    )
