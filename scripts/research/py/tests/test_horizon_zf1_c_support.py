"""Shared helpers of the Part C tests of horizon.zf1.dryrun and of the command `pattern` (the two print-pattern
fixtures, an independent reference of the generator's formula, small hand archives, constructed seed parts). No test
lives here.

THE PRINT-PATTERN FIXTURES follow one recipe (brief zf1-03 Part C, finding 4). Two perp markets (1 is `BTC`, 2 is
`ETH`) and a listed spot market with no print. Every day file holds, per perp market, 450 active minutes (minutes 0 to
449 of the UTC day). Each active minute holds one stretch of 81 prints, the first at second 10 of the minute and the
others 250 ms apart, so a stretch lasts 20 s and the next one starts 40 s after it ends (the brief asks for at least
20 s of stretch, prints at most 250 ms apart and at least 5 s between two stretches). The side of a print is drawn from
a seeded generator, independent of its class and of its time. The maker class and the taker class are Z (fee 0) or P
(fee 20) with probability 1/2 each, drawn independently of the side and of each other. Each print has its own taker
order (its id plus 700,000), so each print is one taker event. The maker account is `ACCOUNT + 1`, the taker account
`ACCOUNT + 2`.
The event clock is the block time, in microseconds. The `price`, `size` and `usdc_amount` columns are written with one
constant, since nothing may read them.

SIZES (computed from the recipe, not measured). One day file holds 450 x 81 = 36,450 prints per perp market, so 72,900
prints. 450 x 7 = 3,150 active minutes per market per week.
- The small fixture: `SPAN_FIRST` 2026-06-15, the day files 2026-06-14 to 2026-06-30 (17 files), 1,239,300 prints.
- The dense fixture: `SPAN_FIRST` 2026-03-30, the day files 2026-03-29 to 2026-06-30 (94 files), 6,852,600 prints.

BOTH FIXTURES are built once per process (`small` and `dense`, cached) in a temporary folder that is removed at exit.
The real density record of a fixture is the one `run density` writes on the same archive, with a spread record whose
every judged market-week holds 3,100 minutes, and a sets file equal to `RULE6_SETS` (taker `P` "200", whose hold in
rule 6 is 150 ms).
"""

from __future__ import annotations

import atexit
import contextlib
import copy
import datetime as dt
import io
import json
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import accumulate, data, density, dryrun, lock, run, run_pattern, skeleton
from tests.test_horizon_zf1_a0_support import FEE_P_TAKER, RULE6_SETS, write_sets
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, TYPES, make_config, micros, pr, write_files
from tests.test_horizon_zf1_a1b_support import D0, D1, D2, D3, FEE_P, FEE_Z, Fill, split
from tests.test_horizon_zf1_a2_support import argv_of, make_spread_record, spread_week, write_json
from tests.test_horizon_zf1_data import SCHEMA, day_ms, write_markets

ACTIVE_MINUTES = 450
STRETCH_PRINTS = 81
STEP_US = 250_000
STRETCH_START_US = 10_000_000
MARKETS = {1: ("BTC", "perp"), 2: ("ETH", "perp"), 3: ("BTC/USDC", "spot")}
PERP_IDS = (1, 2)
SMALL_SPAN = dt.date(2026, 6, 15)
DENSE_SPAN = dt.date(2026, 3, 30)
JUDGED_END = dt.date(2026, 6, 28)
SPREAD_MINUTES = 3_100
PRINTS_PER_FILE = len(PERP_IDS) * ACTIVE_MINUTES * STRETCH_PRINTS
MINUTES_PER_WEEK = 7 * ACTIVE_MINUTES

SMALL_NULL_SEEDS = {"N": (1,), "W": (27,)}
SMALL_PLANT_M = (21,)
SMALL_PLANT_T = (24,)
DENSE_NULL_SEEDS = {"N": (1,)}
DENSE_PLANT_M = (21, 22, 23)
DENSE_PLANT_T = (24, 25, 26)


# ---------------------------------------------------------------- the print-pattern archive


