"""Tests for sandbox.checks.missing_bar_count: the count of sale days of the day book (build brief 35, Part A).

Every array, frame and pull tree here is synthetic and lives in memory or under `tmp_path`. No real pull, export or data
folder is read, and no test asserts any count of the real data. Random generators use `default_rng([35_000, i])` with
`i >= 1`, and no seed of a study, a calibration or a scan is used.
"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import re
import stat
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, book
from sandbox.checks import missing_bar_count as mbc
from sandbox.x1_universe import REQUIRED_COINS, UniverseData, universe_from_frames

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
D0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
HEX_A = "a" * 64
HEX_B = "b" * 64
BAND_NAMES = tuple(name for name, _limit in mbc.BANDS)


# ---------------------------------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------------------------------


def grid(n: int, start: int = D0) -> np.ndarray:
    """n consecutive UTC day opens in milliseconds from `start`."""
    return start + np.arange(n, dtype=np.int64) * DAY_MS


def arrays(
    t_len: int, bar_days: list[Iterable[int]], extra_present: list[Iterable[int]] | None = None
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[str]]:
    """(bar, present, rank, days, symbols) for coins whose bar days are given. `present` is bar plus the extra days."""
    n = len(bar_days)
    bar = np.zeros((t_len, n), dtype=np.bool_)
    present = np.zeros((t_len, n), dtype=np.bool_)
    for j, days in enumerate(bar_days):
        for d in days:
            bar[d, j] = True
            present[d, j] = True
    for j, days in enumerate(extra_present or [() for _ in range(n)]):
        for d in days:
            present[d, j] = True
    rank = np.full((t_len, n), np.nan)
    return bar, present, rank, grid(t_len), [f"C{j:02d}" for j in range(n)]


def total(rows: list[mbc.CountRow], band: str = "all") -> dict[str, int]:
    """The values of the total row (symbol ALL, year ALL) of a band."""
    found = [r for r in rows if r.symbol == "ALL" and r.year == "ALL" and r.band == band]
    assert len(found) == 1
    return dict(found[0].values)


def coin_row(rows: list[mbc.CountRow], symbol: str, band: str = "all") -> dict[str, int]:
    found = [r for r in rows if r.symbol == symbol and r.year == "ALL" and r.band == band]
    assert len(found) == 1
    return dict(found[0].values)


def year_row(rows: list[mbc.CountRow], year: int, band: str = "all") -> dict[str, int]:
    found = [r for r in rows if r.symbol == "ALL" and r.year == year and r.band == band]
    assert len(found) == 1
    return dict(found[0].values)


def day_frame(days_with_bar: Iterable[int], flat_days: Iterable[int] = (), start: int = D0) -> pd.DataFrame:
    """A daily frame with a real bar on each day of `days_with_bar` and a flat zero-volume row on each `flat_days`."""
    flat = set(flat_days)
    rows = []
    for d in sorted(set(days_with_bar) | flat):
        t = start + d * DAY_MS
        if d in flat:
            rows.append((t, 10.0, 10.0, 10.0, 10.0, 0.0, 0.0))
        else:
            rows.append((t, 10.0, 11.0, 9.0, 10.5, 100.0, 1050.0))
    frame = pd.DataFrame(rows, columns=["openTime", "open", "high", "low", "close", "volume", "quoteVolume"])
    return frame.astype({"openTime": "int64"})


def synthetic_universe() -> tuple[UniverseData, dict[str, pd.DataFrame]]:
    """Four coins on 60 days: a full one, one with a hole of 10 days, one that stops, one with a flat row."""
    frames = {
        "AAAUSDT": day_frame(range(60)),
        "BBBUSDT": day_frame([*range(20), *range(30, 60)]),
        "CCCUSDT": day_frame(range(45)),
        "DDDUSDT": day_frame([d for d in range(60) if d != 10], flat_days=[10]),
    }
    universe = universe_from_frames(frames, {}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    return universe, frames


def source_tree() -> ast.Module:
    return ast.parse(Path(mbc.__file__).read_text(encoding="utf-8"))


def identifier_names(tree: ast.AST) -> set[str]:
    """Every identifier of a tree: names, attributes, keyword and argument names, definitions and import aliases."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.FunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.alias):
            names.add(node.name.split(".")[-1])
            if node.asname:
                names.add(node.asname)
    return names


