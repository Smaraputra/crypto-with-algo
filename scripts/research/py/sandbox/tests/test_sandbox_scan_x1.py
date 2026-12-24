"""Tests for sandbox.scan_x1 and the X1 entry of sandbox.scan (build brief 28d), on synthetic data only.

A synthetic universe of 40 coins over 1,100 days that end on 2024-12-31 has returns with a planted two-day memory:
a coin's return today leans on its returns of the last two days and on nothing older. A momentum cell on it earns, a
stale-score twin (scores three days older or more) does not, so its tested series has a large mean and its mirror
(`rev`) loses. The study's own writer makes the artifacts, and the scan reads them back.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import runpy
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_x1_study as xt

from sandbox import book, runlog, runner, scan, scan_x1, synth, x1_cells
from sandbox import x1_declaration as decl
from sandbox.studies import x1_cross_section as m
from sandbox.x1_universe import UniverseData, load_classes, universe_from_frames

STUDY = "x1_cross_section"
LOGGED = "sandbox.studies.x1_cross_section"
SCAN_NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
LAST_DAY_NUMBER = 20_088  # 2024-12-31
N_DAYS = 1_100
N_COINS = 40
DRAWS = 200
FAST_RESAMPLES = 100
GAP_DAYS = (500, 540)
MEMORY = 0.45
VOLATILITY = 0.02

CELL_UP = book.Cell("ret", 1, 0, "mom", 1, 30, "q5", 0)
CELL_DOWN = book.Cell("ret", 1, 0, "rev", 1, 30, "q5", 0)
ARM_UP = dataclasses.replace(CELL_UP, delay=1)
ARM_DOWN = dataclasses.replace(CELL_DOWN, delay=1)
LINES = (CELL_UP, CELL_DOWN, ARM_UP, ARM_DOWN)
CONTROLS = ("x1-ew-H1-U30", decl.BASELINE_FLAT_ID)
ID_UP, ID_DOWN = book.cell_id(CELL_UP), book.cell_id(CELL_DOWN)


# A synthetic universe with a planted effect


def planted_universe(
    n_days: int = N_DAYS,
    n_coins: int = N_COINS,
    seed: int = 5,
    memory: float = MEMORY,
    hole: tuple[int, int] | None = None,
) -> UniverseData:
    """40 coins listed for the whole panel, daily log returns that are an MA(2) of independent shocks.

    `hole` is a range of panel day indices (first, stop) in which no coin has a funding settlement.
    """
    rng = np.random.default_rng(seed)
    shocks = rng.standard_normal((n_days + 2, n_coins)) * VOLATILITY
    z = shocks[2:] + memory * shocks[1:-1] + memory * shocks[:-2]
    close = np.exp(np.cumsum(z, axis=0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    top = np.maximum(opens, close) * (1.0 + np.abs(rng.normal(0.0, 0.005, (n_days, n_coins))))
    bottom = np.minimum(opens, close) * (1.0 - np.abs(rng.normal(0.0, 0.005, (n_days, n_coins))))
    size = np.exp(1.5 * rng.standard_normal(n_coins))
    quote = close * size[None, :] * np.exp(0.3 * rng.standard_normal((n_days, n_coins)))
    start_day = LAST_DAY_NUMBER - n_days + 1
    panel = book.Panel(
        days=(start_day + np.arange(n_days, dtype=np.int64)) * xt.DAY_MS,
        symbols=synth.symbol_names(n_coins),
        open=opens,
        high=top,
        low=bottom,
        close=close,
        volume=quote / close,
        quote_volume=quote,
    )
    times = (panel.days[:, None] + np.array([0, 8, 16], dtype=np.int64)[None, :] * 3_600_000).ravel()
    keep = np.ones(len(times), dtype=bool)
    if hole is not None:
        keep = (times < panel.days[hole[0]]) | (times >= panel.days[hole[1]])
    frames = {
        symbol: pd.DataFrame(
            {
                "time": times[keep],
                "rate": (0.0001 + 0.0001 * rng.standard_normal(len(times)))[keep],
                "intervalHours": 8.0,
            }
        )
        for symbol in panel.symbols
    }
    return universe_from_frames(xt.bars_of(panel), frames, classes_sha256=xt.HEX_A, exchange_info_sha256=xt.HEX_B)


def _of_classes(universe: UniverseData, paths: dict[str, Path]) -> UniverseData:
    """The universe, stamped with the hash of the classes file of the run (the study refuses another)."""
    return dataclasses.replace(universe, classes_sha256=load_classes(paths[m.CLASSES_ID]).file_sha256)


@dataclasses.dataclass(frozen=True)
class World:
    universe: UniverseData
    prep: x1_cells.Prepared
    scored: list[x1_cells.CellResult | x1_cells.ControlResult]
    run_dir: Path
    rows: dict[str, dict[str, Any]]
    market: scan_x1.BookMarket


def _rows_of(scored: list[x1_cells.CellResult | x1_cells.ControlResult], ids: list[str]) -> dict[str, dict[str, Any]]:
    """The run-log rows that `scan_x1` reads: a figure with a net sum for every line that has one."""
    return {
        record_id: {
            "figures": [{"label": m.SEGMENT_LABEL, "net": 0.0 if result.status == x1_cells.STATUS_OK else None}]
        }
        for record_id, result in zip(ids, scored, strict=True)
    }


def _market(universe: UniverseData, prep: x1_cells.Prepared) -> scan_x1.BookMarket:
    return scan_x1.BookMarket(
        bars={scan_x1.TIMEFRAME: {}},
        costs={scan_x1.TIMEFRAME: {}},
        funding=dict(universe.funding),
        hour_span={
            symbol: (int(info.first_open_ms), int(info.last_open_ms) + xt.DAY_MS)
            for symbol, info in universe.coins.items()
            if info.first_open_ms is not None and info.last_open_ms is not None
        },
        prepared=prep,
    )


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> World:
    universe = planted_universe()
    prep = x1_cells.prepare(universe)
    scored = x1_cells.score_all(
        prep,
        LINES,
        CONTROLS,
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    run_dir = tmp_path_factory.mktemp("scan-x1-artifacts")
    m.write_artifacts(prep, universe.funding, LINES, CONTROLS, scored, run_dir)
    ids = [book.cell_id(c) for c in LINES] + list(CONTROLS)
    return World(universe, prep, scored, run_dir, _rows_of(scored, ids), _market(universe, prep))


def _series(world: World, run_dir: Path | None = None) -> scan_x1.BookSeries:
    return scan_x1.series_reader(run_dir or world.run_dir, world.market, world.rows)


def _result(world: World, record_id: str) -> x1_cells.CellResult:
    ids = [book.cell_id(c) for c in LINES]
    result = world.scored[ids.index(record_id)]
    assert isinstance(result, x1_cells.CellResult) and result.status == x1_cells.STATUS_OK
    return result


def _held_pairs(world: World, cell: book.Cell, result: x1_cells.CellResult, *, twins: bool) -> np.ndarray:
    """Boolean (days of the series, coins) mask of the coin-days held by the cell's own book and, with `twins`, by
    any twin book, rebuilt with the study's own books and not with the builder."""
    own, others = book.twin_books(
        world.prep.panel,
        world.prep.R,
        world.prep.last_bar,
        world.prep.score(cell.signal, cell.L, cell.S),
        world.prep.rank,
        world.prep.cost50,
        world.prep.rate_open,
        world.prep.rate_intraday,
        cell=cell,
    )
    start = int(result.start or 0)
    mask = own.W[start:] != 0.0
    if twins:
        for other in others:
            mask = mask | (other.W[start:] != 0.0)
    return mask