def _column(values: Any, name: str) -> pa.Array:
    return pa.array(values, type=SCHEMA.field(name).type)


def write_pattern_day(root: Path, day: dt.date, seed: int = 7) -> int:
    """Write the day file of `day` and return its print count."""
    start = day_ms(day) * 1000
    per_market = ACTIVE_MINUTES * STRETCH_PRINTS
    minute = np.repeat(np.arange(ACTIVE_MINUTES, dtype=np.int64), STRETCH_PRINTS)
    step = np.tile(np.arange(STRETCH_PRINTS, dtype=np.int64), ACTIVE_MINUTES)
    x_one = start + minute * 60_000_000 + STRETCH_START_US + step * STEP_US
    number = (day - dt.date(1970, 1, 1)).days
    parts: dict[str, list[np.ndarray]] = {name: [] for name in SCHEMA.names}
    for k in PERP_IDS:
        rng = np.random.default_rng([seed, number, k])
        side = np.where(rng.random(per_market) < 0.5, 1, -1).astype(np.int64)
        maker_fee = np.where(rng.random(per_market) < 0.5, FEE_Z, FEE_P).astype(np.int64)
        taker_fee = np.where(rng.random(per_market) < 0.5, FEE_Z, FEE_P_TAKER).astype(np.int64)
        ids = number * 10_000_000 + k * 1_000_000 + np.arange(per_market, dtype=np.int64)
        maker_ask = side > 0
        parts["id"].append(ids)
        parts["timestamp"].append(x_one // 1000)
        parts["market_id"].append(np.full(per_market, k, dtype=np.int16))
        parts["trade_type"].append(np.full(per_market, "trade", dtype=object))
        parts["is_maker_ask"].append(maker_ask)
        parts["ask_account_id"].append(ACCOUNT + np.where(maker_ask, 1, 2))
        parts["bid_account_id"].append(ACCOUNT + np.where(maker_ask, 2, 1))
        parts["ask_id"].append(np.where(maker_ask, ids + 800_000, ids + 700_000))
        parts["bid_id"].append(np.where(maker_ask, ids + 700_000, ids + 800_000))
        parts["maker_fee"].append(maker_fee)
        parts["taker_fee"].append(taker_fee)
        parts["transaction_time"].append(x_one)
        for constant in ("price", "size", "usdc_amount"):
            parts[constant].append(np.full(per_market, 111, dtype=np.int64))
    table = pa.table(
        {name: _column(np.concatenate(parts[name]), name) for name in SCHEMA.names},
        schema=SCHEMA,
    )
    root.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, root / f"date={day.isoformat()}.trades.parquet")
    return table.num_rows


@dataclass(frozen=True, eq=False)
class Pattern:
    """A print-pattern fixture: its archive, markets and sets files, its brackets, config, day list and the real density
    record (the `result` of its envelope) with the path and the sha256 of the envelope's file."""

    root: Path
    archive: Path
    markets: Path
    markets_sha: str
    sets: Path
    span_first: dt.date
    days: tuple[dt.date, ...]
    prints: int
    brackets: dict[str, Any]
    config: skeleton.SkeletonConfig
    types: dict[int, str]
    symbols: dict[int, str]
    real_path: Path
    real_sha: str
    real: dict[str, Any]


def pattern_brackets(span_first: dt.date) -> dict[str, Any]:
    """The bracket values of the fixtures as plain JSON, in the form `run_pattern.check_brackets` returns them."""
    return {
        "SPAN_FIRST": span_first.isoformat(),
        "EXCLUDED_MONTHS": [],
        "CLOCK_COLUMN": "transaction_time",
        "CLOCK_UNIT": "us",
        "MAKER_FEE_COLUMN": "maker_fee",
        "TAKER_FEE_COLUMN": "taker_fee",
        "FEE_SETS": copy.deepcopy(RULE6_SETS),
        "TAKER_EVENT_RULE": "order",
        "D_Z": 300_000,
        "D_P": {"200": 150_000},
        "REGISTERED_LEGS": ["M", "T"],
    }