# ---------------------------------------------------------------------------------------------------------------------
# 1 to 10: the count on arrays
# ---------------------------------------------------------------------------------------------------------------------


def test_a_hole_inside_a_life_is_one_inside_sale_day_on_the_day_before_the_hole() -> None:
    bar, present, rank, days, symbols = arrays(10, [[0, 1, 2, 5, 6, 7, 8, 9]])
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    v = total(rows)
    assert v["saleDays"] == 1
    assert v["insideDays"] == 1
    assert v["finalDays"] == 0
    assert v["hole2to3"] == 1
    assert v["holeAbsent"] == 1
    assert v["coinDaysWithBar"] == 8


def test_a_coin_that_stops_is_one_final_sale_day() -> None:
    bar, present, rank, days, symbols = arrays(10, [[0, 1, 2, 3, 4]])
    v = total(mbc.count_from_arrays(bar, present, rank, days, symbols))
    assert v["finalDays"] == 1
    assert v["insideDays"] == 0
    assert v["saleDays"] == 1


def test_the_last_day_of_the_panel_is_never_a_sale_day() -> None:
    bar, present, rank, days, symbols = arrays(10, [list(range(10)), [0, 1, 2, 3, 4, 8, 9]])
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    assert coin_row(rows, "C00")["saleDays"] == 0
    assert coin_row(rows, "C01")["saleDays"] == 1


def test_the_hole_buckets_1_2_3_4_7_8() -> None:
    t_len = 12
    holes = [1, 2, 3, 4, 7, 8]
    coins = []
    for h in holes:
        # bars on days 0 and 1, the hole starts on day 2, bars from the day after the hole through the last day
        coins.append([0, 1, *range(2 + h, t_len)])
    bar, present, rank, days, symbols = arrays(t_len, coins)
    v = total(mbc.count_from_arrays(bar, present, rank, days, symbols))
    assert v["saleDays"] == 6
    assert v["finalDays"] == 0
    assert (v["hole1"], v["hole2to3"], v["hole4to7"], v["holeOver7"]) == (1, 2, 2, 1)
    with pytest.raises(mbc.CountError):
        mbc.bucket_of(0)
    assert [mbc.bucket_of(n) for n in (1, 2, 3, 4, 7, 8, 400)] == ["1", "2-3", "2-3", "4-7", "4-7", "gt7", "gt7"]


def test_flat_rows_are_told_from_absent_rows() -> None:
    coins = [[0, 1, 2, 5, 6, 7, 8, 9]] * 3
    extra = [[3, 4], [], [3]]
    bar, present, rank, days, symbols = arrays(10, coins, extra)
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    assert coin_row(rows, "C00")["holeFlat"] == 1
    assert coin_row(rows, "C01")["holeAbsent"] == 1
    assert coin_row(rows, "C02")["holeMixed"] == 1
    v = total(rows)
    assert (v["holeFlat"], v["holeAbsent"], v["holeMixed"], v["insideDays"]) == (1, 1, 1, 3)


def test_a_bar_day_that_is_not_present_is_refused() -> None:
    bar, present, rank, days, symbols = arrays(10, [[0, 1, 2, 3]])
    present[3, 0] = False
    with pytest.raises(mbc.CountError):
        mbc.count_from_arrays(bar, present, rank, days, symbols)


def test_years_split_by_the_year_of_the_sale_day() -> None:
    start = int(np.datetime64("2021-12-28").astype("datetime64[ms]").astype(np.int64))
    bar, present, rank, _days, symbols = arrays(12, [[0, 1, 2, *range(7, 12)]])
    days = grid(12, start)
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    # bars on 28, 29 and 30 December, a hole from 31 December to 3 January, bars again from 4 January
    assert year_row(rows, 2021)["saleDays"] == 1
    assert year_row(rows, 2022)["saleDays"] == 0
    assert year_row(rows, 2021)["hole4to7"] == 1
    assert sum(year_row(rows, y)["saleDays"] for y in (2021, 2022)) == total(rows)["saleDays"]
    assert sum(year_row(rows, y)["coinDaysWithBar"] for y in (2021, 2022)) == total(rows)["coinDaysWithBar"]


