"""Tests for sandbox.checks.cm1_costs: the CM1 run (build brief 42f). SANDBOX, exploration, no claim.

Every pull here is synthetic and lives under `tmp_path`. No real pull, export or data folder is read. Every expected
figure follows from the rule in the brief, with the arithmetic written beside it.

The standard world. Five futures symbols with files on five days. BTCUSDT has rank 1 on every day. ADAUSDT is the
tenth coin until 2023-10-31 and the eleventh from 2023-11-01 on, AAAUSDT the other way round (its quote volume goes
from 90 to 150 on 2023-10-01, and a rank of month M reads the 30 days before M, so the swap shows from the rank of
November). BBBUSDT is eleventh or twelfth, NEWUSDT has no daily bars and so no rank. The days are 2023-06-15 (a
calendar day whose hour 3 is stressed), 2023-07-15 (calendar, calm), 2023-08-17 (a stressed day, hour 5 stressed),
2023-10-23 (a stressed day, hours 9 and 10 stressed) and 2023-11-15 (calendar, calm). Every symbol-day holds a quote
at the start of hours 3, 5, 9 and 12 and the same six taker orders after it in each of those hours.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END, bars, cm1_stats, costs, quotes
from sandbox.checks import cm1_costs

HOUR = 3_600_000
DAY_MS = 86_400_000
COMMIT = "0123456789abcdef0123456789abcdef01234567"
DAYS = quotes.sample_days(0)
COINS = tuple(sorted(costs.COIN_SLIPPAGE_BPS))
FIRST_MS = quotes.day_start_ms(cm1_stats.WINDOW_FIRST_DAY)
QUOTE_HEADER = quotes.LAYOUTS[quotes.QUOTES].header
TRADE_HEADER = quotes.LAYOUTS[quotes.FUTURES_TRADES].header
STANDARD_DAYS = ("2023-06-15", "2023-07-15", "2023-08-17", "2023-10-23", "2023-11-15")
STANDARD_QUOTE_DAYS = {symbol: STANDARD_DAYS for symbol in ("AAAUSDT", "ADAUSDT", "BBBUSDT", "BTCUSDT", "NEWUSDT")}
DATA_HOURS = (3, 5, 9, 12)
SPOT_HOURS = (3, 12)
# The half-spread of each symbol is 100 x d basis points: d 0.01 reads 1.0, 0.02 reads 2.0 and so on.
HALF = {"BTCUSDT": 0.01, "ADAUSDT": 0.02, "AAAUSDT": 0.03, "BBBUSDT": 0.04, "NEWUSDT": 0.05}
QUOTE_VOLUME = {
    "BTCUSDT": 1000.0,
    "ETHUSDT": 900.0,
    "BNBUSDT": 800.0,
    "SOLUSDT": 700.0,
    "XRPUSDT": 600.0,
    "DOGEUSDT": 500.0,
    "AVAXUSDT": 400.0,
    "DOTUSDT": 300.0,
    "LINKUSDT": 200.0,
    "ADAUSDT": 100.0,
    "AAAUSDT": 90.0,
    "BBBUSDT": 80.0,
    "ZZZUSDT": 70.0,
    "CCCUSDT": 60.0,
}
WIDEST_HIGHS = {
    "2023-10-23": 190.0,
    "2024-03-05": 180.0,
    "2023-08-17": 170.0,
    "2023-10-16": 160.0,
    "2024-02-28": 150.0,
}
Row = tuple[int, float, float, int, bool]  # aggregate trade id, price, quantity, offset in ms, buyer is maker

# One block of futures trades after the quote of an hour. Orders in id order: A buy 100 USD (one fill), B sell
# 150 USD (two fills, first price 100, volume-weighted 75), C buy 300 USD (in no group), E buy 100.02 USD and F sell
# 99.98 USD (50 ms apart, so they form the one opposite-side pair), D buy 1,005 USD (two fills, 100.5 on average).
BLOCK = (
    (100.0, 1.0, 60_000, False),
    (100.0, 1.0, 120_000, True),
    (50.0, 1.0, 120_000, True),
    (100.0, 3.0, 180_000, False),
    (100.02, 1.0, 200_000, False),
    (99.98, 1.0, 200_050, True),
    (100.0, 5.0, 240_000, False),
    (101.0, 5.0, 240_000, False),
)
# One block of spot trades: S1 buy 100.04 USD and S2 sell 99.96 USD 50 ms apart (the pair), S3 buy 1,005 USD.
SPOT_BLOCK = (
    (100.04, 1.0, 10_000, False),
    (99.96, 1.0, 10_050, True),
    (100.0, 5.0, 20_000, False),
    (101.0, 5.0, 20_000, False),
)

NOTE_PART_A = (
    "Part A is a time-weighted spread, the spread at a random moment. It is not the spread at the moments takers "
    "trade. B2 measures that."
)
NOTE_BIAS = (
    "Traders size their orders to the book, so the cost of orders that were sent understates what an order of fixed "
    "size would pay at a random moment. Orders sent within one millisecond whose prices do not repeat cannot be told "
    "apart and are read as one, which moves small orders into larger groups. Part B and B2 are therefore a lower "
    "bound for the sizing effect only, not a strict bound. Part A's room share says how often a walk would have been "
    "needed at all."
)
NOTE_HOURLY = "Its quantiles describe how the typical cost of an hour varies, not the cost of a single order."
NOTE_PART_D = (
    "The check does not cover the difference in tick size between spot and futures. The check bounds the absolute "
    "error only, for coins whose half-spread is below 1 basis point, and the spot figure is the half-spread at "
    "moments of opposite-side trade pairs, not at a random moment."
)
NOTE_STRESSED = (
    "The stressed figures over-weight the most extreme days and likely read high for a typical stressed hour."
)
SENTENCE = (
    "The cost is measured from orders that were sent. That tends to understate what an order of fixed size would pay "
    "at a random moment, but it is not a strict bound. A figure below a charged tier does not show that the tier was "
    "too high."
)
SANDBOX_LINE = "SANDBOX, exploration, no claim."
OUTPUT_NAMES = (
    "setup.json",
    "hours.csv",
    "ranks.csv",
    "check.json",
    "tables.json",
    "counts.json",
    "hourly.csv",
    "tables.md",
    "statement.md",
)


@pytest.fixture(autouse=True)
def _revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The tree this code was synced from: the worktree holds no `sandbox/REVISION`, so each test writes one."""
    path = tmp_path / "REVISION"
    path.write_text(COMMIT + "\n", encoding="utf-8")
    monkeypatch.setattr(cm1_costs, "REVISION_FILE", path)
    bars.reset_refused_rows()
    return path


# ---------------------------------------------------------------------------------------------------------------------
# Building the five pulls
# ---------------------------------------------------------------------------------------------------------------------