def apply_brackets(
    patch: pytest.MonkeyPatch, brackets: Mapping[str, Any], *, none: Sequence[str] = (), **override: Any
) -> None:
    """Set every needed bracket of `lock` from the plain-JSON dict (a name in `none` is set to None, `override` replaces
    a value by the Python object given)."""
    values: dict[str, Any] = {
        "SPAN_FIRST": dt.date.fromisoformat(brackets["SPAN_FIRST"]),
        "EXCLUDED_MONTHS": tuple(brackets["EXCLUDED_MONTHS"]),
        "CLOCK_COLUMN": brackets["CLOCK_COLUMN"],
        "CLOCK_UNIT": brackets["CLOCK_UNIT"],
        "MAKER_FEE_COLUMN": brackets["MAKER_FEE_COLUMN"],
        "TAKER_FEE_COLUMN": brackets["TAKER_FEE_COLUMN"],
        "FEE_SETS": copy.deepcopy(brackets["FEE_SETS"]),
        "TAKER_EVENT_RULE": brackets["TAKER_EVENT_RULE"],
        "D_Z": brackets["D_Z"],
        "D_P": brackets["D_P"],
        "REGISTERED_LEGS": tuple(brackets["REGISTERED_LEGS"]),
    }
    values.update(override)
    for name in none:
        values[name] = None
    for name, value in values.items():
        patch.setattr(lock, name, value)


def _judged_mondays(span_first: dt.date) -> list[dt.date]:
    out = []
    monday = span_first
    while monday + dt.timedelta(days=6) <= JUDGED_END:
        out.append(monday)
        monday += dt.timedelta(days=7)
    return out


def _build(span_first: dt.date) -> Pattern:
    root = Path(tempfile.mkdtemp(prefix="zf1-c-"))
    atexit.register(shutil.rmtree, root, True)
    archive = root / "archive"
    days = skeleton.study_days(span_first)
    prints = sum(write_pattern_day(archive, day) for day in days)
    markets = write_markets(root / "markets.json", MARKETS)
    markets_sha = data.sha256_file(markets)
    sets = write_sets(root, RULE6_SETS)
    brackets = pattern_brackets(span_first)
    config = run_pattern.build_config(brackets)
    rows = [
        spread_week(market, monday.isoformat(), SPREAD_MINUTES, 10.0 + market, symbol=MARKETS[market][0])
        for monday in _judged_mondays(span_first)
        for market in PERP_IDS
    ]
    record = make_spread_record(
        markets_sha, rows, span_first=span_first.isoformat(), last_judged_sunday=JUDGED_END.isoformat()
    )
    spread_path = root / "spread.json"
    spread_sha = write_json(spread_path, record)
    out = root / "density.json"
    options = {
        "--archive-root": str(archive),
        "--markets": str(markets),
        "--sets": str(sets),
        "--span-first": span_first.isoformat(),
        "--clock-column": "transaction_time",
        "--clock-unit": "us",
        "--maker-fee-column": "maker_fee",
        "--taker-fee-column": "taker_fee",
        "--event-rule": "order",
        "--d-z-us": "300000",
        "--excluded-months": "NONE",
        "--spread-record": str(spread_path),
        "--spread-record-sha256": spread_sha,
        "--out": str(out),
    }
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as errors:
        code = run.main(argv_of("density", options))
    if code != 0:
        raise AssertionError(f"the fixture's density record was not written: {errors.getvalue()}")
    envelope = json.loads(out.read_text())
    types = data.market_types(data.read_markets(markets)[0])
    symbols = data.market_symbols(data.read_markets(markets)[0])
    return Pattern(
        root=root,
        archive=archive,
        markets=markets,
        markets_sha=markets_sha,
        sets=sets,
        span_first=span_first,
        days=tuple(days),
        prints=prints,
        brackets=brackets,
        config=config,
        types=types,
        symbols=symbols,
        real_path=out,
        real_sha=data.sha256_file(out),
        real=envelope["result"],
    )