def test_bands_use_the_decision_rank_and_nan_is_outside() -> None:
    coins = [[0, 1, 2, 3, 6, 7, 8, 9, 10, 11]] * 5
    bar, present, rank, days, symbols = arrays(12, coins)
    for j, value in enumerate([10.0, 40.0, 80.0, 150.0, np.nan]):
        rank[:, j] = value
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    sales = {band: total(rows, band)["saleDays"] for band in BAND_NAMES}
    assert sales == {"all": 5, "u30": 1, "u50": 2, "u100": 3}
    bar_days = {band: total(rows, band)["coinDaysWithBar"] for band in BAND_NAMES}
    assert bar_days == {"all": 50, "u30": 10, "u50": 20, "u100": 30}
    for column in mbc.VALUE_COLUMNS:
        values = [total(rows, band)[column] for band in ("u30", "u50", "u100", "all")]
        assert values == sorted(values)


def test_a_rank_equal_to_a_band_limit_is_inside_the_band() -> None:
    coins = [[0, 1, 2, 3, 6, 7, 8, 9, 10, 11]] * 3
    bar, present, rank, days, symbols = arrays(12, coins)
    for j, value in enumerate([30.0, 50.0, 100.0]):
        rank[:, j] = value
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    sales = {band: total(rows, band)["saleDays"] for band in BAND_NAMES}
    assert sales == {"all": 3, "u30": 1, "u50": 2, "u100": 3}
    assert coin_row(rows, "C00", "u30")["saleDays"] == 1
    assert coin_row(rows, "C01", "u30")["saleDays"] == 0
    assert coin_row(rows, "C02", "u100")["coinDaysWithBar"] == 10


def test_a_coin_that_stops_with_flat_rows_after_its_last_bar_is_final() -> None:
    # the file goes on with flat rows (present, no bar) to the end of the panel: no later BAR, so the sale is FINAL
    bar, present, rank, days, symbols = arrays(10, [[0, 1, 2, 3, 4]], [[5, 6, 7, 8, 9]])
    v = total(mbc.count_from_arrays(bar, present, rank, days, symbols))
    assert (v["saleDays"], v["finalDays"], v["insideDays"]) == (1, 1, 0)
    assert (v["holeAbsent"], v["holeFlat"], v["holeMixed"]) == (0, 0, 0)


def test_the_year_is_that_of_a_sale_day_on_the_last_day_of_a_year() -> None:
    start = int(np.datetime64("2021-12-28").astype("datetime64[ms]").astype(np.int64))
    bar, present, rank, _days, symbols = arrays(12, [[0, 1, 2, 3, *range(7, 12)]])
    rows = mbc.count_from_arrays(bar, present, rank, grid(12, start), symbols)
    # bars from 28 to 31 December, a hole from 1 to 3 January: the sale day is 31 December 2021
    assert year_row(rows, 2021)["saleDays"] == 1
    assert year_row(rows, 2022)["saleDays"] == 0
    assert year_row(rows, 2021)["hole2to3"] == 1


def random_arrays(i: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[str]]:
    rng = np.random.default_rng([35_000, i])
    t_len, n = 700, 12
    bar = rng.random((t_len, n)) < 0.9
    present = bar | (rng.random((t_len, n)) < 0.5)
    rank = rng.integers(1, 150, size=(t_len, n)).astype(np.float64)
    rank[rng.random((t_len, n)) < 0.1] = np.nan
    start = int(np.datetime64("2022-06-01").astype("datetime64[ms]").astype(np.int64))
    return bar, present, rank, grid(t_len, start), [f"C{j:02d}" for j in range(n)]


def test_every_row_satisfies_the_identities() -> None:
    bar, present, rank, days, symbols = random_arrays(1)
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    mbc.check_identities(rows)
    for row in rows:
        v = row.values
        assert v["saleDays"] == v["finalDays"] + v["insideDays"]
        assert v["insideDays"] == v["hole1"] + v["hole2to3"] + v["hole4to7"] + v["holeOver7"]
        assert v["insideDays"] == v["holeAbsent"] + v["holeFlat"] + v["holeMixed"]
        assert v["saleDays"] <= v["coinDaysWithBar"]
    for band in BAND_NAMES:
        t = total(rows, band)
        per_coin = [r.values for r in rows if r.symbol != "ALL" and r.band == band]
        per_year = [r.values for r in rows if r.year != "ALL" and r.band == band]
        for column in mbc.VALUE_COLUMNS:
            assert sum(p[column] for p in per_coin) == t[column]
            assert sum(p[column] for p in per_year) == t[column]
    assert total(rows)["saleDays"] == int((bar[:-1] & ~bar[1:]).sum())
    assert {r.year for r in rows if r.symbol == "ALL" and r.year != "ALL"} == {2022, 2023, 2024}