# The registry entry


def test_the_registry_entry_validates_and_names_the_study() -> None:
    spec = scan.STUDIES[STUDY]

    scan.check_registry_counts(scan.STUDIES)
    assert spec.name == STUDY and spec.logged_name == m.__name__ == LOGGED
    assert spec.planned_cells == 3_370 == decl.N_TRIAL_LINES + decl.N_CONTROLS
    assert (spec.fitted, spec.fitted_keys, spec.eras, spec.timeframes) == (False, (), ("perp",), ("1d",))
    assert spec.book is True and spec.reader == scan_x1.__name__
    assert len(spec.cells) == decl.N_CELLS == 1_680
    trial_ids = {book.cell_id(c) for c in decl.trial_lines()}
    assert {cell.record_id for cell in spec.cells} | {cell.arm_id for cell in spec.cells} == trial_ids
    assert {cell.baseline_id for cell in spec.cells} == {decl.BASELINE_FLAT_ID}
    assert all(cell.record_id.endswith("-d0") and cell.arm_id == cell.record_id[:-1] + "1" for cell in spec.cells)
    assert spec.charged_ids == trial_ids | set(decl.control_ids()) and len(spec.charged_ids) == 3_370


def test_the_planned_count_is_23421_and_x1_is_not_counted_twice(tmp_path: Path) -> None:
    registry, briefs = scan.planned_parts()

    assert registry == {
        "m1_atlas": 52,
        STUDY: 3_370,
        "t1_time_series": 675,
        "c1m_carry_positioning": 1_272,
        "xs2_flow_activity": 329,
        "k1_combinations": 53,
        "ab1_absorption_retest": 195,
        "sh1_short_holds": 287,
        "as1_activity_states": 425,
    }
    assert briefs == {
        "k1_combinations_unrun": 8,
        "dr1_depth_rank": 4,
        "t1_time_series_drafts": 867,
        "c1m_carry_positioning_drafts": 144,
        "xs2_flow_activity_drafts": 416,
        "k1_combinations_drafts": 32,
        "m2_formation": 78,
        "m3_reaction": 380,
        "m4_models": 260,
        "dr2_depth_fade_banded": 4,
        "pz1_positioning_fade_banded": 6,
        "pm1_positioning_module": 13,
        "pm1_positioning_module_unrun": 12,
        "tf1_taker_flow_checks": 7,
        "tf1_charged_sharpe_extra": 1,
        "tf2_taker_flow_spot": 3,
        "edge_audit_scores": 14_528,
    }
    assert sum(registry.values()) + sum(briefs.values()) == 23_421
    assert scan.trials_of(tmp_path) == (23_421, 23_421, 0)
    assert scan.PLANNED_BRIEFS == briefs
    with pytest.raises(scan.ScanError, match="both PLANNED_BRIEFS and STUDIES"):
        scan.check_briefs_not_registered({STUDY: 3_370}, scan.STUDIES)
    scan.check_briefs_not_registered({}, scan.STUDIES)


