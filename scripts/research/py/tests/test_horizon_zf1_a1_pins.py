"""Pins of the spread record of horizon-zf1, taken on the code as it stood before Part A1a (E1 stage B).

What is pinned: the bytes of the record that `spread.run_spread` writes for one fixed fold fixture, once with no
excluded month and once with `excluded_months=("2025-02",)`. Each pin is the sha256 of the record after every key whose
name ends in `sha256` is removed, at any depth, and the rest is serialised by the rule of `data.write_json_atomic`
(sorted keys, indent 1, `allow_nan=False`, one trailing newline, UTF-8). Part A1a changes `spread.py` (the months become
a required argument) and `run.py`, and these two digests show that the record itself did not change.

Why the `sha256` keys are removed: they hash Parquet bytes (the manifest lists the sha256 of each fold day file, and the
record carries the manifest's hash), and Parquet bytes carry the pyarrow version that wrote them, so the same fixture
gives other `sha256` values on another pyarrow. Nothing else of the record depends on the pyarrow version.

Phase 2 of Part A1a must not edit this file. If a pin goes red there, the change of phase 2 is wrong, not the pin.

The two digest constants hold the marker `FILL_FROM_SERVER_RED_RUN` until the lead's first run on the research server,
which is red by design: each assertion's message prints the digest it computed.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import spread
from tests.test_horizon_zf1_spread import blocks, write_fold_day, write_manifest, write_markets, y_of

PIN_NO_EXCLUSION = "943a0ff02e64ed32487c55c11dd303cd6eb9cd7defc2f3b7f68ca845fa81b48b"
PIN_EXCLUDING_2025_02 = "06cc841d4f1f34ada278672c44d6112a1ca335e4441350bc08a6880cbf3f9bd1"

MARKET_BTC, MARKET_ETH, MARKET_SOL, MARKET_SPOT = 1, 2, 3, 5  # ids of `tests.test_horizon_zf1_spread.MARKETS`

W_A = dt.date(2025, 1, 20)  # Monday, the week 2025-01-20 to 2025-01-26, all January
W_B = dt.date(2025, 1, 27)  # the week 2025-01-27 to 2025-02-02, January and February
W_C = dt.date(2025, 2, 3)  # the week 2025-02-03 to 2025-02-09, all February

# The one day of each week that holds fold rows with a spread, so each market-week has 1,440 qualifying minutes.
DATA_DAYS = {W_A: dt.date(2025, 1, 20), W_B: dt.date(2025, 2, 1), W_C: dt.date(2025, 2, 3)}
# Buy minus sell price, in price units of SELL = 1,000,000, per week and reference market. y_of(d) is its spread in bps.
LEVELS = {
    W_A: {MARKET_BTC: 100, MARKET_ETH: 120, MARKET_SOL: 140},
    W_B: {MARKET_BTC: 200, MARKET_ETH: 240, MARKET_SOL: 280},
    W_C: {MARKET_BTC: 400, MARKET_ETH: 480, MARKET_SOL: 560},
}
SPOT_LEVEL = 900_000  # the spot market has fold rows too, and none of them may reach the record


def drop_sha256_keys(value: Any) -> Any:
    """`value` without every dict key whose name ends in `sha256`, at any depth, lists included."""
    if isinstance(value, dict):
        return {k: drop_sha256_keys(v) for k, v in value.items() if not str(k).endswith("sha256")}
    if isinstance(value, list):
        return [drop_sha256_keys(v) for v in value]
    return value


def serialised(value: Any) -> bytes:
    """The bytes of the rule of `data.write_json_atomic`."""
    return (json.dumps(value, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8")


def pin_of(record: dict[str, Any]) -> str:
    return hashlib.sha256(serialised(drop_sha256_keys(record))).hexdigest()


def write_fixture(root: Path) -> tuple[list[dt.date], Path, str, Path]:
    """Three whole weeks (2025-01-20 to 2025-02-09), BTC, ETH and SOL perps and a spot market in the fold files.

    Each market-week of a reference market has one data day of 1,440 minutes, all with both prints and a gap of 0 ms, so
    1,440 qualifying minutes against SPREAD_MIN_MINUTES = 500. W_A's data day is in January, W_B's is 2025-02-01 and
    W_C's is 2025-02-03, so the months of 2025-02 make W_B and W_C unjudged and leave W_A.
    """
    days = [W_A + dt.timedelta(days=i) for i in range(21)]
    for day in days:
        per_market: dict[int, list[tuple[int, int] | None]] = {MARKET_BTC: [None]}
        for monday, data_day in DATA_DAYS.items():
            if day == data_day:
                per_market = {m: blocks((1440, d, 0)) for m, d in LEVELS[monday].items()}
                per_market[MARKET_SPOT] = blocks((1440, SPOT_LEVEL, 0))
        write_fold_day(root, day, per_market)
    manifest, sha = write_manifest(root, days)
    return days, manifest, sha, write_markets(root)


@pytest.fixture
def records(tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """The written records without an excluded month and with 2025-02 excluded, read back from their files."""
    root = tmp_path / "fold"
    days, manifest, sha, markets = write_fixture(root)
    out: list[dict[str, Any]] = []
    for name, months in (("free", ()), ("feb", ("2025-02",))):
        path = tmp_path / name / "spread.json"
        spread.run_spread(
            root, manifest, markets, path, manifest_sha256=sha, span_first=W_A, days=days, excluded_months=months
        )
        out.append(json.loads(path.read_text()))
    return out[0], out[1]


def test_the_record_without_an_excluded_month_is_pinned(records: tuple[dict[str, Any], dict[str, Any]]) -> None:
    digest = pin_of(records[0])
    assert digest == PIN_NO_EXCLUSION, f"computed digest, excluded_months=(): {digest}"


def test_the_record_with_2025_02_excluded_is_pinned(records: tuple[dict[str, Any], dict[str, Any]]) -> None:
    digest = pin_of(records[1])
    assert digest == PIN_EXCLUDING_2025_02, f"computed digest, excluded_months=('2025-02',): {digest}"


def test_the_two_records_differ_beyond_their_argument_list(records: tuple[dict[str, Any], dict[str, Any]]) -> None:
    free, feb = records
    assert pin_of(free) != pin_of(feb)
    assert free["arguments"]["excluded_months"] == [] and feb["arguments"]["excluded_months"] == ["2025-02"]
    # the judged weeks and S_ref differ too, so the February exclusion changed the study and not only its argument list
    assert {k: v for k, v in free.items() if k != "arguments"} != {k: v for k, v in feb.items() if k != "arguments"}
    # nine market-weeks of the three reference markets judged against three (W_A only), S_ref by hand
    assert free["S_ref_market_weeks"] == 9 and feb["S_ref_market_weeks"] == 3
    assert free["S_ref"] == pytest.approx(y_of(240)) and feb["S_ref"] == pytest.approx(y_of(120))
    judged_free = {(w["market_id"], w["week_start"]) for w in free["market_weeks"] if w["judged_week"]}
    judged_feb = {(w["market_id"], w["week_start"]) for w in feb["market_weeks"] if w["judged_week"]}
    assert {w for _m, w in judged_free} == {"2025-01-20", "2025-01-27", "2025-02-03"}
    assert {w for _m, w in judged_feb} == {"2025-01-20"}
    # every market-week of a reference market has its 1,440 qualifying minutes, and the spot market is not in the record
    assert len(free["market_weeks"]) == 9 and {w["minutes"] for w in free["market_weeks"]} == {1440}
    assert {w["market_id"] for w in free["market_weeks"]} == {MARKET_BTC, MARKET_ETH, MARKET_SOL}


def test_the_removal_drops_the_sha256_keys_and_nothing_else() -> None:
    record = {
        "manifest_sha256": "a",
        "arguments": {"manifest_sha256": "b", "manifest_file": "m", "list": [{"x_sha256": "c", "keep": 1}]},
        "fold_manifest_sha256": "d",
        "markets_sha256": "e",
        "S_ref": 1.5,
    }
    assert drop_sha256_keys(record) == {
        "arguments": {"manifest_file": "m", "list": [{"keep": 1}]},
        "S_ref": 1.5,
    }
    assert serialised({"b": 1, "a": [1.5]}) == b'{\n "a": [\n  1.5\n ],\n "b": 1\n}\n'