def test_the_denominator_is_the_number_of_bar_days() -> None:
    bar, present, rank, days, symbols = random_arrays(2)
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    assert total(rows)["coinDaysWithBar"] == int(bar.sum())


def test_the_identity_check_refuses_a_broken_table() -> None:
    bar, present, rank, days, symbols = arrays(10, [[0, 1, 2, 5, 6, 7, 8, 9]])
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    broken = [
        mbc.CountRow(r.symbol, r.year, r.band, {**r.values, "finalDays": r.values["finalDays"] + 1}) for r in rows
    ]
    with pytest.raises(mbc.CountError):
        mbc.check_identities(broken)


def test_the_identity_check_refuses_each_broken_relation() -> None:
    bar, present, rank, days, symbols = arrays(10, [[0, 1, 2, 5, 6, 7, 8, 9], [0, 1, 2, 3, 6, 7, 8, 9]])
    rank[:, 0] = 10.0
    rows = mbc.count_from_arrays(bar, present, rank, days, symbols)
    mbc.check_identities(rows)

    def changed(keys: set[tuple[str, Any, str]], column: str, delta: int) -> list[mbc.CountRow]:
        out = []
        for r in rows:
            values = {**r.values, column: r.values[column] + delta} if (r.symbol, r.year, r.band) in keys else r.values
            out.append(mbc.CountRow(r.symbol, r.year, r.band, values))
        return out

    coin_all = {("C00", "ALL", "all")}
    # u30 above u50 in the coin row, its year row and the total, so that every sum still holds: nesting alone breaks
    nested = {("C00", "ALL", "u30"), ("ALL", 2024, "u30"), ("ALL", "ALL", "u30")}
    cases = [
        changed(coin_all, "hole1", 1),
        changed(coin_all, "holeFlat", 1),
        changed(coin_all, "coinDaysWithBar", -8),
        changed(nested, "coinDaysWithBar", 1),
        changed({("ALL", 2024, "all")}, "coinDaysWithBar", 1),
        [r for r in rows if (r.symbol, r.year, r.band) != ("ALL", "ALL", "u50")],
    ]
    for broken in cases:
        with pytest.raises(mbc.CountError):
            mbc.check_identities(broken)


def test_count_from_arrays_refuses_bad_shapes_days_and_symbols() -> None:
    bar, present, rank, days, symbols = arrays(10, [[0, 1, 2], [0, 1, 2]])
    with pytest.raises(mbc.CountError):
        mbc.count_from_arrays(bar, present[:, :1], rank, days, symbols)
    with pytest.raises(mbc.CountError):
        mbc.count_from_arrays(bar, present, rank, days[::-1].copy(), symbols)
    with pytest.raises(mbc.CountError):
        mbc.count_from_arrays(bar, present, rank, days, list(reversed(symbols)))


# ---------------------------------------------------------------------------------------------------------------------
# 11 and 12: the frames
# ---------------------------------------------------------------------------------------------------------------------


def test_present_matrix_marks_a_removed_flat_row_as_present_and_not_a_bar() -> None:
    frames = {"AAA": day_frame([0, 1, 2, 3, 4, 6, 7, 8], flat_days=[5]), "BBB": day_frame(range(9))}
    panel = book.panel_from_frames(frames)
    bar = book.has_bar(panel)
    present = mbc.present_matrix(panel, frames)
    assert not bar[5, 0]
    assert present[5, 0]
    assert present[:, 1].all()
    assert (bar <= present).all()


def test_present_matrix_refuses_a_row_at_the_end_of_exploration() -> None:
    late = day_frame([0, 1], start=EXPLORE_END_MS - DAY_MS)
    frames = {"AAA": late}
    panel = book.panel_from_frames(frames)
    with pytest.raises(mbc.CountError):
        mbc.present_matrix(panel, frames)


def test_a_panel_that_differs_from_the_frames_is_refused() -> None:
    universe, frames = synthetic_universe()
    assert mbc.check_panel_equals_frames(universe.panel, frames) is None
    changed = {s: f.copy() for s, f in frames.items()}
    changed["AAAUSDT"] = changed["AAAUSDT"].drop(index=5).reset_index(drop=True)
    with pytest.raises(mbc.CountError) as excinfo:
        mbc.check_panel_equals_frames(universe.panel, changed)
    assert not any(ch.isdigit() for ch in str(excinfo.value))