def test_the_logged_name_is_the_name_the_runner_logs() -> None:
    assert scan.STUDIES[STUDY].logged_name == "sandbox.studies." + m.__name__.rsplit(".", 1)[1]
    assert scan.STUDIES[STUDY].logged_name == m.__name__


def test_the_m1_entry_is_what_it_was_at_the_head_before_this_edit() -> None:
    spec = scan.STUDIES["m1_atlas"]

    assert (spec.name, spec.logged_name, spec.planned_cells) == ("m1_atlas", "sandbox.studies.m1_atlas", 52)
    assert (spec.fitted, spec.fitted_keys, spec.eras, spec.timeframes) == (False, (), ("perp",), ("1h", "4h", "1d"))
    cells = [[c.record_id, c.family, c.parameter, c.timeframe, c.arm_id, c.baseline_id] for c in spec.cells]
    assert len(cells) == 24
    # The digest of the 24 cells as `scan.py` at head 3d23494d built them.
    assert hashlib.sha256(json.dumps(cells).encode()).hexdigest() == (
        "ad86d0a00f427b4b0c0f7c6e83bfc4a2f67b180192f0ab0e403b807ad41e175c"
    )
    # The new fields hold their defaults, so M1 is read as before.
    assert (spec.book, spec.extra_charged_ids, spec.reader) == (False, (), None)
    assert spec.config_of is scan._report_config and spec.load is scan._m1_load
    assert len(spec.charged_ids) == 52


def test_the_x1_cells_pair_each_delay_0_cell_with_its_arm_and_the_flat_baseline() -> None:
    spec = scan.STUDIES[STUDY]
    by_id = {cell.record_id: cell for cell in spec.cells}

    cell = by_id[ID_UP]

    assert cell.arm_id == book.cell_id(ARM_UP) and cell.baseline_id == "x1-baseline-flat"
    assert (cell.family, cell.parameter, cell.timeframe) == ("ret-mom", 1, "1d")
    assert by_id[ID_DOWN].family == "ret-rev"


# Item 5 for a book study


def test_item_5_of_a_book_study_fails_a_missing_p_sign_and_reads_the_level_otherwise() -> None:
    missing = scan.item_5(None, book=True)
    assert missing.outcome == "fail" and "pSign" in missing.note and "book study" in missing.note
    assert scan.item_5(0.05, book=True).outcome == "pass"
    assert scan.item_5(0.0, book=True).outcome == "pass"
    assert scan.item_5(0.0501, book=True).outcome == "fail"
    assert scan.item_5(0.03, book=True) == scan.item_5(0.03)


def test_item_5_of_m1_is_unchanged() -> None:
    assert scan.item_5(None) == scan.Item("n/a", {}, "the study gives no sign surrogate figure for this cell")
    assert scan.item_5(None, book=False) == scan.item_5(None)
    assert scan.item_5(0.05) == scan.Item("pass", {"pSign": 0.05, "max": scan.SIGN_P_MAX})
    assert scan.item_5(0.06) == scan.Item("fail", {"pSign": 0.06, "max": scan.SIGN_P_MAX})


# The builder


def test_the_builder_reproduces_the_daily_figures_of_a_cell_and_its_arm(world: World) -> None:
    series_of = _series(world)

    for record_id in (ID_UP, ID_DOWN, book.cell_id(ARM_UP), book.cell_id(ARM_DOWN)):
        result = _result(world, record_id)
        built = series_of(record_id, "1d")
        assert np.array_equal(built.days, result.days)
        assert np.array_equal(built.values, result.net)
        assert result.tested_net is not None and np.array_equal(built.drift_free, result.tested_net)
        delay_0 = record_id in (ID_UP, ID_DOWN)
        cell = CELL_UP if record_id == ID_UP else CELL_DOWN
        own_only = int(result.held_per_day.sum())  # type: ignore[union-attr]
        assert own_only > 0
        if delay_0:
            # The union of the cell's and its twins' coin-days, each pair once, is larger than the cell's own.
            union = int(_held_pairs(world, cell, result, twins=True).sum())
            assert built.held_coin_days == union > own_only
            assert own_only == int(_held_pairs(world, cell, result, twins=False).sum())
        else:
            assert built.held_coin_days == own_only  # a delay-1 arm: its own book only
        assert built.n_coins == len(built.coins) > 0 and built.has_series
        assert built.uncovered_coin_days == 0 and built.uncovered_by_kind == {"a": 0, "b": 0, "c": 0}
        assert built.funding_flags == {}
    # The planted effect: the momentum cell's tested series is positive, the mirror's is negative.
    assert float(np.mean(series_of(ID_UP, "1d").drift_free)) > 0 > float(np.mean(series_of(ID_DOWN, "1d").drift_free))


