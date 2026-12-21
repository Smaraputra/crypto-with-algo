"""Shared helpers of the Part A0 tests of horizon.zf1 (a sets file, SPAN_FIRST, markets and the clock arguments).

No test lives here.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from horizon.zf1 import data

SPAN_FIRST = dt.date(2025, 1, 20)  # a Monday, the first day of the synthetic archives
CLOCK_COLUMN = "transaction_time"
CLOCK_UNIT = "us"
MARKETS = {1: ("BTC", "perp"), 2: ("ETH", "perp"), 3: ("BTC/USDC", "spot")}


def day_ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)


def pr(maker: tuple[int, int | None], taker: tuple[int, int | None], market: int = 1, **extra: Any) -> dict[str, Any]:
    """The overrides of one print row: the maker is the ask side (`is_maker_ask` true), each side is given as
    (account, fee value). `extra` replaces or adds any column."""
    return {
        "market_id": market,
        "is_maker_ask": True,
        "ask_account_id": maker[0],
        "maker_fee": maker[1],
        "bid_account_id": taker[0],
        "taker_fee": taker[1],
        **extra,
    }


def with_clock(day: dt.date, rows: list[dict[str, Any]], scale: int = 1_000) -> list[dict[str, Any]]:
    """Give every row its clock: 22 ms after its block time (the i-th row sits at second i + 1), in microseconds
    (`scale` 1,000) or milliseconds (`scale` 1). A row's `x_abs_ms` sets the clock to that absolute millisecond time,
    and a row that names `transaction_time` itself (None, 0) keeps it."""
    out = []
    for i, row in enumerate(rows):
        row = dict(row)
        absolute = row.pop("x_abs_ms", None)
        if absolute is not None:
            row["transaction_time"] = absolute * scale
        row.setdefault("transaction_time", (day_ms(day) + 1000 * (i + 1) + 22) * scale)
        out.append(row)
    return out


def load_markets(folder: Path) -> dict[str, Any]:
    """Write a markets file (two perps and a spot market) under `folder` and return its content as the reader does."""
    path = folder / "markets.json"
    path.write_text(
        json.dumps({"order_books": [{"market_id": i, "symbol": s, "market_type": t} for i, (s, t) in MARKETS.items()]})
    )
    return data.read_markets(path)[0]


DEFAULT_SETS: dict[str, dict[str, list[str]]] = {
    "maker": {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]},
    "taker": {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]},
}


# The sets of the tests that go through rule 6 of lock draft 25 (the `density` command, the lock's hold map): the taker
# `P` key must be one that `lock.D_P_RULE6_US` names, so it is "200" (the flat fee of before the tiers, 150 ms). The
# maker sets and every other class do not change. The tests that read prints with a `SkeletonConfig` of their own keep
# `DEFAULT_SETS`, because a config checks only that its hold map has the taker `P` keys of its sets.
FEE_P_TAKER = 200
RULE6_SETS: dict[str, dict[str, list[str]]] = {
    "maker": {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]},
    "taker": {"P": ["200"], "PLUS": ["50"], "ADV": ["7"]},
}


def write_sets(folder: Path, content: Any = None, name: str = "sets.json") -> Path:
    """Write a sets file under `folder` (the default content, or `content` as given) and return its path."""
    path = folder / name
    path.write_text(json.dumps(DEFAULT_SETS if content is None else content))
    return path


def field_kwargs(folder: Path) -> dict[str, Any]:
    """The required keyword arguments of `check_types`, `check_clocknull` and `check_accounts`."""
    return {"sets_path": write_sets(folder), "span_first": SPAN_FIRST, "clock_unit": CLOCK_UNIT}


def field_argv(folder: Path) -> list[str]:
    """The command line arguments that `types`, `clocknull` and `accounts` require."""
    return [
        "--sets",
        str(write_sets(folder)),
        "--span-first",
        SPAN_FIRST.isoformat(),
        "--clock-column",
        CLOCK_COLUMN,
        "--clock-unit",
        CLOCK_UNIT,
    ]