# ---------------------------------------------------------------------------------------------------------------------
# 13 to 16: the command with the reader replaced
# ---------------------------------------------------------------------------------------------------------------------


def patch_reader(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, Path]]:
    """Replace `read_inputs` by a synthetic universe and return the list that records each call."""
    universe, frames = synthetic_universe()
    calls: list[tuple[Path, Path]] = []

    def fake(pulls_dir: Path, classes_path: Path) -> tuple[UniverseData, dict[str, pd.DataFrame]]:
        calls.append((pulls_dir, classes_path))
        return universe, frames

    monkeypatch.setattr(mbc, "read_inputs", fake)
    return calls


def command(out: Path, pulls_dir: Path, classes: Path) -> list[str]:
    return ["count", "--pulls", str(pulls_dir), "--out", str(out), "--classes", str(classes)]


def make_inputs(tmp_path: Path) -> tuple[Path, Path]:
    """The pulls folder and the classes file, in a folder of their own beside every output case."""
    pulls_dir = tmp_path / "inputs" / "pulls"
    pulls_dir.mkdir(parents=True)
    classes = tmp_path / "inputs" / "classes.json"
    classes.write_text("{}", encoding="utf-8")
    return pulls_dir, classes


def test_main_writes_three_files_exclusively_and_prints_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    patch_reader(monkeypatch)
    pulls_dir, classes = make_inputs(tmp_path)
    (tmp_path / "run").mkdir()
    out = tmp_path / "run" / "out"
    assert mbc.main(command(out, pulls_dir, classes)) == 0
    printed = capsys.readouterr().out.splitlines()
    assert sorted(p.name for p in out.iterdir()) == sorted(mbc.OUTPUT_NAMES)
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    resolved = out.resolve()
    for name in mbc.OUTPUT_NAMES:
        digest = hashlib.sha256((out / name).read_bytes()).hexdigest()
        assert f"{resolved / name} sha256 {digest}" in printed
    assert printed[-1].startswith("elapsed ")
    before = {name: (out / name).read_bytes() for name in mbc.OUTPUT_NAMES}
    assert mbc.main(command(out, pulls_dir, classes)) == 2
    capsys.readouterr()
    assert {name: (out / name).read_bytes() for name in mbc.OUTPUT_NAMES} == before


def test_each_refusal_of_the_out_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = patch_reader(monkeypatch)
    pulls_dir, classes = make_inputs(tmp_path)

    exists_out = tmp_path / "case_exists" / "out"
    exists_out.mkdir(parents=True)
    (exists_out / "keep.txt").write_text("keep", encoding="utf-8")
    assert mbc.main(command(exists_out, pulls_dir, classes)) == 2
    assert [p.name for p in exists_out.iterdir()] == ["keep.txt"]

    (tmp_path / "case_missing").mkdir()
    missing_out = tmp_path / "case_missing" / "nested" / "out"
    assert mbc.main(command(missing_out, pulls_dir, classes)) == 2
    assert not (tmp_path / "case_missing" / "nested").exists()

    inside = pulls_dir / "out"
    assert mbc.main(command(inside, pulls_dir, classes)) == 2
    assert not inside.exists()

    for name in ("runs.jsonl", "intents.jsonl"):
        base = tmp_path / f"case_{name.split('.')[0]}"
        (base / "deeper").mkdir(parents=True)
        (base / name).write_text("", encoding="utf-8")
        out = base / "deeper" / "out"
        assert mbc.main(command(out, pulls_dir, classes)) == 2
        assert not out.exists()
        assert (base / name).read_text(encoding="utf-8") == ""

    assert calls == []
    (tmp_path / "case_control").mkdir()
    control = tmp_path / "case_control" / "out"
    assert mbc.main(command(control, pulls_dir, classes)) == 0
    assert len(calls) == 1
    assert control.is_dir()


def run_and_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    patch_reader(monkeypatch)
    pulls_dir, classes = make_inputs(tmp_path)
    (tmp_path / "run").mkdir()
    out = tmp_path / "run" / "out"
    assert mbc.main(command(out, pulls_dir, classes)) == 0
    return out


