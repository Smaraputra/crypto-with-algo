"""Tests for sandbox.studies.sh1_short_holds, part 2: the real pass written line by line, the draws, the results, the
artifacts and their check, the report and `run`.

Every test runs on two coins of hand-built 5-minute frames of 4,000 bars (`walk_frame` from a seed of 45,500 to 45,599,
each written as an integer literal at its call), given to `plan` and `run` with `load_market` patched to return
hand-built `Coin`s, as the tests of part 1 do. No real pull is read and no test calls `causal_cases` or the runner's run
entry. `COINS` and `TRIAL_LINES` are replaced by a few lines, `DRAWS` by 3, `SHIFT_COUNT` by 5 and
`runner.MIN_NULL_DRAWS` by 3. An autouse fixture replaces every reserved seed of `sh1_declaration` and the study's
`CASE_SEED` by a seed of the range, so that no test draws from a reserved seed.
"""

from __future__ import annotations

import ast
import hashlib
import math
import re
import signal
import types
import weakref
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sandbox import runner, sh1_declaration, sh1_frames, sh1_scoring
from sandbox.studies import sh1_short_holds as m
from sandbox.studies import t1_time_series

STEP = sh1_scoring.STEP_MS
T0 = 1_577_836_800_000  # 2020-01-01 00:00 UTC
EIGHT_HOURS = 8 * 3_600_000
TWO = ("BTCUSDT", "ETHUSDT")
N_BARS = 4_000
FUNDING_ROWS = 60
STUDY = "sandbox.studies.sh1_short_holds"
COMMIT = "b" * 40
FP = {"um-5m": "1" * 64, "um-funding": "2" * 64, "sh1-treated-missing": "3" * 64}
BASELINE = sh1_declaration.BASELINE_ID
# One time stop at both delays, one dynamic exit (a trailing stop) and one flow entry, entries in a row.
LINES = (
    "sh1-tsm12-t3-5m-f-d0",
    "sh1-tsm12-t3-5m-f-d1",
    "sh1-don12-tr2-5m-f-d1",
    "sh1-tb1c-t12-5m-f-d0",
)
IDS = [*LINES, BASELINE]
# The reserved seeds as they are when this file is imported, before the autouse fixture replaces them.
RESERVED = (
    sh1_declaration.REGISTERED_NULL_SEED,
    sh1_declaration.SIGN_NULL_SEED,
    sh1_declaration.SHIFT_VIEW_SEED,
    sh1_declaration.CAUSAL_CASES_SEED,
    sh1_declaration.TIMING_SEED,
)
SEALED_NAMES = ("trades.parquet.partial", "daily.parquet.partial", "trades.parquet", "daily.parquet")


def patch_seeds(mp: pytest.MonkeyPatch) -> None:
    """Every reserved seed of the declaration and the study's own `CASE_SEED`, replaced by a seed of the range."""
    mp.setattr(sh1_declaration, "REGISTERED_NULL_SEED", 45_501)
    mp.setattr(sh1_declaration, "SIGN_NULL_SEED", 45_502)
    mp.setattr(sh1_declaration, "SHIFT_VIEW_SEED", 45_503)
    mp.setattr(sh1_declaration, "CAUSAL_CASES_SEED", 45_504)
    mp.setattr(sh1_declaration, "TIMING_SEED", 45_505)
    mp.setattr(m, "CASE_SEED", 45_506)


def patch_small(mp: pytest.MonkeyPatch, lines: tuple[str, ...] = LINES) -> None:
    """The two coins, a few lines, three draws, five offsets and a floor of three draws for the runner."""
    mp.setattr(m, "COINS", TWO)
    mp.setattr(m, "TRIAL_LINES", lines)
    mp.setattr(m, "DRAWS", 3)
    mp.setattr(m, "SHIFT_COUNT", 5)
    mp.setattr(runner, "MIN_NULL_DRAWS", 3)


@pytest.fixture(autouse=True)
def seeds_of_the_range(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    patch_seeds(monkeypatch)
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    m._MARKET.clear()
    yield
    m._MARKET.clear()


# 1. Helpers


def good_funding() -> pd.DataFrame:
    """One settlement every 8 hours from the first bar open, one millisecond late as the pull's rows are."""
    return pd.DataFrame(
        {
            "time": np.array([T0 + k * EIGHT_HOURS + 1 for k in range(FUNDING_ROWS)], dtype=np.int64),
            "rate": np.full(FUNDING_ROWS, 0.0001),
            "intervalHours": np.full(FUNDING_ROWS, 8.0),
        }
    )


def hand_coin(symbol: str, frame: pd.DataFrame) -> Any:
    reasons = types.MappingProxyType(dict.fromkeys(sh1_frames.REASONS, 0))
    coin_frame = sh1_frames.CoinFrame(
        symbol=symbol,
        frame=frame,
        raw_rows=len(frame),
        cut_rows=0,
        dropped=reasons,
        dropped_rows=0,
        missing_steps=0,
        first_open=int(frame["openTime"].iloc[0]),
        last_open=int(frame["openTime"].iloc[-1]),
    )
    return m.Coin(frame=coin_frame, funding=good_funding())


def make_market() -> dict[str, Any]:
    return {
        "BTCUSDT": hand_coin("BTCUSDT", m.walk_frame(45_510, N_BARS).copy()),
        "ETHUSDT": hand_coin("ETHUSDT", m.walk_frame(45_511, N_BARS).copy()),
    }


def context_for(tmp_path: Path, declaration_hash: str | None = None) -> Any:
    """A context with invented fingerprints and no file: the market is patched in."""
    fingerprints = [{"id": name, "sha256": FP[name]} for name in m.DATASET_KINDS]
    if declaration_hash is None:
        declaration_hash = m.rebuild_declaration(fingerprints)[1]
    config = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": sh1_declaration.REGISTERED_NULL_SEED,
        "sign_seed": sh1_declaration.SIGN_NULL_SEED,
        "datasets": [
            {"id": name, "path": str(tmp_path / name), "kind": kind} for name, kind in m.DATASET_KINDS.items()
        ],
        "declarationHash": declaration_hash,
    }
    return runner.Context(
        config=config,
        study=STUDY,
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=tuple(fingerprints),
        paths={name: tmp_path / name for name in m.DATASET_KINDS},
        include_holdout_a=True,
        include_lockbox=True,
        seed=config["seed"],
        run_dir=tmp_path / "run",
    )