def test_the_baseline_is_a_flat_series_with_no_coin(world: World) -> None:
    built = _series(world)(decl.BASELINE_FLAT_ID, "1d")

    assert built.coins == () and built.held_coin_days == 0 and built.has_series
    assert np.all(built.values == 0.0) and len(built.days) == len(world.prep.panel.days)


def test_a_line_that_is_not_a_cell_or_the_baseline_has_no_series(world: World) -> None:
    with pytest.raises(scan.ScanError, match="the scan reads no series of x1-ew-H1-U30"):
        _series(world)("x1-ew-H1-U30", "1d")
    with pytest.raises(scan.ScanError, match="no series on the timeframe 4h"):
        _series(world)(ID_UP, "4h")


@pytest.fixture(scope="module")
def gap_world(tmp_path_factory: pytest.TempPathFactory) -> World:
    """The same panel with no funding settlement on panel days 500 to 539, for every coin."""
    universe = planted_universe(hole=GAP_DAYS)
    prep = x1_cells.prepare(universe)
    lines = (CELL_UP, ARM_UP)
    scored = x1_cells.score_all(
        prep,
        lines,
        (decl.BASELINE_FLAT_ID,),
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    run_dir = tmp_path_factory.mktemp("scan-x1-gap")
    m.write_artifacts(prep, universe.funding, lines, (decl.BASELINE_FLAT_ID,), scored, run_dir)
    ids = [book.cell_id(c) for c in lines] + [decl.BASELINE_FLAT_ID]
    return World(universe, prep, scored, run_dir, _rows_of(scored, ids), _market(universe, prep))


def _inside_gap(world: World, result: x1_cells.CellResult) -> np.ndarray:
    """Which days of the series have a bar, (open, close], that meets the gap [00:00 of day 500, 00:00 of day 540):
    the bars of panel days 499 to 539."""
    first, stop = GAP_DAYS
    assert result.days is not None
    index = (result.days - int(world.prep.panel.days[0])) // xt.DAY_MS
    return (index >= first - 1) & (index <= stop - 1)


def test_held_coin_days_inside_a_gap_of_the_funding_data_are_counted_by_kind(gap_world: World) -> None:
    result = gap_world.scored[0]
    assert isinstance(result, x1_cells.CellResult) and result.held_per_day is not None
    inside = _inside_gap(gap_world, result)
    # The expected counts come from the study's own books (the cell and its twins), not from the builder.
    union = _held_pairs(gap_world, CELL_UP, result, twins=True)
    own = _held_pairs(gap_world, CELL_UP, result, twins=False)
    assert int(own.sum()) == int(result.held_per_day.sum())
    expected = int(union[inside].sum())

    built = scan_x1.series_reader(gap_world.run_dir, gap_world.market, gap_world.rows)(ID_UP, "1d")

    assert expected > 0 and built.held_coin_days == int(union.sum())
    assert built.uncovered_by_kind == {"a": expected, "b": 0, "c": 0}
    assert built.uncovered_coin_days == expected
    assert built.uncovered_share == expected / built.held_coin_days > 0.01 and not built.has_series


def test_a_coin_day_held_only_by_a_twin_book_inside_a_gap_raises_the_uncovered_count(
    gap_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = gap_world.scored[0]
    assert isinstance(result, x1_cells.CellResult)
    inside = _inside_gap(gap_world, result)
    union = _held_pairs(gap_world, CELL_UP, result, twins=True)
    own = _held_pairs(gap_world, CELL_UP, result, twins=False)
    only_twins = union & ~own
    assert int(only_twins[inside].sum()) > 0  # coin-days that only a twin holds, inside the gap

    built = scan_x1.series_reader(gap_world.run_dir, gap_world.market, gap_world.rows)(ID_UP, "1d")

    own_uncovered = int(own[inside].sum())
    assert built.uncovered_coin_days == own_uncovered + int(only_twins[inside].sum()) > own_uncovered
    own_share = own_uncovered / int(own.sum())
    assert built.uncovered_share > own_share
    # A limit between the two shares: the cell's own book alone would have a series, the union has none.
    monkeypatch.setattr(scan, "UNCOVERED_MAX_PERCENT", 100 * (own_share + built.uncovered_share) / 2)
    assert not built.has_series
    assert dataclasses.replace(built, held_coin_days=int(own.sum()), uncovered_coin_days=own_uncovered).has_series


def test_a_delay_1_arm_is_judged_over_its_own_book_only(gap_world: World) -> None:
    result = gap_world.scored[1]
    assert isinstance(result, x1_cells.CellResult) and result.held_per_day is not None
    inside = _inside_gap(gap_world, result)
    own = int(result.held_per_day[inside].sum())

    built = scan_x1.series_reader(gap_world.run_dir, gap_world.market, gap_world.rows)(book.cell_id(ARM_UP), "1d")

    assert own > 0 and built.held_coin_days == int(result.held_per_day.sum())
    assert built.uncovered_by_kind == {"a": own, "b": 0, "c": 0} and built.uncovered_coin_days == own


def test_the_last_bar_after_the_last_settlement_is_a_gap_of_kind_c_when_the_reference_span_runs_on(
    world: World,
) -> None:
    result = _result(world, ID_UP)
    spans = {s: (a, b + 5 * xt.DAY_MS) for s, (a, b) in world.market.hour_span.items()}
    market = dataclasses.replace(world.market, hour_span=spans)

    built = scan_x1.series_reader(world.run_dir, market, world.rows)(ID_UP, "1d")

    # The coins held on the last day by the cell or by any twin book, each once.
    assert built.uncovered_by_kind == {
        "a": 0,
        "b": 0,
        "c": int(_held_pairs(world, CELL_UP, result, twins=True)[-1].sum()),
    }
    assert built.has_series  # about one day in a thousand: under the 1% limit


def test_funding_that_is_not_the_pull_s_makes_the_reconstruction_refuse(world: World) -> None:
    cut = {s: f.iloc[: len(f) // 2].reset_index(drop=True) for s, f in world.universe.funding.items()}
    market = dataclasses.replace(world.market, funding=cut)

    with pytest.raises(scan.ScanError, match="settlements of the pull"):
        scan_x1.series_reader(world.run_dir, market, world.rows)(ID_UP, "1d")


# Tampering with the artifacts


def _rewrite(path: Path, edit: Any) -> None:
    """Rewrite a parquet file group by group (one group per cell and book, as the study writes it)."""
    source = pq.ParquetFile(path)
    tables = [source.read_row_group(g) for g in range(source.metadata.num_row_groups)]
    schema = source.schema_arrow
    path.unlink()
    with pq.ParquetWriter(path, schema, compression=m.PARQUET_COMPRESSION) as writer:
        for g, table in enumerate(tables):
            writer.write_table(edit(g, table))


def _group_of(path: Path, cell: str, book_name: str | None) -> int:
    source = pq.ParquetFile(path)
    names = ("cell",) if book_name is None else ("cell", "book")
    wanted = (cell,) if book_name is None else (cell, book_name)
    return [key for key in m._group_keys(source, names)].index(wanted)


def _set_column(table: pa.Table, name: str, values: np.ndarray) -> pa.Table:
    index = table.schema.get_field_index(name)
    return table.set_column(index, name, pa.array(values, table.schema.field(name).type))


def _copy_artifacts(world: World, tmp_path: Path) -> Path:
    target = tmp_path / "artifacts"
    shutil.copytree(world.run_dir, target)
    return target


@pytest.mark.parametrize(
    ("file", "column", "book_name", "match"),
    [
        (m.WEIGHTS_FILE, "weight", m.BOOK_CELL, r"funding differs|differs from"),
        (m.WEIGHTS_FILE, "cost", m.BOOK_CELL, "the cost column"),
        (m.FUNDING_FILE, "funding", m.BOOK_CELL, "settlements"),
        (m.WEIGHTS_FILE, "weight", "twin-3", r"funding differs|differs from"),
        (m.FUNDING_FILE, "funding", "twin-4", "settlements"),
    ],
)
def test_a_changed_weight_cost_or_funding_row_makes_the_builder_raise(
    world: World, tmp_path: Path, file: str, column: str, book_name: str, match: str
) -> None:
    run_dir = _copy_artifacts(world, tmp_path)
    path = run_dir / file
    group = _group_of(path, ID_UP, book_name)

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column(column).to_numpy().copy()
        values[len(values) // 2] += 0.37 if column != "cost" else 0.01
        return _set_column(table, column, values)

    _rewrite(path, edit)

    with pytest.raises(scan.ScanError, match=match) as caught:
        _series(world, run_dir)(ID_UP, "1d")
    message = str(caught.value)
    assert message.startswith("reconstruction: ") and ID_UP in message and "\n" not in message
    assert not any(ch.isdigit() for ch in message.replace(ID_UP, "").replace("twin-3", "").replace("twin-4", ""))


def test_a_changed_daily_figure_makes_the_builder_raise_naming_the_column(world: World, tmp_path: Path) -> None:
    run_dir = _copy_artifacts(world, tmp_path)
    path = run_dir / m.DAILY_FILE
    group = _group_of(path, ID_UP, None)

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("net").to_numpy().copy()
        values[10] += 1e-6
        return _set_column(table, "net", values)

    _rewrite(path, edit)

    with pytest.raises(scan.ScanError, match=rf"reconstruction: {ID_UP}: .*net") as caught:
        _series(world, run_dir)(ID_UP, "1d")
    assert "\n" not in str(caught.value)


def test_a_changed_tested_net_of_a_delay_0_cell_is_caught(world: World, tmp_path: Path) -> None:
    run_dir = _copy_artifacts(world, tmp_path)
    path = run_dir / m.DAILY_FILE
    group = _group_of(path, ID_UP, None)

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("testedNet").to_numpy().copy()
        values[3] += 1e-6
        return _set_column(table, "testedNet", values)

    _rewrite(path, edit)

    with pytest.raises(scan.ScanError, match="testedNet"):
        _series(world, run_dir)(ID_UP, "1d")


def test_a_baseline_that_is_not_flat_is_refused(world: World, tmp_path: Path) -> None:
    run_dir = _copy_artifacts(world, tmp_path)
    path = run_dir / m.DAILY_FILE
    group = _group_of(path, decl.BASELINE_FLAT_ID, None)

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("net").to_numpy().copy()
        values[0] = 0.001
        return _set_column(table, "net", values)

    _rewrite(path, edit)

    with pytest.raises(scan.ScanError, match="not a flat series"):
        _series(world, run_dir)(decl.BASELINE_FLAT_ID, "1d")


def test_daily_rows_for_a_line_with_no_figure_in_the_log_are_refused(world: World) -> None:
    rows = {k: v for k, v in world.rows.items() if k != ID_DOWN}

    with pytest.raises(scan.ScanError, match="gives no figure, and none for 0"):
        scan_x1.series_reader(world.run_dir, world.market, rows)


# Rows as the scan judges them


def test_judged_rows_relabel_the_book_figure_and_drop_an_arm_with_no_figure() -> None:
    figure = {"label": "book", "net": 0.1, "p": 0.5, "extra": {"pSign": 0.2}}
    empty = {"label": "book", "net": None, "p": None, "extra": {}}
    rows = {
        ID_UP: {"kind": "trial", "figures": [figure]},
        ID_DOWN: {"kind": "trial", "figures": [empty]},
        book.cell_id(ARM_UP): {"kind": "trial", "figures": [figure]},
        book.cell_id(ARM_DOWN): {"kind": "trial", "figures": [empty]},
        decl.BASELINE_FLAT_ID: {"kind": "control", "figures": [{"label": "book", "net": 0.0}]},
        "x1-ew-H1-U30": {"kind": "control", "figures": [empty]},
    }

    judged = scan_x1.judged_rows(rows)

    assert judged[ID_UP]["figures"] == [{**figure, "label": "perp"}] and judged[ID_UP]["kind"] == "trial"
    assert (
        judged[ID_DOWN]["figures"] == []
    )  # a cell with no figure stays, with no segment: the scan calls it ineligible
    assert book.cell_id(ARM_UP) in judged and book.cell_id(ARM_DOWN) not in judged
    assert decl.BASELINE_FLAT_ID in judged and "x1-ew-H1-U30" not in judged
    assert rows[ID_UP]["figures"][0]["label"] == "book"  # the run's rows are not changed


# Reading a run through the scan


@pytest.fixture(scope="module")
def planted_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, runner.RunRecord, dict[str, Any]]:
    """The cut X1 study (two cells, their arms, two controls) run once through the runner on the planted universe."""
    base = tmp_path_factory.mktemp("scan-x1-run")
    universe = planted_universe()
    config = xt.make_config(base)
    revision = base / "REVISION"
    revision.write_text(xt.COMMIT + "\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(m, "lines", lambda: LINES)
        patch.setattr(m, "controls", lambda: CONTROLS)
        patch.setattr(m, "NULL_RESAMPLES", DRAWS)
        patch.setattr(m, "SIGN_DRAWS", DRAWS)
        patch.setattr(m, "PERMUTATION_DRAWS", 4)
        patch.setattr(m, "load_market", lambda paths: _of_classes(universe, paths))
        record = runner.run_study(
            m,
            LOGGED,
            config,
            base / "out",
            revision_file=revision,
            now=lambda: datetime(2026, 12, 4, 11, 0, tzinfo=UTC),
        )
    return base / "out", record, config


def _cut_spec() -> scan.StudySpec:
    """The X1 entry cut to the two cells of the fixture run: 2 cells, 2 arms, the baseline and one control."""
    full = scan.STUDIES[STUDY]
    cells = tuple(cell for cell in full.cells if cell.record_id in (ID_UP, ID_DOWN))
    spec = dataclasses.replace(full, planned_cells=6, cells=cells, extra_charged_ids=("x1-ew-H1-U30",))
    assert len(spec.charged_ids) == spec.planned_cells == 6
    return spec


@pytest.fixture
def cut_registry(monkeypatch: pytest.MonkeyPatch, planted_run: Any) -> None:
    universe = planted_universe()
    monkeypatch.setattr(scan, "STUDIES", {STUDY: _cut_spec()})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {})
    monkeypatch.setattr(scan, "RESAMPLES", FAST_RESAMPLES)
    monkeypatch.setattr(m, "load_market", lambda paths: _of_classes(universe, paths))


@pytest.fixture
def root(planted_run: Any, tmp_path: Path, cut_registry: None) -> Path:
    """A fresh copy of the run's output root, with the config file copied into the run folder (the report of an X1 run
    prints no config, see `scan_x1.config_of`)."""
    target = tmp_path / "out"
    shutil.copytree(planted_run[0], target)
    (run_dir,) = (target / "runs" / LOGGED).iterdir()
    (run_dir / scan_x1.CONFIG_FILE).write_text(json.dumps(planted_run[2]), encoding="utf-8")
    return target


def _run_dir(root: Path) -> Path:
    (path,) = (root / "runs" / LOGGED).iterdir()
    return path


def test_a_scan_of_an_x1_run_names_the_planted_cell_and_not_its_mirror(root: Path) -> None:
    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    text = paths[1].read_text(encoding="utf-8")
    assert [p.name for p in paths] == ["scan.json", "scan.md"] and paths[0].parent == root / "scans" / STUDY
    cells = {cell["recordId"]: cell for cell in record["cells"]}
    up, down = cells[ID_UP], cells[ID_DOWN]
    assert up["status"] == down["status"] == "eligible"
    assert {number: item["outcome"] for number, item in up["items"].items()} == {
        "1": "pass",
        "2": "pass",
        "3": "pass",
        "4": "pass",
        "5": "pass",
        "6": "pass",
        "7": "n/a",
    }
    assert up["qualifies"] is True and down["qualifies"] is False
    assert down["items"]["1"]["outcome"] == "fail" and down["items"]["2"]["outcome"] == "fail"
    assert [entry["recordId"] for entry in record["qualifying"]] == [ID_UP]
    assert record["nominee"]["recordId"] == ID_UP and f"Nominated for a sealed read: {ID_UP}" in text
    assert up["delayArm"] == book.cell_id(ARM_UP) and up["baseline"] == decl.BASELINE_FLAT_ID
    assert up["series"]["heldCoinDays"] > 0 and up["series"]["uncoveredCoinDays"] == 0
    assert up["baselineSeries"]["heldCoinDays"] == 0
    assert record["counts"] == {"cells": 2, "excluded": 0, "ineligible": 0, "eligible": 2, "qualifying": 1}
    assert (
        record["trials"]["plannedInRegistry"] == {STUDY: 6} and record["trials"]["plannedInBriefsNotRegistered"] == {}
    )
    assert record["loggedStudy"] == LOGGED and record["fitted"] is False


def test_the_scan_record_of_x1_has_the_fields_of_the_record_of_m1(root: Path) -> None:
    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))

    assert list(record) == [
        "mark",
        "study",
        "loggedStudy",
        "runId",
        "commit",
        "configHash",
        "firstRun",
        "replacement",
        "artifactHashes",
        "datasetFingerprints",
        "fundingFrame",
        "fundingRowChecks",
        "trials",
        "programCount",
        "programCountNote",
        "seed",
        "resamples",
        "time",
        "cells",
        "qualifying",
        "nominee",
        "counts",
        "fitted",
        "statement",
    ]
    assert [a["path"] for a in record["artifactHashes"]["firstRun"]] == list(m.ARTIFACT_FILES)
    assert set(record["cells"][0]) == {
        "recordId",
        "family",
        "parameter",
        "timeframe",
        "delayArm",
        "baseline",
        "status",
        "reason",
        "qualifies",
        "blockedByFirstRun",
        "series",
        "delayArmSeries",
        "baselineSeries",
        "sharpeMinusBenchmark",
        "items",
    }
    assert len(record["fundingRowChecks"]) == N_COINS
    assert record["nominee"]["power"]["days"] == scan.SEALED_DAYS


def test_a_book_study_cell_with_a_figure_and_no_p_sign_fails_item_5_and_is_not_nominated(root: Path) -> None:
    run_dir = _run_dir(root)
    rows = [json.loads(line) for line in (root / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row["recordId"] == ID_UP:
            del row["figures"][0]["extra"]["pSign"]
    (root / runlog.RUNS_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    result = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    result["rows"] = rows
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(result), encoding="utf-8")

    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    up = next(cell for cell in record["cells"] if cell["recordId"] == ID_UP)
    assert up["items"]["5"]["outcome"] == "fail" and "pSign" in up["items"]["5"]["note"]
    assert [item["outcome"] for number, item in up["items"].items() if number != "5"] == [
        "pass",
        "pass",
        "pass",
        "pass",
        "pass",
        "n/a",
    ]
    assert record["nominee"] is None and record["qualifying"] == [] and record["statement"] == scan.NO_CANDIDATE


def test_a_run_with_a_row_that_is_not_ok_yields_no_cell(root: Path) -> None:
    rows = [json.loads(line) for line in (root / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    rows[1]["status"] = "failed"
    (root / runlog.RUNS_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    assert scan.complete_runs(root, LOGGED) == []
    with pytest.raises(scan.ScanError, match="no run of x1_cross_section"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    assert not (root / "scans").exists()


def test_the_x1_reader_never_reads_the_run_log_and_run_scan_picks_runs_through_complete_runs(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = ast.parse(Path(scan_x1.__file__).read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    assert not names & {"RUNS_FILE", "INTENTS_FILE", "read_jsonl", "_read_log", "complete_runs", "_load_logs"}
    strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert not {"runs.jsonl", "intents.jsonl"} & strings  # a file name is never opened here (one message names it)

    calls: list[str] = []
    real = scan.complete_runs
    monkeypatch.setattr(scan, "complete_runs", lambda *a, **k: calls.append(a[1]) or real(*a, **k))
    scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    assert calls == [LOGGED]


def test_the_scan_refuses_a_hash_that_does_not_match_and_names_the_artifact(root: Path) -> None:
    run_dir = _run_dir(root)
    with open(run_dir / m.WEIGHTS_FILE, "ab") as handle:
        handle.write(b"x")

    with pytest.raises(scan.ScanError, match=r"artifact weights\.parquet of run .* does not match its hash"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


def test_verify_artifacts_of_x1_agrees_with_the_scan_where_both_apply(root: Path) -> None:
    run_dir = _run_dir(root)
    (pick,) = scan.complete_runs(root, LOGGED)

    checked = scan_x1.verify_artifacts(run_dir, pick)

    assert [entry["path"] for entry in checked] == list(m.ARTIFACT_FILES)
    # The scan's own check holds the same lines but asks for M1's `trades.parquet`, which a book study does not write.
    with pytest.raises(scan.ScanError, match="lists no artifact trades.parquet"):
        scan.verify_artifacts(run_dir, pick)

    # A hash mismatch, a missing file and a result that disagrees with the log raise the same messages in both.
    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    with open(run_dir / m.DAILY_FILE, "ab") as handle:
        handle.write(b"x")
    for check in (scan.verify_artifacts, scan_x1.verify_artifacts):
        with pytest.raises(scan.ScanError, match=r"artifact daily\.parquet of run .* does not match its hash"):
            check(run_dir, pick)
    (run_dir / m.DAILY_FILE).unlink()
    for check in (scan.verify_artifacts, scan_x1.verify_artifacts):
        with pytest.raises(scan.ScanError, match=r"artifact daily\.parquet of run .* is missing"):
            check(run_dir, pick)
    payload["rows"] = payload["rows"][:-1]
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")
    for check in (scan.verify_artifacts, scan_x1.verify_artifacts):
        with pytest.raises(scan.ScanError, match="disagrees with the rows of run"):
            check(run_dir, pick)


def test_a_run_that_plans_other_records_than_the_registry_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = dataclasses.replace(scan.STUDIES[STUDY], extra_charged_ids=())
    monkeypatch.setattr(scan, "STUDIES", {STUDY: dataclasses.replace(spec, planned_cells=5)})

    with pytest.raises(scan.ScanError, match="planned 6 charged configurations"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_run_as_a_module_the_scan_catches_the_errors_of_the_x1_reader(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`python -m sandbox.scan` runs this file as `__main__`, and the reader imports it again as `sandbox.scan`: the
    error of the reader must still be the one `main` catches."""
    run_dir = _run_dir(root)
    with open(run_dir / m.FUNDING_FILE, "ab") as handle:
        handle.write(b"x")
    briefs = tmp_path / "briefs"
    briefs.mkdir()
    monkeypatch.setattr(
        "sys.argv",
        [
            "sandbox.scan",
            "--out-root",
            str(root),
            "--study",
            STUDY,
            "--program-count",
            "4500",
            "--briefs-dir",
            str(briefs),
        ],
    )

    with pytest.raises(SystemExit) as caught:
        runpy.run_module("sandbox.scan", run_name="__main__")

    captured = capsys.readouterr()
    assert caught.value.code == 2 and captured.out == ""
    assert captured.err.startswith("scan refused: artifact funding.parquet of run ")


def test_the_config_comes_from_config_json_in_the_run_folder_and_is_checked_against_the_run_hash(
    root: Path, planted_run: Any
) -> None:
    run_dir = _run_dir(root)
    config = planted_run[2]

    assert scan.STUDIES[STUDY].config_of(run_dir) == config
    assert runner.config_hash(scan_x1.config_of(run_dir)) == planted_run[1].rows[0]["configHash"]

    # Another config: the scan refuses it by the hash, whatever the file says.
    other = {**config, "declarationHash": "f" * 64}
    (run_dir / scan_x1.CONFIG_FILE).write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(scan.ScanError, match="does not give its configHash"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    # Neither a printed config nor the file, a file that is not JSON, and one that is not an object.
    (run_dir / scan_x1.CONFIG_FILE).unlink()
    with pytest.raises(scan.ScanError, match="prints no config and .*config.json does not exist"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    (run_dir / scan_x1.CONFIG_FILE).write_text("{", encoding="utf-8")
    with pytest.raises(scan.ScanError, match="is unreadable"):
        scan_x1.config_of(run_dir)
    (run_dir / scan_x1.CONFIG_FILE).write_text("[1]", encoding="utf-8")
    with pytest.raises(scan.ScanError, match="is not a JSON object"):
        scan_x1.config_of(run_dir)


def test_a_config_section_in_the_report_is_read_first(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "report.md").write_text('# Run\n\n## Config\n\n```json\n{"a": 1}\n```\n', encoding="utf-8")
    (run_dir / scan_x1.CONFIG_FILE).write_text('{"a": 2}', encoding="utf-8")

    assert scan_x1.config_of(run_dir) == {"a": 1}


def test_the_cli_of_the_scan_names_a_reader_error_in_one_line(
    root: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run_dir = _run_dir(root)
    with open(run_dir / m.FUNDING_FILE, "ab") as handle:
        handle.write(b"x")
    briefs = tmp_path / "briefs"
    briefs.mkdir()

    code = scan.main(
        ["--out-root", str(root), "--study", STUDY, "--program-count", "4500", "--briefs-dir", str(briefs)]
    )

    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    assert captured.err.startswith("scan refused: artifact funding.parquet of run ") and captured.err.count("\n") == 1