def test_the_files_hold_no_value_a_price_or_a_side(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = run_and_read(tmp_path, monkeypatch)
    forbidden = {"price", "return", "long", "short", "side"}
    for name in mbc.OUTPUT_NAMES[:2]:
        with (out / name).open(encoding="utf-8", newline="") as handle:
            table = list(csv.reader(handle))
        assert tuple(table[0]) == mbc.COUNT_COLUMNS
        assert forbidden.isdisjoint({c.lower() for c in table[0]})
        assert len(table) > 1
        for row in table[1:]:
            assert len(row) == len(mbc.COUNT_COLUMNS)
            assert row[0] == "ALL" or re.fullmatch(r"[A-Z0-9]+", row[0])
            assert row[1] == "ALL" or re.fullmatch(r"[0-9]{4}", row[1])
            assert row[2] in BAND_NAMES
            for cell in row[3:]:
                assert re.fullmatch(r"0|[1-9][0-9]*", cell)
    document = json.loads((out / mbc.OUTPUT_NAMES[2]).read_text(encoding="utf-8"))
    assert set(document) == {"schema", "marking", "coins", "days", "notes", "bands"}
    assert document["schema"] == mbc.SCHEMA
    assert document["marking"] == mbc.MARKING
    assert set(document["bands"]) == set(BAND_NAMES)
    for band_values in document["bands"].values():
        assert tuple(band_values) == mbc.VALUE_COLUMNS or set(band_values) == set(mbc.VALUE_COLUMNS)
        assert all(isinstance(v, int) and not isinstance(v, bool) for v in band_values.values())
    assert forbidden.isdisjoint({k.lower() for k in document})
    assert all(isinstance(note, str) for note in document["notes"])


def test_no_ledger_no_seed_no_score_names() -> None:
    tree = source_tree()
    for name in identifier_names(tree):
        assert name != "default_rng"
        assert "seed" not in name.lower()
        assert "ledger" not in name.lower()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "book":
                assert node.func.attr != "signal"


def test_the_module_imports_neither_runner_nor_runlog() -> None:
    tree = source_tree()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("sandbox.runner", "sandbox.runlog"))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith(("sandbox.runner", "sandbox.runlog"))
            if module == "sandbox":
                assert {alias.name for alias in node.names}.isdisjoint({"runner", "runlog"})


def test_the_help_texts_hold_neither_explore_nor_seal() -> None:
    parser = mbc.build_parser()
    texts = [parser.format_help()]
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            texts.extend(sub.format_help() for sub in action.choices.values())
    assert len(texts) == 2
    for text in texts:
        assert "explore" not in text.lower()
        assert "seal" not in text.lower()


# ---------------------------------------------------------------------------------------------------------------------
# 17: end to end through a synthetic pull tree
# ---------------------------------------------------------------------------------------------------------------------


def kline_row(t_ms: int, close: float, volume: float) -> str:
    close_ms = t_ms + DAY_MS - 1
    return f"{t_ms},{close - 0.5},{close + 1},{close - 1},{close},{volume},{close_ms},{volume * close},10,5.0,500.0,0"


def flat_row(t_ms: int, close: float) -> str:
    close_ms = t_ms + DAY_MS - 1
    return f"{t_ms},{close},{close},{close},{close},0.0,{close_ms},0.0,0,0.0,0.0,0"