@dataclass
class World:
    context: Any
    market: dict[str, Any]
    planned: list[Any]


@dataclass
class Finished:
    world: World
    output: Any

    @property
    def run_dir(self) -> Path:
        return Path(self.world.context.run_dir)


def make_world(mp: pytest.MonkeyPatch, tmp_path: Path, lines: tuple[str, ...] = LINES) -> World:
    """The small patches, the hand-built market behind `load_market`, and the planned records of `plan`."""
    patch_small(mp, lines)
    market = make_market()
    mp.setattr(m, "load_market", lambda paths: market)
    context = context_for(tmp_path)
    return World(context=context, market=market, planned=m.plan(context))


def finish_run(directory: Path, row_group_rows: int | None) -> Finished:
    """One whole run on the small world, kept for several tests (the patches are undone before it returns)."""
    mp = pytest.MonkeyPatch()
    try:
        patch_seeds(mp)
        mp.delenv(m.WORKERS_ENV, raising=False)
        m._MARKET.clear()
        world = make_world(mp, directory)
        mp.setattr(m, "ROW_GROUP_ROWS", row_group_rows)
        return Finished(world=world, output=m.run(world.context, world.planned))
    finally:
        mp.undo()
        m._MARKET.clear()


@pytest.fixture(scope="module")
def finished(tmp_path_factory: pytest.TempPathFactory) -> Finished:
    return finish_run(tmp_path_factory.mktemp("sh1_run"), None)


@pytest.fixture(scope="module")
def grouped(tmp_path_factory: pytest.TempPathFactory) -> Finished:
    """A run whose row groups hold two rows, so that every line spans several consecutive row groups."""
    return finish_run(tmp_path_factory.mktemp("sh1_grouped"), 2)