def _zip_bytes(text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("member.csv", text)
    return buffer.getvalue()


def _row_times(text: str) -> list[int]:
    """The time column (field 5) of every line that reads as a data row."""
    times: list[int] = []
    for line in text.splitlines():
        fields = line.split(",")
        if len(fields) > 5 and fields[0].strip().isdigit():
            times.append(int(fields[5]))
    return times


def _write_sample_pull(
    root: Path,
    dataset: str,
    texts: dict[tuple[str, str], str],
    *,
    dropped: int = 0,
    lines: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> None:
    """A sample pull folder: plan.json, the zips and manifest.jsonl. `texts` maps (symbol, day) to the file text."""
    layout = quotes.LAYOUTS[dataset]
    root.mkdir(parents=True)
    plan = {
        "dataset": dataset,
        "historyEnd": HISTORY_END,
        "dayList": list(quotes.sample_days(dropped)),
        "droppedStressed": dropped,
    }
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    manifest: list[str] = []
    for (symbol, day), text in sorted(texts.items()):
        key = f"{layout.prefix}{symbol}/{symbol}-{layout.word}-{day}.zip"
        data = _zip_bytes(text)
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        times = _row_times(text)
        line: dict[str, Any] = {
            "key": key,
            "symbol": symbol,
            "period": day,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "rows": len(times),
            "badRows": 0,
            "firstTime": min(times) if times else None,
            "lastTime": max(times) if times else None,
            "rowsAfterEnd": 0,
            "rowsOutsideDay": 0,
        }
        line.update((lines or {}).get((symbol, day), {}))
        manifest.append(json.dumps(line))
    (root / "manifest.jsonl").write_text("".join(f"{item}\n" for item in manifest), encoding="utf-8")


def _write_kline_pull(root: Path, dataset: str, interval: str, files: dict[tuple[str, str], str]) -> None:
    """A kline pull folder in the way test_sandbox_pulls builds one: one zip per (symbol, period)."""
    root.mkdir(parents=True)
    symbols = sorted({symbol for symbol, _period in files})
    plan = {"dataset": dataset, "historyEnd": HISTORY_END, "symbols": [{"symbol": s, "flags": []} for s in symbols]}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    manifest: list[str] = []
    for (symbol, period), text in sorted(files.items()):
        key = f"data/futures/um/monthly/klines/{symbol}/{interval}/{symbol}-{interval}-{period}.zip"
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_zip_bytes(text))
        manifest.append(json.dumps({"key": key, "symbol": symbol, "period": period}))
    (root / "manifest.jsonl").write_text("".join(f"{item}\n" for item in manifest), encoding="utf-8")


def _hour_index(day: str, hour: int) -> int:
    return (quotes.day_start_ms(day) - FIRST_MS) // HOUR + hour


# The 384 stressed hours of the window: the first 20 hours of the window, the 15 days 2024-03-16 to 2024-03-30
# (15 x 24 = 360 hours) and four hours on sample days: 2023-06-15 hour 3, 2023-08-17 hour 5, 2023-10-23 hours 9 and 10.
# 20 + 360 + 4 = 384, and 384 is 5 percent of 7,680 hours.
STRESSED_INDEX = (
    set(range(20))
    | {_hour_index("2024-03-16", 0) + k for k in range(15 * 24)}
    | {_hour_index("2023-06-15", 3), _hour_index("2023-08-17", 5)}
    | {_hour_index("2023-10-23", 9), _hour_index("2023-10-23", 10)}
)


def _hour_text(skip: int | None = None) -> str:
    """The 7,680 hourly bars: open 1, low 1 and high 4 in a stressed hour (range 3) or 2 otherwise (range 1)."""
    lines: list[str] = []
    for i in range(cm1_stats.WINDOW_HOURS):
        if i == skip:
            continue
        t = FIRST_MS + i * HOUR
        high = 4.0 if i in STRESSED_INDEX else 2.0
        lines.append(f"{t},1.0,{high},1.0,1.0,1.0,{t + HOUR - 1},1.0,1,0.5,0.5,0")
    return "\n".join(lines) + "\n"


def _daily_months(symbol: str, highs: dict[str, float]) -> dict[str, str]:
    """Daily bars from 2023-04-01 to 2024-03-31 in one text per month. Open 100, low 100, high 110 (range 0.1)."""
    months: dict[str, list[str]] = {}
    day_ms = quotes.day_start_ms("2023-04-01")
    end = quotes.day_start_ms("2024-04-01")
    swap = quotes.day_start_ms("2023-10-01")
    while day_ms < end:
        stamp = datetime.fromtimestamp(day_ms // 1000, UTC)
        high = highs.get(stamp.strftime("%Y-%m-%d"), 110.0) if symbol == "BTCUSDT" else 110.0
        volume = 150.0 if symbol == "AAAUSDT" and day_ms >= swap else QUOTE_VOLUME[symbol]
        line = f"{day_ms},100.0,{high},100.0,100.0,1.0,{day_ms + DAY_MS - 1},{volume},1,0.5,0.5,0"
        months.setdefault(stamp.strftime("%Y-%m"), []).append(line)
        day_ms += DAY_MS
    return {month: "\n".join(rows) + "\n" for month, rows in months.items()}


def _quote_text(symbol: str, day: str, hours: Sequence[int] = DATA_HOURS) -> str:
    """A quote at the start of each listed hour: bid 100 - d, ask 100 + d, size 20 (5 for BBBUSDT)."""
    d = HALF.get(symbol, 0.01)
    size = 5.0 if symbol == "BBBUSDT" else 20.0
    start = quotes.day_start_ms(day)
    lines = [QUOTE_HEADER]
    for number, hour in enumerate(hours, start=1):
        stamp = start + hour * HOUR
        lines.append(f"{number},{100 - d:.2f},{size},{100 + d:.2f},{size},{stamp},{stamp}")
    return "\n".join(lines) + "\n"


def _standard_rows(hours: Sequence[int] = DATA_HOURS) -> list[Row]:
    rows: list[Row] = []
    next_id = 1
    for hour in hours:
        for price, quantity, offset, maker in BLOCK:
            rows.append((next_id, price, quantity, hour * HOUR + offset, maker))
            next_id += 1
    return rows


def _trade_text(day: str, rows: Sequence[Row], *, spot: bool = False) -> str:
    start = quotes.day_start_ms(day)
    lines = [] if spot else [TRADE_HEADER]
    for agg_id, price, quantity, offset, maker in rows:
        stamp = start + offset
        text = f"{agg_id},{price},{quantity},{agg_id},{agg_id},{stamp},{str(maker).lower()}"
        lines.append(text + (",True" if spot else ""))
    return "\n".join(lines) + "\n"


def _spot_rows() -> list[Row]:
    rows: list[Row] = []
    next_id = 1
    for hour in SPOT_HOURS:
        for price, quantity, offset, maker in SPOT_BLOCK:
            rows.append((next_id, price, quantity, hour * HOUR + offset, maker))
            next_id += 1
    return rows


def _standard_quote_text(symbol: str, day: str) -> str:
    return _quote_text(symbol, day)


def _standard_trade_text(_symbol: str, day: str) -> str:
    return _trade_text(day, _standard_rows())


def build_world(
    root: Path,
    *,
    quote_days: dict[str, tuple[str, ...]] | None = None,
    trade_days: dict[str, tuple[str, ...]] | None = None,
    quote_text: Callable[[str, str], str] | None = None,
    trade_text: Callable[[str, str], str] | None = None,
    quote_dropped: int = 0,
    spot_coins: Sequence[str] = COINS,
    skip_hour: int | None = None,
    highs: dict[str, float] | None = None,
    quote_lines: dict[tuple[str, str], dict[str, Any]] | None = None,
    trade_lines: dict[tuple[str, str], dict[str, Any]] | None = None,
    spot_lines: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> Path:
    """The five pulls under `root`, by their ids. The standard world unless an argument changes a part of it."""
    days_of_quotes = STANDARD_QUOTE_DAYS if quote_days is None else quote_days
    days_of_trades = days_of_quotes if trade_days is None else trade_days
    make_quote = quote_text or _standard_quote_text
    make_trade = trade_text or _standard_trade_text
    root.mkdir(parents=True)
    _write_sample_pull(
        root / quotes.QUOTES,
        quotes.QUOTES,
        {(s, d): make_quote(s, d) for s, days in days_of_quotes.items() for d in days},
        dropped=quote_dropped,
        lines=quote_lines,
    )
    _write_sample_pull(
        root / quotes.FUTURES_TRADES,
        quotes.FUTURES_TRADES,
        {(s, d): make_trade(s, d) for s, days in days_of_trades.items() for d in days},
        lines=trade_lines,
    )
    spot_text = _trade_text("2023-06-15", _spot_rows(), spot=True)
    _write_sample_pull(
        root / quotes.SPOT_TRADES,
        quotes.SPOT_TRADES,
        {(coin, day): _trade_text(day, _spot_rows(), spot=True) for coin in spot_coins for day in DAYS},
        lines=spot_lines,
    )
    assert spot_text  # the spot text of one day, kept so that the helper's output is read once in a failure
    _write_kline_pull(root / "um-1h", "um-1h", "1h", {("BTCUSDT", "2023-05"): _hour_text(skip_hour)})
    daily: dict[tuple[str, str], str] = {}
    for symbol in QUOTE_VOLUME:
        for month, text in _daily_months(symbol, {**WIDEST_HIGHS, **(highs or {})}).items():
            daily[(symbol, month)] = text
    _write_kline_pull(root / "um-1d", "um-1d", "1d", daily)
    return root


@dataclass(frozen=True)
class Std:
    pulls: Path
    out: Path


@pytest.fixture(scope="module")
def std(tmp_path_factory: pytest.TempPathFactory) -> Std:
    """One finished run of the standard world, read by the tests that only look at its outputs."""
    base = tmp_path_factory.mktemp("cm1_std")
    revision = base / "REVISION"
    revision.write_text(COMMIT + "\n", encoding="utf-8")
    pulls_dir = build_world(base / "pulls")
    out = base / "out"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cm1_costs, "REVISION_FILE", revision)
        code = cm1_costs.main(["--pulls", str(pulls_dir), "--out", str(out)])
    assert code == 0
    return Std(pulls=pulls_dir, out=out)


def _run(pulls: Path, out: Path, *extra: str) -> int:
    return cm1_costs.main(["--pulls", str(pulls), "--out", str(out), *extra])


def _load(out: Path, name: str) -> Any:
    return json.loads((out / name).read_text(encoding="utf-8"))


def _levels(table: dict[str, Any]) -> list[float | None]:
    return [table[f"p{level}"] for level in cm1_stats.LEVELS]


def _same_counts(left: tuple[np.ndarray, np.ndarray], right: tuple[np.ndarray, np.ndarray]) -> bool:
    return bool(np.array_equal(left[0], right[0]) and np.array_equal(left[1], right[1]))


def _same_part_a(left: cm1_stats.PartAHours, right: cm1_stats.PartAHours) -> None:
    assert np.array_equal(left.state_counts, right.state_counts)
    assert np.array_equal(left.room_counts, right.room_counts)
    assert np.array_equal(left.spread_median, right.spread_median, equal_nan=True)
    assert len(left.spread_counts) == len(right.spread_counts) == cm1_stats.HOURS
    for a, b in zip(left.spread_counts, right.spread_counts, strict=True):
        assert _same_counts(a, b)


def _same_grid(left: Sequence[Sequence[Any]], right: Sequence[Sequence[Any]]) -> None:
    assert len(left) == len(right) == cm1_stats.HOURS
    for row_a, row_b in zip(left, right, strict=True):
        assert len(row_a) == len(row_b) == cm1_stats.GROUPS
        for a, b in zip(row_a, row_b, strict=True):
            assert _same_counts(a, b)


def _same_part_b(left: cm1_stats.PartBHours, right: cm1_stats.PartBHours) -> None:
    assert np.array_equal(left.orders, right.orders)
    assert np.array_equal(left.other_orders, right.other_orders)
    assert np.array_equal(left.walked, right.walked)
    assert np.array_equal(left.walk_median, right.walk_median, equal_nan=True)
    assert np.array_equal(left.quote_state_counts, right.quote_state_counts)
    _same_grid(left.notional_counts, right.notional_counts)
    _same_grid(left.walk_counts, right.walk_counts)
    _same_grid(left.cost_counts, right.cost_counts)


def _same_day(left: cm1_costs.DayRecord, right: cm1_costs.DayRecord) -> None:
    _same_part_a(left.part_a, right.part_a)
    _same_part_b(left.part_b, right.part_b)
    assert left.counts == right.counts
    assert (left.pairs is None) == (right.pairs is None)
    if left.pairs is not None and right.pairs is not None:
        assert np.array_equal(left.pairs.left_out, right.pairs.left_out)
        for a, b in zip(left.pairs.estimate_counts, right.pairs.estimate_counts, strict=True):
            assert _same_counts(a, b)
        for a, b in zip(left.pairs.true_counts, right.pairs.true_counts, strict=True):
            assert _same_counts(a, b)


# ---------------------------------------------------------------------------------------------------------------------
# 1. Setup
# ---------------------------------------------------------------------------------------------------------------------


def test_01_setup_files(std: Std) -> None:
    setup = _load(std.out, "setup.json")
    assert setup["commit"] == COMMIT
    assert len(setup["commit"]) == 40
    # setup.json names the manifest of each of the five pulls by the sha256 of its bytes, so that a resume against a
    # changed pull no longer matches it.
    pull_ids = (quotes.QUOTES, quotes.FUTURES_TRADES, quotes.SPOT_TRADES, "um-1d", "um-1h")
    assert sorted(setup["manifests"]) == sorted(pull_ids)
    for pull_id in pull_ids:
        manifest_bytes = (std.pulls / pull_id / "manifest.jsonl").read_bytes()
        assert setup["manifests"][pull_id] == hashlib.sha256(manifest_bytes).hexdigest()
    assert setup["days"] == list(DAYS)
    assert len(setup["days"]) == 15
    assert setup["calendarDays"] == list(quotes.CALENDAR_DAYS)
    assert setup["droppedStressed"] == 0
    # 384 hours have range 3 and 7,296 have range 1. The sorted ranges hold 1 at positions 0 to 7,295 and 3 from
    # position 7,296. The 95th percentile sits at position 0.95 x 7,679 = 7,295.05, so it is 1 + 0.05 x (3 - 1) = 1.1.
    assert len(STRESSED_INDEX) == 384
    assert setup["stressThreshold"] == pytest.approx(1.1, abs=1e-9)
    assert setup["stressedHours"] == 384
    expected_by_day = {day: 0 for day in DAYS}
    expected_by_day.update({"2023-06-15": 1, "2023-08-17": 1, "2023-10-23": 2})
    assert setup["stressedHoursByDay"] == expected_by_day
    assert [item["day"] for item in setup["widestDays"]] == list(quotes.STRESSED_DAYS)
    # The high of BTCUSDT on the five days is 190, 180, 170, 160 and 150 against an open and a low of 100.
    assert [item["range"] for item in setup["widestDays"]] == pytest.approx([0.9, 0.8, 0.7, 0.6, 0.5])
    assert setup["symbolDays"] == 25
    assert setup["signalCoins"] == list(COINS)
    # NEWUSDT has no daily bars, so its five quote files have no rank.
    assert setup["quoteSymbolDaysWithoutRank"] == 5
    coverage = setup["coverage"]
    assert set(coverage) == set(DAYS)
    # On 2023-06-15 the ten coins hold ranks 1 to 10 and AAAUSDT, BBBUSDT, ZZZUSDT, CCCUSDT ranks 11 to 14. Quote
    # files: BTCUSDT and ADAUSDT in 1-10, AAAUSDT and BBBUSDT in 11-25.
    assert coverage["2023-06-15"]["1-10"] == {"ranked": 10, "withQuoteFile": 2}
    assert coverage["2023-06-15"]["11-25"] == {"ranked": 4, "withQuoteFile": 2}
    assert coverage["2023-06-15"]["26-50"] == {"ranked": 0, "withQuoteFile": 0}
    # From November AAAUSDT is tenth and ADAUSDT eleventh: BTCUSDT and AAAUSDT in 1-10, ADAUSDT and BBBUSDT in 11-25.
    assert coverage["2023-11-15"]["1-10"] == {"ranked": 10, "withQuoteFile": 2}
    assert coverage["2023-11-15"]["11-25"] == {"ranked": 4, "withQuoteFile": 2}
    # 2023-09-15 has no quote file at all.
    assert coverage["2023-09-15"]["1-10"] == {"ranked": 10, "withQuoteFile": 0}

    hours = (std.out / "hours.csv").read_text(encoding="utf-8").splitlines()
    assert hours[0] == "openMs,range,stressed"
    assert len(hours) == 7_681
    for index, line in enumerate(hours[1:]):
        open_ms, value, flag = line.split(",")
        assert int(open_ms) == FIRST_MS + index * HOUR
        assert float(value) == (3.0 if index in STRESSED_INDEX else 1.0)
        assert flag == ("1" if index in STRESSED_INDEX else "0")

    ranks = (std.out / "ranks.csv").read_text(encoding="utf-8").splitlines()
    assert ranks[0] == "symbol,day,rank,bucket,quoteFile"
    assert len(ranks) == 1 + 14 * 15  # 14 symbols in the daily pull, 15 days
    keys = [(line.split(",")[1], line.split(",")[0]) for line in ranks[1:]]
    assert keys == sorted(keys)
    assert "BTCUSDT,2023-06-15,1,1-10,1" in ranks
    assert "ZZZUSDT,2023-06-15,13,11-25,0" in ranks  # ranked, and no quote file
    assert "CCCUSDT,2023-06-15,14,11-25,0" in ranks
    assert "ADAUSDT,2023-10-23,10,1-10,1" in ranks  # the rank of October reads September
    assert "AAAUSDT,2023-10-23,11,11-25,1" in ranks
    assert "AAAUSDT,2023-11-15,10,1-10,1" in ranks
    assert "ADAUSDT,2023-11-15,11,11-25,1" in ranks
    assert not any(line.startswith("NEWUSDT") for line in ranks)


# ---------------------------------------------------------------------------------------------------------------------
# 2. Refusals in stage 1
# ---------------------------------------------------------------------------------------------------------------------


def _case_other_day_list(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    return build_world(tmp_path / "pulls", quote_dropped=1), []


def _case_quote_without_trade(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    days = {**STANDARD_QUOTE_DAYS, "BTCUSDT": STANDARD_DAYS[:-1]}
    return build_world(tmp_path / "pulls", trade_days=days), []


def _case_trade_without_quote(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    days = {**STANDARD_QUOTE_DAYS, "BTCUSDT": STANDARD_DAYS[:-1]}
    return build_world(tmp_path / "pulls", quote_days=days, trade_days=STANDARD_QUOTE_DAYS), []


def _case_another_widest_day(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    return build_world(tmp_path / "pulls", highs={"2023-06-15": 300.0}), []


def _case_hour_missing(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    return build_world(tmp_path / "pulls", skip_hour=100), []


def _case_spot_coin_missing(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    return build_world(tmp_path / "pulls", spot_coins=COINS[1:]), []


def _case_out_not_empty(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "earlier.txt").write_text("x", encoding="utf-8")
    return build_world(tmp_path / "pulls"), []


def _case_zero_workers(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    return build_world(tmp_path / "pulls"), ["--workers", "0"]


def _case_symbol_not_usdt(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    days = {**STANDARD_QUOTE_DAYS, "FOOBUSD": ("2023-06-15",)}
    return build_world(tmp_path / "pulls", quote_days=days), []


def _case_quote_pull_missing(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    pulls_dir = build_world(tmp_path / "pulls")
    shutil.rmtree(pulls_dir / quotes.QUOTES)
    return pulls_dir, []


def _case_revision_missing(tmp_path: Path, patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    patch.setattr(cm1_costs, "REVISION_FILE", tmp_path / "no-such-REVISION")
    return build_world(tmp_path / "pulls"), []


def _case_revision_short(tmp_path: Path, patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    short = tmp_path / "short-REVISION"
    short.write_text(COMMIT[:39] + "\n", encoding="utf-8")
    patch.setattr(cm1_costs, "REVISION_FILE", short)
    return build_world(tmp_path / "pulls"), []


def _case_daily_zip_broken(tmp_path: Path, _patch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    # Every zip of the daily pull holds bytes that are no zip: the reader raises BadZipFile, which is no ValueError.
    pulls_dir = build_world(tmp_path / "pulls")
    for path in sorted((pulls_dir / "um-1d" / "zips").rglob("*.zip")):
        path.write_bytes(b"not a zip")
    return pulls_dir, []


REFUSALS: dict[str, Callable[[Path, pytest.MonkeyPatch], tuple[Path, list[str]]]] = {
    "other_day_list": _case_other_day_list,
    "quote_without_trade": _case_quote_without_trade,
    "trade_without_quote": _case_trade_without_quote,
    "another_widest_day": _case_another_widest_day,
    "hour_missing": _case_hour_missing,
    "spot_coin_missing": _case_spot_coin_missing,
    "out_not_empty": _case_out_not_empty,
    "zero_workers": _case_zero_workers,
    "symbol_not_usdt": _case_symbol_not_usdt,
    "quote_pull_missing": _case_quote_pull_missing,
    "revision_missing": _case_revision_missing,
    "revision_short": _case_revision_short,
    "daily_zip_broken": _case_daily_zip_broken,
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_02_stage_1_refusals_are_exit_2_with_one_line(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pulls_dir, extra = REFUSALS[case](tmp_path, monkeypatch)
    out = tmp_path / "out"
    assert _run(pulls_dir, out, *extra) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.strip().splitlines()) == 1
    assert captured.err.startswith("bad input:")
    assert not (out / "days").exists()
    assert not (out / "spot").exists()


# ---------------------------------------------------------------------------------------------------------------------
# 3. One symbol-day by hand
# ---------------------------------------------------------------------------------------------------------------------

HAND_DAY = "2023-06-15"
HAND_START = quotes.day_start_ms(HAND_DAY)


def _hand_quote_text(_symbol: str, day: str) -> str:
    """Ten good quotes at seconds 0 to 9, a crossed quote at second 10 and a quote at second 7,200 (hour 2)."""
    start = quotes.day_start_ms(day)
    lines = [QUOTE_HEADER]
    for second in range(10):
        stamp = start + second * 1000
        lines.append(f"{second + 1},99.99,20,100.01,20,{stamp},{stamp}")
    lines.append(f"11,100.0,1,100.0,1,{start + 10_000},{start + 10_000}")
    lines.append(f"12,100.0,0.4,100.5,0.4,{start + 7_200_000},{start + 7_200_000}")
    return "\n".join(lines) + "\n"


# (id, price, quantity, offset, buyer is maker). In id order: f sell 75 USD with no quote before it, a buy 100 USD,
# b sell 150 USD in two fills, c buy 300 USD, d buy 1,005 USD in two fills, e buy 62.5 USD (the quote before it is
# the crossed one), g buy 87.5 USD in hour 3 (the quote before it is 3,601 s old).
HAND_ROWS: list[Row] = [
    (1, 100.0, 0.75, 0, True),
    (2, 100.0, 1.0, 9_500, False),
    (3, 100.0, 1.0, 9_600, True),
    (4, 50.0, 1.0, 9_600, True),
    (5, 100.0, 3.0, 9_700, False),
    (6, 100.0, 5.0, 9_800, False),
    (7, 101.0, 5.0, 9_800, False),
    (8, 100.0, 0.625, 20_000, False),
    (9, 100.0, 0.875, 10_801_000, False),
]


def test_03_one_symbol_day_by_hand(tmp_path: Path) -> None:
    pulls_dir = build_world(
        tmp_path / "pulls",
        quote_days={"BTCUSDT": (HAND_DAY,)},
        quote_text=_hand_quote_text,
        trade_text=lambda _symbol, day: _trade_text(day, HAND_ROWS),
    )
    out = tmp_path / "out"
    assert _run(pulls_dir, out) == 0
    record = cm1_costs.load_day(out / "days" / HAND_DAY / "BTCUSDT.npz")

    # Part A. Seconds 0 to 9: a quote stamped at the second, in force. Seconds 10 to 7,199: the crossed quote of
    # second 10 (state 2 wins over stale). Seconds 7,200 to 7,500: in force (age 0 to 300 s), the other 3,299 seconds
    # of hour 2 and every later hour: stale.
    times = quotes.second_times(HAND_DAY)
    sec_time = np.full(quotes.SECONDS, -1, dtype=np.int64)
    bid = np.full(quotes.SECONDS, np.nan)
    bid_qty = np.full(quotes.SECONDS, np.nan)
    ask = np.full(quotes.SECONDS, np.nan)
    ask_qty = np.full(quotes.SECONDS, np.nan)
    for second in range(10):
        sec_time[second] = times[second]
        bid[second], ask[second], bid_qty[second], ask_qty[second] = 99.99, 100.01, 20.0, 20.0
    sec_time[10:7200] = times[10]
    bid[10:7200], ask[10:7200], bid_qty[10:7200], ask_qty[10:7200] = 100.0, 100.0, 1.0, 1.0
    sec_time[7200:] = times[7200]
    bid[7200:], ask[7200:], bid_qty[7200:], ask_qty[7200:] = 100.0, 100.5, 0.4, 0.4
    expected_a = cm1_stats.part_a_hours(sec_time, bid, bid_qty, ask, ask_qty, times)
    _same_part_a(record.part_a, expected_a)
    assert record.part_a.state_counts[0].tolist() == [10, 0, 3590, 0]
    assert record.part_a.state_counts[1].tolist() == [0, 0, 3600, 0]
    assert record.part_a.state_counts[2].tolist() == [301, 0, 0, 3299]
    assert record.part_a.state_counts[3].tolist() == [0, 0, 0, 3600]
    # Hour 0: bid 99.99 x 20 = 1,999.8 USD and ask 100.01 x 20 = 2,000.2 USD fit 100 and 1,000, not 10,000. Hour 2:
    # 100 x 0.4 = 40 USD fits none.
    assert record.part_a.room_counts[0].tolist() == [10, 10, 0]
    assert record.part_a.room_counts[2].tolist() == [0, 0, 0]
    # Hour 0: (100.01 - 99.99) / 200 x 10,000 = 1.0 bp, ten times. Hour 2: 0.5 / 200.5 x 10,000 = 24.9377 bp, which
    # rounds to 24,938 thousandths, 301 times.
    assert record.part_a.spread_counts[0][0].tolist() == [1000]
    assert record.part_a.spread_counts[0][1].tolist() == [10]
    assert record.part_a.spread_counts[2][0].tolist() == [24938]
    assert record.part_a.spread_counts[2][1].tolist() == [301]
    assert record.part_a.spread_median[0] == 1.0
    assert record.part_a.spread_median[2] == 24.938
    assert np.isnan(record.part_a.spread_median[1])

    # Part B and B2. The quote before each order is the one in the expected arrays below (f has none).
    q_time = np.array([-1] + [HAND_START + 9_000] * 4 + [HAND_START + 10_000, HAND_START + 7_200_000], dtype=np.int64)
    expected_b = cm1_stats.part_b_hours(
        time=HAND_START + np.array([0, 9_500, 9_600, 9_700, 9_800, 20_000, 10_801_000], dtype=np.int64),
        side=np.array([-1, 1, -1, 1, 1, 1, 1], dtype=np.int64),
        fills=np.array([1, 1, 2, 1, 2, 1, 1], dtype=np.int64),
        notional=np.array([75.0, 100.0, 150.0, 300.0, 1005.0, 62.5, 87.5]),
        first_price=np.full(7, 100.0),
        vwap=np.array([100.0, 100.0, 75.0, 100.0, 100.5, 100.0, 100.0]),
        q_time=q_time,
        q_bid=np.array([np.nan, 99.99, 99.99, 99.99, 99.99, 100.0, 100.0]),
        q_ask=np.array([np.nan, 100.01, 100.01, 100.01, 100.01, 100.0, 100.5]),
        day_start_ms=HAND_START,
    )
    _same_part_b(record.part_b, expected_b)
    part_b = record.part_b
    # Hour 0 holds f (75 USD), a (100), b (150), e (62.5) in group 0, d (1,005) in group 1 and c (300) in no group.
    assert part_b.orders[0].tolist() == [4, 1, 0]
    assert part_b.orders[3].tolist() == [1, 0, 0]
    assert int(part_b.other_orders[0]) == 1
    assert part_b.walked[0].tolist() == [1, 1, 0]  # b and d have two fills
    # States of the quote before the order: f none (1), a and b in force (0), e crossed (2), d in force, g stale (3).
    assert part_b.quote_state_counts[0, 0].tolist() == [2, 1, 1, 0]
    assert part_b.quote_state_counts[0, 1].tolist() == [1, 0, 0, 0]
    assert part_b.quote_state_counts[3, 0].tolist() == [0, 0, 0, 1]
    # Notional in cents: 62.5, 75, 100 and 150 USD.
    assert part_b.notional_counts[0][0][0].tolist() == [6250, 7500, 10000, 15000]
    assert part_b.notional_counts[0][0][1].tolist() == [1, 1, 1, 1]
    # Walks: f, a and e have one fill (0), b walks |75 - 100| / 100 x 10,000 = 2,500 bp, which is 2,500,000
    # thousandths. Costs in force: a 0 and b 2,500,000 (sell, 75 against mid 100). d: 50,000 for walk and cost.
    assert part_b.walk_counts[0][0][0].tolist() == [0, 2500000]
    assert part_b.walk_counts[0][0][1].tolist() == [3, 1]
    assert part_b.cost_counts[0][0][0].tolist() == [0, 2500000]
    assert part_b.cost_counts[0][1][0].tolist() == [50000]
    assert part_b.cost_counts[3][0][0].size == 0
    assert part_b.walk_median[0, 0] == 0.0
    assert part_b.walk_median[0, 1] == pytest.approx(50.0)
    assert np.isnan(part_b.walk_median[0, 2])

    # Part D's pair data: a and b, then b and c, are opposite-side orders 100 ms apart. Both estimates are 0 (the first
    # prices are equal) and the quote before the first order of both pairs is the one of second 9, half-spread 1.0.
    assert record.pairs is not None
    assert record.pairs.estimate_counts[0][0].tolist() == [0]
    assert record.pairs.estimate_counts[0][1].tolist() == [2]
    assert record.pairs.true_counts[0][0].tolist() == [1000]
    assert record.pairs.true_counts[0][1].tolist() == [2]
    assert record.pairs.left_out.shape == (24, 3)
    assert int(record.pairs.left_out.sum()) == 0
    assert record.counts == {
        "quoteRows": 12,
        "quoteOutOfDayRows": 0,
        "quoteBadRows": 0,
        "quoteLateRows": 0,
        "tradeRows": 9,
        "tradeOutOfDayRows": 0,
        "tradeBadRows": 0,
        "tradeUnorderedRows": 0,
        "tradeIdGaps": 0,
        "cuts": 0,
        "broken": 0,
    }


def test_03_b_a_symbol_day_of_another_symbol_holds_no_pair_data(std: Std) -> None:
    assert cm1_costs.load_day(std.out / "days" / "2023-07-15" / "AAAUSDT.npz").pairs is None
    assert cm1_costs.load_day(std.out / "days" / "2023-07-15" / "ADAUSDT.npz").pairs is not None


# ---------------------------------------------------------------------------------------------------------------------
# 4. The tables of the standard world
# ---------------------------------------------------------------------------------------------------------------------


def test_04_tables_by_bucket_and_hour_set(std: Std) -> None:
    tables = _load(std.out, "tables.json")
    assert tables["sets"] == {
        "calm": 239,  # the calendar days hold 10 x 24 = 240 hours, one of them stressed
        "stressed": 4,  # 2023-06-15 hour 3, 2023-08-17 hour 5, 2023-10-23 hours 9 and 10
        "stressedCalendar": 1,
        "calmHoursOfStressedDays": 117,  # 5 x 24 = 120 hours on the stressed days, three of them stressed
    }
    part_a = tables["partA"]

    # Bucket 1-10 holds BTCUSDT on five days, ADAUSDT on the four days before November and AAAUSDT on 2023-11-15.
    # Calm symbol-days: BTCUSDT 06-15, 07-15, 11-15, ADAUSDT 06-15, 07-15, AAAUSDT 11-15: six, with three symbols.
    # In force seconds per calm symbol-day: 06-15 has 3 data hours (hour 3 is stressed) 3 x 301 = 903, 07-15 and
    # 11-15 have 4 x 301 = 1,204. BTCUSDT 903 + 1,204 + 1,204 = 3,311, ADAUSDT 903 + 1,204 = 2,107, AAAUSDT 1,204.
    # Total 6,622. Without a quote: hours 0 to 2 on six symbol-days, 6 x 3 x 3,600 = 64,800. Stale: the calm hours
    # are 2 x 23 + 4 x 24 = 142, 142 x 3,600 = 511,200 seconds, and 511,200 - 6,622 - 64,800 = 439,778.
    calm = part_a["rank:1-10"]["calm"]
    assert calm["symbols"] == 3
    assert calm["symbolDays"] == 6
    assert calm["seconds"] == {"inForce": 6622, "noQuote": 64800, "crossed": 0, "stale": 439778}
    # Half-spreads in thousandths: BTCUSDT 1,000 (3,311 times), ADAUSDT 2,000 (2,107), AAAUSDT 3,000 (1,204).
    # n = 6,622. Ranks (n x level + 99) // 100: 50 gives 3,311, 75 gives 4,967, 90 gives 5,960, 99 gives 6,556.
    # The cumulative counts are 3,311, 5,418 and 6,622: 1.0, then 2.0 (4,967 <= 5,418), then 3.0 twice.
    expected = cm1_stats.pooled_quantiles(
        [(np.array([1000, 2000, 3000], dtype=np.int64), np.array([3311, 2107, 1204]))]
    )
    assert _levels(calm["halfSpread"]) == [expected[level] for level in cm1_stats.LEVELS]
    assert _levels(calm["halfSpread"]) == [1.0, 2.0, 3.0, 3.0]
    assert calm["medianOfMedians"] == 2.0  # the symbol medians are 1.0, 2.0 and 3.0
    assert calm["room"] == {"100": 1.0, "1000": 1.0, "10000": 0.0}

    # Stressed hours of the bucket: 2023-06-15 hour 3, 2023-08-17 hour 5, 2023-10-23 hours 9 and 10, on BTCUSDT and
    # ADAUSDT (AAAUSDT is in the bucket on 2023-11-15 only). Per symbol: 3 x 301 = 903 in force and 3 x 3,299 +
    # 3,600 = 13,497 stale (hour 10 is stale), so 1,806 and 26,994 for both. Six symbol-days and two symbols.
    stressed = part_a["rank:1-10"]["stressed"]
    assert stressed["symbols"] == 2
    assert stressed["symbolDays"] == 6
    assert stressed["seconds"] == {"inForce": 1806, "noQuote": 0, "crossed": 0, "stale": 26994}
    # n = 1,806: rank 50 is 903 (1.0), rank 75 is 1,355 and ranks 90 and 99 are above 903 (2.0).
    assert _levels(stressed["halfSpread"]) == [1.0, 2.0, 2.0, 2.0]
    assert stressed["medianOfMedians"] == 1.5
    # Only 2023-06-15 hour 3 is a stressed hour of a calendar day: BTCUSDT and ADAUSDT, 301 + 301 seconds in force.
    # The hour of 2023-08-17 and the hours of 2023-10-23 enter `stressed` and not `stressedCalendar`.
    calendar = part_a["rank:1-10"]["stressedCalendar"]
    assert calendar["symbols"] == 2
    assert calendar["symbolDays"] == 2
    assert calendar["seconds"] == {"inForce": 602, "noQuote": 0, "crossed": 0, "stale": 6598}
    assert _levels(calendar["halfSpread"]) == [1.0, 2.0, 2.0, 2.0]
    assert stressed["seconds"]["inForce"] > calendar["seconds"]["inForce"]

    # Bucket 11-25: ADAUSDT 11-15, AAAUSDT 06-15 and 07-15, BBBUSDT 06-15, 07-15, 11-15. In force: ADAUSDT 1,204,
    # AAAUSDT 903 + 1,204 = 2,107, BBBUSDT 903 + 1,204 + 1,204 = 3,311, in total 6,622 at 2,000, 3,000 and 4,000.
    # Rank 50 is 3,311 (cumulative 1,204, 3,311: 3.0), rank 75 is 4,967 (4.0).
    bucket = part_a["rank:11-25"]["calm"]
    assert bucket["symbols"] == 3
    assert bucket["symbolDays"] == 6
    assert bucket["seconds"]["inForce"] == 6622
    assert _levels(bucket["halfSpread"]) == [3.0, 4.0, 4.0, 4.0]
    assert bucket["medianOfMedians"] == 3.0
    # BBBUSDT quotes 5 contracts, 99.96 x 5 = 499.8 USD: it fits 100 and not 1,000. ADAUSDT and AAAUSDT (1,204 +
    # 2,107 = 3,311 seconds of 6,622) fit both.
    assert bucket["room"] == {"100": 1.0, "1000": 0.5, "10000": 0.0}

    # NEWUSDT has no rank: it is in no bucket row and is counted in the row `unranked` (3 calm symbol-days, 3 + 3
    # calendar days 06-15, 07-15, 11-15, with the seconds of a calm symbol-day each).
    unranked = part_a["unranked"]["calm"]
    assert unranked == {
        "symbols": 1,
        "symbolDays": 3,
        "seconds": {"inForce": 3311, "noQuote": 32400, "crossed": 0, "stale": 219889},
    }
    assert part_a["unranked"]["stressed"]["symbolDays"] == 3
    assert part_a["unranked"]["stressed"]["seconds"] == {"inForce": 903, "noQuote": 0, "crossed": 0, "stale": 13497}
    assert part_a["unranked"]["stressedCalendar"]["symbolDays"] == 1
    # 5 symbols x 3 calm days = 15 calm symbol-days: 6 + 6 in the two buckets, 3 unranked, none in another bucket.
    bucket_rows = [f"rank:{name}" for name in cm1_stats.BUCKET_NAMES]
    assert sum(part_a[row]["calm"]["symbolDays"] for row in bucket_rows) == 12
    assert all(part_a[row]["calm"]["symbolDays"] == 0 for row in bucket_rows[2:])
    assert "halfSpread" not in part_a["unranked"]["calm"]
    # The unranked row holds orders only: 11 calm blocks of six orders, one of them in no group.
    assert tables["partB"]["unranked"]["calm"] == {"orders": 66, "otherOrders": 11}
    assert tables["b2"]["unranked"]["calm"] == {"orders": {"inForce": 55, "noQuote": 0, "crossed": 0, "stale": 0}}

    # A coin row pools the symbol-days of one coin, whatever its rank on the day.
    assert part_a["coin:BTCUSDT"]["calm"]["symbolDays"] == 3
    assert part_a["coin:BTCUSDT"]["calm"]["symbols"] == 1
    assert part_a["coin:ADAUSDT"]["stressed"]["symbolDays"] == 3
    assert part_a["coin:ETHUSDT"]["calm"]["symbolDays"] == 0

    # The counts of the readers per row group, over all hours: 10 symbol-days in bucket 1-10, each with 4 quote
    # rows and 4 x 8 = 32 trade rows.
    counts = tables["partBCounts"]["rank:1-10"]
    assert counts["quoteRows"] == 40
    assert counts["tradeRows"] == 320
    assert counts["cuts"] == 0
    assert counts["broken"] == 0
    assert counts["quoteOutOfDayRows"] == counts["quoteBadRows"] == counts["quoteLateRows"] == 0
    assert tables["partBCounts"]["unranked"]["tradeRows"] == 160
    # The orders in no group over all 24 hours: each data hour holds one order of 300 USD per block, and every
    # symbol-day has four blocks. Bucket 1-10 holds 10 symbol-days (10 x 4 = 40), the unranked row holds the five of
    # NEWUSDT (5 x 4 = 20). The calm hours of the stressed days count here although they enter no hour set.
    assert counts["otherOrders"] == 40
    assert tables["partBCounts"]["unranked"]["otherOrders"] == 20
    markdown = (std.out / "tables.md").read_text(encoding="utf-8")
    counts_block = next(block for block in _blocks(markdown) if block[0] == "### Part B counts, Ranks 1-10")
    assert [line for line in counts_block if line.startswith("|")][-1] == "| otherOrders | 40 |"


# ---------------------------------------------------------------------------------------------------------------------
# 5. Calm hours of a stressed day
# ---------------------------------------------------------------------------------------------------------------------


def test_05_calm_hour_of_a_stressed_day_enters_no_set(tmp_path: Path) -> None:
    # BTCUSDT on 2023-08-17 only, with its quote and its six orders in hour 12. Hour 5 of that day is stressed and
    # hour 12 is calm: the orders of hour 12 enter none of the three sets.
    pulls_dir = build_world(
        tmp_path / "pulls",
        quote_days={"BTCUSDT": ("2023-08-17",)},
        quote_text=lambda symbol, day: _quote_text(symbol, day, (12,)),
        trade_text=lambda _symbol, day: _trade_text(day, _standard_rows((12,))),
    )
    out = tmp_path / "out"
    assert _run(pulls_dir, out) == 0
    tables = _load(out, "tables.json")
    # 2023-08-17, 10-16, 10-23, 2024-02-28 and 2024-03-05: 5 x 24 = 120 hours, three of them stressed.
    assert tables["sets"]["calmHoursOfStressedDays"] == 117
    for name in ("calm", "stressed", "stressedCalendar"):
        part_b = tables["partB"]["rank:1-10"][name]
        assert part_b["otherOrders"] == 0
        assert [part_b[key]["orders"] for key in ("100", "1000", "10000")] == [0, 0, 0]
        assert tables["b2"]["rank:1-10"][name]["1000"]["orders"] == {
            "inForce": 0,
            "noQuote": 0,
            "crossed": 0,
            "stale": 0,
        }
    part_a = tables["partA"]["rank:1-10"]
    assert part_a["calm"]["symbolDays"] == 0
    assert part_a["stressedCalendar"]["symbolDays"] == 0
    # The symbol-day counts for `stressed` because hour 5 lies in it, whatever its seconds hold: no quote there.
    assert part_a["stressed"]["symbolDays"] == 1
    assert part_a["stressed"]["seconds"] == {"inForce": 0, "noQuote": 3600, "crossed": 0, "stale": 0}
    hourly = (out / "hourly.csv").read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("BTCUSDT,2023-08-17,5,1-10,stressed,1000,") for line in hourly)
    assert not any(line.startswith("BTCUSDT,2023-08-17,12,") for line in hourly)
    statement = (out / "statement.md").read_text(encoding="utf-8")
    assert "Calm hours of the stressed days that entered no set: 117." in statement.splitlines()


# ---------------------------------------------------------------------------------------------------------------------
# 6. too few
# ---------------------------------------------------------------------------------------------------------------------


def _bulk_rows(hour: int, count: int) -> list[Row]:
    """`count` buy orders of 1,000 USD (price 100, quantity 10) 1 ms apart, each its own order, in force."""
    return [(k + 1, 100.0, 10.0, hour * HOUR + 1000 + k, False) for k in range(count)]


def test_06_too_few_is_printed_and_the_numbers_are_kept(tmp_path: Path) -> None:
    # Bucket 1-10 holds BTCUSDT, ETHUSDT, BNBUSDT, SOLUSDT and XRPUSDT (ranks 1 to 5), bucket 11-25 holds AAAUSDT,
    # BBBUSDT, CCCUSDT and ZZZUSDT (ranks 11 to 14 before November). Orders at hour 12 on 2023-07-15 are calm hours,
    # orders at hour 5 on 2023-08-17 are stressed hours.
    calm_counts = {
        "BTCUSDT": 40,
        "ETHUSDT": 40,
        "BNBUSDT": 40,
        "SOLUSDT": 40,
        "XRPUSDT": 39,  # 40 + 40 + 40 + 40 + 39 = 199
        "AAAUSDT": 250,
        "BBBUSDT": 250,
        "CCCUSDT": 250,
        "ZZZUSDT": 250,  # 4 x 250 = 1,000
    }
    stressed_counts = {symbol: 40 for symbol in ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")}  # 5 x 40 = 200
    days = ("2023-07-15", "2023-08-17")

    def trades(symbol: str, day: str) -> str:
        if day == "2023-07-15":
            return _trade_text(day, _bulk_rows(12, calm_counts[symbol]))
        return _trade_text(day, _bulk_rows(5, stressed_counts.get(symbol, 10)))

    pulls_dir = build_world(
        tmp_path / "pulls",
        quote_days={symbol: days for symbol in calm_counts},
        quote_text=lambda symbol, day: _quote_text(symbol, day, (5, 12)),
        trade_text=trades,
    )
    out = tmp_path / "out"
    assert _run(pulls_dir, out) == 0
    b2 = _load(out, "tables.json")["b2"]

    few = b2["rank:1-10"]["calm"]["1000"]
    assert few["orders"]["inForce"] == 199
    assert few["symbols"] == 5
    assert few["tooFew"] is True  # 5 symbols but 199 < 200 orders
    assert _levels(few["cost"]) == [0.0, 0.0, 0.0, 0.0]  # the numbers stay in the file
    enough = b2["rank:1-10"]["stressed"]["1000"]
    assert enough["orders"]["inForce"] == 200
    assert enough["symbols"] == 5
    assert enough["tooFew"] is False  # 5 symbols and 200 orders
    four = b2["rank:11-25"]["calm"]["1000"]
    assert four["orders"]["inForce"] == 1000
    assert four["symbols"] == 4
    assert four["tooFew"] is True  # 4 symbols and 1,000 orders
    assert _levels(four["cost"]) == [0.0, 0.0, 0.0, 0.0]

    statement = (out / "statement.md").read_text(encoding="utf-8").splitlines()
    by_start = {line.split(" hours:")[0]: line for line in statement if " hours: per-order cost" in line}
    assert by_start["Ranks 1-10, calm"].startswith(
        "Ranks 1-10, calm hours: per-order cost at 1,000 USD median too few bp, p90 too few bp "
        "(5 symbols, 199 orders). Hourly view median "
    )
    assert by_start["Ranks 1-10, stressed"].startswith(
        "Ranks 1-10, stressed hours: per-order cost at 1,000 USD median 0.000 bp, p90 0.000 bp "
        "(5 symbols, 200 orders). Hourly view median "
    )
    assert by_start["Ranks 11-25, calm"].startswith(
        "Ranks 11-25, calm hours: per-order cost at 1,000 USD median too few bp, p90 too few bp "
        "(4 symbols, 1000 orders). Hourly view median "
    )
    markdown = (out / "tables.md").read_text(encoding="utf-8")
    assert "| 1,000 USD: effective cost p50 (bp) | too few | 0.000 | too few |" in markdown.splitlines()
    assert "| 1,000 USD: too few | yes | no | yes |" in markdown.splitlines()


# ---------------------------------------------------------------------------------------------------------------------
# 7. The hourly view
# ---------------------------------------------------------------------------------------------------------------------


def test_07_hourly_view_counts_each_reason_apart(tmp_path: Path) -> None:
    # BTCUSDT on 2023-07-15 (24 calm hours), one quote at the start of hour 12 and the standard block after it, and
    # one more 1,000 USD order in hour 20, when the quote is 8 hours old (no second in force in hour 20).
    rows = [*_standard_rows((12,)), (9, 100.0, 10.0, 20 * HOUR + 1000, False)]
    pulls_dir = build_world(
        tmp_path / "pulls",
        quote_days={"BTCUSDT": ("2023-07-15",)},
        quote_text=lambda symbol, day: _quote_text(symbol, day, (12,)),
        trade_text=lambda _symbol, day: _trade_text(day, rows),
    )
    out = tmp_path / "out"
    assert _run(pulls_dir, out) == 0
    tables = _load(out, "tables.json")
    hourly = tables["hourly"]["rank:1-10"]["calm"]
    # Group 1,000: hour 12 has an order and a second in force, so it enters with 1.0 (half-spread) + 50.0 (the walk of
    # the order d, 100.5 against 100). Hour 20 has an order and no second in force. The other 22 hours have no order.
    group = hourly["1000"]
    assert group["entered"] == 1
    assert group["noSecondInForce"] == 1
    assert group["noOrder"] == 22
    assert group["shareLeftOut"] == pytest.approx(23 / 24)
    assert _levels(group["sum"]) == [51.0, 51.0, 51.0, 51.0]
    # Group 100: the four orders of hour 12 give one entering hour (1.0 + 0.0), the other 23 hours have no order.
    small = hourly["100"]
    assert (small["entered"], small["noSecondInForce"], small["noOrder"]) == (1, 0, 23)
    assert small["shareLeftOut"] == pytest.approx(23 / 24)
    assert _levels(small["sum"]) == [1.0, 1.0, 1.0, 1.0]
    # Group 10,000: no order at all, so every hour is left out and the quantiles have no value.
    large = hourly["10000"]
    assert (large["entered"], large["noSecondInForce"], large["noOrder"]) == (0, 0, 24)
    assert large["shareLeftOut"] == 1.0
    assert _levels(large["sum"]) == [None, None, None, None]
    # The order of hour 20 is stale: orders by state of the quote before them.
    assert tables["b2"]["rank:1-10"]["calm"]["1000"]["orders"] == {
        "inForce": 1,
        "noQuote": 0,
        "crossed": 0,
        "stale": 1,
    }
    lines = (out / "hourly.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "symbol,day,hour,bucket,set,group,spreadMedian,walkMedian,orders,secondsInForce"
    assert "BTCUSDT,2023-07-15,20,1-10,calm,1000,,0.000,1,0" in lines
    assert "BTCUSDT,2023-07-15,12,1-10,calm,1000,1.000,50.000,1,301" in lines
    assert "BTCUSDT,2023-07-15,3,1-10,calm,1000,,,0,0" in lines


# ---------------------------------------------------------------------------------------------------------------------
# 8. Part D
# ---------------------------------------------------------------------------------------------------------------------


def test_08_part_d_estimate_is_kept_only_for_a_coin_that_passes_its_check(std: Std) -> None:
    check = _load(std.out, "check.json")
    assert sorted(check) == list(COINS)
    # Each block gives one pair E and F whose first-order prices are 100.02 and 99.98: (100.02 - 99.98) / 100 x
    # 10,000 / 2 = 2.0 bp. Five days x four blocks = 20 pairs. ADAUSDT quotes a half-spread of 2.0: usable, with
    # the tolerance max(0.25, 0.25 x 2.0) = 0.5. BTCUSDT quotes 1.0: |2.0 - 1.0| = 1.0 > 0.25, not usable.
    ada = check["ADAUSDT"]
    assert ada["pairs"] == 20
    assert ada["estimateMedian"] == 2.0
    assert ada["trueMedian"] == 2.0
    assert ada["tolerance"] == 0.5
    assert ada["usable"] is True
    assert ada["leftOut"] == {"noQuote": 0, "crossed": 0, "stale": 0}
    btc = check["BTCUSDT"]
    assert btc["pairs"] == 20
    assert btc["estimateMedian"] == 2.0
    assert btc["trueMedian"] == 1.0
    assert btc["tolerance"] == 0.25
    assert btc["usable"] is False
    # A coin without a futures file has no pair.
    assert check["ETHUSDT"]["pairs"] == 0
    assert check["ETHUSDT"]["usable"] is False
    assert check["ETHUSDT"]["estimateMedian"] is None

    tables = _load(std.out, "tables.json")
    assert tables["partDCheck"] == check
    spot = tables["partD"]
    # Spot: 19 calm blocks (hour 12 on ten calendar days, hour 3 on nine of them), 1 stressed block (2023-06-15 hour
    # 3). Each block holds the pair S1, S2: (100.04 - 99.96) / 100 x 10,000 / 2 = 4.0 bp.
    ada_calm = spot["ADAUSDT"]["calm"]
    assert ada_calm["usable"] is True
    assert ada_calm["pairs"] == 19
    assert _levels(ada_calm["estimate"]) == [4.0, 4.0, 4.0, 4.0]
    assert spot["ADAUSDT"]["stressed"]["pairs"] == 1
    assert spot["ADAUSDT"]["stressedCalendar"]["pairs"] == 1
    # Spot walk: S1 (100.04 USD) and S2 (99.96 USD) in group 100, S3 (1,005 USD, two fills, 50 bp) in group 1,000.
    walk = ada_calm["spotWalk"]
    assert walk["100"]["orders"] == 38
    assert walk["100"]["medianNotionalUsd"] == 99.96  # 19 x 9,996 cents and 19 x 10,004 cents, rank 19
    assert walk["100"]["shareWalked"] == 0.0
    assert _levels(walk["100"]["walk"]) == [0.0, 0.0, 0.0, 0.0]
    assert walk["1000"]["orders"] == 19
    assert walk["1000"]["medianNotionalUsd"] == 1005.0
    assert walk["1000"]["shareWalked"] == 1.0
    assert _levels(walk["1000"]["walk"]) == [50.0, 50.0, 50.0, 50.0]
    assert walk["10000"]["orders"] == 0
    assert walk["10000"]["medianNotionalUsd"] is None
    # A coin whose check fails prints no estimate and keeps its spot walk.
    btc_calm = spot["BTCUSDT"]["calm"]
    assert btc_calm["usable"] is False
    assert btc_calm["pairs"] is None
    assert btc_calm["estimate"] is None
    assert btc_calm["spotWalk"] == walk

    counts = _load(std.out, "counts.json")["partD"]
    assert counts["ADAUSDT"]["calm"]["estimate"] == {"values": [4000], "counts": [19]}
    assert "estimate" not in counts["BTCUSDT"]["calm"]
    assert counts["BTCUSDT"]["calm"]["spotWalk"]["1000"]["walk"] == {"values": [50000], "counts": [19]}
    markdown = (std.out / "tables.md").read_text(encoding="utf-8")
    blocks = _blocks(markdown)
    btc_block = next(block for block in blocks if block[0] == "### Part D, BTCUSDT")
    assert "| Estimate p50 (bp) | not usable | not usable | not usable |" in btc_block
    ada_block = next(block for block in blocks if block[0] == "### Part D, ADAUSDT")
    assert "| Estimate p50 (bp) | 4.000 | 4.000 | 4.000 |" in ada_block
    assert "| Pairs | 19 | 1 | 1 |" in ada_block


# ---------------------------------------------------------------------------------------------------------------------
# 9. The order of the stages
# ---------------------------------------------------------------------------------------------------------------------


def test_09_the_check_is_written_before_the_first_spot_file_is_opened(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pulls_dir = build_world(tmp_path / "pulls")
    for path in (pulls_dir / quotes.SPOT_TRADES / "zips").rglob("*.zip"):
        path.write_bytes(b"not a zip")
    out = tmp_path / "out"
    assert _run(pulls_dir, out) == 4
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "data/spot/daily/aggTrades/" in captured.err
    assert "SampleError" in captured.err
    assert (out / "check.json").is_file()
    assert sorted(_load(out, "check.json")) == list(COINS)
    assert not (out / "tables.json").exists()
    assert not (out / "statement.md").exists()


# ---------------------------------------------------------------------------------------------------------------------
# 10. Sealed stops
# ---------------------------------------------------------------------------------------------------------------------

QUOTE_KEY = "data/futures/um/daily/bookTicker/BTCUSDT/BTCUSDT-bookTicker-2023-06-15.zip"
TRADE_KEY = "data/futures/um/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2023-06-15.zip"
SPOT_KEY = "data/spot/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2023-06-15.zip"
SEALED_ROW_OFFSET = EXPLORE_END_MS + 5_000 - quotes.day_start_ms("2023-06-15")
SEALED_ROW_STAMP = EXPLORE_END_MS + 5_000


@pytest.mark.parametrize("kind", ["quote_manifest", "trade_manifest", "trade_row", "quote_row", "spot_manifest"])
def test_10_a_sealed_file_or_row_is_exit_3(kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    day = "2023-06-15"
    one = {"BTCUSDT": (day,)}
    sealed_line = {("BTCUSDT", day): {"lastTime": EXPLORE_END_MS}}
    # The closing progress line before the stop. A futures world of one symbol-day stops its only task: 0 of 1 files.
    # In the standard world BTCUSDT is the fourth of the ten sorted coins on the first of 15 days, so three spot tasks
    # finished before it (ADAUSDT, AVAXUSDT, BNBUSDT) and the stage holds 15 x 10 = 150 tasks.
    progress = r"stage futures: 0 of 1 files, \d+ s"
    stage_lines = r"stage \w+: \d+ of \d+ files, \d+ s"
    futures_stop = True
    if kind == "quote_manifest":
        pulls_dir = build_world(tmp_path / "pulls", quote_days=one, quote_lines=sealed_line)
        key = QUOTE_KEY
    elif kind == "trade_manifest":
        pulls_dir = build_world(tmp_path / "pulls", quote_days=one, trade_lines=sealed_line)
        key = TRADE_KEY
    elif kind == "trade_row":
        # The file holds a row stamped 5 s after the end of exploration while its manifest line claims a last time
        # inside the day: the row guard stops it.
        rows = [*_standard_rows(), (99, 100.0, 1.0, SEALED_ROW_OFFSET, False)]
        pulls_dir = build_world(
            tmp_path / "pulls",
            quote_days=one,
            trade_text=lambda _symbol, d: _trade_text(d, rows),
            trade_lines={("BTCUSDT", day): {"lastTime": quotes.day_start_ms(day) + 1000}},
        )
        key = TRADE_KEY
    elif kind == "quote_row":
        # The quote file holds a row whose transaction time and event time are 5 s after the end of exploration while
        # its manifest line claims a last time inside the day: the row guard stops it.
        sealed_row = f"9,99.99,20.0,100.01,20.0,{SEALED_ROW_STAMP},{SEALED_ROW_STAMP}\n"
        pulls_dir = build_world(
            tmp_path / "pulls",
            quote_days=one,
            quote_text=lambda symbol, d: _quote_text(symbol, d) + sealed_row,
            quote_lines={("BTCUSDT", day): {"lastTime": quotes.day_start_ms(day) + 1000}},
        )
        key = QUOTE_KEY
    else:
        # One spot file whose manifest line states a last time at the end of exploration. Every futures day and the
        # check of Part D run first, so check.json exists and the tables do not.
        pulls_dir = build_world(tmp_path / "pulls", spot_lines={("BTCUSDT", day): {"lastTime": EXPLORE_END_MS}})
        key = SPOT_KEY
        futures_stop = False
        progress = rf"stage spot: {COINS.index('BTCUSDT')} of {len(DAYS) * len(COINS)} files, \d+ s"
        stage_lines = r"stage \w+: (done|\d+ of \d+ files), \d+ s"
    out = tmp_path / "out"
    assert _run(pulls_dir, out) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    # Progress lines of counts and seconds may come first. The stop is the last line and names the key. The line
    # before it is the closing progress line of the stage that stopped, which does not count the failed task.
    err_lines = captured.err.splitlines()
    assert err_lines[-1] == f"sealed stop: {key}"
    assert all(re.fullmatch(stage_lines, line) for line in err_lines[:-1])
    assert re.fullmatch(progress, err_lines[-2])
    assert not (out / "tables.json").exists()
    if futures_stop:
        assert not (out / "check.json").exists()
    else:
        assert (out / "check.json").exists()


def test_10_b_an_error_that_is_not_a_sealed_stop_is_exit_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # `quotes.quote_state` raises ValueError for a quote stamped after its instant. Nothing catches it as a normal
    # case: here a reader that raises it ends the run.
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("a quote is stamped after the instant it is asked for")

    pulls_dir = build_world(tmp_path / "pulls", quote_days={"BTCUSDT": ("2023-06-15",)})
    monkeypatch.setattr(quotes, "read_quote_day", refuse)
    out = tmp_path / "out"
    assert _run(pulls_dir, out) == 4
    captured = capsys.readouterr()
    # Progress lines of counts and seconds may come first. The error is the last line: the key and the error's type.
    err_lines = captured.err.splitlines()
    assert err_lines[-1] == f"error: {QUOTE_KEY}: ValueError"
    assert all(re.fullmatch(r"stage \w+: \d+ of \d+ files, \d+ s", line) for line in err_lines[:-1])
    # The failed task is not counted as done.
    assert re.fullmatch(r"stage futures: 0 of 1 files, \d+ s", err_lines[-2])
    assert not (out / "tables.json").exists()


# ---------------------------------------------------------------------------------------------------------------------
# 11. --resume
# ---------------------------------------------------------------------------------------------------------------------


def test_11_resume_gives_the_outputs_of_a_full_run(std: Std, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    partial = tmp_path / "partial"
    shutil.copytree(std.out, partial)
    # A run that stopped after stage 2 wrote some day files, and nothing after them.
    for name in ("check.json", "tables.json", "counts.json", "hourly.csv", "tables.md", "statement.md"):
        (partial / name).unlink()
    shutil.rmtree(partial / "spot")
    removed = partial / "days" / "2023-07-15" / "BTCUSDT.npz"
    removed.unlink()
    kept = sorted((partial / "days").rglob("*.npz"))
    assert len(kept) == 24
    stamps = {path: path.stat().st_mtime_ns for path in kept}

    # Without --resume the folder is refused.
    assert _run(std.pulls, partial) == 2
    assert _run(std.pulls, partial, "--resume") == 0
    for name in OUTPUT_NAMES:
        assert (partial / name).read_bytes() == (std.out / name).read_bytes(), name
    # A day file that existed was not computed again, the removed one was, and no temporary file is left.
    assert {path: path.stat().st_mtime_ns for path in kept} == stamps
    for path in sorted((std.out / "days").rglob("*.npz")):
        relative = path.relative_to(std.out)
        _same_day(cm1_costs.load_day(partial / relative), cm1_costs.load_day(path))
    for path in sorted((std.out / "spot").rglob("*.npz")):
        relative = path.relative_to(std.out)
        left = cm1_costs.load_spot(partial / relative)
        right = cm1_costs.load_spot(path)
        _same_part_b(left.part_b, right.part_b)
        assert left.counts == right.counts
        assert (left.estimates is None) == (right.estimates is None)
    assert not list(partial.rglob("*.tmp"))

    # A changed input that changes setup.json (another commit) is refused.
    other = tmp_path / "other-REVISION"
    other.write_text("f" * 40 + "\n", encoding="utf-8")
    monkeypatch.setattr(cm1_costs, "REVISION_FILE", other)
    assert _run(std.pulls, partial, "--resume") == 2


def test_11_b_resume_refuses_a_changed_manifest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pulls_dir = build_world(tmp_path / "pulls")
    out = tmp_path / "out"
    assert _run(pulls_dir, out) == 0
    capsys.readouterr()
    # One blank line is added to the manifest of the hourly pull. The pull still opens (a blank line is skipped), but
    # setup.json names the sha256 of the manifest, so the setup of the resume differs from the stored one.
    with (pulls_dir / "um-1h" / "manifest.jsonl").open("ab") as handle:
        handle.write(b"\n")
    assert _run(pulls_dir, out, "--resume") == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("bad input:")
    assert "setup.json" in captured.err


# ---------------------------------------------------------------------------------------------------------------------
# 12. Workers
# ---------------------------------------------------------------------------------------------------------------------


def test_12_the_result_does_not_depend_on_the_number_of_workers(std: Std, tmp_path: Path) -> None:
    out = tmp_path / "two"
    assert _run(std.pulls, out, "--workers", "2") == 0
    for name in ("tables.json", "counts.json", "hourly.csv", "tables.md", "statement.md"):
        assert (out / name).read_bytes() == (std.out / name).read_bytes(), name


# ---------------------------------------------------------------------------------------------------------------------
# 13. statement.md
# ---------------------------------------------------------------------------------------------------------------------


def test_13_statement_has_the_lines_of_the_form_and_no_other(std: Std) -> None:
    text = (std.out / "statement.md").read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.strip()]
    assert len(lines) == 12 + 20 + 4  # six buckets and ten coins, two sets each, then four closing lines
    tiers = ["2", "5", "10", "50 (clause C1)", "50 (clause C1)", "50 (clause C1)"]
    for index, name in enumerate(cm1_stats.BUCKET_NAMES):
        for offset, set_name in enumerate(("calm", "stressed")):
            line = lines[2 * index + offset]
            assert line.startswith(f"Ranks {name}, {set_name} hours: per-order cost at 1,000 USD median ")
            assert line.endswith(f"Charged today: {tiers[index]} bp. {SENTENCE}")
    for index, coin in enumerate(COINS):
        for offset, set_name in enumerate(("calm", "stressed")):
            line = lines[12 + 2 * index + offset]
            assert line.startswith(f"Coin {coin}, {set_name} hours: per-order cost at 1,000 USD median ")
            assert line.endswith(f"Charged today: {costs.COIN_SLIPPAGE_BPS[coin]} bp. {SENTENCE}")
    # Stressed hours on the calendar days: 2023-06-15 hour 3 is the only one, so 1. On the stressed days: 2023-08-17
    # hour 5 and 2023-10-23 hours 9 and 10, so 1 + 2 = 3 (the other three stressed days have no stressed hour among
    # the flags of the helper). The 20 hours at the start of the window and the 360 hours of 2024-03-16 to
    # 2024-03-30 lie on no sample day.
    assert lines[32:] == [
        "Stressed hours from the calendar days: 1.",
        "Stressed hours from the stressed days: 3.",
        "Calm hours of the stressed days that entered no set: 117.",
        "The full tables are in tables.md.",
    ]
    # The number of the second line is the count of stressed hours on the stressed days of the run, read from the
    # per-day counts of setup.json, and the calendar days hold the rest of the stressed set.
    by_day = _load(std.out, "setup.json")["stressedHoursByDay"]
    assert sum(by_day[day] for day in quotes.STRESSED_DAYS) == 3
    assert sum(by_day[day] for day in quotes.CALENDAR_DAYS) == 1
    # Bucket 1-10, calm: 3 symbols and 22 orders in the 1,000 USD group (22 calm blocks, one such order each), 3
    # symbols is below 5 so the per-order figures read too few. The hourly view enters 22 symbol-hours: 11 at 1.0 +
    # 50 = 51.0 (BTCUSDT), 7 at 52.0 (ADAUSDT), 4 at 53.0 (AAAUSDT). Position 0.5 x 21 = 10.5 lies between the
    # eleventh value (51.0) and the twelfth (52.0): 51.5. Position 0.9 x 21 = 18.9 lies between two values of 53.0.
    assert lines[0] == (
        "Ranks 1-10, calm hours: per-order cost at 1,000 USD median too few bp, p90 too few bp "
        f"(3 symbols, 22 orders). Hourly view median 51.500 bp, p90 53.000 bp. Charged today: 2 bp. {SENTENCE}"
    )
    # Stressed: BTCUSDT and ADAUSDT with three blocks each: 51.0 three times, 52.0 three times. Position 2.5 gives
    # 51.5, position 4.5 gives 52.0.
    assert lines[1] == (
        "Ranks 1-10, stressed hours: per-order cost at 1,000 USD median too few bp, p90 too few bp "
        f"(2 symbols, 6 orders). Hourly view median 51.500 bp, p90 52.000 bp. Charged today: 2 bp. {SENTENCE}"
    )
    # Bucket 11-25, calm: 4 blocks at 52.0 (ADAUSDT), 7 at 53.0 (AAAUSDT), 11 at 54.0 (BBBUSDT): position 10.5 lies
    # between 53.0 and 54.0 (53.5), position 18.9 between two values of 54.0.
    assert lines[2] == (
        "Ranks 11-25, calm hours: per-order cost at 1,000 USD median too few bp, p90 too few bp "
        f"(3 symbols, 22 orders). Hourly view median 53.500 bp, p90 54.000 bp. Charged today: 5 bp. {SENTENCE}"
    )
    # A bucket without a symbol: nothing to show. Ranks 26-50 is the third bucket, so its calm line is lines[4].
    assert lines[4] == (
        "Ranks 26-50, calm hours: per-order cost at 1,000 USD median too few bp, p90 too few bp "
        f"(0 symbols, 0 orders). Hourly view median n/a bp, p90 n/a bp. Charged today: 10 bp. {SENTENCE}"
    )
    # BTCUSDT, calm: 11 blocks at 51.0.
    assert lines[12 + 2 * COINS.index("BTCUSDT")] == (
        "Coin BTCUSDT, calm hours: per-order cost at 1,000 USD median too few bp, p90 too few bp "
        f"(1 symbols, 11 orders). Hourly view median 51.000 bp, p90 51.000 bp. Charged today: 1 bp. {SENTENCE}"
    )


# ---------------------------------------------------------------------------------------------------------------------
# 14. stdout and stderr
# ---------------------------------------------------------------------------------------------------------------------


def test_14_stdout_holds_paths_and_stderr_counts(std: Std, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "run"
    assert _run(std.pulls, out) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [str(out / name) for name in OUTPUT_NAMES]
    for name in OUTPUT_NAMES:
        assert (out / name).is_file()
    assert not re.search(r"\d bp", captured.err)
    assert captured.err.strip()
    assert all(line.startswith("stage ") for line in captured.err.splitlines())
    assert all(re.fullmatch(r"stage \w+: (done|\d+ of \d+ files), \d+ s", line) for line in captured.err.splitlines())


# ---------------------------------------------------------------------------------------------------------------------
# 15. tables.md
# ---------------------------------------------------------------------------------------------------------------------


def _blocks(text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if line.startswith("### "):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    return blocks


def test_15_every_table_has_its_heading_and_its_notes(std: Std) -> None:
    text = (std.out / "tables.md").read_text(encoding="utf-8")
    blocks = _blocks(text)
    # 17 row groups: Part A, Part B, the Part B counts and Part B2 each (68), the hourly view for 16 of them, Part
    # D for ten coins and one check table.
    assert len(blocks) == 68 + 16 + 10 + 1
    seen = {"Part A": 0, "Part B2": 0, "Part B counts": 0, "Part B": 0, "Hourly view": 0, "Part D": 0}
    for block in blocks:
        title = block[0][len("### ") :]
        body = [line for line in block[1:] if line.strip()]
        assert body[0] == SANDBOX_LINE
        table = [line for line in body if line.startswith("|")]
        notes = [line for line in body[1:] if not line.startswith("|")]
        assert body[1 : 1 + len(table)] == table
        header = [cell.strip() for cell in table[0].strip("|").split("|")]
        if title.startswith("Part A,"):
            kind, expected = "Part A", [NOTE_PART_A]
        elif title.startswith("Part B2,"):
            kind, expected = "Part B2", [NOTE_BIAS]
        elif title.startswith("Part B counts,"):
            kind, expected = "Part B counts", [NOTE_BIAS]
        elif title.startswith("Part B,"):
            kind, expected = "Part B", [NOTE_BIAS]
        elif title.startswith("Hourly view,"):
            kind, expected = "Hourly view", [NOTE_HOURLY]
        else:
            assert title.startswith("Part D,"), title
            kind, expected = "Part D", [NOTE_PART_D]
        seen[kind] += 1
        if "stressed" in header:
            expected = [*expected, NOTE_STRESSED]
        assert notes == expected, title
        # The column of the calendar-day figures stands beside the column of the stressed ones.
        if "stressed" in header:
            assert header[header.index("stressed") + 1] == "stressedCalendar"
    assert seen == {"Part A": 17, "Part B2": 17, "Part B counts": 17, "Part B": 17, "Hourly view": 16, "Part D": 11}
    # A value that is not a number reads n/a and a figure has three decimals.
    assert "| Half-spread p50 (bp) | 1.000 | 1.000 | 1.000 |" in text.splitlines()
    block = next(block for block in blocks if block[0] == "### Part A, Ranks 26-50")
    assert "| Half-spread p50 (bp) | n/a | n/a | n/a |" in block


# ---------------------------------------------------------------------------------------------------------------------
# 16. The median notional
# ---------------------------------------------------------------------------------------------------------------------


def test_16_median_notional_is_in_usd_not_a_tenth_of_it(std: Std) -> None:
    tables = _load(std.out, "tables.json")
    # Group 100 of bucket 1-10, calm: per block the orders A (100.00 USD, 10,000 cents), B (150.00 USD, 15,000
    # cents), E (100.02 USD) and F (99.98 USD). Over 22 blocks n = 88 and the median rank is (88 x 50 + 99) // 100 =
    # 44: the cumulative counts are 22 (9,998 cents), 44 (10,000 cents), so the median is 10,000 cents, 100.0 USD.
    # The quantile function of value counts would divide by 1,000 and read 10.0.
    group = tables["partB"]["rank:1-10"]["calm"]["100"]
    assert group["orders"] == 88
    assert group["medianNotionalUsd"] == 100.0
    assert group["medianNotionalUsd"] != 10.0
    assert group["shareWalked"] == 0.25  # one order of four, B, has two fills
    # Six blocks (n = 24, rank 12) and two blocks (n = 8, rank 4) give 100.0 as well.
    assert tables["partB"]["rank:1-10"]["stressed"]["100"]["medianNotionalUsd"] == 100.0
    assert tables["partB"]["rank:1-10"]["stressedCalendar"]["100"]["medianNotionalUsd"] == 100.0
    assert tables["partB"]["rank:1-10"]["calm"]["1000"]["medianNotionalUsd"] == 1005.0
    assert tables["partB"]["rank:1-10"]["calm"]["10000"]["medianNotionalUsd"] is None
    # Walks of group 100: B walks |75 - 100| / 100 x 10,000 = 2,500 bp, the other three orders 0.
    assert _levels(group["walk"]) == [0.0, 0.0, 2500.0, 2500.0]
    markdown = (std.out / "tables.md").read_text(encoding="utf-8")
    block = next(block for block in _blocks(markdown) if block[0] == "### Part B, Ranks 1-10")
    assert "| 100 USD: median notional (USD) | 100.000 | 100.000 | 100.000 |" in block
    # Effective cost of group 100 (B2): 0 (A), 2,000 (E), 2,000 (F), 2,500,000 (B) thousandths per block. Over 88
    # orders p50 has rank 44 (cumulative 22, 66: 2.0), p75 rank 66 (2.0), p90 rank 80 and p99 rank 88 (2,500.0).
    cost = tables["b2"]["rank:1-10"]["calm"]["100"]
    assert _levels(cost["cost"]) == [2.0, 2.0, 2500.0, 2500.0]
    assert cost["orders"] == {"inForce": 88, "noQuote": 0, "crossed": 0, "stale": 0}
    assert cost["symbols"] == 3
    assert cost["medianOfMedians"] == 2.0
    assert cost["tooFew"] is True  # three symbols


# ---------------------------------------------------------------------------------------------------------------------
# 17. counts.json
# ---------------------------------------------------------------------------------------------------------------------


def test_17_counts_json_layout_and_values(std: Std) -> None:
    text = (std.out / "counts.json").read_text(encoding="utf-8")
    counts = json.loads(text)
    # The keys stand in sorted order at every level, as the file writes them.
    assert list(counts) == ["partD", "rows", "schema"]
    assert counts["schema"] == cm1_costs.SCHEMA
    assert list(counts["partD"]) == list(COINS)
    # 6 rank rows and 10 coin rows, and no row for the unranked symbols.
    expected_rows = sorted([*(f"rank:{name}" for name in cm1_stats.BUCKET_NAMES), *(f"coin:{coin}" for coin in COINS)])
    assert len(expected_rows) == 16
    assert list(counts["rows"]) == expected_rows
    assert "unranked" not in counts["rows"]
    sets = ["calm", "stressed", "stressedCalendar"]
    for leaves in (*counts["rows"].values(), *counts["partD"].values()):
        assert list(leaves) == sets
    # One leaf per line: (10 coins + 16 rows) x 3 hour sets = 78 lines that open with a set name.
    leaf_lines = [line for line in text.splitlines() if line.startswith(tuple(f'"{name}":' for name in sets))]
    assert len(leaf_lines) == 78
    assert not list(std.out.rglob("*.tmp"))

    calm = counts["rows"]["rank:1-10"]["calm"]
    assert list(calm) == ["b2", "partA", "partB"]
    # The figures of test 4: half-spreads of 1,000, 2,000 and 3,000 thousandths in force 3,311, 2,107 and 1,204 times.
    assert calm["partA"]["halfSpread"] == {"values": [1000, 2000, 3000], "counts": [3311, 2107, 1204]}
    # Group 100, per calm block the orders F 99.98, A 100.00, E 100.02 and B 150.00 USD (9,998, 10,000, 10,002 and
    # 15,000 cents), 22 calm blocks. Costs as in test 16: A 0, E and F 2,000, B 2,500,000 thousandths, so 22, 44 and 22.
    assert calm["partB"]["100"]["notionalCents"] == {
        "values": [9998, 10000, 10002, 15000],
        "counts": [22, 22, 22, 22],
    }
    assert calm["b2"]["100"]["cost"] == {"values": [0, 2000, 2500000], "counts": [22, 44, 22]}


def test_18_compaction_does_not_change_a_figure(std: Std, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Merging value counts is exact, so compacting the pools after every second part gives the same bytes.
    monkeypatch.setattr(cm1_costs, "_COMPACT_AT", 2)
    out = tmp_path / "compact"
    assert _run(std.pulls, out) == 0
    for name in ("tables.json", "counts.json", "hourly.csv", "tables.md", "statement.md"):
        assert (out / name).read_bytes() == (std.out / name).read_bytes(), name