@cache
def small() -> Pattern:
    return _build(SMALL_SPAN)


@cache
def dense() -> Pattern:
    return _build(DENSE_SPAN)


@cache
def shared_of(name: str) -> dryrun.SharedPass:
    """The shared pass of the fixture `name` (`"small"` or `"dense"`)."""
    fixture = small() if name == "small" else dense()
    return dryrun.shared_pass(fixture.archive, fixture.types, fixture.days, fixture.config)


def tasks_of(
    name: str,
    null_seeds: Mapping[str, Sequence[int]],
    plant_m: Sequence[int],
    plant_t: Sequence[int],
) -> list[dryrun.SeedTask]:
    fixture = small() if name == "small" else dense()
    return run_pattern.build_tasks(
        archive_root=fixture.archive,
        types=fixture.types,
        symbols=fixture.symbols,
        days=fixture.days,
        config=fixture.config,
        brackets=fixture.brackets,
        package_digest="p" * 64,
        markets_sha256=fixture.markets_sha,
        registered_legs=fixture.brackets["REGISTERED_LEGS"],
        shared=shared_of(name),
        real_eligible=density_eligible(fixture),
        null_seeds=null_seeds,
        plant_m_seeds=plant_m,
        plant_t_seeds=plant_t,
    )


def density_eligible(fixture: Pattern) -> frozenset[tuple[int, int]]:
    return density.eligible_market_weeks(fixture.real)


@cache
def small_tasks() -> tuple[dryrun.SeedTask, ...]:
    return tuple(tasks_of("small", SMALL_NULL_SEEDS, SMALL_PLANT_M, SMALL_PLANT_T))


@cache
def small_parts() -> tuple[dict[str, Any], ...]:
    """`run_seed` of the four tasks of the small fixture, in seed order (N null, W null, M plant, T plant)."""
    return tuple(dryrun.run_seed(task) for task in small_tasks())


# ---------------------------------------------------------------- an independent reference of the generator


def reference_latent(seed: int, setting: str, market: int, x: Sequence[int]) -> np.ndarray:
    """The latent value `L` of the prints of one market in `(x, id)` order, written from the lock's rule 11 item 2 with
    one draw at a time: no draw for the first print and for an equal `x`."""
    vol, _half = lock.DRY_SETTINGS[setting]
    vol *= 1 + market % lock.DRY_MARKET_MOD
    rng = np.random.default_rng([seed, market])
    latent = 0.0
    out = []
    previous = int(x[0])
    for value in x:
        dx = int(value) - previous
        if dx > 0:
            z = float(rng.standard_normal(1)[0])
            latent = latent + vol * np.sqrt(dx / 1_000_000) * z
        previous = int(value)
        out.append(latent)
    return np.array(out, dtype=np.float64)


def reference_prices(
    seed: int,
    setting: str,
    market: int,
    x: Sequence[int],
    side: Sequence[int],
    offset: Sequence[float] | None = None,
) -> np.ndarray:
    """The synthetic prices of one market in `(x, id)` order: `rint(SCALE x exp((L + P + s x HALF_k) / 10,000))`."""
    _vol, half = lock.DRY_SETTINGS[setting]
    half *= 1 + market % lock.DRY_MARKET_MOD
    latent = reference_latent(seed, setting, market, x)
    plant = np.zeros(len(latent)) if offset is None else np.array(offset, dtype=np.float64)
    signs = np.array(side, dtype=np.float64)
    return np.rint(lock.DRY_PRICE_SCALE * np.exp((latent + plant + signs * half) / 10_000))


# ---------------------------------------------------------------- small hand archives


HAND_DAYS = (D0, D1, D2, D3)
HAND_WEEK = (D1 - dt.date(1970, 1, 1)).days  # 2025-01-20 is a Monday