def write_pull(root: Path, dataset: str, symbols: list[str], rows: list[dict[str, str]], zips: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    plan = {
        "dataset": dataset,
        "historyEnd": "2026-11-01T00:00:00Z",
        "symbols": [{"symbol": s, "flags": []} for s in symbols],
    }
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (root / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    for key, text in zips.items():
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(path.with_suffix(".csv").name, text)
    return root


def write_pulls(pulls_dir: Path, bar_days: dict[str, list[int]], flat_days: dict[str, list[int]], n_days: int) -> None:
    symbols = list(bar_days)
    rows, zips = [], {}
    for i, symbol in enumerate(symbols):
        key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-2024-01.zip"
        rows.append({"key": key, "symbol": symbol, "period": "2024-01"})
        flat = set(flat_days.get(symbol, []))
        lines = []
        for d in sorted(set(bar_days[symbol]) | flat):
            t = D0 + d * DAY_MS
            lines.append(flat_row(t, 10.0 + i) if d in flat else kline_row(t, 10.0 + i + 0.01 * d, 100.0 + i))
        zips[key] = "\n".join(lines)
    write_pull(pulls_dir / "um-1d", "um-1d", symbols, rows, zips)
    f_rows, f_zips = [], {}
    for symbol in symbols:
        key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-2024-01.zip"
        f_rows.append({"key": key, "symbol": symbol, "period": "2024-01"})
        lines = ["calc_time,funding_interval_hours,last_funding_rate"]
        lines += [f"{D0 + k * 8 * HOUR_MS},8,0.0001" for k in range(3 * n_days + 1)]
        f_zips[key] = "\n".join(lines)
    write_pull(pulls_dir / "um-funding", "um-funding", symbols, f_rows, f_zips)


def write_classes(path: Path, extra: dict[str, bool]) -> Path:
    perp = {"include": True, "reason": "exchange:perpetual-coin-usdt", "excluded": False}
    folders: dict[str, Any] = {s: dict(perp) for s in REQUIRED_COINS}
    folders["BTCDOMUSDT"] = {"include": False, "reason": "unclassified-absent", "excluded": False}
    for symbol, kept in extra.items():
        folders[symbol] = {"include": kept, "reason": "x", "excluded": not kept}
    body = {
        "exchangeInfoSha256": HEX_A,
        "constantsSource": "scripts/research/universe-source.ts",
        "constantsSourceSha256": HEX_B,
        "folders": folders,
    }
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def test_count_end_to_end_through_a_synthetic_pull_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    n_days = 31
    symbols = [*REQUIRED_COINS, "ETCUSDT", "BTCDOMUSDT"]
    bar_days = {s: list(range(n_days)) for s in symbols}
    bar_days["ETCUSDT"] = [*range(10), *range(15, n_days)]  # a hole of five days, days 10 to 14
    bar_days["ADAUSDT"] = list(range(21))  # stops: a final sale day on day 20
    bar_days["DOGEUSDT"] = [d for d in range(n_days) if d != 5]
    flat_days = {"DOGEUSDT": [5]}  # a row of the file on day 5 that is not a bar: a hole of one flat day
    pulls_dir = tmp_path / "inputs" / "pulls"
    write_pulls(pulls_dir, bar_days, flat_days, n_days)
    classes = write_classes(tmp_path / "inputs" / "classes.json", {"ETCUSDT": True})
    (tmp_path / "run").mkdir()
    out = tmp_path / "run" / "out"
    real_calls: list[int] = []
    original = mbc.read_inputs

    def spy(pulls_arg: Path, classes_arg: Path) -> Any:
        real_calls.append(1)
        return original(pulls_arg, classes_arg)

    monkeypatch.setattr(mbc, "read_inputs", spy)
    assert mbc.main(command(out, pulls_dir, classes)) == 0
    capsys.readouterr()
    assert real_calls == [1]
    assert sorted(p.name for p in out.iterdir()) == sorted(mbc.OUTPUT_NAMES)
    document = json.loads((out / mbc.OUTPUT_NAMES[2]).read_text(encoding="utf-8"))
    v = document["bands"]["all"]
    assert document["coins"] == 11
    assert document["days"] == n_days
    assert v["coinDaysWithBar"] == 8 * n_days + 26 + 21 + 30
    assert (v["saleDays"], v["finalDays"], v["insideDays"]) == (3, 1, 2)
    assert (v["hole1"], v["hole4to7"]) == (1, 1)
    assert (v["holeAbsent"], v["holeFlat"], v["holeMixed"]) == (1, 1, 0)
    rows = []
    with (out / mbc.OUTPUT_NAMES[0]).open(encoding="utf-8", newline="") as handle:
        for record in csv.DictReader(handle):
            values = {c: int(record[c]) for c in mbc.VALUE_COLUMNS}
            rows.append(mbc.CountRow(record["symbol"], "ALL", record["band"], values))
    with (out / mbc.OUTPUT_NAMES[1]).open(encoding="utf-8", newline="") as handle:
        for record in csv.DictReader(handle):
            values = {c: int(record[c]) for c in mbc.VALUE_COLUMNS}
            rows.append(mbc.CountRow("ALL", int(record["year"]), record["band"], values))
    for band, values in document["bands"].items():
        rows.append(mbc.CountRow("ALL", "ALL", band, values))
    mbc.check_identities(rows)
    assert coin_row(rows, "ETCUSDT")["hole4to7"] == 1
    assert coin_row(rows, "ADAUSDT")["finalDays"] == 1
    assert coin_row(rows, "DOGEUSDT")["holeFlat"] == 1
