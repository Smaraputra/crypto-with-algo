"""Tests for the artifacts of study C1m (brief 31d2): the book files, the single-coin files, the features file, the
transaction around the six and the run that plugs them in.

Synthetic and hand-made data only: panels drawn here (the helpers of the other C1m test files), no file under `data/`,
no pull, no network. Nothing is dated 2025-01-01 or later except the frames that test the refusal of it. A separate file
from `test_sandbox_c1m_study.py` because that one is close to 2,000 lines.
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import math
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_c1m_cells as ct
import test_sandbox_c1m_study as st

from sandbox import EXPLORE_END_MS, book, c1m_cells, c1m_single, runner, x1_cells
from sandbox import c1m_declaration as decl
from sandbox import c1m_features as feat
from sandbox.atlas import bar_returns
from sandbox.runlog import MARK
from sandbox.studies import c1m_carry_positioning as m
from sandbox.studies import x1_cross_section as x1s

m1 = importlib.import_module("sandbox.studies.m1_atlas")

DAY_MS = 86_400_000
DRAWS = 40
SINGLE_DRAWS = 5
SEALED_SHIFT = 5_000 * DAY_MS


# Helpers on parquet files


def read_groups(path: Path) -> tuple[pa.Schema, list[pa.Table]]:
    file = pq.ParquetFile(path)
    schema = file.schema_arrow
    tables = [file.read_row_group(g) for g in range(file.metadata.num_row_groups)]
    file.close()
    return schema, tables


def write_groups(path: Path, schema: pa.Schema, tables: list[pa.Table]) -> None:
    with pq.ParquetWriter(path, schema, compression="zstd") as writer:
        for table in tables:
            writer.write_table(table)


def rewrite(path: Path, change: Callable[[list[pa.Table]], list[pa.Table]]) -> None:
    schema, tables = read_groups(path)
    write_groups(path, schema, change(tables))


def corrupt(path: Path, group: int, column: str, row: int, new: Callable[[Any], Any]) -> None:
    """Change one value of one column of one row group and leave the file's groups and schema as they were."""

    def change(tables: list[pa.Table]) -> list[pa.Table]:
        table = tables[group]
        field = table.schema.field(column)
        values = table.column(column).to_numpy(zero_copy_only=False).copy()
        values[row] = new(values[row])
        mask = np.isnan(values) if field.type == pa.float64() else None
        tables[group] = table.set_column(
            table.schema.get_field_index(column), column, pa.array(values, field.type, mask=mask)
        )
        return tables

    rewrite(path, change)


def frame_of(path: Path) -> pd.DataFrame:
    return pq.read_table(path).to_pandas()


# 1. Constants, schemas and copies


def test_the_file_names_are_the_six_in_the_order_of_the_brief_and_the_book_ones_are_x1s() -> None:
    assert m.ARTIFACT_FILES == (
        "daily.parquet",
        "weights.parquet",
        "funding.parquet",
        "single-daily.parquet",
        "single-trades.parquet",
        "features.parquet",
    )
    assert m.BOOK_FILES == x1s.ARTIFACT_FILES
    assert (m.BOOK_CELL, m.TWIN_PREFIX) == (x1s.BOOK_CELL, x1s.TWIN_PREFIX)
    assert m.SINGLE_FILES == (m.SINGLE_DAILY_FILE, m.SINGLE_TRADES_FILE)
    assert len(set(m.ARTIFACT_FILES)) == 6


def test_the_constants_copied_from_x1_equal_x1s() -> None:
    assert m.PARTIAL_SUFFIX == x1s.PARTIAL_SUFFIX
    assert m.CONSISTENCY_TOL == x1s.CONSISTENCY_TOL
    assert m.PARQUET_COMPRESSION == x1s.PARQUET_COMPRESSION
    assert m.FUNDING_CHECK_STRIDE == x1s.FUNDING_CHECK_STRIDE == 1
    assert m.FUNDING_CHECK_SEED == x1s.FUNDING_CHECK_SEED
    assert m.FUNDING_CHECK_LIMIT_SECONDS == x1s.FUNDING_CHECK_LIMIT_SECONDS
    assert m.HOUR_MS == x1s.HOUR_MS
    assert m.BOOK_DAILY_COLUMNS == x1s.DAILY_COLUMNS


def test_the_book_schemas_are_x1s_and_the_single_schemas_are_m1s() -> None:
    assert m.BOOK_DAILY_SCHEMA is x1s.DAILY_SCHEMA
    assert m.BOOK_WEIGHTS_SCHEMA is x1s.WEIGHTS_SCHEMA
    assert m.BOOK_FUNDING_SCHEMA is x1s.FUNDING_SCHEMA
    assert m.SINGLE_DAILY_SCHEMA is m1.DAILY_SCHEMA
    assert m.SINGLE_TRADES_SCHEMA is m1.TRADES_SCHEMA
    assert (m.CONSISTENCY_REL_TOL, m.CONSISTENCY_ABS_TOL) == (m1.CONSISTENCY_REL_TOL, m1.CONSISTENCY_ABS_TOL)
    assert tuple(m.SINGLE_DAILY_SCHEMA.names) == c1m_single.DAILY_COLUMNS
    assert tuple(m.SINGLE_TRADES_SCHEMA.names) == c1m_single.TRADES_COLUMNS


def test_expected_books_are_x1s_rule_on_the_carrier() -> None:
    for line in (
        decl.C1mCell("doi", 7, "mom", 7, 30, "q5", 0),
        decl.C1mCell("doi", 7, "mom", 7, 30, "q5", 1),
        decl.C1mCell("fdelta", 30, "rev", 28, 100, "rk", 0),
        decl.C1mCell("fdelta", 1, "mom", 1, 30, "q5", 0),
    ):
        names = m.expected_books(line)
        assert names == x1s.expected_books(decl.carrier(line))
        assert names[0] == "cell"
        lags = decl.stale_lags(line)
        assert names[1:] == (() if line.delay == 1 else tuple(f"twin-{lag}" for lag in lags))
    # fdelta at L = 30 takes the one-lag branch (Lc = 60), a signal at L = 30 has three lags
    assert len(m.expected_books(decl.C1mCell("fdelta", 30, "mom", 7, 30, "q5", 0))) == 2
    assert len(m.expected_books(decl.C1mCell("doi", 30, "mom", 7, 30, "q5", 0))) == 4


# 2. The book writer against X1's writer


TIE_LINES = (
    ("doi", 7, "mom", 7, 30, "q5"),
    ("lsrTop", 1, "rev", 1, 100, "rk"),
    ("taker", 7, "rev", 7, 30, "rk"),
    ("oipx", 7, "mom", 1, 30, "q5"),
    ("fdelta", 1, "mom", 7, 30, "q5"),
    ("bchg", 30, "mom", 7, 30, "q5"),
)


@dataclass(frozen=True)
class Tie:
    panel: book.Panel
    funding: dict[str, pd.DataFrame]
    x1_prep: x1_cells.Prepared
    prep: c1m_cells.C1mPrepared
    lines: list[decl.C1mCell]
    x1_lines: list[book.Cell]
    controls: tuple[str, ...]
    x1_controls: tuple[str, ...]
    scored: list[Any]
    x1_scored: list[Any]


@pytest.fixture(scope="module")
def tie() -> Tie:
    """A panel where each C1m cell's score matrix is X1's `ret` score at the carrier's window (the stand-in of the 31c1
    tie), so the C1m engine and X1's engine see the same series and X1's writer is the original of C1m's."""
    panel = ct.make_market(200, 40, seed=3, gap_prob=0.02)
    funding = ct.funding_frames(panel)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    lines = [decl.C1mCell(*spec, delay) for delay in (0, 1) for spec in TIE_LINES]
    matrices = ct.random_matrices(panel)
    for line in lines:
        matrices[(line.signal, line.L)] = x1_prep.score("ret", decl.carrier(line).L, 0)
    prep = c1m_cells.prepare_c1m(panel, funding, ct.to_scores(panel, matrices), scores_panel=panel)
    x1_lines = [
        book.Cell("ret", decl.carrier(line).L, 0, line.direction, line.H, line.U, line.weights, line.delay)
        for line in lines
    ]
    controls = ("c1m-eqw-H7-U30", decl.BASELINE_FLAT_ID)
    x1_controls = ("x1-ew-H7-U30", x1_cells.BASELINE_FLAT_ID)
    kwargs: dict[str, Any] = {
        "module_seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "workers": 1,
        "draws": DRAWS,
        "sign_draws": DRAWS,
    }
    scored = c1m_cells.score_all(prep, lines, controls, **kwargs)
    x1_scored = x1_cells.score_all(x1_prep, x1_lines, x1_controls, **kwargs)
    assert [r.status for r in scored] == [r.status for r in x1_scored]
    assert sum(r.status == x1_cells.STATUS_OK for r in scored) >= 8
    return Tie(panel, funding, x1_prep, prep, lines, x1_lines, controls, x1_controls, scored, x1_scored)


def test_the_three_book_files_equal_x1s_value_for_value_except_the_cell_ids(tie: Tie, tmp_path: Path) -> None:
    mine_dir, theirs_dir = tmp_path / "mine", tmp_path / "theirs"
    report = m.write_book_artifacts(tie.prep, tie.funding, tie.lines, tie.controls, tie.scored, mine_dir)
    x1s.write_artifacts(tie.x1_prep, tie.funding, tie.x1_lines, tie.x1_controls, tie.x1_scored, theirs_dir)
    ids = {book.cell_id(x): decl.line_id(c) for x, c in zip(tie.x1_lines, tie.lines, strict=True)}
    ids.update(zip(tie.x1_controls, tie.controls, strict=True))
    assert report.names == m.BOOK_FILES and report.check.lines == sum(
        r.status == x1_cells.STATUS_OK for r in tie.scored[: len(tie.lines)]
    ) + len(tie.controls)
    for name in m.BOOK_FILES:
        mine, theirs = frame_of(mine_dir / name), frame_of(theirs_dir / name)
        assert list(mine.columns) == list(theirs.columns) and len(mine) == len(theirs) > 0, name
        assert (theirs["cell"].map(ids) == mine["cell"]).all(), name
        pd.testing.assert_frame_equal(mine.drop(columns="cell"), theirs.drop(columns="cell"), check_exact=True)
        a, b = pq.ParquetFile(mine_dir / name), pq.ParquetFile(theirs_dir / name)
        assert a.schema_arrow.remove_metadata().equals(b.schema_arrow.remove_metadata())
        assert a.metadata.num_row_groups == b.metadata.num_row_groups
        assert a.schema_arrow.metadata[b"mark"] == MARK.encode("utf-8")
    assert not list(mine_dir.glob("*.partial"))