def write_hand(root: Path, fills: Sequence[Fill], days: Sequence[dt.date] = HAND_DAYS) -> None:
    """Write one day file per day of `days` from the fills. A day with no fill holds one print of the spot market 3
    only, so its file has no perp print (the generator sees an empty file)."""
    rows, _ = split(fills)
    for day in days:
        if not rows.get(day):
            rows[day] = [pr(day, 8_000_000 + (day - dt.date(1970, 1, 1)).days, micros(day, 12), market=3)]
    write_files(root, rows)


@dataclass(frozen=True, eq=False)
class HandRun:
    generator: dryrun.Generator
    files: list[tuple[dt.date, dryrun.FilePrints, np.ndarray]]
    units: list[dict[str, np.ndarray]]

    def prices(self) -> dict[tuple[int, int], float]:
        """`{(market, id): synthetic price}` of every print handed on."""
        out: dict[tuple[int, int], float] = {}
        for _day, rows, values in self.files:
            for market, id_, value in zip(rows.market.tolist(), rows.id.tolist(), values.tolist(), strict=True):
                assert (market, id_) not in out
                out[(market, id_)] = value
        return out


def run_hand(
    root: Path,
    tmp_path: Path,
    *,
    seed: int = 1,
    setting: str = "N",
    plants: dryrun.PlantSpec | None = None,
    perp_ids: Sequence[int] = (1, 2),
    types: Mapping[int, str] = TYPES,
    days: Sequence[dt.date] = HAND_DAYS,
) -> HandRun:
    """A walk of the hand archive with a `Generator`. `units` holds, per window, the `x` and `side` of the units of both
    legs as the skeleton built them (so a test reads the sign of a unit)."""
    files: list[tuple[dt.date, dryrun.FilePrints, np.ndarray]] = []

    def sink(day: dt.date, rows: dryrun.FilePrints, values: np.ndarray) -> None:
        files.append((day, rows, values.copy()))

    generator = dryrun.Generator(seed, setting, perp_ids=perp_ids, plants=plants, sink=sink)
    units: list[dict[str, np.ndarray]] = []

    def visit(window: skeleton.Window) -> None:
        units.append(
            {
                "m_x": window.m_units.x.copy(),
                "m_side": window.m_units.side.copy(),
                "t_x": window.t_units.x.copy(),
                "t_side": window.t_units.side.copy(),
            }
        )
        generator(window)

    skeleton.walk(root, types, list(days), make_config(tmp_path), visit)
    generator.finish()
    return HandRun(generator, files, units)


# ---------------------------------------------------------------- constructed seed parts (item 8 of the record)


def make_part(
    seed: int,
    setting: str,
    plant: str | None,
    *,
    legs: Mapping[str, Mapping[str, Any]],
    bes_h: float | None = None,
    ratios: Sequence[float] = (1.0,),
) -> dict[str, Any]:
    """A seed part with the keys `build_result` reads. `legs` maps a leg to `verdict`, `excludes_zero`, `sd` and `h`."""
    part: dict[str, Any] = {
        "seed": seed,
        "setting": setting,
        "plant": plant,
        "spread": {"ratios": list(ratios)},
        "legs": {leg: dict(figures) for leg, figures in legs.items()},
    }
    if plant is not None:
        part["bes"] = {"h": bes_h, "n": 12, "reason": None}
    return part


def leg_figures(
    verdict: str = "CANNOT BE DECIDED", excludes_zero: bool = False, sd: float = 1.0, h: float = 0.0
) -> dict:
    return {"verdict": verdict, "excludes_zero": excludes_zero, "sd": sd, "h": h}


class CountsStub:
    """What `PassResult.skeleton_counts` is for a test: only `as_dict`."""

    def __init__(self, counts: Mapping[str, Any]) -> None:
        self._counts = dict(counts)

    def as_dict(self) -> dict[str, Any]:
        return dict(self._counts)


def stub_pass_result(tally: accumulate.Tally, counts: Mapping[str, Any]) -> accumulate.PassResult:
    return accumulate.PassResult(
        tally=tally,
        sums=None,
        clipped=None,
        outside_eligible=None,
        jumps=None,
        skeleton_counts=CountsStub(counts),  # type: ignore[arg-type]
        complete=True,
    )
