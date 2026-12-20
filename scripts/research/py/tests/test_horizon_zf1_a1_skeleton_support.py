"""Shared helpers of the skeleton tests of Part A1a (synthetic day files, a config, a pass). No test lives here.

The day files are written with `tests.test_horizon_zf1_data.write_day`, so they hold the `price`, `size` and
`usdc_amount` columns that the skeleton must never read. Account ids are of the form 9,000,000,000,000 plus a small
number, so a leak into a message or a record can be searched for in decimal and in float form.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import pyarrow as pa

from horizon.zf1 import checks, skeleton
from tests.test_horizon_zf1_a0_support import SPAN_FIRST, write_sets
from tests.test_horizon_zf1_data import SCHEMA, day_ms, write_day

ACCOUNT = 9_000_000_000_000
EPOCH = dt.date(1970, 1, 1)
TYPES = {1: "perp", 2: "perp", 3: "spot", 4: "spot"}
# the archive schema with a wide market id, so that an id outside the int32 range can be written
WIDE_SCHEMA = pa.schema([pa.field(f.name, pa.int64()) if f.name == "market_id" else f for f in SCHEMA])
US_PER_DAY = 86_400_000_000
SECOND = 1_000_000
# The hold of each taker `P` key of the sets file of the tests (`DEFAULT_SETS`), as `SkeletonConfig.d_p_by_fee` holds
# it. A config checks only that its keys are the taker `P` keys of its sets, not that they are the keys of rule 6, so
# the tests that read prints directly keep the key "20" and the 140 ms hold of their expected values. The tests that
# go through the lock or a command use `RULE6_SETS` (taker key "200") and the hold of rule 6 instead.
D_P_BY_FEE = (("20", 140_000),)


def micros(day: dt.date, hours: int = 0, minutes: int = 0, seconds: int = 0, micro: int = 0) -> int:
    """A clock in microseconds since the epoch: the given time of the UTC `day`."""
    return day_ms(day) * 1000 + ((hours * 60 + minutes) * 60 + seconds) * SECOND + micro


def day_number(day: dt.date) -> int:
    return (day - EPOCH).days


def block_ms(day: dt.date, x_us: int) -> int:
    """A block time in milliseconds for a clock: the clock itself, held inside the UTC day of the file."""
    start = day_ms(day)
    return min(max(x_us // 1000, start), start + 86_400_000 - 1)


def pr(
    day: dt.date,
    id_: int,
    x_us: int | None,
    *,
    market: int | None = 1,
    side: int = 1,
    maker: int = 1,
    taker: int = 2,
    maker_fee: int | None = 0,
    taker_fee: int | None = 0,
    order: int | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """The overrides of one print row. `side` +1 means the maker asks (the taker bought). The maker and taker account
    are ACCOUNT + `maker` and ACCOUNT + `taker`, the taker order id is `order` (default id + 700,000) and sits in the
    column that rule 3 item 3 names. `extra` replaces or adds any column."""
    order_id = id_ + 700_000 if order is None else order
    other_id = id_ + 800_000
    row = {
        "id": id_,
        "market_id": market,
        "trade_type": "trade",
        "is_maker_ask": side > 0,
        "ask_account_id": ACCOUNT + (maker if side > 0 else taker),
        "bid_account_id": ACCOUNT + (taker if side > 0 else maker),
        "ask_id": other_id if side > 0 else order_id,
        "bid_id": order_id if side > 0 else other_id,
        "maker_fee": maker_fee,
        "taker_fee": taker_fee,
        "transaction_time": x_us,
        "timestamp": block_ms(day, x_us if x_us else day_ms(day) * 1000),
    }
    row.update(extra)
    return row


def write_files(root: Path, per_day: Mapping[dt.date, list[dict[str, Any]]], schema: pa.Schema = WIDE_SCHEMA) -> None:
    """Write one archive file per day. A day with no row gets a file with one filler print of market 2 that no test
    looks at (a file with zero rows is not what the archive holds)."""
    for day, rows in per_day.items():
        write_day(root, day, rows or [pr(day, 9_000_000 + day_number(day), micros(day, 12), market=2)], schema=schema)


def consecutive(first: dt.date, count: int) -> list[dt.date]:
    return [first + dt.timedelta(days=i) for i in range(count)]


def make_config(
    folder: Path,
    *,
    span_first: dt.date = SPAN_FIRST,
    unit: str = "us",
    columns: checks.Columns | None = None,
    **override: Any,
) -> skeleton.SkeletonConfig:
    """A valid config with the documented holds, the rule `"order"` and the scope `"perp"`. The sets file of the Part A0
    tests is written under `folder`."""
    args: dict[str, Any] = {
        "columns": columns or checks.Columns(),
        "setup": checks.field_setup(write_sets(folder), span_first, unit),
        "excluded_months": (),
        "event_rule": "order",
        "d_z_us": 300_000,
        "d_p_by_fee": D_P_BY_FEE,
        "extra_m_offsets_us": (),
        "extra_t_offsets_us": (),
        "account_index": None,
        "market_scope": "perp",
    }
    args.update(override)
    return skeleton.SkeletonConfig(**args)


def run_walk(
    root: Path,
    days: Iterable[dt.date],
    config: skeleton.SkeletonConfig,
    types: Mapping[int, str] = TYPES,
    visit: Callable[[skeleton.Window], None] | None = None,
) -> tuple[list[skeleton.Window], skeleton.SkeletonCounts]:
    """One pass. Returns the windows in the order they were visited and the counts."""
    windows: list[skeleton.Window] = []

    def keep(window: skeleton.Window) -> None:
        windows.append(window)
        if visit is not None:
            visit(window)

    counts = skeleton.walk(root, types, list(days), config, keep)
    return windows, counts


def ids_of(window: skeleton.Window, indices: Iterable[int]) -> list[int]:
    """The `id` of the prints at the given window indices."""
    return [int(window.prints.id[i]) for i in indices]


def id_forms(account: int) -> list[str]:
    """An account id as it could leak into a text: decimal, float and scientific."""
    return [str(account), repr(float(account)), f"{float(account):.12e}"]


def assert_no_account_id(text: str) -> None:
    """No account id of the form ACCOUNT + k (k below 200) appears in `text` in decimal, float or scientific form."""
    for k in range(200):
        for form in id_forms(ACCOUNT + k):
            assert form not in text, form