def refused(call: Callable[[], Any], error: type[Exception]) -> str:
    try:
        call()
    except error:
        return "refused"
    return "ok"


def test_each_book_helper_equals_its_x1_original(tie: Tie, tmp_path: Path) -> None:
    base, x1_prep = tie.prep.base, tie.x1_prep
    assert np.array_equal(m._growth(base), x1s._growth(x1_prep))
    seen_delays = set()
    for index, line in enumerate(tie.lines):
        result, x1_result = tie.scored[index], tie.x1_scored[index]
        if result.status != x1_cells.STATUS_OK:
            continue
        x1_cell, carrier = tie.x1_lines[index], decl.carrier(line)
        seen_delays.add(line.delay)
        assert book.stale_lags(carrier) == book.stale_lags(x1_cell)
        score = feat.signal_matrix(tie.prep.scores, line.signal, line.L)
        mine_book = m._own_book(base, score, carrier)
        theirs_book = x1s._cell_book(x1_prep, x1_cell)
        for field in ("gross", "cost", "funding", "W", "traded", "exits"):
            assert np.array_equal(getattr(mine_book, field), getattr(theirs_book, field)), (line, field)
        assert np.array_equal(m._funding_dense(base, mine_book.W), x1s._funding_dense(x1_prep, mine_book.W))
        start = int(result.start)
        name = decl.line_id(line)
        mine_cost = m._cost_matrix(base, score, carrier, mine_book, name)
        theirs_cost = x1s._cost_matrix(x1_prep, x1_cell, theirs_book)
        assert np.array_equal(mine_cost, theirs_cost)
        for mine_part, theirs_part in zip(
            m._trade_split(base, score, carrier), x1s._trade_split(x1_prep, x1_cell), strict=True
        ):
            assert np.array_equal(mine_part, theirs_part)
        mine_rows = m._rows_of(base, "cell", mine_book, mine_cost, start)
        theirs_rows = x1s._rows_of(x1_prep, "cell", theirs_book, theirs_cost, start)
        assert mine_rows.book == theirs_rows.book
        for mine_dict, theirs_dict in (
            (mine_rows.weights, theirs_rows.weights),
            (mine_rows.funding, theirs_rows.funding),
        ):
            assert list(mine_dict) == list(theirs_dict)
            for key in mine_dict:
                assert np.array_equal(mine_dict[key], theirs_dict[key]), key
        mine_all = m.book_line_rows(tie.prep, line, result)
        theirs_all = x1s.book_rows(x1_prep, x1_cell, x1_result)
        assert [p.book for p in mine_all] == [p.book for p in theirs_all]
        assert len(mine_all) == len(m.expected_books(line))
        for a, b in zip(mine_all, theirs_all, strict=True):
            assert all(np.array_equal(a.weights[k], b.weights[k]) for k in a.weights)
            assert all(np.array_equal(a.funding[k], b.funding[k]) for k in a.funding)
    assert seen_delays == {0, 1}
    # the tables and the group helpers
    mine_table = m._book_daily_table(decl.line_id(tie.lines[0]), tie.scored[0])
    theirs_table = x1s._daily_table(book.cell_id(tie.x1_lines[0]), tie.x1_scored[0])
    assert mine_table.drop_columns("cell").equals(theirs_table.drop_columns("cell"))
    control, x1_control = tie.scored[len(tie.lines)], tie.x1_scored[len(tie.lines)]
    assert m._book_daily_table("c", control).equals(x1s._daily_table("c", x1_control))
    flat, x1_flat = tie.scored[-1], tie.x1_scored[-1]
    assert m._book_daily_table("c", flat).equals(x1s._daily_table("c", x1_flat))
    columns = {"day": np.arange(3, dtype=np.int64) * DAY_MS, "symbol": np.array(["A", "B", "C"]), "funding": np.ones(3)}
    assert m._book_table(m.BOOK_FUNDING_SCHEMA, "x", "cell", columns).equals(
        x1s._table(x1s.FUNDING_SCHEMA, "x", "cell", columns)
    )
    mine_dir, theirs_dir = tmp_path / "mine", tmp_path / "theirs"
    m.write_book_artifacts(tie.prep, tie.funding, tie.lines, tie.controls, tie.scored, mine_dir)
    x1s.write_artifacts(tie.x1_prep, tie.funding, tie.x1_lines, tie.x1_controls, tie.x1_scored, theirs_dir)
    for name, keys in (("daily.parquet", ("cell",)), ("weights.parquet", ("cell", "book"))):
        mine_file, theirs_file = pq.ParquetFile(mine_dir / name), pq.ParquetFile(theirs_dir / name)
        mine_keys, theirs_keys = m._group_keys(mine_file, keys), x1s._group_keys(theirs_file, keys)
        assert len(mine_keys) == len(theirs_keys) > 0
        assert [k[1:] for k in mine_keys] == [k[1:] for k in theirs_keys]
        assert list(m._unique_groups(mine_file, keys, name).values()) == list(
            x1s._unique_groups(theirs_file, keys, name).values()
        )
    # the byte count of a file read by both functions (the ids differ in length between the two writers' files)
    for path in (mine_dir / "weights.parquet", theirs_dir / "weights.parquet"):
        assert m._bytes_by_cell(path) == x1s._bytes_by_cell(path)
    assert len(m._bytes_by_cell(mine_dir / "weights.parquet")) == len(set(k[0] for k in mine_keys))
    ids = [f"line-{i}" for i in range(40)]
    for stride in (1, 3, 10):
        assert m._funding_sample(ids, stride, 7) == x1s._funding_sample(ids, stride, 7)
    assert m._funding_sample([], 10, 7) == x1s._funding_sample([], 10, 7) == set()
    a, b = np.array([1.0, np.nan]), np.array([1.0, np.nan])
    assert m._same(a, b) is x1s._same(a, b) is True
    assert m._same(a, np.array([1.0, 2.0])) is x1s._same(a, np.array([1.0, 2.0])) is False
    one, other = np.array([1.0]), np.array([1.0])
    for gap in (5e-13, 5e-12):
        assert m._close(one, other + gap) is x1s._close(one, other + gap)


def test_the_settlement_funding_dense_and_cost_column_helpers_equal_x1s(tie: Tie) -> None:
    base, x1_prep = tie.prep.base, tie.x1_prep
    index = next(
        i for i, line in enumerate(tie.lines) if line.delay == 1 and tie.scored[i].status == x1_cells.STATUS_OK
    )
    line, x1_cell = tie.lines[index], tie.x1_lines[index]
    own = m._own_book(base, feat.signal_matrix(tie.prep.scores, line.signal, line.L), decl.carrier(line))
    start = int(tie.scored[index].start)
    assert np.array_equal(
        m._settlement_funding(base, tie.funding, own.W, start),
        x1s._settlement_funding(x1_prep, tie.funding, own.W, start),
    )
    coins = pd.Index(tie.panel.symbols)
    day0 = int(tie.panel.days[0])
    grid, x1_grid = m._Grid(day0, tie.panel.open.shape, coins), x1s._Grid(day0, tie.panel.open.shape, coins)
    rows = m._rows_of(base, "cell", own, None, start).weights
    names = ("weight", "traded", "cost")
    mine = m._dense(grid, rows, names, "w")
    theirs = x1s._dense(x1_grid, rows, names, "w")
    assert all(np.array_equal(mine[n], theirs[n]) for n in names)
    assert all(np.array_equal(m._dense(grid, None, names, "w")[n], np.zeros(grid.shape)) for n in names)
    for bad in (
        {**rows, "day": rows["day"] + 1},
        {**rows, "symbol": np.array(["NOPE"] * len(rows["day"]))},
        {k: np.concatenate([v[:1], v[:1], v[2:]]) for k, v in rows.items()},
    ):
        assert (
            refused(lambda b=bad: m._dense(grid, b, names, "w"), m.ArtifactError)
            == refused(lambda b=bad: x1s._dense(x1_grid, b, names, "w"), x1s.ArtifactError)
            == "refused"
        )
    traded = np.abs(own.traded)
    newer = np.zeros_like(base.cost50)
    newer[1:] = base.cost50[:-1]
    good = traded * newer
    for delay in (0, 1):
        x1_delayed = dataclasses.replace(x1_cell, delay=delay)
        for name in ("cell", "twin-3"):
            for column in (good, good + 1.0, np.where(traded > 0, 0.0, good), np.zeros_like(good)):
                mine_outcome = refused(
                    lambda c=column, d=delay, n=name: m._check_cost_column(base, d, n, traded, c, "w"), m.ArtifactError
                )
                theirs_outcome = refused(
                    lambda c=column, x=x1_delayed, n=name: x1s._check_cost_column(x1_prep, x, n, traded, c, "w"),
                    x1s.ArtifactError,
                )
                assert mine_outcome == theirs_outcome, (delay, name)


# 3. The book writer: what is written, refused and removed


@dataclass(frozen=True)
class Small:
    prep: c1m_cells.C1mPrepared
    funding: dict[str, pd.DataFrame]
    lines: list[decl.C1mCell]
    controls: tuple[str, ...]
    scored: list[Any]