def fail_if_called(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("this function must not be called")


class StopRun(Exception):
    """Raised by a stand-in for `run_draws`, to end a run right after its real pass."""


def stop_run(*args: Any, **kwargs: Any) -> Any:
    raise StopRun


def leftovers(run_dir: Path) -> list[str]:
    return sorted(path.name for path in run_dir.glob("*.parquet*"))


def read_line(directory: Path, record_id: str) -> tuple[pa.Table, pa.Table]:
    """The trades table (empty when the line has no trade) and the daily table of one line of the files."""
    with (
        pq.ParquetFile(directory / m.TRADES_FILE) as trades_file,
        pq.ParquetFile(directory / m.DAILY_FILE) as daily_file,
    ):
        trade_groups = dict(m._runs(trades_file))
        daily_groups = dict(m._runs(daily_file))
        daily = daily_file.read_row_groups(daily_groups[record_id])
        if record_id in trade_groups:
            return trades_file.read_row_groups(trade_groups[record_id]), daily
        return m.TRADES_SCHEMA.empty_table(), daily


def replace_column(table: pa.Table, name: str, values: Any) -> pa.Table:
    index = table.schema.get_field_index(name)
    field = table.schema.field(index)
    return table.set_column(index, field, pa.array(values, type=field.type))


def row_groups(path: Path) -> list[tuple[str, pa.Table]]:
    """Every row group of a file as (the record id it holds, its table), in file order."""
    with pq.ParquetFile(path) as file:
        groups = []
        for group in range(file.metadata.num_row_groups):
            table = file.read_row_group(group)
            groups.append((table.column("recordId")[0].as_py(), table))
        return groups


def write_groups(path: Path, groups: list[tuple[str, pa.Table]]) -> Path:
    """Write each table as a row group of its own, in the order given."""
    with pq.ParquetWriter(path, groups[0][1].schema) as writer:
        for _, table in groups:
            writer.write_table(table)
    return path


def of_line(groups: list[tuple[str, pa.Table]], record_id: str) -> list[tuple[str, pa.Table]]:
    return [group for group in groups if group[0] == record_id]


# 2. Constants and the shape of the artifacts


def test_the_constants_of_part_2() -> None:
    assert m.DRAWS == sh1_declaration.N_NULL_DRAWS
    assert m.SHIFT_COUNT == sh1_declaration.N_SHIFT_OFFSETS
    assert m.ROW_GROUP_ROWS is None
    assert m.HASH_CHUNK_BYTES == 1_048_576
    assert m.ARTIFACT_FILES == ("trades.parquet", "daily.parquet")
    assert m.PARTIAL_SUFFIX == ".partial"
    assert m.PARQUET_COMPRESSION == t1_time_series.PARQUET_COMPRESSION
    assert m.CONSISTENCY_REL_TOL == t1_time_series.CONSISTENCY_REL_TOL
    assert m.CONSISTENCY_ABS_TOL == t1_time_series.CONSISTENCY_ABS_TOL
    assert m.TERMINATE_CODE == 143
    assert hasattr(m, "run")


def test_the_schemas_are_t1s_without_the_two_coverage_columns() -> None:
    kept = [name for name in t1_time_series.TRADES_SCHEMA.names if name not in ("covered", "atIntervalChange")]
    assert m.TRADES_SCHEMA.names == kept
    assert "covered" not in m.TRADES_SCHEMA.names
    assert "atIntervalChange" not in m.TRADES_SCHEMA.names
    for name in m.TRADES_SCHEMA.names:
        assert m.TRADES_SCHEMA.field(name).type == t1_time_series.TRADES_SCHEMA.field(name).type
    assert m.DAILY_SCHEMA.equals(t1_time_series.DAILY_SCHEMA)


def test_the_summary_holds_the_fields_of_the_brief_and_no_frame(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = make_world(monkeypatch, tmp_path)
    prep = m.prepare(world.market)
    offsets = sh1_scoring.shift_offsets(prep.calendar_length, np.random.default_rng(45_520), count=5)
    result = sh1_scoring.score_line(prep, LINES[0], offsets=offsets)

    summary = m.summary_of(result)

    assert [field for field in summary.__dataclass_fields__] == [
        "record_id",
        "kind",
        "bars",
        "figure",
        "net",
        "net_funding",
        "trades_count",
        "years",
        "extras",
        "views",
    ]
    assert summary.record_id == LINES[0]
    assert summary.figure == result.figure
    assert summary.trades_count == int(summary.extras["trades"])
    assert summary.extras is not result.extras
    for value in (summary.years, summary.extras, summary.views):
        assert not any(isinstance(item, (pd.DataFrame, np.ndarray)) for item in value)


# 3. A whole run


def test_run_ends_with_both_files_and_every_planned_record_has_its_result(
    finished: Finished, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_small(monkeypatch)
    output = finished.output
    world = finished.world

    assert output.artifacts == ["trades.parquet", "daily.parquet"]
    assert leftovers(finished.run_dir) == ["daily.parquet", "trades.parquet"]
    assert [result.record_id for result in output.results] == IDS
    runner.validate_results(world.planned, output.results)

    prep = m.prepare(world.market)
    offsets = sh1_scoring.shift_offsets(prep.calendar_length, np.random.default_rng(45_521), count=5)
    for line in LINES:
        segment = next(r for r in output.results if r.record_id == line).segments[0]
        figure = sh1_scoring.score_line(prep, line, offsets=offsets).figure
        assert segment.label == "perp"
        assert segment.observed == figure
        assert segment.gross == figure
        assert segment.null_name == sh1_scoring.REGISTERED_NULL
        assert len(segment.null_draws) == 3
        assert "p" not in segment.extra
        assert 0.25 <= segment.extra["pSign"] <= 1.0
        for key in ("meanDrawTradesRegistered", "meanDrawTradesSign", "trades", "pShift", "clockFigure"):
            assert segment.extra[key] is not None
        assert "netFundingPerBar" in segment.extra
    control = next(r for r in output.results if r.record_id == BASELINE).segments[0]
    assert control.observed is None
    assert control.null_draws is None
    assert control.null_name is None
    assert control.gross == sh1_scoring.score_baseline(prep, offsets=offsets).figure
    assert "pSign" not in control.extra
    assert "meanDrawTradesRegistered" not in control.extra


def test_the_files_hold_each_line_in_declaration_order_and_reproduce_their_figures(
    finished: Finished, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_small(monkeypatch)
    trades_path = finished.run_dir / m.TRADES_FILE
    daily_path = finished.run_dir / m.DAILY_FILE
    with pq.ParquetFile(daily_path) as daily_file, pq.ParquetFile(trades_path) as trades_file:
        daily_ids = [name for name, _ in m._runs(daily_file)]
        trade_ids = [name for name, _ in m._runs(trades_file)]
    assert daily_ids == IDS
    assert BASELINE in trade_ids
    assert trade_ids == [name for name in IDS if name in set(trade_ids)]
    assert pq.ParquetFile(trades_path).schema_arrow.names == m.TRADES_SCHEMA.names

    gross = {result.record_id: result.segments[0].gross for result in finished.output.results}
    daily = pq.read_table(daily_path).to_pandas()
    for record_id in IDS:
        rows = daily[daily["recordId"] == record_id]
        assert set(rows["symbol"]) == set(TWO)
        figure = float(rows["gross"].sum()) / int(rows["bars"].sum())
        assert math.isclose(figure, gross[record_id], rel_tol=1e-9, abs_tol=1e-15)

    basis = m.basis_of(finished.world.market)
    trades = pq.read_table(trades_path).to_pandas()
    for record_id in IDS:
        for symbol in TWO:
            mine = trades[(trades["recordId"] == record_id) & (trades["symbol"] == symbol)].reset_index(drop=True)
            if mine.empty:
                continue
            settle_time, rate = basis.settlements[symbol]
            charges = sh1_scoring.trade_charges(
                mine, basis.frames[symbol]["openTime"].to_numpy(dtype=np.int64), settle_time, rate
            )
            assert np.array_equal(mine["fundingPaid"].to_numpy(dtype=np.float64), charges)
    assert m.check_files(basis, IDS, trades_path, daily_path, gross) == len(IDS)


def test_the_baseline_trade_is_charged_every_settlement_from_the_first_bar_to_the_close_of_the_last(
    finished: Finished,
) -> None:
    trades = pq.read_table(finished.run_dir / m.TRADES_FILE).to_pandas()
    rows = trades[trades["recordId"] == BASELINE]

    assert sorted(rows["symbol"]) == sorted(TWO)
    for row in rows.itertuples():
        # Settlements at T0 + k * 8 hours for k from 1 to 41 lie after the entry and at or before the last close.
        assert row.exitKind == "end"
        assert row.entryTime == T0
        assert row.exitTime == T0 + N_BARS * STEP
        assert row.exitIdx == N_BARS - 1
        assert math.isclose(row.fundingPaid, 41 * 0.0001, rel_tol=1e-12)
        assert row.sign == 1


def test_an_end_trade_exits_at_the_close_of_its_last_bar_and_every_other_trade_at_the_open_of_its_exit_bar(
    finished: Finished,
) -> None:
    trades = pq.read_table(finished.run_dir / m.TRADES_FILE).to_pandas()
    open_times = {symbol: finished.world.market[symbol].frame.frame["openTime"].to_numpy() for symbol in TWO}

    ended = 0
    for row in trades.itertuples():
        open_time = open_times[row.symbol]
        assert row.entryTime == open_time[row.entryIdx]
        if row.exitKind == "end":
            ended += 1
            assert row.exitTime == open_time[row.exitIdx] + STEP
        else:
            assert row.exitTime == open_time[row.exitIdx]
    assert ended >= 2


def test_a_net_per_trade_charges_an_end_trade_its_entry_only(finished: Finished) -> None:
    trades = pq.read_table(finished.run_dir / m.TRADES_FILE).to_pandas()

    for row in trades.itertuples():
        fills = 1.0 if row.exitKind == "end" else 2.0
        gross = row.sign * math.log(row.exitPrice / row.entryPrice)
        assert math.isclose(row.gross, gross, rel_tol=1e-12, abs_tol=1e-15)
        assert math.isclose(row.net, gross - fills * m.cost_of(row.symbol), rel_tol=1e-9, abs_tol=1e-12)


# 4. Row groups and the reading rule of `check_files`


def test_a_line_may_span_several_row_groups_and_check_files_accepts_it(
    grouped: Finished, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_small(monkeypatch)
    trades_path = grouped.run_dir / m.TRADES_FILE
    daily_path = grouped.run_dir / m.DAILY_FILE
    with pq.ParquetFile(trades_path) as trades_file, pq.ParquetFile(daily_path) as daily_file:
        trade_runs = m._runs(trades_file)
        daily_runs = m._runs(daily_file)
        assert all(
            len(groups) <= 1 or trades_file.metadata.row_group(groups[0]).num_rows <= 2 for _, groups in trade_runs
        )
    assert any(len(groups) > 1 for _, groups in trade_runs)
    assert all(len(groups) > 1 for _, groups in daily_runs)
    assert [name for name, _ in daily_runs] == IDS

    basis = m.basis_of(grouped.world.market)
    assert m.check_files(basis, IDS, trades_path, daily_path) == len(IDS)


def test_a_record_id_in_two_runs_that_are_not_adjacent_is_refused(
    grouped: Finished, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_small(monkeypatch)
    basis = m.basis_of(grouped.world.market)
    trades_path = grouped.run_dir / m.TRADES_FILE
    daily_path = grouped.run_dir / m.DAILY_FILE

    daily = row_groups(daily_path)
    again = write_groups(tmp_path / "daily-again.parquet", [*daily, daily[0]])
    with pytest.raises(m.ArtifactError, match="more than one run"):
        m.check_files(basis, IDS, trades_path, again)

    trades = row_groups(trades_path)
    first = of_line(trades, IDS[0])
    assert len(first) >= 2
    rest = [group for group in trades if group[0] != IDS[0]]
    split = write_groups(tmp_path / "trades-split.parquet", [first[0], *rest, *first[1:]])
    with pytest.raises(m.ArtifactError, match="more than one run"):
        m.check_files(basis, IDS, split, daily_path)


def test_files_out_of_the_order_planned_are_refused(
    grouped: Finished, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_small(monkeypatch)
    basis = m.basis_of(grouped.world.market)
    trades_path = grouped.run_dir / m.TRADES_FILE
    daily_path = grouped.run_dir / m.DAILY_FILE

    daily = row_groups(daily_path)
    swapped = [*of_line(daily, IDS[1]), *of_line(daily, IDS[0]), *[g for g in daily if g[0] not in IDS[:2]]]
    with pytest.raises(m.ArtifactError, match="order planned"):
        m.check_files(basis, IDS, trades_path, write_groups(tmp_path / "daily-swapped.parquet", swapped))

    trades = row_groups(trades_path)
    assert of_line(trades, IDS[0]) and of_line(trades, IDS[1])
    reordered = [*of_line(trades, IDS[1]), *of_line(trades, IDS[0]), *[g for g in trades if g[0] not in IDS[:2]]]
    with pytest.raises(m.ArtifactError, match="order planned"):
        m.check_files(basis, IDS, write_groups(tmp_path / "trades-swapped.parquet", reordered), daily_path)

    with pytest.raises(m.ArtifactError, match="order planned"):
        m.check_files(basis, IDS[:-1], trades_path, daily_path)


def test_a_row_group_that_holds_two_record_ids_is_refused(
    grouped: Finished, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_small(monkeypatch)
    basis = m.basis_of(grouped.world.market)
    daily = row_groups(grouped.run_dir / m.DAILY_FILE)
    merged = (IDS[0], pa.concat_tables([of_line(daily, IDS[0])[0][1], of_line(daily, IDS[1])[0][1]]))
    path = write_groups(tmp_path / "daily-merged.parquet", [merged])

    with pytest.raises(m.ArtifactError, match="exactly one record id"):
        m.check_files(basis, IDS, grouped.run_dir / m.TRADES_FILE, path)


# 5. The check of a line


def checked_line(finished: Finished, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, pa.Table, pa.Table, float]:
    patch_small(monkeypatch)
    basis = m.basis_of(finished.world.market)
    trades, daily = read_line(finished.run_dir, LINES[0])
    figure = next(r for r in finished.output.results if r.record_id == LINES[0]).segments[0].gross
    assert trades.num_rows > 0
    m.check_line(basis, LINES[0], trades, daily, figure)
    return basis, trades, daily, figure


def test_a_line_of_the_files_passes_its_own_check(finished: Finished, monkeypatch: pytest.MonkeyPatch) -> None:
    basis, trades, daily, _ = checked_line(finished, monkeypatch)

    m.check_line(basis, LINES[0], trades, daily)


def test_a_wrong_figure_is_refused(finished: Finished, monkeypatch: pytest.MonkeyPatch) -> None:
    basis, trades, daily, figure = checked_line(finished, monkeypatch)

    with pytest.raises(m.ArtifactError, match="not the figure of the line"):
        m.check_line(basis, LINES[0], trades, daily, figure + 1e-3)


@pytest.mark.parametrize(
    ("column", "match"),
    [
        ("exitTime", "an exitTime"),
        ("entryTime", "an entryTime"),
        ("fundingPaid", "the funding of a trade"),
        ("exitPrice", "is not what the trades and the bars rebuild"),
    ],
)
def test_a_changed_trade_column_is_refused(
    finished: Finished, monkeypatch: pytest.MonkeyPatch, column: str, match: str
) -> None:
    basis, trades, daily, figure = checked_line(finished, monkeypatch)
    values = trades.column(column).to_numpy().copy()
    values[0] = values[0] * 1.5 if column == "exitPrice" else values[0] + (1 if column.endswith("Time") else 1e-6)

    with pytest.raises(m.ArtifactError, match=match):
        m.check_line(basis, LINES[0], replace_column(trades, column, values), daily, figure)


def test_a_changed_daily_row_and_a_row_of_another_line_are_refused(
    finished: Finished, monkeypatch: pytest.MonkeyPatch
) -> None:
    basis, trades, daily, figure = checked_line(finished, monkeypatch)
    gross = daily.column("gross").to_numpy().copy()
    gross[0] += 0.5

    with pytest.raises(m.ArtifactError, match="the daily gross is not what"):
        m.check_line(basis, LINES[0], trades, replace_column(daily, "gross", gross), figure)
    other = np.array([LINES[1]] * trades.num_rows, dtype=object)
    with pytest.raises(m.ArtifactError, match="belongs to another line"):
        m.check_line(basis, LINES[0], replace_column(trades, "recordId", other), daily, figure)
    with pytest.raises(m.ArtifactError, match="other columns"):
        m.check_line(basis, LINES[0], trades.drop_columns(["unit"]), daily, figure)


def test_a_line_with_no_trade_has_an_empty_trades_table(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    world = make_world(monkeypatch, tmp_path)
    prep = m.prepare(world.market)
    offsets = sh1_scoring.shift_offsets(prep.calendar_length, np.random.default_rng(45_522), count=5)
    result = sh1_scoring.score_line(prep, LINES[0], offsets=offsets)
    bare = replace(
        result,
        trades={symbol: frame.iloc[0:0] for symbol, frame in result.trades.items()},
        funding={symbol: np.empty(0) for symbol in result.trades},
    )

    table = m.trades_table(bare, m.basis_of(world.market))

    assert table.num_rows == 0
    assert table.schema.names == m.TRADES_SCHEMA.names


# 6. Refusals and cleanup


def test_a_planted_failure_of_the_check_stops_the_run_before_the_draws_and_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = make_world(monkeypatch, tmp_path)
    real = m.trades_table

    def tampered(result: Any, basis: Any) -> pa.Table:
        table = real(result, basis)
        if not table.num_rows:
            return table
        return replace_column(
            table,
            "exitPrice",
            np.concatenate(([table.column("exitPrice")[0].as_py() * 1.5], table.column("exitPrice").to_numpy()[1:])),
        )

    monkeypatch.setattr(m, "trades_table", tampered)
    monkeypatch.setattr(sh1_scoring, "run_draws", fail_if_called)

    with pytest.raises(m.ArtifactError, match="not what the trades and the bars rebuild"):
        m.run(world.context, world.planned)

    assert leftovers(world.context.run_dir) == []


def test_a_terminated_real_pass_leaves_no_final_file_and_no_partial(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = make_world(monkeypatch, tmp_path)
    real = sh1_scoring.score_real

    def dying(prep: Any, lines: Any, *, offsets: Any, baseline: bool = True) -> Iterator[Any]:
        inner = real(prep, lines, offsets=offsets, baseline=baseline)
        yield next(inner)
        yield next(inner)
        raise m.Terminated(m.TERMINATE_CODE)

    monkeypatch.setattr(sh1_scoring, "score_real", dying)
    monkeypatch.setattr(sh1_scoring, "run_draws", fail_if_called)

    with pytest.raises(m.Terminated):
        m.run(world.context, world.planned)

    assert leftovers(world.context.run_dir) == []


def test_a_sigterm_inside_the_block_raises_terminated_and_the_old_handler_returns() -> None:
    before = signal.getsignal(signal.SIGTERM)

    with m._sigterm_raises():
        handler = signal.getsignal(signal.SIGTERM)
        assert handler is not before
        with pytest.raises(m.Terminated) as raised:
            handler(signal.SIGTERM, None)  # type: ignore[operator]
        assert raised.value.code == 143

    assert signal.getsignal(signal.SIGTERM) == before


@pytest.mark.parametrize("name", SEALED_NAMES)
def test_a_run_folder_that_holds_an_artifact_is_refused_before_anything_is_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    world = make_world(monkeypatch, tmp_path)
    run_dir = world.context.run_dir
    run_dir.mkdir(parents=True)
    held = run_dir / name
    held.write_bytes(b"held")
    monkeypatch.setattr(m, "load_market", fail_if_called)
    monkeypatch.setattr(m, "basis_of", fail_if_called)
    monkeypatch.setattr(sh1_scoring, "score_real", fail_if_called)

    with pytest.raises(m.ArtifactError, match="exists already"):
        m.run(world.context, world.planned)

    assert held.read_bytes() == b"held"
    assert sorted(path.name for path in run_dir.iterdir()) == [name]
    assert m._MARKET  # the market that `plan` kept was not taken


def test_a_wrong_declaration_hash_and_wrong_planned_records_are_refused_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = make_world(monkeypatch, tmp_path)
    monkeypatch.setattr(m, "load_market", fail_if_called)
    monkeypatch.setattr(sh1_scoring, "score_real", fail_if_called)

    with pytest.raises(m.ConfigError, match="differs from the rebuilt one"):
        m.run(context_for(tmp_path, declaration_hash="0" * 64), world.planned)
    with pytest.raises(ValueError, match="not the lines of the declaration"):
        m.run(world.context, world.planned[1:])

    assert not world.context.run_dir.exists()
    assert m._MARKET


def test_the_market_is_taken_from_plan_or_loaded_again_and_refused_as_plan_refuses_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = make_world(monkeypatch, tmp_path)
    monkeypatch.setattr(m, "load_market", fail_if_called)

    market, prep = m._market_and_prepared(world.context)

    assert market is world.market
    assert isinstance(prep, sh1_scoring.Prepared)
    assert not m._MARKET

    again = make_market()
    monkeypatch.setattr(m, "load_market", lambda paths: again)
    market, prep = m._market_and_prepared(world.context)
    assert market is again
    assert isinstance(prep, sh1_scoring.Prepared)

    short = {"BTCUSDT": again["BTCUSDT"], "ETHUSDT": hand_coin("ETHUSDT", m.walk_frame(45_512, 100).copy())}
    monkeypatch.setattr(m, "load_market", lambda paths: short)
    with pytest.raises(m.ConfigError, match="ETHUSDT: the coin has fewer than"):
        m._market_and_prepared(world.context)
    swapped = {"ETHUSDT": again["ETHUSDT"], "BTCUSDT": again["BTCUSDT"]}
    monkeypatch.setattr(m, "load_market", lambda paths: swapped)
    with pytest.raises(m.ConfigError, match="in order"):
        m._market_and_prepared(world.context)


# 7. Memory


def test_no_line_result_is_alive_when_the_next_line_is_scored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    world = make_world(monkeypatch, tmp_path)
    real = sh1_scoring.score_real
    refs: list[weakref.ref[Any]] = []
    alive_before_each: list[int] = []

    def watched(prep: Any, lines: Any, *, offsets: Any, baseline: bool = True) -> Iterator[Any]:
        inner = real(prep, lines, offsets=offsets, baseline=baseline)
        while True:
            alive_before_each.append(sum(ref() is not None for ref in refs))
            try:
                pair = next(inner)
            except StopIteration:
                return
            refs.append(weakref.ref(pair[1]))
            yield pair
            del pair

    monkeypatch.setattr(sh1_scoring, "score_real", watched)
    monkeypatch.setattr(sh1_scoring, "run_draws", stop_run)

    with pytest.raises(StopRun):
        m.run(world.context, world.planned)

    assert len(refs) == len(IDS)
    assert alive_before_each == [0] * (len(IDS) + 1)
    assert leftovers(world.context.run_dir) == []


# 8. Results


def draw_result(record_id: str, figure: float, trades: int) -> sh1_scoring.DrawResult:
    return sh1_scoring.DrawResult(figures={record_id: figure}, trades={record_id: trades})


def planned_item(record_id: str, kind: str) -> Any:
    return runner.Planned(
        record_id=record_id,
        kind=kind,
        universe="BTCUSDT,ETHUSDT",
        span=(T0, T0 + STEP),
        input="price-ohlcv",
        horizon="1h",
        target="direction" if kind == "trial" else "control",
        configurations=1,
    )


def hand_summary(record_id: str, kind: str, extras: dict[str, float | None]) -> Any:
    return m.Summary(
        record_id=record_id,
        kind=kind,
        bars=10,
        figure=0.5,
        net=0.4,
        net_funding=None,
        trades_count=3,
        years=((2020, 10, 0.5, 0.4, None, 0.1, None, 0.3, None),),
        extras=extras,
        views={"pShift": 0.25},
    )


def test_a_trial_result_has_the_gross_figure_the_registered_draws_and_both_p_values() -> None:
    record_id = LINES[0]
    outcomes = {
        sh1_scoring.REGISTERED_NULL: [draw_result(record_id, f, n) for f, n in ((0.1, 2), (0.5, 4), (0.9, 6))],
        sh1_scoring.SIGN_NULL: [draw_result(record_id, f, n) for f, n in ((0.1, 1), (0.2, 2), (0.3, 3))],
    }

    result, p, p_sign = m.to_result(
        planned_item(record_id, "trial"), hand_summary(record_id, "trial", {"trades": 3.0}), outcomes, "cost text"
    )

    (segment,) = result.segments
    assert result.cost == "cost text"
    assert segment.label == "perp"
    assert segment.gross == 0.5
    assert segment.net == 0.4
    assert segment.observed == 0.5
    assert segment.null_name == sh1_scoring.REGISTERED_NULL
    assert list(segment.null_draws) == [0.1, 0.5, 0.9]
    assert p == 0.75  # (1 + 2 draws at or above 0.5) / (1 + 3)
    assert p_sign == 0.25
    assert segment.years == (runner.Year(year=2020, n=10, gross=0.5, net=0.4),)
    assert segment.extra["pSign"] == 0.25
    assert segment.extra["meanDrawTradesRegistered"] == 4.0
    assert segment.extra["meanDrawTradesSign"] == 2.0
    assert segment.extra["trades"] == 3.0
    assert segment.extra["pShift"] == 0.25
    assert segment.extra["netFundingPerBar"] is None
    assert "p" not in segment.extra


def test_netfundingperbar_of_the_extras_is_kept_and_a_trial_line_needs_its_draws() -> None:
    record_id = LINES[0]
    item = planned_item(record_id, "trial")

    result, _, _ = m.to_result(
        planned_item(BASELINE, "control"), hand_summary(BASELINE, "control", {"netFundingPerBar": 0.01}), None, "c"
    )
    assert result.segments[0].extra["netFundingPerBar"] == 0.01
    with pytest.raises(ValueError, match="needs both nulls"):
        m.to_result(item, hand_summary(record_id, "trial", {}), None, "c")


def test_a_control_result_has_its_figures_and_no_null_and_no_p() -> None:
    result, p, p_sign = m.to_result(
        planned_item(BASELINE, "control"), hand_summary(BASELINE, "control", {"trades": 2.0}), None, "cost"
    )

    (segment,) = result.segments
    assert (p, p_sign) == (None, None)
    assert segment.gross == 0.5
    assert segment.net == 0.4
    assert segment.observed is None
    assert segment.null_draws is None
    assert segment.null_name is None
    assert "pSign" not in segment.extra


def test_cost_text_says_that_neither_the_cost_nor_the_funding_is_in_the_tested_figure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(m, "COINS", TWO)

    text = m.cost_text()

    for words in (
        "taker fee",
        "BTCUSDT",
        "ETHUSDT",
        "The tested figure is gross",
        "neither the cost nor the funding is in it",
        "A trade marked open at the end pays its entry only, in every line, the baseline included.",
    ):
        assert words in text
    assert "SOLUSDT" not in text
    assert "SOLUSDT" in m.cost_text(["SOLUSDT"])


def test_the_file_hash_is_taken_in_chunks_of_one_mebibyte(tmp_path: Path) -> None:
    path = tmp_path / "big.bin"
    path.write_bytes(b"abc" * 900_000)

    assert m.file_sha256(path) == hashlib.sha256(b"abc" * 900_000).hexdigest()


# 9. The report


def test_the_report_holds_every_section_in_order_and_the_lines_in_order(finished: Finished) -> None:
    output = finished.output

    assert [section.splitlines()[0] for section in output.sections] == [
        "## Declaration",
        "## Preflight",
        "## Lines",
        "## Per calendar year",
        "## Holding",
        "## Notes",
        "## Artifacts",
    ]
    for section in output.sections[2:5]:
        positions = [section.index(f"| {record_id} |") for record_id in IDS]
        assert positions == sorted(positions)
    lines = output.sections[2]
    assert lines.rstrip().splitlines()[-1].startswith(f"| {BASELINE} |")
    assert "meanDrawTradesRegistered" in lines
    assert "pShift" in lines
    assert "grossMinusClock" in lines
    declaration = output.sections[0]
    for seed in (45_501, 45_502, 45_503, 45_504):
        assert str(seed) in declaration


def test_the_header_and_the_sections_hold_no_date_from_2025_on_and_name_the_end_by_its_constant(
    finished: Finished,
) -> None:
    output = finished.output
    text = "\n".join([*output.header, *output.sections])
    phrase = "the end of exploration (`EXPLORE_END`, exclusive)"

    dates = re.findall(r"\b(\d{4})-(\d{2})-(\d{2})", text)
    assert all(int(year) < 2025 for year, _, _ in dates)
    assert output.header[0] == "SANDBOX, exploration, no claim."
    assert phrase in "\n".join(output.header)
    assert phrase in output.sections[5]
    assert "Study sh1-short-holds" in output.header[1]
    assert any(line.startswith("Cost model: ") and "neither the cost nor the funding" in line for line in output.header)


def test_the_notes_quote_the_two_paragraphs_on_the_tested_figure(finished: Finished) -> None:
    notes = finished.output.sections[5]

    assert "**Tested figure of a line (gate B2, the lead's choice, third question for the owner):**" in notes
    assert "**What that choice means for a sealed read (clause C4).**" in notes
    assert "The third owner question says so." in notes
    assert "`pShift` (the same holds on other days) and the clock view" in notes
    assert "decide nothing" in notes
    assert "none is a sealed read" in notes
    assert "SANDBOX, exploration, no claim" in notes


def test_the_artifact_section_names_the_files_with_their_rows_sizes_and_sha256(finished: Finished) -> None:
    section = finished.output.sections[6]

    for name in m.ARTIFACT_FILES:
        path = finished.run_dir / name
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        with pq.ParquetFile(path) as handle:
            rows = handle.metadata.num_rows
        assert f"| {name} | {rows} | {path.stat().st_size} | {digest} |" in section
    assert f"{len(IDS)} lines were rebuilt" in section


# 10. Source tests


def top_level_functions(tree: ast.Module) -> list[ast.FunctionDef]:
    return [node for node in tree.body if isinstance(node, ast.FunctionDef)]


def call_names(node: ast.AST) -> list[str]:
    return [
        call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
    ]


def test_the_module_draws_only_in_walk_frame_and_in_step_3_of_run_and_declares_its_counts() -> None:
    source = Path(m.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    drawers = {node.name for node in top_level_functions(tree) if "default_rng" in call_names(node)}
    assert drawers == {"walk_frame", "_run"}
    (run_node,) = [node for node in top_level_functions(tree) if node.name == "_run"]
    assert call_names(run_node).count("default_rng") == 1
    (call,) = [
        node for node in ast.walk(run_node) if isinstance(node, ast.Call) and call_names(node)[:1] == ["default_rng"]
    ]
    (argument,) = call.args
    assert isinstance(argument, ast.List)
    (seed,) = argument.elts
    assert isinstance(seed, ast.Attribute)
    assert seed.attr == "SHIFT_VIEW_SEED"
    assert isinstance(seed.value, ast.Name)
    assert seed.value.id == "sh1_declaration"

    (offsets_call,) = [
        node
        for node in ast.walk(run_node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "shift_offsets"
    ]
    assert [(kw.arg, getattr(kw.value, "id", None)) for kw in offsets_call.keywords] == [("count", "SHIFT_COUNT")]
    (draws_call,) = [
        node
        for node in ast.walk(run_node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run_draws"
    ]
    assert ("draws", "DRAWS") in [(kw.arg, getattr(kw.value, "id", None)) for kw in draws_call.keywords]

    declared = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("DRAWS", "SHIFT_COUNT"):
                value = node.value
                assert isinstance(value, ast.Attribute)
                assert isinstance(value.value, ast.Name)
                declared[node.targets[0].id] = f"{value.value.id}.{value.attr}"
    assert declared == {"DRAWS": "sh1_declaration.N_NULL_DRAWS", "SHIFT_COUNT": "sh1_declaration.N_SHIFT_OFFSETS"}
    assert m.DRAWS == sh1_declaration.N_NULL_DRAWS
    assert m.SHIFT_COUNT == sh1_declaration.N_SHIFT_OFFSETS


def test_the_module_never_calls_the_functions_of_t1_that_read_fields_sh1_does_not_have() -> None:
    tree = ast.parse(Path(m.__file__).read_text(encoding="utf-8"))
    refused = {"trades_table", "daily_table", "check_line", "check_files", "traits_of", "to_result"}
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if isinstance(owner, ast.Name) and owner.id in ("t1_time_series", "t1_cells", "t1_bars"):
                assert node.func.attr not in refused, node.lineno
            if isinstance(owner, ast.Name) and owner.id == "t1_time_series":
                called.add(node.func.attr)
        if isinstance(node, ast.ImportFrom) and node.module and node.module.endswith("t1_time_series"):
            assert not ({alias.name for alias in node.names} & refused)
    assert called == {"rebuild_returns", "daily_of"}


def test_the_seeds_of_this_file_are_those_of_the_range_and_none_is_reserved() -> None:
    path = Path(__file__)
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    reserved = set(RESERVED)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name == "default_rng":
                (argument,) = node.args
                assert isinstance(argument, ast.Constant) and not isinstance(argument.value, bool), node.lineno
                assert isinstance(argument.value, int) and 45_500 <= argument.value <= 45_599, node.lineno
            assert name not in ("causal_cases", "run_study", "check_all", "check_causal"), node.lineno
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert node.value not in reserved, node.lineno
    for number in reserved:
        assert str(number) not in source
    walk_seeds = [
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", "") == "walk_frame"
        and isinstance(node.args[0], ast.Constant)
    ]
    assert walk_seeds
    assert all(45_500 <= seed <= 45_599 for seed in walk_seeds)
