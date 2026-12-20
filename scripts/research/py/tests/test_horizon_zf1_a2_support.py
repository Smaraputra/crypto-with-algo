"""Shared helpers of the Part A2 tests of horizon.zf1.density and of the commands `density` and `share` (hand-built
tallies and records, print chains with known coverage, a spread record writer, the command fixture). No test lives here.

THE CHAIN. `chain(day, market, first_id, n, t0)` writes `n` prints of one market 100 ms apart from `t0`, the sides
alternating +1, -1, +1, ... (print k at `t0 + k x 100 ms`, side +1 for an even k). For every unit of either leg the
reference at `+1 s` is defined, and the reference at `-300 ms` is defined from print k = 4 on (the prints before the
reference clock of print 3 are print 0 alone, one side only), so the chain has `n - 4` covered prints out of `n`: 16 of
20 (exactly 4/5) and 12 of 16 (exactly 3/4). The fee class of a print comes from `maker(k)` and `taker(k)`; with none
given it is class OTHER on both sides, so the chain enters no cell. With `maker_pattern` and `taker_pattern`, 20 prints:
- leg M: prints 0 to 7 class Z, 8 to 15 class P, 16 to 19 class OTHER. One cell (one minute) with 8 Z and 8 P units,
  `w = 8 x 8 / 16 = 4.0`.
- leg T: every print is its own event (distinct clocks). Events 0 to 3 are class OTHER, 4 to 9 and 16 to 19 class Z
  (10 events, the reference at -300 ms is defined from event 4 on), 10 to 15 class P (6 events, the reference at -140 ms
  is defined from event 3 on). One cell with 10 Z and 6 P units, `w = 10 x 6 / 16 = 3.75`.
Both weights are exactly representable, so a sum of them is exact in every order.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import accumulate, data, density, fields, run
from tests.test_horizon_zf1_a0_support import DEFAULT_SETS, FEE_P_TAKER, RULE6_SETS, write_sets
from tests.test_horizon_zf1_a1_skeleton_support import day_number, micros, pr, write_files
from tests.test_horizon_zf1_a1b_support import FEE_P, FEE_Z, Fill, fill, split
from tests.test_horizon_zf1_data import write_markets

SPAN = dt.date(2025, 1, 20)  # a Monday
WEEK = day_number(SPAN)
COUNTS: dict[str, Any] = {"files_read": 1}


def iso_week(index: int) -> str:
    """The ISO date of the Monday `index` weeks after `WEEK`."""
    return (fields.EPOCH + dt.timedelta(days=WEEK + 7 * index)).isoformat()


def make_parameters(**override: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "span_first": SPAN,
        "excluded_months": (),
        "days": [SPAN - dt.timedelta(days=1), dt.date(2026, 6, 30)],
        "event_rule": "order",
        "d_z_us": 300_000,
        "d_p_by_fee": {"20": 140_000},
        "clock_column": "transaction_time",
        "clock_unit": "us",
        "maker_fee_column": "maker_fee",
        "taker_fee_column": "taker_fee",
        "sets": fields.parse_sets(DEFAULT_SETS),
        "sets_sha256": "a" * 64,
        "markets_sha256": "b" * 64,
        "spread_record_sha256": "c" * 64,
        "package_digest": "d" * 64,
    }
    args.update(override)
    return density.build_parameters(**args)


# ---------------------------------------------------------------- tallies and records built by hand


def make_tally(rows: Sequence[dict[str, Any]], scope: str = "perp") -> accumulate.Tally:
    """A `Tally` from rows `{"week", "market", "judged", "covered"}` (the legs hold zeros)."""
    size = len(rows)

    def leg() -> accumulate.LegTally:
        zeros = np.zeros(size, dtype=np.int64)
        return accumulate.LegTally(
            n_def_a=zeros,
            n_def_b=zeros.copy(),
            n_undef_a=zeros.copy(),
            n_undef_b=zeros.copy(),
            cells=zeros.copy(),
            units_by_class=np.zeros((size, len(fields.CLASS_LABELS)), dtype=np.int64),
            w_sum=np.zeros(size, dtype=np.float64),
        )

    return accumulate.Tally(
        week=np.array([r["week"] for r in rows], dtype=np.int64),
        market=np.array([r["market"] for r in rows], dtype=np.int64),
        judged_prints=np.array([r.get("judged", 0) for r in rows], dtype=np.int64),
        covered=np.array([r.get("covered", 0) for r in rows], dtype=np.int64),
        market_scope=scope,
        legs={"M": leg(), "T": leg()},
    )


def units(
    *, z: int = 0, p: int = 0, plus: int = 0, adv: int = 0, other: int = 0, null_before_span: int = 0
) -> dict[str, int]:
    """A `units_by_class` dict with every class label, zeros included."""
    return {
        "Z": z,
        "P": p,
        "PLUS": plus,
        "ADV": adv,
        "OTHER": other,
        "NULL_BEFORE_SPAN": null_before_span,
    }


def assert_native(value: Any) -> None:
    """Every key a str and every value a Python str, int, float, bool or None, in dicts and lists only (no numpy type,
    no tuple, no set): what `json.dump` writes and `json.load` reads back with the same types."""
    if isinstance(value, dict):
        for key, inner in value.items():
            assert type(key) is str, type(key)
            assert_native(inner)
    elif isinstance(value, list):
        for inner in value:
            assert_native(inner)
    else:
        assert type(value) in (str, int, float, bool, type(None)), type(value)


def leg_entry(
    cells: int = 0,
    w: float = 0.0,
    *,
    n_def_z: int = 0,
    n_def_p: int = 0,
    n_undef_z: int = 0,
    n_undef_p: int = 0,
    other: int = 0,
) -> dict[str, Any]:
    """One leg of an entry of the density record, with `units_by_class` consistent with the counts."""
    units = dict.fromkeys(fields.CLASS_LABELS, 0)
    units["Z"] = n_def_z + n_undef_z
    units["P"] = n_def_p + n_undef_p
    units["OTHER"] = other
    return {
        "n_def_z": n_def_z,
        "n_def_p": n_def_p,
        "n_undef_z": n_undef_z,
        "n_undef_p": n_undef_p,
        "cells": cells,
        "units_by_class": units,
        "W": float(w),
    }


def cell_leg(cells: int, w: float) -> dict[str, Any]:
    """A leg with `cells` usable cells of one Z and one P unit each, and the weight `w`."""
    return leg_entry(cells, w, n_def_z=cells, n_def_p=cells)


def make_entry(
    market: int,
    symbol: str,
    week: int,
    *,
    eligible: bool = True,
    m: dict[str, Any] | None = None,
    t: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "market_id": market,
        "symbol": symbol,
        "week_start": iso_week(week),
        "judged_prints": 100,
        "covered": 100,
        "coverage_ok": True,
        "spread_minutes": 500 if eligible else None,
        "eligible": eligible,
        "legs": {"M": m if m is not None else leg_entry(), "T": t if t is not None else leg_entry()},
    }


def make_record(entries: list[dict[str, Any]], *, perp: Sequence[tuple[int, str]] | None = None) -> dict[str, Any]:
    pairs = sorted({(e["market_id"], e["symbol"]) for e in entries}) if perp is None else list(perp)
    return {
        "parameters": make_parameters(),
        "perp_markets": [[market, symbol] for market, symbol in pairs],
        "eligible_count": sum(1 for e in entries if e["eligible"]),
        "spread_without_prints": 0,
        "skeleton_counts": dict(COUNTS),
        "entries": entries,
    }


# ---------------------------------------------------------------- print chains


def maker_pattern(k: int) -> int:
    return FEE_Z if k < 8 else FEE_P if k < 16 else 99


def taker_pattern(k: int) -> int:
    return 99 if k < 4 else FEE_Z if k < 10 else FEE_P if k < 16 else FEE_Z


def rule6_taker_pattern(k: int) -> int:
    """`taker_pattern` of the command fixture, whose sets are `RULE6_SETS`: class P is the taker fee value 200."""
    return FEE_P_TAKER if taker_pattern(k) == FEE_P else taker_pattern(k)


def chain(
    day: dt.date,
    market: int,
    first_id: int,
    n: int,
    t0: int,
    *,
    maker: Callable[[int], int] | None = None,
    taker: Callable[[int], int] | None = None,
) -> list[Fill]:
    out: list[Fill] = []
    for k in range(n):
        kw: dict[str, Any] = {"market": market, "side": 1 if k % 2 == 0 else -1}
        if maker is not None:
            kw["maker_fee"] = maker(k)
        if taker is not None:
            kw["taker_fee"] = taker(k)
        out.append(fill(day, first_id + k, t0 + k * 100_000, 10_000 + k, **kw))
    return out


# ---------------------------------------------------------------- the command fixture

CMD_SPAN = dt.date(2026, 6, 22)  # a Monday: the day list of the study is 2026-06-21 to 2026-06-30
CMD_WEEK = day_number(CMD_SPAN)
CMD_DAY = dt.date(2026, 6, 23)
CMD_DAYS = [dt.date(2026, 6, 21) + dt.timedelta(days=i) for i in range(10)]
MARKET_ENTRIES = {1: ("BTC", "perp"), 2: ("ETH", "perp"), 3: ("BTC/USDC", "spot"), 4: ("ETH/USDC", "spot")}


def command_fills() -> list[Fill]:
    """On 2026-06-23: a chain of 20 prints in perp market 1 (the patterns above, 16 of 20 covered), 16 in perp market 2
    (12 of 16), 20 in spot market 3 and 20 in market 77 that the markets file does not list. Every other day holds one
    print of spot market 4, so no day file is empty and no perp market has a print there."""
    t0 = micros(CMD_DAY, 12)
    fills = [
        *chain(CMD_DAY, 1, 1_000, 20, t0, maker=maker_pattern, taker=rule6_taker_pattern),
        *chain(CMD_DAY, 2, 2_000, 16, t0),
        *chain(CMD_DAY, 3, 3_000, 20, t0),
        *chain(CMD_DAY, 77, 7_000, 20, t0),
    ]
    fills += [
        fill(day, 5_000_000 + day_number(day), micros(day, 12), 10_000, market=4) for day in CMD_DAYS if day != CMD_DAY
    ]
    return fills


@dataclass(frozen=True)
class Fixture:
    root: Path
    archive: Path
    markets: Path
    markets_sha: str
    sets: Path


def command_fixture(tmp_path: Path, *, null_id_in_spot: bool = False) -> Fixture:
    """The archive of `command_fills`, a markets file and a sets file. With `null_id_in_spot` a trade row of spot market
    3 has a null id, a required-field stop of the scope `"other"` only (the perp pass never reads it)."""
    archive = tmp_path / "archive"
    rows, _ = split(command_fills())
    if null_id_in_spot:
        rows[CMD_DAY].append(pr(CMD_DAY, 123, micros(CMD_DAY, 13), market=3, id=None))
    write_files(archive, rows)
    markets = write_markets(tmp_path / "markets.json", MARKET_ENTRIES)
    return Fixture(tmp_path, archive, markets, data.sha256_file(markets), write_sets(tmp_path, RULE6_SETS))


# ---------------------------------------------------------------- the spread record


def spread_week(
    market: int, week_start: str, minutes: Any, s_kv: Any, *, judged: Any = True, symbol: str = ""
) -> dict[str, Any]:
    """One `market_weeks` row of the spread record (`S_star_kv` is derived from `S_kv`, null with it)."""
    return {
        "market_id": market,
        "symbol": symbol,
        "week_start": week_start,
        "minutes": minutes,
        "S_kv": s_kv,
        "judged_week": judged,
        "S_star_kv": None if s_kv is None else s_kv * 0.77,
    }


def command_spread_rows(scale: float = 1.0) -> list[dict[str, Any]]:
    """Six rows. The spreads are products of `31.41592653589793` and long decimals, so no one of them equals a count of
    minutes, a count of rows or a weight (the weights of the fixture are 4.0, 3.75, 1.5 and 0.0), whatever `scale`. Of
    them the density reader keeps three: (1, week 2026-06-22) with 9,001 minutes, (2, week 2026-06-22) with 8,002 and
    (2, week 2026-06-29) with 777. The others are not a judged week or have no spread."""
    base = 31.41592653589793 * scale
    return [
        spread_week(1, "2026-06-22", 9_001, base),
        spread_week(2, "2026-06-22", 8_002, base * 1.1234567),
        spread_week(1, "2026-06-15", 9_003, base * 0.7654321, judged=False),
        spread_week(2, "2026-06-15", 400, None, judged=False),
        spread_week(1, "2026-06-29", 120, None),
        spread_week(2, "2026-06-29", 777, base * 1.3579246),
    ]


def make_spread_record(
    markets_sha: str,
    rows: list[dict[str, Any]],
    *,
    scale: float = 1.0,
    span_first: str = "2026-06-22",
    last_judged_sunday: str = "2026-06-28",
    excluded_months: Sequence[str] = (),
    spread_min_minutes: Any = 500,
    **top: Any,
) -> dict[str, Any]:
    """A spread record with the layout of `spread.build_spread_record`. `top` replaces a top-level field (the counts
    derived from the spreads, for example)."""
    record: dict[str, Any] = {
        "record": "horizon-zf1 spread record",
        "arguments": {
            "span_first": span_first,
            "first_day": "2026-06-21",
            "last_day": "2026-06-30",
            "last_judged_sunday": last_judged_sunday,
            "excluded_months": list(excluded_months),
            "manifest_sha256": "e" * 64,
            "manifest_file": "manifest.jsonl",
            "markets_file": "markets.json",
            "spread_min_minutes": spread_min_minutes,
        },
        "fold_manifest_sha256": "e" * 64,
        "markets_sha256": markets_sha,
        "S_ref": 17.17171717171717 * scale,
        "SHARE": 0.10 / (17.17171717171717 * scale),
        "S_ref_market_weeks": 3,
        "market_weeks_at_floor_judged": 0,
        "market_weeks_at_cap_judged": 0,
        "market_weeks_at_floor_all": 0,
        "market_weeks_at_cap_all": 0,
        "market_weeks": rows,
    }
    record.update(top)
    return record


def spread_values(record: dict[str, Any]) -> set[float]:
    """Every spread value of a spread record: the `S_kv` and `S_star_kv` of its rows, `S_ref` and `SHARE`."""
    values = {record["S_ref"], record["SHARE"]}
    for row in record["market_weeks"]:
        for name in ("S_kv", "S_star_kv"):
            if row[name] is not None:
                values.add(row[name])
    return values


def write_json(path: Path, payload: Any) -> str:
    """Write a JSON file and return the sha256 of its bytes."""
    raw = json.dumps(payload, sort_keys=True).encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def floats_of(value: Any) -> list[float]:
    """Every float of a JSON value, at any depth."""
    if isinstance(value, float):
        return [value]
    if isinstance(value, dict):
        return [f for inner in value.values() for f in floats_of(inner)]
    if isinstance(value, list):
        return [f for inner in value for f in floats_of(inner)]
    return []


# ---------------------------------------------------------------- the command line


def density_options(fix: Fixture, spread_path: Path, spread_sha: str, out: Path) -> dict[str, str]:
    """Every option of `density`, in the order of the command line (a test drops or adds one)."""
    return {
        "--archive-root": str(fix.archive),
        "--markets": str(fix.markets),
        "--sets": str(fix.sets),
        "--span-first": CMD_SPAN.isoformat(),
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


def argv_of(command: str, options: dict[str, str]) -> list[str]:
    return [command, *(word for pair in options.items() for word in pair)]


def run_cli(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    code = run.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def assert_path_and_hash_only(stdout: str, out: Path) -> None:
    lines = stdout.splitlines()
    assert len(lines) == 1
    path, digest = lines[0].split("\t")
    assert path == str(out)
    assert digest == hashlib.sha256(out.read_bytes()).hexdigest()


def run_density(
    capsys: pytest.CaptureFixture[str],
    fix: Fixture,
    name: str,
    *,
    scale: float = 1.0,
    **top: Any,
) -> tuple[dict[str, Any], Path, str, dict[str, Any]]:
    """Write a spread record (`scale` and `top` as in `make_spread_record`) and run `density`. Returns the envelope, its
    path, its sha256 and the spread record."""
    record = make_spread_record(fix.markets_sha, command_spread_rows(scale), scale=scale, **top)
    spread_path = fix.root / f"spread_{name}.json"
    spread_sha = write_json(spread_path, record)
    out = fix.root / f"density_{name}.json"
    code, stdout, stderr = run_cli(capsys, argv_of("density", density_options(fix, spread_path, spread_sha, out)))
    assert (code, stderr) == (0, "")
    assert_path_and_hash_only(stdout, out)
    return json.loads(out.read_text()), out, stdout.split("\t")[1].strip(), record