@pytest.fixture(scope="module")
def small() -> Small:
    """Random score matrices on a 200-day panel with gaps. The line on `lsrGlobal` at L = 30 has an all-NaN score, so it
    has no figure."""
    panel = ct.make_market(200, 40, seed=4, gap_prob=0.02)
    funding = ct.funding_frames(panel)
    matrices = ct.random_matrices(panel, seed=11)
    matrices[("lsrGlobal", 30)] = np.full(panel.open.shape, np.nan)
    prep = c1m_cells.prepare_c1m(panel, funding, ct.to_scores(panel, matrices), scores_panel=panel)
    zero = [
        decl.C1mCell("doi", 7, "mom", 7, 30, "q5", 0),
        decl.C1mCell("basis", 1, "rev", 1, 100, "rk", 0),
        decl.C1mCell("lsrGlobal", 30, "mom", 1, 30, "q5", 0),
        decl.C1mCell("fdelta", 30, "mom", 7, 30, "q5", 0),
    ]
    lines = [*zero, *(dataclasses.replace(c, delay=1) for c in zero)]
    controls = ("c1m-eqw-H7-U30", "c1m-eqw-H1-U100", decl.BASELINE_FLAT_ID)
    scored = c1m_cells.score_all(
        prep,
        lines,
        controls,
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    return Small(prep, funding, lines, controls, scored)


def write_small(small: Small, run_dir: Path, **kwargs: Any) -> Any:
    return m.write_book_artifacts(
        small.prep, small.funding, small.lines, small.controls, small.scored, run_dir, **kwargs
    )


def groups_of(path: Path, *keys: str) -> list[tuple[Any, ...]]:
    _, tables = read_groups(path)
    return [tuple(t.column(k)[0].as_py() for k in keys) for t in tables]


def test_the_lines_write_the_books_the_brief_names_and_a_line_with_no_figure_writes_nothing(
    small: Small, tmp_path: Path
) -> None:
    assert [r.status for r in small.scored[:8]] == ["ok", "ok", "no-figure", "ok", "ok", "ok", "no-figure", "ok"]
    report = write_small(small, tmp_path)
    ids = [decl.line_id(line) for line in small.lines]
    daily = groups_of(tmp_path / "daily.parquet", "cell")
    assert [g[0] for g in daily] == [ids[i] for i in (0, 1, 3, 4, 5, 7)] + list(small.controls)
    expected = []
    for i in (0, 1, 3, 4, 5, 7):
        expected += [(ids[i], name) for name in m.expected_books(small.lines[i])]
    weights = groups_of(tmp_path / "weights.parquet", "cell", "book")
    # a book with no row at all has no group, and each cell and book has at most one group
    assert len(set(weights)) == len(weights) and set(weights) <= set(expected)
    assert {c for c, _ in weights} == {ids[i] for i in (0, 1, 3, 4, 5, 7)}
    for cell_id, name in weights:
        assert name == "cell" or decl.line_id(small.lines[ids.index(cell_id)]).endswith("-d0")
    assert not any(c in small.controls for c, _ in weights)
    assert [b for c, b in weights if c == ids[4]] == ["cell"]  # a delay-1 cell holds its own book only
    assert {b for c, b in weights if c == ids[0]} == set(m.expected_books(small.lines[0]))
    controls_rows = frame_of(tmp_path / "daily.parquet").query("cell in @small.controls")
    assert controls_rows["testedGross"].isna().all() and controls_rows["testedNet"].isna().all()
    flat = controls_rows[controls_rows["cell"] == decl.BASELINE_FLAT_ID]
    assert len(flat) == small.prep.panel.open.shape[0] and (flat["gross"] == 0.0).all() and (flat["held"] == 0).all()
    assert report.check.lines == 9 and report.check.cells_rebuilt == 6
    assert report.check.books_rebuilt == sum(len(m.expected_books(small.lines[i])) for i in (0, 1, 3, 4, 5, 7))
    assert report.check.funding_stride == 1 and report.check.funding_cells_checked == 6
    assert report.names == m.BOOK_FILES and sorted(p.name for p in tmp_path.iterdir()) == sorted(m.BOOK_FILES)


def test_a_delay_one_line_starts_on_the_day_of_its_delay_zero_line_and_the_check_refuses_another(
    small: Small, tmp_path: Path
) -> None:
    write_small(small, tmp_path / "ok", keep=True)
    bad = list(small.scored)
    bad[4] = dataclasses.replace(bad[4], start=int(bad[4].start) + 1, days=bad[4].days[1:], gross=bad[4].gross[1:])
    with pytest.raises(m.ArtifactError):
        m.check_book_artifacts(
            small.prep,
            small.funding,
            small.lines,
            small.controls,
            bad,
            tmp_path / "ok/daily.parquet",
            tmp_path / "ok/weights.parquet",
            tmp_path / "ok/funding.parquet",
        )
    # the check reaches the start rule before any other: the message names it
    changed = dataclasses.replace(small.scored[4], start=int(small.scored[4].start) + 1)
    bad[4] = changed
    with pytest.raises(m.ArtifactError, match="must start on the day of its delay-0 line"):
        m.check_book_artifacts(
            small.prep,
            small.funding,
            small.lines,
            small.controls,
            bad,
            tmp_path / "ok/daily.parquet",
            tmp_path / "ok/weights.parquet",
            tmp_path / "ok/funding.parquet",
        )


def test_the_names_must_be_free_and_nothing_that_was_there_is_removed(small: Small, tmp_path: Path) -> None:
    (tmp_path / "weights.parquet").write_bytes(b"mine")
    with pytest.raises(m.ArtifactError, match="exists already"):
        write_small(small, tmp_path)
    assert (tmp_path / "weights.parquet").read_bytes() == b"mine" and sorted(p.name for p in tmp_path.iterdir()) == [
        "weights.parquet"
    ]
    other = tmp_path / "partial"
    other.mkdir()
    (other / "daily.parquet.partial").write_bytes(b"x")
    with pytest.raises(m.ArtifactError, match="exists already"):
        write_small(small, other)
    assert (other / "daily.parquet.partial").read_bytes() == b"x"


def test_keep_false_leaves_no_file_and_a_result_in_the_wrong_place_is_refused(small: Small, tmp_path: Path) -> None:
    report = write_small(small, tmp_path / "gone", keep=False)
    assert report.check.lines == 9 and list((tmp_path / "gone").iterdir()) == []
    swapped = [small.scored[1], small.scored[0], *small.scored[2:]]
    with pytest.raises(ValueError, match="result 0 is"):
        m.write_book_artifacts(small.prep, small.funding, small.lines, small.controls, swapped, tmp_path / "swapped")
    with pytest.raises(ValueError, match="one result is needed"):
        m.write_book_artifacts(
            small.prep, small.funding, small.lines, small.controls, small.scored[:-1], tmp_path / "short"
        )
    assert not (tmp_path / "swapped").exists() or list((tmp_path / "swapped").iterdir()) == []


def test_a_failure_in_the_check_or_a_sigterm_leaves_no_partial_and_no_final_file(
    small: Small, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise m.ArtifactError("refused here")

    with monkeypatch.context() as patch:
        patch.setattr(m, "check_book_artifacts", refuse)
        with pytest.raises(m.ArtifactError, match="refused here"):
            write_small(small, tmp_path / "check")
    assert list((tmp_path / "check").iterdir()) == []

    def term(*args: Any, **kwargs: Any) -> Any:
        raise m.Terminated(m.TERMINATE_CODE)

    real = m._rows_of
    seen = {"n": 0}

    def term_after_some(*args: Any, **kwargs: Any) -> Any:
        seen["n"] += 1
        if seen["n"] == 5:
            term()
        return real(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(m, "_rows_of", term_after_some)
        with pytest.raises(m.Terminated):
            write_small(small, tmp_path / "term")
    assert seen["n"] == 5 and list((tmp_path / "term").iterdir()) == []


def test_the_book_writer_refuses_a_day_in_the_sealed_span_and_writes_nothing(small: Small, tmp_path: Path) -> None:
    bad = list(small.scored)
    bad[0] = dataclasses.replace(bad[0], days=bad[0].days + SEALED_SHIFT)
    with pytest.raises(m.ArtifactError, match="sealed span"):
        m.write_book_artifacts(small.prep, small.funding, small.lines, small.controls, bad, tmp_path / "a")
    assert list((tmp_path / "a").iterdir()) == []
    assert int(small.prep.panel.days[-1]) < EXPLORE_END_MS
    late = dataclasses.replace(small.prep.panel, days=small.prep.panel.days + SEALED_SHIFT)
    late_prep = dataclasses.replace(small.prep, base=dataclasses.replace(small.prep.base, panel=late))
    with pytest.raises(m.ArtifactError, match="sealed span"):
        m.write_book_artifacts(late_prep, small.funding, small.lines, small.controls, small.scored, tmp_path / "b")
    assert list((tmp_path / "b").iterdir()) == []


@pytest.fixture
def written(small: Small, tmp_path: Path) -> Path:
    write_small(small, tmp_path / "w")
    return tmp_path / "w"


def check_small(small: Small, directory: Path, scored: list[Any] | None = None) -> Any:
    return m.check_book_artifacts(
        small.prep,
        small.funding,
        small.lines,
        small.controls,
        small.scored if scored is None else scored,
        directory / "daily.parquet",
        directory / "weights.parquet",
        directory / "funding.parquet",
    )


def test_the_check_accepts_what_the_writer_wrote(small: Small, written: Path) -> None:
    summary = check_small(small, written)
    assert summary.lines == 9 and summary.cells_rebuilt == 6


@pytest.mark.parametrize(
    ("file", "column", "row", "new", "match"),
    [
        ("daily.parquet", "net", 5, lambda v: v + 1e-3, "differs from the result"),
        ("daily.parquet", "gross", 3, lambda v: v + 1e-3, "differs from the result"),
        ("daily.parquet", "held", 4, lambda v: v + 1, "differs from the result"),
        ("daily.parquet", "testedNet", 6, lambda v: v + 1e-3, "differs from the result"),
        ("daily.parquet", "day", 2, lambda v: v + SEALED_SHIFT, "sealed span"),
        (
            "weights.parquet",
            "weight",
            3,
            lambda v: v + 0.01,
            "funding differs from the funding of the settlements|rebuilt",
        ),
        ("weights.parquet", "traded", 3, lambda v: v + 0.01, "cost column|rebuilt|funding differs"),
        ("weights.parquet", "cost", 3, lambda v: v + 1e-4, "cost column"),
        ("funding.parquet", "funding", 0, lambda v: v + 1e-4, "funding differs from the funding of the settlements"),
    ],
)
def test_a_corrupted_value_in_a_book_file_is_refused(
    small: Small, written: Path, file: str, column: str, row: int, new: Callable[[Any], Any], match: str
) -> None:
    corrupt(written / file, 0, column, row, new)
    with pytest.raises(m.ArtifactError, match=match):
        check_small(small, written)


def test_a_corrupted_twin_book_is_refused_by_the_funding_check(small: Small, written: Path) -> None:
    """The stored funding rows of the twin no longer match its weights, so the settlements refuse it first (the rebuilt
    tested series is reached only when the funding is consistent: the next tests)."""
    groups = groups_of(written / "weights.parquet", "cell", "book")
    twin = next(i for i, (_, book_name) in enumerate(groups) if book_name.startswith("twin-"))
    corrupt(written / "weights.parquet", twin, "weight", 2, lambda v: v + 0.02)
    with pytest.raises(m.ArtifactError, match="funding differs from the funding of the settlements"):
        check_small(small, written)


# The rebuild of a line (`_rebuild_line`): its refusals are reached only when the stored funding rows are consistent
# with the corrupted weights, so these tests regenerate them from the corrupted weights.

WEIGHT_NAMES = ("day", "symbol", "weight", "traded", "cost")
FUNDING_NAMES = ("day", "symbol", "funding")


def daily_of(line: Any, result: Any) -> dict[str, np.ndarray]:
    daily = {
        "day": result.days,
        "gross": result.gross,
        "cost": result.cost,
        "funding": result.funding,
        "netExFunding": result.net_ex_funding,
        "net": result.net,
        "held": result.held_per_day,
    }
    if line.delay == 0:
        daily["testedGross"] = result.tested_gross
        daily["testedNet"] = result.tested_net
    return daily


def regenerated_funding(
    module: Any, prep: Any, frames: Any, grid: Any, panel: book.Panel, w_cols: dict[str, np.ndarray], start: int
) -> dict[str, np.ndarray]:
    """The funding rows a book with these stored weights must have: the settlements of the pull charged on the weights
    (the module's own `_settlement_funding`, which is what the check compares the stored rows with)."""
    weight = module._dense(grid, w_cols, ("weight", "traded", "cost"), "w")["weight"]
    fund = module._settlement_funding(prep, frames, weight, start)
    f_day, f_coin = np.nonzero(fund != 0.0)
    return {
        "day": panel.days[f_day + start],
        "symbol": np.asarray(panel.symbols)[f_coin],
        "funding": fund[f_day, f_coin],
    }


def corrupt_book(
    module: Any,
    prep: Any,
    frames: Any,
    grid: Any,
    panel: book.Panel,
    parts: dict[str, Any],
    name: str,
    start: int,
    bump: float = 0.02,
) -> None:
    """Add `bump` to one stored weight in the middle of a book's rows and regenerate that book's funding rows from the
    corrupted weights, so that the funding re-derivation passes."""
    w_cols, _ = parts[name]
    w_cols["weight"][len(w_cols["day"]) // 2] += bump
    parts[name] = (w_cols, regenerated_funding(module, prep, frames, grid, panel, w_cols, start))


def small_rebuild_args(small: Small, k: int) -> dict[str, Any]:
    line, result = small.lines[k], small.scored[k]
    assert result.status == "ok"
    panel = small.prep.panel
    rows = m.book_line_rows(small.prep, line, result)
    parts = {
        r.book: ({n: v.copy() for n, v in r.weights.items()}, {n: v.copy() for n, v in r.funding.items()}) for r in rows
    }
    grid = m._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    return {
        "base": small.prep.base,
        "frames": small.funding,
        "grid": grid,
        "line": line,
        "result": result,
        "daily": daily_of(line, result),
        "parts": parts,
    }


def corrupt_small(small: Small, args: dict[str, Any], name: str) -> None:
    corrupt_book(
        m,
        args["base"],
        args["frames"],
        args["grid"],
        small.prep.panel,
        args["parts"],
        name,
        int(args["result"].start),
    )


@pytest.mark.parametrize("k", [0, 4])
def test_a_corrupted_cell_book_with_consistent_funding_is_refused_by_the_gross_rebuild(small: Small, k: int) -> None:
    """A delay-0 cell (k 0) and a delay-1 cell (k 4) of the fixture. The accept path first, with the settlements on."""
    clean = small_rebuild_args(small, k)
    assert m._rebuild_line(**clean, settlements=True, daily_name="daily.parquet") == len(
        m.expected_books(clean["line"])
    )
    bad = small_rebuild_args(small, k)
    corrupt_small(small, bad, "cell")
    # the funding of the corrupted weights passes the settlements, so the rebuild is what refuses
    for settlements in (False, True):
        with pytest.raises(m.ArtifactError, match="the gross rebuilt from the stored books differs from daily.parquet"):
            m._rebuild_line(**bad, settlements=settlements, daily_name="daily.parquet")


@pytest.mark.parametrize("twin_index", [0, 1, 2])
def test_a_corrupted_twin_book_with_consistent_funding_is_refused_by_the_tested_series_rebuild(
    small: Small, twin_index: int
) -> None:
    clean = small_rebuild_args(small, 0)
    names = m.expected_books(clean["line"])
    assert len(names) == 4
    bad = small_rebuild_args(small, 0)
    corrupt_small(small, bad, names[1 + twin_index])
    for settlements in (False, True):
        with pytest.raises(
            m.ArtifactError, match="the testedGross rebuilt from the stored books differs from daily.parquet"
        ):
            m._rebuild_line(**bad, settlements=settlements, daily_name="daily.parquet")
    # the own book and the other twins still rebuild: only the corrupted twin is refused, and not the cell's own series
    assert m._rebuild_line(**clean, settlements=True, daily_name="daily.parquet") == 4


def regenerate_stored_funding(small: Small, directory: Path, k: int, name: str) -> None:
    """Rewrite the funding group of a line's book in a written folder from the (corrupted) weights stored there."""
    line_id = decl.line_id(small.lines[k])
    panel = small.prep.panel
    grid = m._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    w_groups = groups_of(directory / "weights.parquet", "cell", "book")
    f_groups = groups_of(directory / "funding.parquet", "cell", "book")
    w_cols = m._group_columns(
        pq.ParquetFile(directory / "weights.parquet"), w_groups.index((line_id, name)), WEIGHT_NAMES
    )
    assert w_cols is not None
    start = int(small.scored[k].start)
    f_cols = regenerated_funding(m, small.prep.base, small.funding, grid, panel, w_cols, start)
    table = m._book_table(m.BOOK_FUNDING_SCHEMA, line_id, name, f_cols)
    at = f_groups.index((line_id, name))
    rewrite(directory / "funding.parquet", lambda tables: [*tables[:at], table, *tables[at + 1 :]])


@pytest.mark.parametrize(
    ("k", "book_name", "match"),
    [
        (0, "cell", "the gross rebuilt from the stored books differs"),
        (4, "cell", "the gross rebuilt from the stored books differs"),
        (0, "twin", "the testedGross rebuilt from the stored books differs"),
    ],
)
def test_the_whole_check_refuses_weights_whose_funding_rows_were_regenerated(
    small: Small, written: Path, k: int, book_name: str, match: str
) -> None:
    """Through `check_book_artifacts` and the files: the weights are corrupted in the file and the funding group is
    rewritten to match them, so the settlements agree and the rebuild is the check that refuses."""
    line_id = decl.line_id(small.lines[k])
    groups = groups_of(written / "weights.parquet", "cell", "book")
    name = next(
        b for c, b in groups if c == line_id and (b == "cell" if book_name == "cell" else b.startswith("twin-"))
    )
    at = groups.index((line_id, name))
    rows = len(read_groups(written / "weights.parquet")[1][at])
    corrupt(written / "weights.parquet", at, "weight", rows // 2, lambda v: v + 0.02)
    # the funding rows no longer match: the settlements refuse first
    with pytest.raises(m.ArtifactError, match="funding differs from the funding of the settlements"):
        check_small(small, written)
    regenerate_stored_funding(small, written, k, name)
    with pytest.raises(m.ArtifactError, match=match):
        check_small(small, written)


def tie_rebuild_args(tie: Tie, index: int, which: str) -> dict[str, Any]:
    """The arguments of the rebuild of line `index` of the tie fixture for C1m's engine (`which` "m") or X1's ("x1")."""
    result = tie.scored[index] if which == "m" else tie.x1_scored[index]
    panel = tie.panel
    grid_class = m._Grid if which == "m" else x1s._Grid
    grid = grid_class(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    if which == "m":
        line, prep = tie.lines[index], tie.prep.base
        rows = m.book_line_rows(tie.prep, line, result)
    else:
        line, prep = tie.x1_lines[index], tie.x1_prep
        rows = x1s.book_rows(prep, line, result)
    parts = {
        r.book: ({n: v.copy() for n, v in r.weights.items()}, {n: v.copy() for n, v in r.funding.items()}) for r in rows
    }
    return {
        "prep": prep,
        "frames": tie.funding,
        "grid": grid,
        "line": line,
        "result": result,
        "daily": daily_of(line, result),
        "parts": parts,
    }


def outcome_of(call: Callable[[], Any]) -> str:
    """The return value, or the refusal's message without the line id before its first colon."""
    try:
        return f"returned {call()}"
    except (m.ArtifactError, x1s.ArtifactError) as exc:
        return "refused " + str(exc).split(": ", 1)[1]


def test_rebuild_line_is_called_beside_x1s_on_the_same_books(tie: Tie) -> None:
    """On the panel where C1m's score is X1's `ret` score both rebuilds see the same books: the same return value on the
    stored rows and the same refusal (without the line id) for a corrupted cell book and for a corrupted twin book, with
    the funding regenerated from the corrupted weights in each module's own way."""
    seen: set[str] = set()
    for index, line in enumerate(tie.lines):
        if tie.scored[index].status != x1_cells.STATUS_OK:
            continue
        names = m.expected_books(line)
        for settlements in (False, True):
            for corrupted in (None, *names[:2]):
                outcomes = []
                for which, module in (("m", m), ("x1", x1s)):
                    args = tie_rebuild_args(tie, index, which)
                    if corrupted is not None:
                        corrupt_book(
                            module,
                            args["prep"],
                            tie.funding,
                            args["grid"],
                            tie.panel,
                            args["parts"],
                            corrupted,
                            int(args["result"].start),
                        )
                    outcomes.append(
                        outcome_of(
                            lambda a=args, mod=module, s=settlements: mod._rebuild_line(
                                a["prep"],
                                a["frames"],
                                a["grid"],
                                a["line"],
                                a["result"],
                                a["daily"],
                                a["parts"],
                                settlements=s,
                                daily_name="daily.parquet",
                            )
                        )
                    )
                assert outcomes[0] == outcomes[1], (index, corrupted, settlements)
                if outcomes[0].startswith("returned"):
                    seen.add("returned")
                elif "the gross rebuilt" in outcomes[0]:
                    seen.add("gross")
                elif "the testedGross rebuilt" in outcomes[0]:
                    seen.add("testedGross")
                else:
                    seen.add(outcomes[0])
    assert seen == {"returned", "gross", "testedGross"}


def test_refuse_early_rows_and_the_group_columns_helper_equal_x1s(tie: Tie, tmp_path: Path) -> None:
    panel = tie.panel
    coins = pd.Index(panel.symbols)
    day0 = int(panel.days[0])
    grid, x1_grid = m._Grid(day0, panel.open.shape, coins), x1s._Grid(day0, panel.open.shape, coins)
    columns = {"day": panel.days[5:9].copy(), "symbol": np.array([panel.symbols[0]] * 4), "weight": np.ones(4)}
    empty = {"day": np.empty(0, dtype=np.int64)}
    cases: list[tuple[Any, int]] = [(None, 5)]
    cases += [(empty, 5)] + [(columns, first) for first in (-3, 0, 4, 5, 6, 8)]
    refused_any = accepted_any = False
    for cols, first in cases:
        mine = outcome_of(lambda c=cols, f=first: m._refuse_early_rows(grid, c, f, "w", "weights"))
        theirs = outcome_of(lambda c=cols, f=first: x1s._refuse_early_rows(x1_grid, c, f, "w", "weights"))
        assert mine == theirs, (first, mine, theirs)
        refused_any |= mine.startswith("refused")
        accepted_any |= mine.startswith("returned")
    assert refused_any and accepted_any
    # the columns of a stored row group, beside X1's reader of the same file
    m.write_book_artifacts(tie.prep, tie.funding, tie.lines, tie.controls, tie.scored, tmp_path)
    for name, names in (("weights.parquet", WEIGHT_NAMES), ("funding.parquet", FUNDING_NAMES)):
        file = pq.ParquetFile(tmp_path / name)
        assert file.metadata.num_row_groups > 2
        assert m._group_columns(file, None, names) is None and x1s._columns(file, None, names) is None
        for group in range(file.metadata.num_row_groups):
            mine_cols, theirs_cols = m._group_columns(file, group, names), x1s._columns(file, group, names)
            assert mine_cols is not None and theirs_cols is not None
            assert list(mine_cols) == list(theirs_cols)
            for key in mine_cols:
                assert mine_cols[key].dtype == theirs_cols[key].dtype, key
                assert np.array_equal(mine_cols[key], theirs_cols[key]), key


def test_the_group_rules_of_the_book_check(small: Small, written: Path) -> None:
    ids = [decl.line_id(line) for line in small.lines]

    def fresh(name: str) -> Path:
        target = written.parent / f"case-{name}"
        shutil.copytree(written, target)
        return target

    def retag(table: pa.Table, **values: str) -> pa.Table:
        for column, value in values.items():
            table = table.set_column(
                table.schema.get_field_index(column), column, pa.array([value] * table.num_rows, pa.string())
            )
        return table

    # a duplicate group
    target = fresh("dup")
    rewrite(target / "daily.parquet", lambda tables: [*tables, tables[0]])
    with pytest.raises(m.ArtifactError, match="more than one row group"):
        check_small(small, target)
    # a row group of a line that is not planned
    target = fresh("unplanned")
    rewrite(target / "daily.parquet", lambda tables: [retag(tables[0], cell="c1m-nope"), *tables[1:]])
    with pytest.raises(m.ArtifactError, match="not a planned line"):
        check_small(small, target)
    # a line with a figure and no group
    target = fresh("missing")
    rewrite(target / "daily.parquet", lambda tables: tables[1:])
    with pytest.raises(m.ArtifactError, match="has no rows"):
        check_small(small, target)
    # rows for a line with no figure
    target = fresh("nofigure")
    rewrite(target / "daily.parquet", lambda tables: [*tables, retag(tables[0], cell=ids[2])])
    with pytest.raises(m.ArtifactError, match="has no figure but has rows"):
        check_small(small, target)
    # a control in the weights, an unplanned id, and a book the cell does not write
    for case, values, match in (
        ("control", {"cell": small.controls[0]}, "not a cell with a figure"),
        ("unplanned-w", {"cell": "c1m-nope"}, "not a planned line"),
        ("twin", {"book": "twin-999"}, "does not write"),
    ):
        target = fresh(case)
        rewrite(target / "weights.parquet", lambda tables, v=values: [*tables, retag(tables[0], **v)])
        with pytest.raises(m.ArtifactError, match=match):
            check_small(small, target)
    # the schema: another dtype is refused
    target = fresh("schema")

    def other_type(tables: list[pa.Table]) -> list[pa.Table]:
        table = tables[0]
        index = table.schema.get_field_index("held")
        return [table.set_column(index, "held", table.column("held").cast(pa.int64())), *tables[1:]]

    schema, tables = read_groups(target / "daily.parquet")
    wide = pa.schema([pa.field("held", pa.int64()) if f.name == "held" else f for f in schema])
    write_groups(target / "daily.parquet", wide, [t.cast(wide) for t in tables])
    with pytest.raises(m.ArtifactError, match="differ from the expected schema"):
        check_small(small, target)


# 4. The single-coin files


@dataclass(frozen=True)
class SingleCase:
    segment: c1m_single.Segment
    lines: list[c1m_single.SingleLine]
    results: list[c1m_single.SingleResult]
    observed: dict[str, float]


@pytest.fixture(scope="module")
def world() -> st.World:
    universe = st.make_universe()
    inputs, funding = st.make_inputs(universe)
    market = m.assemble_market(universe, feat.read_pairs(), inputs, st.COUNTS, funding.gaps)
    return st.World(universe, inputs, market)


@pytest.fixture(scope="module")
def single(world: st.World) -> SingleCase:
    singles = [line for line in st.cut_lines() if isinstance(line, decl.C1mSingleCell)]
    results, baseline, segment = m.score_single_part(
        world.market, singles, with_baseline=True, module_seed=decl.MODULE_SEED, draws=SINGLE_DRAWS
    )
    assert baseline is not None
    lines = [r.line for r in results] + [baseline]
    return SingleCase(segment, lines, results, {r.line.line_id: r.observed for r in results})


def write_single(case: SingleCase, run_dir: Path, **kwargs: Any) -> Any:
    kwargs.setdefault("observed", case.observed)
    return m.write_single_artifacts(case.segment, case.lines, run_dir, **kwargs)


def test_the_single_files_have_m1s_schemas_and_one_row_group_per_line(single: SingleCase, tmp_path: Path) -> None:
    report = write_single(single, tmp_path)
    assert report.names == m.SINGLE_FILES and sorted(p.name for p in tmp_path.iterdir()) == sorted(m.SINGLE_FILES)
    daily_file, trades_file = (
        pq.ParquetFile(tmp_path / m.SINGLE_DAILY_FILE),
        pq.ParquetFile(tmp_path / m.SINGLE_TRADES_FILE),
    )
    assert daily_file.schema_arrow.remove_metadata().equals(m1.DAILY_SCHEMA)
    assert trades_file.schema_arrow.remove_metadata().equals(m1.TRADES_SCHEMA)
    assert daily_file.schema_arrow.metadata[b"mark"] == MARK.encode("utf-8")
    ids = [line.line_id for line in single.lines]
    assert [g[0] for g in groups_of(tmp_path / m.SINGLE_DAILY_FILE, "recordId")] == ids
    assert [g[0] for g in groups_of(tmp_path / m.SINGLE_TRADES_FILE, "recordId")] == ids
    assert ids[-1] == decl.SINGLE_BASELINE_ID and sum("-d1" in i for i in ids) == 3
    daily = frame_of(tmp_path / m.SINGLE_DAILY_FILE)
    assert set(daily["era"]) == {"perp"} and set(daily["timeframe"]) == {"1d"}
    assert sorted(set(daily["symbol"])) == list(single.segment.symbols) == sorted(book.COIN_SLIPPAGE_BPS)
    assert report.check.lines == len(ids) and report.check.observed_checked == len(single.results)
    assert report.rows[m.SINGLE_DAILY_FILE] == len(daily) == sum(len(line.daily) for line in single.lines)
    assert (
        report.check.trade_rows
        == report.check.funding_trades_rederived
        == sum(len(line.trades_frame) for line in single.lines)
    )


def test_the_single_files_equal_m1s_writers_except_the_record_id(single: SingleCase, tmp_path: Path) -> None:
    write_single(single, tmp_path)
    daily, trades = frame_of(tmp_path / m.SINGLE_DAILY_FILE), frame_of(tmp_path / m.SINGLE_TRADES_FILE)
    for line in single.lines:
        returns = {
            symbol: bar_returns(line.trades[symbol], single.segment.frames[symbol], single.segment.costs[symbol])
            for symbol in single.segment.symbols
        }
        theirs_daily = m1._daily_table(line.line_id, "perp", "1d", returns).to_pandas()
        theirs_trades = m1._trades_table(
            line.line_id, "perp", "1d", line.trades, line.settled, single.segment.costs
        ).to_pandas()
        mine_daily, mine_trades = daily[daily["recordId"] == line.line_id], trades[trades["recordId"] == line.line_id]
        assert len(mine_daily) == len(theirs_daily) > 0
        # the record id is the one difference: M1 takes it from its rule table, C1m from the declaration
        pd.testing.assert_frame_equal(
            mine_daily.drop(columns="recordId").reset_index(drop=True),
            theirs_daily.drop(columns="recordId"),
            check_exact=True,
        )
        pd.testing.assert_frame_equal(
            mine_trades.drop(columns="recordId").reset_index(drop=True),
            theirs_trades.drop(columns="recordId"),
            check_exact=True,
        )
        assert (mine_daily["recordId"] == line.line_id).all() and (mine_trades["recordId"] == line.line_id).all()
        assert len(theirs_trades) == line.n_trades


def test_the_daily_copy_equals_the_original_and_the_trades_rebuild_the_daily_rows(single: SingleCase) -> None:
    line = single.lines[0]
    for symbol in single.segment.symbols:
        returns = bar_returns(line.trades[symbol], single.segment.frames[symbol], single.segment.costs[symbol])
        pd.testing.assert_frame_equal(m._daily_of(returns), c1m_single._daily_of(returns), check_exact=True)


def test_a_line_with_no_trade_writes_no_trade_row_and_a_line_with_no_figure_nothing(
    single: SingleCase, tmp_path: Path
) -> None:
    line = single.lines[0]
    empty_trades = line.trades_frame.iloc[0:0]
    # the stored daily rows would no longer match: `bar_returns` of no trade is flat. Make the daily flat too.
    flat_daily = line.daily.copy()
    flat_daily["recordId"] = "c1m1-no-trade"
    for column in ("gross", "cost", "net", "longNet", "shortNet"):
        flat_daily[column] = 0.0
    no_trade = dataclasses.replace(
        line,
        line_id="c1m1-no-trade",
        trades_frame=empty_trades,
        n_trades=0,
        trades={s: t.iloc[0:0] for s, t in line.trades.items()},
        daily=flat_daily,
    )
    nothing = dataclasses.replace(no_trade, line_id="c1m1-nothing", daily=flat_daily.iloc[0:0])
    report = m.write_single_artifacts(single.segment, [no_trade, nothing], tmp_path)
    assert [g[0] for g in groups_of(tmp_path / m.SINGLE_DAILY_FILE, "recordId")] == ["c1m1-no-trade"]
    assert groups_of(tmp_path / m.SINGLE_TRADES_FILE, "recordId") == []
    assert report.rows[m.SINGLE_TRADES_FILE] == 0 and report.check.lines == 1


def test_a_stored_trade_with_no_exposure_a_wrong_fill_or_wrong_funding_is_refused(
    single: SingleCase, tmp_path: Path
) -> None:
    line = single.lines[0]
    index = int(np.flatnonzero(~line.trades_frame["markedOpen"].to_numpy(dtype=bool))[0])

    def modified(**changes: Any) -> c1m_single.SingleLine:
        frame = line.trades_frame.copy()
        for column, value in changes.items():
            frame.loc[index, column] = value
        return dataclasses.replace(line, trades_frame=frame)

    row = line.trades_frame.loc[index]
    for case, changes, match in (
        ("exposure", {"exitIdx": int(row["entryIdx"])}, "same open"),
        ("fill", {"entryPrice": float(row["entryPrice"]) * 1.01}, "do not equal the coin's bars"),
        ("paid", {"fundingPaid": float(row["fundingPaid"]) + 1e-4}, "funding of a trade differs"),
        ("flag", {"covered": not bool(row["covered"])}, "funding of a trade differs"),
        ("sign", {"sign": 0}, "sign other than"),
    ):
        with pytest.raises(m.ArtifactError, match=match):
            m.write_single_artifacts(single.segment, [modified(**changes)], tmp_path / case)
        assert list((tmp_path / case).iterdir()) == [], case


def test_a_daily_row_that_the_trades_do_not_give_and_a_reported_net_that_differs_are_refused(
    single: SingleCase, tmp_path: Path
) -> None:
    line = single.lines[0]
    daily = line.daily.copy()
    daily.loc[3, "gross"] = daily.loc[3, "gross"] + 1e-3
    daily.loc[3, "net"] = daily.loc[3, "net"] + 1e-3
    with pytest.raises(m.ArtifactError, match="differs from the one the trades give"):
        m.write_single_artifacts(single.segment, [dataclasses.replace(line, daily=daily)], tmp_path / "a")
    with pytest.raises(m.ArtifactError, match="net per bar"):
        m.write_single_artifacts(
            single.segment, [line], tmp_path / "b", observed={line.line_id: single.observed[line.line_id] + 1e-4}
        )
    assert list((tmp_path / "a").iterdir()) == [] and list((tmp_path / "b").iterdir()) == []
    # without `observed` the daily rows are still held to the trades
    m.write_single_artifacts(single.segment, [line], tmp_path / "c")


def test_a_corrupted_value_in_a_single_file_is_refused(single: SingleCase, tmp_path: Path) -> None:
    write_single(single, tmp_path)
    daily, trades = tmp_path / m.SINGLE_DAILY_FILE, tmp_path / m.SINGLE_TRADES_FILE

    def check() -> Any:
        return m.check_single_artifacts(single.segment, single.lines, daily, trades, observed=single.observed)

    assert check().lines == len(single.lines)
    for path, column, row, new, match in (
        (daily, "net", 4, lambda v: v + 1e-3, "differs from the result"),
        (daily, "bars", 4, lambda v: v + 1, "differs from the result"),
        (daily, "day", 1, lambda v: v + DAY_MS, "differs from the result"),
        (trades, "gross", 2, lambda v: v + 1e-3, "differs from the result"),
        (trades, "fundingPaid", 2, lambda v: v + 1e-4, "differs from the result"),
        (trades, "exitIdx", 2, lambda v: v + 1, "differs from the result"),
    ):
        saved = path.read_bytes()
        corrupt(path, 0, column, row, new)
        with pytest.raises(m.ArtifactError, match=match):
            check()
        path.write_bytes(saved)
    assert check().observed_checked == len(single.results)


def test_the_group_rules_of_the_single_check(single: SingleCase, tmp_path: Path) -> None:
    write_single(single, tmp_path)
    daily, trades = tmp_path / m.SINGLE_DAILY_FILE, tmp_path / m.SINGLE_TRADES_FILE

    def check() -> Any:
        return m.check_single_artifacts(single.segment, single.lines, daily, trades)

    saved = daily.read_bytes(), trades.read_bytes()
    rewrite(daily, lambda tables: [*tables, tables[0]])
    with pytest.raises(m.ArtifactError, match="more than one row group"):
        check()
    daily.write_bytes(saved[0])
    rewrite(daily, lambda tables: tables[1:])
    with pytest.raises(m.ArtifactError, match="has no rows"):
        check()
    daily.write_bytes(saved[0])
    rewrite(trades, lambda tables: tables[1:])
    with pytest.raises(m.ArtifactError, match="has no rows"):
        check()
    trades.write_bytes(saved[1])

    def other(tables: list[pa.Table]) -> list[pa.Table]:
        first = tables[0]
        i = first.schema.get_field_index("recordId")
        return [first.set_column(i, "recordId", pa.array(["c1m1-nope"] * first.num_rows, pa.string())), *tables[1:]]

    rewrite(daily, other)
    with pytest.raises(m.ArtifactError, match="not a planned line"):
        check()


def test_the_single_checks_use_m1s_isclose_rule_not_allclose() -> None:
    """`_agree` is `math.isclose` with M1's tolerances, elementwise. `np.allclose` measures against `|b|` alone and adds
    the absolute tolerance, so it accepts a pair that `math.isclose` refuses at these tolerances."""
    rel, absolute = m1.CONSISTENCY_REL_TOL, m1.CONSISTENCY_ABS_TOL
    stored = 1e-6
    mine = stored - 1.5e-15  # 1.5e-15 apart: allclose bound 1e-15 + 1e-15, isclose bound max(1e-15, 1e-15)
    assert np.allclose(mine, stored, rtol=rel, atol=absolute)
    assert not math.isclose(mine, stored, rel_tol=rel, abs_tol=absolute)
    assert not m._agree(np.array([mine]), np.array([stored]))
    values = [0.0, 1e-300, 1e-15, 3e-15, 1e-6, 1.0, 1.0 + 1e-9, 1.0 + 3e-9, -2.5, np.nan, np.inf, -np.inf]
    for a in values:
        for b in values:
            want = math.isclose(a, b, rel_tol=rel, abs_tol=absolute)
            assert m._agree(np.array([a]), np.array([b])) == want, (a, b)
    # elementwise: one bad pair refuses the array, and shapes that differ are refused
    good = np.array([1.0, 2.0, 3.0])
    assert m._agree(good, good.copy()) and not m._agree(good, good + np.array([0.0, 0.0, 1e-6]))
    assert not m._agree(good, good[:2]) and m._agree(np.empty(0), np.empty(0))


def test_the_single_writer_refuses_a_day_an_entry_or_an_exit_in_the_sealed_span(
    single: SingleCase, tmp_path: Path
) -> None:
    line = single.lines[0]
    late_day = line.daily.assign(day=line.daily["day"] + SEALED_SHIFT)
    late_entry = line.trades_frame.assign(entryTime=line.trades_frame["entryTime"] + SEALED_SHIFT)
    late_exit = line.trades_frame.assign(exitTime=line.trades_frame["exitTime"] + SEALED_SHIFT)
    for case, changed in (
        ("day", dataclasses.replace(line, daily=late_day)),
        ("entry", dataclasses.replace(line, trades_frame=late_entry)),
        ("exit", dataclasses.replace(line, trades_frame=late_exit)),
    ):
        with pytest.raises(m.ArtifactError, match="sealed span"):
            m.write_single_artifacts(single.segment, [changed], tmp_path / case)
        assert list((tmp_path / case).iterdir()) == [], case
    # the close of a trade marked open at the last bar is the end instant itself and is allowed, for that trade only
    marked = line.trades_frame["markedOpen"].to_numpy(dtype=bool)
    assert marked.any() and not marked.all()
    at_end_marked = line.trades_frame.assign(exitTime=np.where(marked, EXPLORE_END_MS, line.trades_frame["exitTime"]))
    m._refuse_sealed_single(dataclasses.replace(line, trades_frame=at_end_marked))
    first_unmarked = int(np.flatnonzero(~marked)[0])
    at_end_unmarked = line.trades_frame.copy()
    at_end_unmarked.loc[first_unmarked, "exitTime"] = EXPLORE_END_MS
    with pytest.raises(m.ArtifactError, match="an exit lies after"):
        m._refuse_sealed_single(dataclasses.replace(line, trades_frame=at_end_unmarked))
    with pytest.raises(m.ArtifactError, match="an exit lies after"):
        m._refuse_sealed_single(
            dataclasses.replace(line, trades_frame=line.trades_frame.assign(exitTime=EXPLORE_END_MS))
        )
    with pytest.raises(m.ArtifactError, match="an exit lies after"):
        m._refuse_sealed_single(
            dataclasses.replace(line, trades_frame=line.trades_frame.assign(exitTime=EXPLORE_END_MS + 1))
        )
    with pytest.raises(m.ArtifactError, match="sealed span"):
        m._refuse_sealed_single(
            dataclasses.replace(line, trades_frame=line.trades_frame.assign(entryTime=EXPLORE_END_MS))
        )


def test_the_single_writer_refuses_a_repeated_line_and_cleans_up_on_failure(
    single: SingleCase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="appears twice"):
        m.write_single_artifacts(single.segment, [single.lines[0], single.lines[0]], tmp_path / "dup")
    (tmp_path / m.SINGLE_TRADES_FILE).write_bytes(b"mine")
    with pytest.raises(m.ArtifactError, match="exists already"):
        write_single(single, tmp_path)
    assert (tmp_path / m.SINGLE_TRADES_FILE).read_bytes() == b"mine"

    def term(*args: Any, **kwargs: Any) -> Any:
        raise m.Terminated(m.TERMINATE_CODE)

    with monkeypatch.context() as patch:
        patch.setattr(m, "check_single_artifacts", term)
        with pytest.raises(m.Terminated):
            write_single(single, tmp_path / "term")
    assert list((tmp_path / "term").iterdir()) == []
    assert list(write_single(single, tmp_path / "gone", keep=False).names) == list(m.SINGLE_FILES)
    assert list((tmp_path / "gone").iterdir()) == []


# 5. The features file


def test_the_features_file_holds_every_matrix_one_row_group_per_coin_and_nulls_for_nan(
    world: st.World, tmp_path: Path
) -> None:
    scores, panel = world.market.scores, world.universe.panel
    report = m.write_features(scores, panel, tmp_path)
    n_days, n_coins = panel.open.shape
    keys = sorted(scores.matrices, key=lambda k: (feat.SIGNAL_NAMES.index(k[0]), k[1]))
    assert len(keys) == c1m_cells.N_MATRICES == 27 and report.matrices == 27 and report.columns == 29
    assert report.rows[m.FEATURES_FILE] == n_days * n_coins and report.values_checked == 27 * n_days * n_coins
    file = pq.ParquetFile(tmp_path / m.FEATURES_FILE)
    assert file.schema_arrow.names == ["coin", "day", *(f"{name}_{length}" for name, length in keys)]
    assert file.schema_arrow.field("coin").type == pa.string() and file.schema_arrow.field("day").type == pa.int64()
    assert all(file.schema_arrow.field(i).type == pa.float64() for i in range(2, 29))
    assert file.metadata.num_row_groups == n_coins
    assert [g[0] for g in groups_of(tmp_path / m.FEATURES_FILE, "coin")] == list(panel.symbols)
    assert file.metadata.row_group(0).column(0).compression == "ZSTD"
    table = pq.read_table(tmp_path / m.FEATURES_FILE)
    for name, length in keys:
        column = table.column(f"{name}_{length}")
        want = np.concatenate([scores.matrices[(name, length)][:, j] for j in range(n_coins)])
        assert column.null_count == int(np.isnan(want).sum())
        got = column.to_numpy()
        assert np.array_equal(got, want, equal_nan=True)
        assert not np.isnan(column.drop_null().to_numpy()).any()  # NaN is a null, never a stored NaN
    assert table.column("day").to_numpy()[:n_days].tolist() == panel.days.tolist()
    assert file.schema_arrow.metadata[b"mark"] == MARK.encode("utf-8")


def test_a_corrupted_feature_or_a_null_that_is_not_a_nan_is_refused(world: st.World, tmp_path: Path) -> None:
    scores, panel = world.market.scores, world.universe.panel
    m.write_features(scores, panel, tmp_path)
    path = tmp_path / m.FEATURES_FILE
    assert m.check_features(scores, panel, path) == 27 * panel.open.size
    column = "doi_7"
    matrix = scores.matrices[("doi", 7)]
    finite_row = int(np.flatnonzero(np.isfinite(matrix[:, 0]))[0])
    nan_row = int(np.flatnonzero(np.isnan(matrix[:, 0]))[0])
    saved = path.read_bytes()
    for row, new, match in (
        (finite_row, lambda v: v + 1e-9, "differs from the score matrix"),
        (finite_row, lambda v: np.nan, "nulls where the score is not NaN"),
        (nan_row, lambda v: 0.0, "nulls where the score is not NaN"),
    ):
        corrupt(path, 0, column, row, new)
        with pytest.raises(m.ArtifactError, match=match):
            m.check_features(scores, panel, path)
        path.write_bytes(saved)
    # a stored NaN (not a null) is refused too
    schema, tables = read_groups(path)
    table = tables[0]
    values = table.column(column).to_numpy(zero_copy_only=False).copy()
    values[finite_row] = np.nan
    tables[0] = table.set_column(table.schema.get_field_index(column), column, pa.array(values, pa.float64()))
    write_groups(path, schema, tables)
    with pytest.raises(m.ArtifactError):
        m.check_features(scores, panel, path)
    path.write_bytes(saved)
    # the wrong coin, the wrong day, a missing group, a wrong schema
    corrupt(path, 0, "day", 3, lambda v: v + DAY_MS)
    with pytest.raises(m.ArtifactError, match="days of"):
        m.check_features(scores, panel, path)
    path.write_bytes(saved)
    rewrite(path, lambda tables: tables[1:])
    with pytest.raises(m.ArtifactError, match="not the coins of the panel"):
        m.check_features(scores, panel, path)
    path.write_bytes(saved)
    fewer = feat.Scores(
        type(scores.matrices)({k: v for k, v in scores.matrices.items() if k != ("doi", 7)}), scores.basis_bound_days
    )
    with pytest.raises(m.ArtifactError, match="differ from the expected schema"):
        m.check_features(fewer, panel, path)


def test_the_features_writer_refuses_a_sealed_day_a_bad_matrix_and_an_existing_name(
    world: st.World, tmp_path: Path
) -> None:
    scores, panel = world.market.scores, world.universe.panel
    late = dataclasses.replace(panel, days=panel.days + SEALED_SHIFT)
    with pytest.raises(m.ArtifactError, match="sealed span"):
        m.write_features(scores, late, tmp_path / "a")
    assert not list((tmp_path / "a").glob("*")) if (tmp_path / "a").exists() else True
    wrong = feat.Scores(
        type(scores.matrices)({**scores.matrices, ("doi", 7): scores.matrices[("doi", 7)].astype(np.float32)}),
        scores.basis_bound_days,
    )
    with pytest.raises(m.ArtifactError, match="float64"):
        m.write_features(wrong, panel, tmp_path / "b")
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / m.FEATURES_FILE).write_bytes(b"x")
    with pytest.raises(m.ArtifactError, match="exists already"):
        m.write_features(scores, panel, tmp_path / "c")
    assert (tmp_path / "c" / m.FEATURES_FILE).read_bytes() == b"x"
    assert m.write_features(scores, panel, tmp_path / "d", keep=False).matrices == 27
    assert list((tmp_path / "d").iterdir()) == []


# 6. The run: the six files together


@dataclass(frozen=True)
class RunCase:
    output: Any
    run_dir: Path
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    market: m.C1mMarket


@pytest.fixture(scope="module")
def run_case(world: st.World, tmp_path_factory: pytest.TempPathFactory) -> RunCase:
    tmp_path = tmp_path_factory.mktemp("c1m_artifacts_run")
    seen: dict[str, Any] = {}
    real = m.write_artifacts

    def recording(*args: Any, **kwargs: Any) -> Any:
        seen["args"], seen["kwargs"] = args, kwargs
        return real(*args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(m, "lines", st.cut_lines)
        mp.setattr(m, "controls", lambda: st.CUT_CONTROLS)
        mp.setattr(m, "NULL_RESAMPLES", st.DRAWS)
        mp.setattr(m, "SIGN_DRAWS", st.DRAWS)
        mp.setattr(m, "SINGLE_DRAWS", st.DRAWS)
        mp.setattr(m, "write_artifacts", recording)
        mp.setattr(
            m, "load_market", lambda paths: st.market_for(world, m.load_classes(paths[m.CLASSES_ID]).file_sha256)
        )
        config = st.make_config(tmp_path)
        context = st.make_context(config, tmp_path / "run")
        planned = m.plan(context)
        output = m.run(context, planned)
    return RunCase(output, tmp_path / "run", seen["args"], seen["kwargs"], world.market)


def test_the_run_writes_the_six_files_and_lists_them_in_order(run_case: RunCase) -> None:
    assert run_case.output.artifacts == list(m.ARTIFACT_FILES)
    on_disk = sorted(p.name for p in run_case.run_dir.iterdir())
    assert on_disk == sorted(m.ARTIFACT_FILES)  # six files, no partial one
    assert all((run_case.run_dir / name).stat().st_size > 0 for name in m.ARTIFACT_FILES)
    section = run_case.output.sections[-1]
    assert section.startswith("## Artifacts")
    for name in m.ARTIFACT_FILES:
        assert f"| {name} |" in section
    assert "27 matrices" in section and "The scan does not read it" in section
    assert "every line with a figure" in section
    # the section is built from the values the writes return and the files are what it counts
    daily_rows = pq.ParquetFile(run_case.run_dir / "daily.parquet").metadata.num_rows
    assert f"| daily.parquet | {daily_rows} |" in section


def check_all(case: RunCase, directory: Path) -> None:
    prep, market, cells, control_list, scored, single_lines, segment, _ = case.args
    m.check_book_artifacts(
        prep,
        market.universe.funding,
        cells,
        control_list,
        scored,
        directory / "daily.parquet",
        directory / "weights.parquet",
        directory / "funding.parquet",
    )
    m.check_single_artifacts(
        segment,
        single_lines,
        directory / m.SINGLE_DAILY_FILE,
        directory / m.SINGLE_TRADES_FILE,
        observed=case.kwargs["observed"],
    )
    m.check_features(market.scores, market.universe.panel, directory / m.FEATURES_FILE)


def test_the_run_files_pass_every_check_again_and_hold_the_expected_groups(run_case: RunCase, tmp_path: Path) -> None:
    check_all(run_case, run_case.run_dir)
    args = run_case.args
    cells, control_list, single_lines = args[2], args[3], args[5]
    assert len(cells) == 14 and len(control_list) == 2 and len(single_lines) == 7
    assert [g[0] for g in groups_of(run_case.run_dir / "daily.parquet", "cell")] == [
        *(decl.line_id(c) for c in cells),
        *control_list,
    ]
    assert [g[0] for g in groups_of(run_case.run_dir / m.SINGLE_DAILY_FILE, "recordId")] == [
        line.line_id for line in single_lines
    ]
    assert single_lines[-1].line_id == decl.SINGLE_BASELINE_ID
    assert run_case.kwargs["observed"].keys() == {line.line_id for line in single_lines[:-1]}


@pytest.mark.parametrize(
    ("file", "column", "group", "row", "new", "match"),
    [
        ("daily.parquet", "net", 0, 5, lambda v: v + 1e-3, "differs from the result"),
        ("weights.parquet", "weight", 0, 3, lambda v: v + 0.01, "funding differs from the funding of the settlements"),
        (
            "funding.parquet",
            "funding",
            0,
            0,
            lambda v: v + 1e-4,
            "funding differs from the funding of the settlements",
        ),
        (m.SINGLE_DAILY_FILE, "net", 0, 7, lambda v: v + 1e-3, "differs from the result"),
        (m.SINGLE_TRADES_FILE, "gross", 0, 1, lambda v: v + 1e-3, "differs from the result"),
        (m.FEATURES_FILE, "oipx_7", 0, 300, lambda v: v + 1e-6, "differs from the score matrix"),
    ],
)
def test_a_corrupted_value_in_each_of_the_six_files_is_refused_by_its_check(
    run_case: RunCase,
    tmp_path: Path,
    file: str,
    column: str,
    group: int,
    row: int,
    new: Callable[[Any], Any],
    match: str,
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(run_case.run_dir, copy)
    schema, tables = read_groups(copy / file)
    if column == "oipx_7":
        # a finite value: take the first finite row of the first coin at or after `row`
        values = tables[0].column(column).to_numpy(zero_copy_only=False)
        row = int(np.flatnonzero(np.isfinite(values))[0])
    corrupt(copy / file, group, column, row, new)
    with pytest.raises(m.ArtifactError, match=match):
        check_all(run_case, copy)
    # the untouched files of the same copy pass: only the corrupted file is refused
    shutil.copy(run_case.run_dir / file, copy / file)
    check_all(run_case, copy)


def test_a_failure_of_any_group_removes_every_file_of_the_six(run_case: RunCase, tmp_path: Path) -> None:
    for failing in ("write_single_artifacts", "write_features"):
        target = tmp_path / failing

        def boom(*args: Any, **kwargs: Any) -> Any:
            raise m.ArtifactError("a group failed")

        args = (*run_case.args[:-1], target)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(m, failing, boom)
            with pytest.raises(m.ArtifactError, match="a group failed"):
                m.write_artifacts(*args, **run_case.kwargs)
        # the groups written before the failing one are removed, finals and partials alike
        assert list(target.iterdir()) == [], failing


def test_a_sigterm_while_the_features_are_written_leaves_none_of_the_six(run_case: RunCase, tmp_path: Path) -> None:
    target = tmp_path / "term"
    args = (*run_case.args[:-1], target)
    real = pq.ParquetWriter.write_table
    seen = {"n": 0}

    def terminate(self: Any, table: Any, *a: Any, **k: Any) -> Any:
        if table.schema.names[0] == "coin":
            seen["n"] += 1
            if seen["n"] == 3:
                raise m.Terminated(m.TERMINATE_CODE)
        return real(self, table, *a, **k)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pq.ParquetWriter, "write_table", terminate)
        with pytest.raises(m.Terminated):
            m.write_artifacts(*args, **run_case.kwargs)
    assert seen["n"] == 3 and list(target.iterdir()) == []


def test_the_whole_write_refuses_a_name_that_exists_and_removes_nothing(run_case: RunCase, tmp_path: Path) -> None:
    target = tmp_path / "exists"
    target.mkdir()
    (target / m.FEATURES_FILE).write_bytes(b"keep me")
    args = (*run_case.args[:-1], target)
    with pytest.raises(m.ArtifactError, match="exists already"):
        m.write_artifacts(*args, **run_case.kwargs)
    assert sorted(p.name for p in target.iterdir()) == [m.FEATURES_FILE]
    assert (target / m.FEATURES_FILE).read_bytes() == b"keep me"


def test_a_run_whose_artifacts_fail_through_the_runner_logs_no_ok_row_and_leaves_no_file(
    world: st.World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Driven by `runner.run_study` on the synthetic market with a revision file and an output folder: the intent is
    charged, the artifacts fail at the last step (the features check), every row of the run log is `failed`, no `ok`
    row, no `result.json` and no `report.md` exist, and the run folder holds no file."""
    monkeypatch.setattr(m, "lines", st.cut_lines)
    monkeypatch.setattr(m, "controls", lambda: st.CUT_CONTROLS)
    monkeypatch.setattr(m, "NULL_RESAMPLES", st.DRAWS)
    monkeypatch.setattr(m, "SIGN_DRAWS", st.DRAWS)
    monkeypatch.setattr(m, "SINGLE_DRAWS", st.DRAWS)
    monkeypatch.setattr(
        m, "load_market", lambda paths: st.market_for(world, m.load_classes(paths[m.CLASSES_ID]).file_sha256)
    )
    config = st.make_config(tmp_path)
    revision = tmp_path / "REVISION"
    revision.write_text(st.COMMIT + "\n", encoding="utf-8")
    out = tmp_path / "out"

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise m.ArtifactError("the features differ")

    monkeypatch.setattr(m, "check_features", refuse)
    with pytest.raises(m.ArtifactError, match="the features differ"):
        runner.run_study(
            m,
            "sandbox.studies.c1m_carry_positioning",
            config,
            out,
            revision_file=revision,
            now=lambda: datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
        )
    intents = [json.loads(line) for line in (out / "intents.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(intents) == 1 and len(intents[0]["planned"]) == len(st.cut_lines()) + len(st.CUT_CONTROLS)
    rows = [json.loads(line) for line in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == len(intents[0]["planned"])
    assert {row["status"] for row in rows} == {"failed"}
    assert all("the features differ" in row["error"] for row in rows)
    (run_dir,) = (out / "runs" / "sandbox.studies.c1m_carry_positioning").iterdir()
    assert list(run_dir.iterdir()) == []  # no artifact, no result.json, no report.md


def test_no_day_written_by_the_run_is_on_or_after_the_end_of_exploration(run_case: RunCase) -> None:
    for name, column in (
        ("daily.parquet", "day"),
        ("weights.parquet", "day"),
        ("funding.parquet", "day"),
        (m.SINGLE_DAILY_FILE, "day"),
        (m.FEATURES_FILE, "day"),
    ):
        days = pq.read_table(run_case.run_dir / name, columns=[column]).column(column).to_numpy()
        assert len(days) and int(days.max()) < EXPLORE_END_MS, name
    trades = pq.read_table(run_case.run_dir / m.SINGLE_TRADES_FILE, columns=["entryTime", "exitTime"])
    assert int(trades.column("entryTime").to_numpy().max()) < EXPLORE_END_MS
    assert int(trades.column("exitTime").to_numpy().max()) <= EXPLORE_END_MS


def test_a_rev_book_is_the_mom_book_with_the_weights_turned_over(small: Small, tmp_path: Path) -> None:
    """The timing sample runs `mom` only: a `rev` line holds the same rows as its `mom` partner with every weight sign
    flipped, so it adds no kind of row that the sample would miss."""
    mom = decl.C1mCell("doi", 7, "mom", 7, 30, "q5", 0)
    rev = dataclasses.replace(mom, direction="rev")
    scored = c1m_cells.score_all(
        small.prep,
        [mom, rev],
        (),
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    assert [r.status for r in scored[:2]] == ["ok", "ok"]
    frames = []
    for line, result in zip((mom, rev), scored[:2], strict=True):
        run_dir = tmp_path / line.direction
        m.write_book_artifacts(small.prep, small.funding, [line], (), [result], run_dir)
        frames.append(frame_of(run_dir / "weights.parquet").query("book == 'cell'").reset_index(drop=True))
    first, second = frames
    assert len(first) == len(second) > 0
    assert (first["day"] == second["day"]).all() and (first["symbol"] == second["symbol"]).all()
    assert np.allclose(first["weight"].to_numpy(), -second["weight"].to_numpy(), rtol=0, atol=1e-12)


def test_a_stored_trade_that_exits_at_the_end_instant_is_refused_unless_it_is_marked_open() -> None:
    """Lead L4 of the narrow review of the timing commit: the check of the stored trades, like the writer's guard,
    accepts an exit at 2025-01-01 00:00 only for a trade marked open at the last close. The bars here are hand-made
    and hold a bar that opens at the end instant, which no loader gives: it is the only way an unmarked exit can
    carry that time, and the check must refuse it on its own."""
    import types

    day = 86_400_000
    end = EXPLORE_END_MS
    open_time = np.array([end - 3 * day, end - 2 * day, end - day, end], dtype=np.int64)
    frame = pd.DataFrame({"openTime": open_time, "open": [10.0, 11.0, 12.0, 13.0], "close": [11.0, 12.0, 13.0, 14.0]})
    segment = types.SimpleNamespace(frames={"BTCUSDT": frame})

    def rows(exit_idx: int, marked: bool) -> pd.DataFrame:
        exit_time = int(open_time[-1]) + day if marked else int(open_time[exit_idx])
        exit_price = 14.0 if marked else float(frame["open"].iloc[exit_idx])
        return pd.DataFrame(
            {
                "sign": [1],
                "entryIdx": [0],
                "exitIdx": [exit_idx],
                "markedOpen": [marked],
                "entryTime": [int(open_time[0])],
                "exitTime": [exit_time],
                "entryPrice": [10.0],
                "exitPrice": [exit_price],
                "gross": [float(np.log(exit_price / 10.0))],
            }
        )

    # an unmarked exit at a bar that opens before the end instant passes
    m._check_trades_on_bars(segment, "BTCUSDT", rows(2, False), "line x, BTCUSDT")
    # an unmarked exit at the open of a bar at the end instant is refused, although the fills equal the bars
    with pytest.raises(m.ArtifactError, match="the sealed span is not written"):
        m._check_trades_on_bars(segment, "BTCUSDT", rows(3, False), "line x, BTCUSDT")
    # a trade marked open on bars that END on 2024-12-31 exits at the end instant and passes
    short = types.SimpleNamespace(frames={"BTCUSDT": frame.iloc[:3].reset_index(drop=True)})
    marked = pd.DataFrame(
        {
            "sign": [1],
            "entryIdx": [0],
            "exitIdx": [2],
            "markedOpen": [True],
            "entryTime": [int(open_time[0])],
            "exitTime": [end],
            "entryPrice": [10.0],
            "exitPrice": [13.0],
            "gross": [float(np.log(13.0 / 10.0))],
        }
    )
    m._check_trades_on_bars(short, "BTCUSDT", marked, "line x, BTCUSDT")
