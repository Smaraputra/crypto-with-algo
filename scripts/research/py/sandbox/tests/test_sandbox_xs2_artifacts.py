"""Tests for the artifacts of study XS2 (build brief 32e2): the three book files, the features file, the transaction
around the four and the run that plugs them in.

Synthetic and hand-made data only: panels drawn here (the helpers of the C1m, XS2 cell and XS2 study test files), no
file under `data/`, no pull, no network. Nothing is dated 2025-01-01 or later except the frames that test the refusal
of it. No reserved seed is drawn from: the fixtures that score pass small test seeds (`TIE_SEEDS`, `SMALL_SEEDS`), and
every test that builds a config or runs patches the declaration's two seeds to the small test seeds of the study test
file (`st.activate`) and writes them into the config. Each test name carries the number of the test table of the brief
(`test_NN_...`); a letter after the number marks a second function of the same row.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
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
import test_sandbox_xs2_cells as xt
import test_sandbox_xs2_study as st

from sandbox import EXPLORE_END_MS, book, c1m_cells, runner, x1_cells, xs2_cells
from sandbox import c1m_declaration as c1m_decl
from sandbox import c1m_features as c1m_feat
from sandbox import xs2_declaration as decl
from sandbox import xs2_features as feat
from sandbox.runlog import MARK
from sandbox.studies import c1m_carry_positioning as c1m
from sandbox.studies import x1_cross_section as x1s
from sandbox.studies import xs2_flow_activity as m

DAY_MS = 86_400_000
DRAWS = 100
SEALED_SHIFT = 5_000 * DAY_MS
FOUR_FILES = ["daily.parquet", "weights.parquet", "funding.parquet", "features.parquet"]
# The seeds that brief 32e1 section 3 reserves, written out so that the fixtures' own seeds can be checked against them.
RESERVED_BY_THE_BRIEF = (
    20261210,
    20261220,
    20261221,
    20261222,
    20270111,
    20270112,
    20270113,
    20270114,
    20270125,
    20270126,
    20270127,
    20270128,
    20270129,
    60331,
    60341,
    60351,
    60353,
    515153,
    515154,
)
TIE_SEEDS = (4301, 4302)  # module seed, sign seed of the `tie` fixture
SMALL_SEEDS = (4303, 4304)  # the same for the `small` fixture
assert not {*TIE_SEEDS, *SMALL_SEEDS} & {*RESERVED_BY_THE_BRIEF, *decl.SEEDS_IN_USE, *st.RESERVED}


# Helpers on parquet files (as the C1m artifact tests)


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
    """Change one value of one column of one row group through pyarrow and leave the file's groups and schema as they
    were. A NaN that `new` returns is written as a null."""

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


def groups_of(path: Path, *keys: str) -> list[tuple[Any, ...]]:
    _, tables = read_groups(path)
    return [tuple(t.column(k)[0].as_py() for k in keys) for t in tables]


def refused(call: Callable[[], Any], error: type[Exception]) -> str:
    try:
        call()
    except error:
        return "refused"
    return "ok"


def outcome_of(call: Callable[[], Any]) -> str:
    """The return value, or the refusal's message (the two modules' errors are different classes of one name)."""
    try:
        return f"returned {call()}"
    except (m.ArtifactError, c1m.ArtifactError) as exc:
        return f"refused {exc}"


def without_line_id(outcome: str) -> str:
    """An outcome with the line id before the first colon of a refusal's message removed."""
    return outcome if not outcome.startswith("refused") else "refused " + outcome.split(": ", 1)[1]


# 1. Constants, schemas and copies


def test_01_the_file_names_are_the_four_in_order_and_the_book_ones_are_x1s() -> None:
    assert m.ARTIFACT_FILES == ("daily.parquet", "weights.parquet", "funding.parquet", "features.parquet")
    assert m.BOOK_FILES == m.ARTIFACT_FILES[:3] == x1s.ARTIFACT_FILES
    assert (m.DAILY_FILE, m.WEIGHTS_FILE, m.FUNDING_FILE, m.FEATURES_FILE) == m.ARTIFACT_FILES
    assert len(set(m.ARTIFACT_FILES)) == 4


# 2. The copied constants


def test_02_the_constants_copied_from_x1_equal_x1s() -> None:
    assert m.PARTIAL_SUFFIX == x1s.PARTIAL_SUFFIX
    assert m.PARQUET_COMPRESSION == x1s.PARQUET_COMPRESSION
    assert m.CONSISTENCY_TOL == x1s.CONSISTENCY_TOL
    assert m.FUNDING_CHECK_STRIDE == x1s.FUNDING_CHECK_STRIDE == 1
    assert m.FUNDING_CHECK_SEED == x1s.FUNDING_CHECK_SEED
    assert m.FUNDING_CHECK_LIMIT_SECONDS == x1s.FUNDING_CHECK_LIMIT_SECONDS
    assert m.HOUR_MS == x1s.HOUR_MS
    assert (m.BOOK_CELL, m.TWIN_PREFIX) == (x1s.BOOK_CELL, x1s.TWIN_PREFIX)
    assert m.BOOK_DAILY_COLUMNS == x1s.DAILY_COLUMNS
    # the check seed of X1 is a fixed check seed (the sample seed of a stride above 1) and not a reserved study seed
    assert m.FUNDING_CHECK_SEED == 5_150_707 and m.FUNDING_CHECK_SEED not in RESERVED_BY_THE_BRIEF


# 4. The expected books


def test_04_the_expected_books() -> None:
    zero = decl.XS2Cell("tbi", 7, "mom", 7, 30, "q5", 0)
    assert m.expected_books(zero) == ("cell", "twin-15", "twin-22", "twin-29")
    assert m.expected_books(dataclasses.replace(zero, delay=1)) == ("cell",)
    assert m.expected_books(decl.XS2Cell("clv", 30, "rev", 28, 100, "q5", 0)) == (
        "cell",
        "twin-59",
        "twin-89",
        "twin-119",
    )
    for line in decl.trial_lines():
        assert m.expected_books(line) == x1s.expected_books(decl.carrier(line)), decl.line_id(line)
        assert m.expected_books(line)[0] == "cell"
        assert len(m.expected_books(line)) == (1 if line.delay == 1 else 4)


# The `tie` fixture: one matrix M as the XS2 `(signal, L)` matrix and as the C1m `(signal, L)` matrix


TIE_SPECS = (
    # (C1m signal, XS2 signal, L, direction, H, U): C1m signals whose carrier window is L (not `fdelta`, not `bchg`),
    # and no cell with H = 1 and U = 100, which XS2 does not have
    ("doi", "tbi", 7, "mom", 7, 30),
    ("lsrTop", "clv", 1, "rev", 7, 100),
    ("taker", "tbi", 7, "rev", 7, 30),
    ("oipx", "clv", 7, "mom", 1, 30),
    ("basis", "tbi", 1, "mom", 7, 30),
    ("lsrGlobal", "clv", 30, "mom", 7, 30),
)


@dataclass(frozen=True)
class Tie:
    panel: book.Panel
    funding: dict[str, pd.DataFrame]
    prep: xs2_cells.XS2Prepared
    c1m_prep: c1m_cells.C1mPrepared
    lines: list[decl.XS2Cell]
    c1m_lines: list[c1m_decl.C1mCell]
    controls: tuple[str, ...]
    c1m_controls: tuple[str, ...]
    scored: list[Any]
    c1m_scored: list[Any]

    @property
    def ids(self) -> dict[str, str]:
        """The C1m id of each line and control to its XS2 id."""
        out = {c1m_decl.line_id(c): decl.line_id(x) for c, x in zip(self.c1m_lines, self.lines, strict=True)}
        out.update(zip(self.c1m_controls, self.controls, strict=True))
        return out


@pytest.fixture(scope="module")
def tie() -> Tie:
    """A panel where each XS2 matrix and its C1m partner are the same matrix (X1's `ret` score at the carrier's window),
    so the XS2 engine and C1m's see the same series and C1m's writer is the original of XS2's."""
    panel = ct.make_market(200, 40, seed=3, gap_prob=0.02)
    funding = ct.funding_frames(panel)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    lines = [decl.XS2Cell(x, L, d, H, U, "q5", delay) for delay in (0, 1) for _, x, L, d, H, U in TIE_SPECS]
    c1m_lines = [c1m_decl.C1mCell(c, L, d, H, U, "q5", delay) for delay in (0, 1) for c, _, L, d, H, U in TIE_SPECS]
    xs2_matrices = xt.random_matrices(panel)
    c1m_matrices = ct.random_matrices(panel)
    for line, c1m_line in zip(lines, c1m_lines, strict=True):
        assert decl.carrier(line) == c1m_decl.carrier(c1m_line)
        matrix = x1_prep.score("ret", decl.carrier(line).L, 0)
        xs2_matrices[(line.signal, line.L)] = matrix
        c1m_matrices[(c1m_line.signal, c1m_line.L)] = matrix
    prep = xs2_cells.prepare_xs2(panel, funding, xt.to_scores(xs2_matrices), scores_panel=panel)
    c1m_prep = c1m_cells.prepare_c1m(panel, funding, ct.to_scores(panel, c1m_matrices), scores_panel=panel)
    controls = ("xs2-eqw-H7-U30", decl.BASELINE_FLAT_ID)
    c1m_controls = ("c1m-eqw-H7-U30", c1m_decl.BASELINE_FLAT_ID)
    kwargs: dict[str, Any] = {
        "module_seed": TIE_SEEDS[0],
        "sign_seed": TIE_SEEDS[1],
        "workers": 1,
        "draws": DRAWS,
        "sign_draws": DRAWS,
    }
    scored = xs2_cells.score_all(prep, lines, controls, **kwargs)
    c1m_scored = c1m_cells.score_all(c1m_prep, c1m_lines, c1m_controls, **kwargs)
    assert [r.status for r in scored] == [r.status for r in c1m_scored]
    assert sum(r.status == x1_cells.STATUS_OK for r in scored) >= 8
    return Tie(panel, funding, prep, c1m_prep, lines, c1m_lines, controls, c1m_controls, scored, c1m_scored)


def write_tie(tie: Tie, directory: Path) -> None:
    m.write_book_artifacts(tie.prep, tie.funding, tie.lines, tie.controls, tie.scored, directory / "mine")
    c1m.write_book_artifacts(
        tie.c1m_prep, tie.funding, tie.c1m_lines, tie.c1m_controls, tie.c1m_scored, directory / "theirs"
    )


# 3 and 5. The schemas and the writer against C1m's writer


def test_03_the_schemas_are_x1s_objects_and_a_written_file_has_them(tie: Tie, tmp_path: Path) -> None:
    assert m.BOOK_DAILY_SCHEMA is x1s.DAILY_SCHEMA
    assert m.BOOK_WEIGHTS_SCHEMA is x1s.WEIGHTS_SCHEMA
    assert m.BOOK_FUNDING_SCHEMA is x1s.FUNDING_SCHEMA
    m.write_book_artifacts(tie.prep, tie.funding, tie.lines, tie.controls, tie.scored, tmp_path)
    for name, schema in (
        ("daily.parquet", x1s.DAILY_SCHEMA),
        ("weights.parquet", x1s.WEIGHTS_SCHEMA),
        ("funding.parquet", x1s.FUNDING_SCHEMA),
    ):
        written = pq.ParquetFile(tmp_path / name).schema_arrow
        assert written.remove_metadata().equals(schema), name
        assert written.metadata[b"mark"] == MARK.encode("utf-8")


def test_05_the_three_files_equal_c1ms_writers_value_for_value_except_the_cell_ids(tie: Tie, tmp_path: Path) -> None:
    write_tie(tie, tmp_path)
    mine_dir, theirs_dir = tmp_path / "mine", tmp_path / "theirs"
    ids = tie.ids
    figures = [r.status == x1_cells.STATUS_OK for r in tie.scored]
    assert any(f and line.delay == 0 for f, line in zip(figures, tie.lines, strict=False))
    assert any(f and line.delay == 1 for f, line in zip(figures, tie.lines, strict=False))
    for name in m.BOOK_FILES:
        mine, theirs = frame_of(mine_dir / name), frame_of(theirs_dir / name)
        assert list(mine.columns) == list(theirs.columns) and len(mine) == len(theirs) > 0, name
        assert (theirs["cell"].map(ids) == mine["cell"]).all(), name
        pd.testing.assert_frame_equal(mine.drop(columns="cell"), theirs.drop(columns="cell"), check_exact=True)
        a, b = pq.ParquetFile(mine_dir / name), pq.ParquetFile(theirs_dir / name)
        assert a.schema_arrow.remove_metadata().equals(b.schema_arrow.remove_metadata())
        assert a.metadata.num_row_groups == b.metadata.num_row_groups
        # group by group in order: the same rows in each group, with the id mapped
        for g in range(a.metadata.num_row_groups):
            mine_group, theirs_group = a.read_row_group(g).to_pandas(), b.read_row_group(g).to_pandas()
            assert (theirs_group["cell"].map(ids) == mine_group["cell"]).all(), (name, g)
            pd.testing.assert_frame_equal(
                mine_group.drop(columns="cell"), theirs_group.drop(columns="cell"), check_exact=True
            )
    daily_ids = [g[0] for g in groups_of(mine_dir / "daily.parquet", "cell")]
    assert any(i.endswith("-d0") for i in daily_ids) and any(i.endswith("-d1") for i in daily_ids)
    assert tie.controls[0] in daily_ids and tie.controls[1] in daily_ids
    assert not list(mine_dir.glob("*.partial"))


# 6. Each copied helper beside its original


def test_06_each_book_helper_is_called_beside_c1ms(tie: Tie, tmp_path: Path) -> None:
    base, c_base = tie.prep.base, tie.c1m_prep.base
    assert np.array_equal(m._growth(base), c1m._growth(c_base))
    seen_delays = set()
    for index, line in enumerate(tie.lines):
        result, c_result = tie.scored[index], tie.c1m_scored[index]
        if result.status != x1_cells.STATUS_OK:
            continue
        c_line, carrier = tie.c1m_lines[index], decl.carrier(line)
        seen_delays.add(line.delay)
        score = feat.signal_matrix(tie.prep.scores, line.signal, line.L)
        c_score = c1m_feat.signal_matrix(tie.c1m_prep.scores, c_line.signal, c_line.L)
        assert np.array_equal(score, c_score, equal_nan=True)
        mine_book = m._own_book(base, score, carrier)
        theirs_book = c1m._own_book(c_base, c_score, carrier)
        for field in ("gross", "cost", "funding", "W", "traded", "exits"):
            assert np.array_equal(getattr(mine_book, field), getattr(theirs_book, field)), (line, field)
        assert np.array_equal(m._funding_dense(base, mine_book.W), c1m._funding_dense(c_base, mine_book.W))
        start = int(result.start)
        name = decl.line_id(line)
        mine_cost = m._cost_matrix(base, score, carrier, mine_book, name)
        theirs_cost = c1m._cost_matrix(c_base, c_score, carrier, theirs_book, c1m_decl.line_id(c_line))
        assert np.array_equal(mine_cost, theirs_cost)
        bad_book = dataclasses.replace(mine_book, cost=mine_book.cost + 1.0)
        mine_refusal = outcome_of(lambda b=bad_book, s=score, k=carrier: m._cost_matrix(base, s, k, b, "x"))
        assert mine_refusal.startswith("refused")
        assert mine_refusal == outcome_of(
            lambda b=bad_book, s=c_score, k=carrier: c1m._cost_matrix(c_base, s, k, b, "x")
        )
        for mine_part, theirs_part in zip(
            m._trade_split(base, score, carrier), c1m._trade_split(c_base, c_score, carrier), strict=True
        ):
            assert np.array_equal(mine_part, theirs_part)
        mine_rows = m._rows_of(base, "cell", mine_book, mine_cost, start)
        theirs_rows = c1m._rows_of(c_base, "cell", theirs_book, theirs_cost, start)
        assert mine_rows.book == theirs_rows.book
        for mine_dict, theirs_dict in (
            (mine_rows.weights, theirs_rows.weights),
            (mine_rows.funding, theirs_rows.funding),
        ):
            assert list(mine_dict) == list(theirs_dict)
            for key in mine_dict:
                assert np.array_equal(mine_dict[key], theirs_dict[key]), key
        mine_all = m.book_line_rows(tie.prep, line, result)
        theirs_all = c1m.book_line_rows(tie.c1m_prep, c_line, c_result)
        assert [p.book for p in mine_all] == [p.book for p in theirs_all]
        assert len(mine_all) == len(m.expected_books(line))
        for a, b in zip(mine_all, theirs_all, strict=True):
            assert all(np.array_equal(a.weights[k], b.weights[k]) for k in a.weights)
            assert all(np.array_equal(a.funding[k], b.funding[k]) for k in a.funding)
    assert seen_delays == {0, 1}
    # the tables, the schema mark and the sealed-day and name guards
    mine_table = m._book_daily_table(decl.line_id(tie.lines[0]), tie.scored[0])
    theirs_table = c1m._book_daily_table(c1m_decl.line_id(tie.c1m_lines[0]), tie.c1m_scored[0])
    assert mine_table.drop_columns("cell").equals(theirs_table.drop_columns("cell"))
    for k in (len(tie.lines), len(tie.lines) + 1):  # the equal-weight control and the flat baseline
        assert m._book_daily_table("c", tie.scored[k]).equals(c1m._book_daily_table("c", tie.c1m_scored[k]))
    columns = {"day": np.arange(3, dtype=np.int64) * DAY_MS, "symbol": np.array(["A", "B", "C"]), "funding": np.ones(3)}
    assert m._book_table(m.BOOK_FUNDING_SCHEMA, "x", "cell", columns).equals(
        c1m._book_table(c1m.BOOK_FUNDING_SCHEMA, "x", "cell", columns)
    )
    assert m._marked_schema(m.BOOK_DAILY_SCHEMA).equals(c1m._marked_schema(c1m.BOOK_DAILY_SCHEMA), check_metadata=True)
    for result in (tie.scored[0], tie.scored[len(tie.lines)], tie.scored[2]):
        assert m._is_written_cell(result) is c1m._is_written_cell(result)
    days = np.array([EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS])
    for case in (days[:1], days, np.empty(0, dtype=np.int64)):
        assert outcome_of(lambda c=case: m._refuse_sealed_days(c, "w")) == outcome_of(
            lambda c=case: c1m._refuse_sealed_days(c, "w")
        )
    mine_dir, theirs_dir = tmp_path / "mine", tmp_path / "theirs"
    write_tie(tie, tmp_path)
    mine_dir.mkdir(exist_ok=True)
    for names in (("daily.parquet",), ("weights.parquet", "daily.parquet.partial"), ("features.parquet",), ()):
        folder = tmp_path / f"exists-{'-'.join(names) or 'none'}"
        folder.mkdir()
        for name in names:
            (folder / name).write_bytes(b"x")
        assert outcome_of(lambda f=folder: m._refuse_existing(f, m.BOOK_FILES)) == outcome_of(
            lambda f=folder: c1m._refuse_existing(f, m.BOOK_FILES)
        ), names
    for name, keys in (("daily.parquet", ("cell",)), ("weights.parquet", ("cell", "book"))):
        mine_file, theirs_file = pq.ParquetFile(mine_dir / name), pq.ParquetFile(theirs_dir / name)
        mine_keys, theirs_keys = m._group_keys(mine_file, keys), c1m._group_keys(theirs_file, keys)
        assert len(mine_keys) == len(theirs_keys) > 0
        assert [k[1:] for k in mine_keys] == [k[1:] for k in theirs_keys]
        assert list(m._unique_groups(mine_file, keys, name).values()) == list(
            c1m._unique_groups(theirs_file, keys, name).values()
        )
        m._check_schema(mine_file, x1s.DAILY_SCHEMA if name == "daily.parquet" else x1s.WEIGHTS_SCHEMA, name)
        assert outcome_of(lambda f=mine_file, n=name: m._check_schema(f, x1s.FUNDING_SCHEMA, n)) == outcome_of(
            lambda f=mine_file, n=name: c1m._check_schema(f, x1s.FUNDING_SCHEMA, n)
        )
    # the byte count of one file read by both functions (the ids differ in length between the two writers' files)
    for path in (mine_dir / "weights.parquet", theirs_dir / "weights.parquet"):
        assert m._bytes_by_cell(path) == c1m._bytes_by_cell(path)
    assert len(m._bytes_by_cell(mine_dir / "weights.parquet")) == len({k[0] for k in mine_keys})
    ids = [f"line-{i}" for i in range(40)]
    for stride in (1, 3, 10):
        assert m._funding_sample(ids, stride, 7) == c1m._funding_sample(ids, stride, 7)
    assert m._funding_sample([], 10, 7) == c1m._funding_sample([], 10, 7) == set()
    a, b = np.array([1.0, np.nan]), np.array([1.0, np.nan])
    assert m._same(a, b) is c1m._same(a, b) is True
    assert m._same(a, np.array([1.0, 2.0])) is c1m._same(a, np.array([1.0, 2.0])) is False
    one, other = np.array([1.0]), np.array([1.0])
    for gap in (5e-13, 5e-12):
        assert m._close(one, other + gap) is c1m._close(one, other + gap)
    assert m._close(one, np.array([1.0, 1.0])) is c1m._close(one, np.array([1.0, 1.0])) is False
    # the refusing inputs of the group helpers, beside C1m's: two values of `cell` in one group, and a duplicate group
    schema, tables = read_groups(mine_dir / "weights.parquet")
    cells = tables[0].column("cell").to_pylist()
    cells[0] = "other"
    two = tmp_path / "two-values.parquet"
    first = tables[0].set_column(tables[0].schema.get_field_index("cell"), "cell", pa.array(cells, pa.string()))
    write_groups(two, schema, [first, *tables[1:]])
    duplicate = tmp_path / "duplicate.parquet"
    write_groups(duplicate, schema, [*tables, tables[0]])
    for path in (two, duplicate):
        mine_outcome = outcome_of(lambda p=path: m._unique_groups(pq.ParquetFile(p), ("cell", "book"), "w"))
        assert mine_outcome.startswith("refused"), path.name
        assert mine_outcome == outcome_of(lambda p=path: c1m._unique_groups(pq.ParquetFile(p), ("cell", "book"), "w"))
    assert outcome_of(lambda: m._group_keys(pq.ParquetFile(two), ("cell",))) == outcome_of(
        lambda: c1m._group_keys(pq.ParquetFile(two), ("cell",))
    )


def test_06_a_the_settlement_funding_dense_and_cost_column_helpers_equal_c1ms(tie: Tie) -> None:
    base, c_base = tie.prep.base, tie.c1m_prep.base
    index = next(
        i for i, line in enumerate(tie.lines) if line.delay == 1 and tie.scored[i].status == x1_cells.STATUS_OK
    )
    line, c_line = tie.lines[index], tie.c1m_lines[index]
    own = m._own_book(base, feat.signal_matrix(tie.prep.scores, line.signal, line.L), decl.carrier(line))
    start = int(tie.scored[index].start)
    assert np.array_equal(
        m._settlement_funding(base, tie.funding, own.W, start),
        c1m._settlement_funding(c_base, tie.funding, own.W, start),
    )
    coins = pd.Index(tie.panel.symbols)
    day0 = int(tie.panel.days[0])
    grid, c_grid = m._Grid(day0, tie.panel.open.shape, coins), c1m._Grid(day0, tie.panel.open.shape, coins)
    rows = m._rows_of(base, "cell", own, None, start).weights
    names = ("weight", "traded", "cost")
    mine, theirs = m._dense(grid, rows, names, "w"), c1m._dense(c_grid, rows, names, "w")
    assert all(np.array_equal(mine[n], theirs[n]) for n in names)
    assert all(np.array_equal(m._dense(grid, None, names, "w")[n], np.zeros(grid.shape)) for n in names)
    refusals = 0
    for bad in (
        {**rows, "day": rows["day"] + 1},
        {**rows, "symbol": np.array(["NOPE"] * len(rows["day"]))},
        {k: np.concatenate([v[:1], v[:1], v[2:]]) for k, v in rows.items()},
    ):
        mine_outcome = outcome_of(lambda b=bad: m._dense(grid, b, names, "w"))
        assert mine_outcome == outcome_of(lambda b=bad: c1m._dense(c_grid, b, names, "w"))
        refusals += mine_outcome.startswith("refused")
    assert refusals == 3
    traded = np.abs(own.traded)
    newer = np.zeros_like(base.cost50)
    newer[1:] = base.cost50[:-1]
    good = traded * newer
    outcomes = set()
    for delay in (0, 1):
        for name in ("cell", "twin-3"):
            for column in (good, good + 1.0, np.where(traded > 0, 0.0, good), np.zeros_like(good)):
                mine_outcome = outcome_of(
                    lambda c=column, d=delay, n=name: m._check_cost_column(base, d, n, traded, c, "w")
                )
                theirs_outcome = outcome_of(
                    lambda c=column, d=delay, n=name: c1m._check_cost_column(c_base, d, n, traded, c, "w")
                )
                assert mine_outcome == theirs_outcome, (delay, name)
                outcomes.add(mine_outcome.split(" ")[0])
    assert outcomes == {"returned", "refused"}
    assert c_line.delay == line.delay == 1


def test_06_b_the_early_rows_and_the_group_columns_helpers_equal_c1ms(tie: Tie, tmp_path: Path) -> None:
    panel = tie.panel
    coins = pd.Index(panel.symbols)
    day0 = int(panel.days[0])
    grid, c_grid = m._Grid(day0, panel.open.shape, coins), c1m._Grid(day0, panel.open.shape, coins)
    columns = {"day": panel.days[5:9].copy(), "symbol": np.array([panel.symbols[0]] * 4), "weight": np.ones(4)}
    empty = {"day": np.empty(0, dtype=np.int64)}
    cases: list[tuple[Any, int]] = [(None, 5), (empty, 5)] + [(columns, first) for first in (-3, 0, 4, 5, 6, 8)]
    refused_any = accepted_any = False
    for cols, first in cases:
        mine = outcome_of(lambda c=cols, f=first: m._refuse_early_rows(grid, c, f, "w", "weights"))
        theirs = outcome_of(lambda c=cols, f=first: c1m._refuse_early_rows(c_grid, c, f, "w", "weights"))
        assert mine == theirs, (first, mine, theirs)
        refused_any |= mine.startswith("refused")
        accepted_any |= mine.startswith("returned")
    assert refused_any and accepted_any
    m.write_book_artifacts(tie.prep, tie.funding, tie.lines, tie.controls, tie.scored, tmp_path)
    for name, names in (
        ("weights.parquet", ("day", "symbol", "weight", "traded", "cost")),
        ("funding.parquet", ("day", "symbol", "funding")),
    ):
        file = pq.ParquetFile(tmp_path / name)
        assert file.metadata.num_row_groups > 2
        assert m._group_columns(file, None, names) is None and c1m._group_columns(file, None, names) is None
        for group in range(file.metadata.num_row_groups):
            mine_cols, theirs_cols = m._group_columns(file, group, names), c1m._group_columns(file, group, names)
            assert mine_cols is not None and theirs_cols is not None
            assert list(mine_cols) == list(theirs_cols)
            for key in mine_cols:
                assert mine_cols[key].dtype == theirs_cols[key].dtype, key
                assert np.array_equal(mine_cols[key], theirs_cols[key]), key


def test_06_c_the_features_writer_and_check_equal_c1ms_on_the_same_matrices(tie: Tie, tmp_path: Path) -> None:
    """XS2's `tbi` matrices and C1m's `doi` matrices are the same arrays, so the two features files are the same table
    but for the column prefix, and each module's check accepts its own file and refuses the other module's values."""
    panel = tie.panel
    lengths = (1, 7, 30)
    matrices = {L: tie.prep.scores.matrices[("tbi", L)] for L in lengths}
    xs2_scores = feat.FlowScores({("tbi", L): matrices[L] for L in lengths})
    c1m_scores = ct.to_scores(panel, {("doi", L): matrices[L] for L in lengths})
    assert [k for k in m._feature_keys(xs2_scores)] == [("tbi", L) for L in lengths]
    assert m._feature_schema(m._feature_keys(xs2_scores)).names == ["coin", "day", "tbi_1", "tbi_7", "tbi_30"]
    mine_report = m.write_features(xs2_scores, panel, tmp_path / "mine")
    theirs_report = c1m.write_features(c1m_scores, panel, tmp_path / "theirs")
    mine, theirs = frame_of(tmp_path / "mine" / "features.parquet"), frame_of(tmp_path / "theirs" / "features.parquet")
    pd.testing.assert_frame_equal(
        mine, theirs.rename(columns={f"doi_{L}": f"tbi_{L}" for L in lengths}), check_exact=True
    )
    assert (mine_report.rows, mine_report.columns, mine_report.matrices, mine_report.values_checked) == (
        theirs_report.rows,
        theirs_report.columns,
        theirs_report.matrices,
        theirs_report.values_checked,
    )
    assert m.check_features(xs2_scores, panel, tmp_path / "mine" / "features.parquet") == mine_report.values_checked
    # the same corrupted file is refused by both, with the same message but for the column name
    for directory, module, scores, column in (
        ("mine", m, xs2_scores, "tbi_7"),
        ("theirs", c1m, c1m_scores, "doi_7"),
    ):
        path = tmp_path / directory / "features.parquet"
        row = int(np.flatnonzero(np.isfinite(matrices[7][:, 0]))[0])
        corrupt(path, 0, column, row, lambda v: v + 1e-9)
        with pytest.raises(module.ArtifactError, match="differs from the score matrix"):
            module.check_features(scores, panel, path)


# 7. The rebuild beside C1m's


def rebuild_args(tie: Tie, index: int, which: str) -> dict[str, Any]:
    """The arguments of the rebuild of line `index` of the tie fixture for XS2's module ("m") or C1m's ("c1m")."""
    panel = tie.panel
    if which == "m":
        module, line, prep, result = m, tie.lines[index], tie.prep, tie.scored[index]
        rows = m.book_line_rows(prep, line, result)
    else:
        module, line, prep, result = c1m, tie.c1m_lines[index], tie.c1m_prep, tie.c1m_scored[index]
        rows = c1m.book_line_rows(prep, line, result)
    grid = module._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    parts = {
        r.book: ({n: v.copy() for n, v in r.weights.items()}, {n: v.copy() for n, v in r.funding.items()}) for r in rows
    }
    return {
        "base": prep.base,
        "frames": tie.funding,
        "grid": grid,
        "line": line,
        "result": result,
        "daily": daily_of(line, result),
        "parts": parts,
    }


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


WEIGHT_NAMES = ("day", "symbol", "weight", "traded", "cost")
FUNDING_NAMES = ("day", "symbol", "funding")


def regenerated_funding(
    module: Any, base: Any, frames: Any, grid: Any, panel: book.Panel, w_cols: dict[str, np.ndarray], start: int
) -> dict[str, np.ndarray]:
    """The funding rows a book with these stored weights must have: the settlements of the pull charged on the weights
    (the module's own `_settlement_funding`, which is what the check compares the stored rows with)."""
    weight = module._dense(grid, w_cols, ("weight", "traded", "cost"), "w")["weight"]
    fund = module._settlement_funding(base, frames, weight, start)
    f_day, f_coin = np.nonzero(fund != 0.0)
    return {
        "day": panel.days[f_day + start],
        "symbol": np.asarray(panel.symbols)[f_coin],
        "funding": fund[f_day, f_coin],
    }


def corrupt_book(
    module: Any,
    base: Any,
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
    parts[name] = (w_cols, regenerated_funding(module, base, frames, grid, panel, w_cols, start))


def call_rebuild(module: Any, args: dict[str, Any], settlements: bool) -> Any:
    return module._rebuild_line(
        args["base"],
        args["frames"],
        args["grid"],
        args["line"],
        args["result"],
        args["daily"],
        args["parts"],
        settlements=settlements,
        daily_name="daily.parquet",
    )


def test_07_rebuild_line_is_called_beside_c1ms_on_the_same_books(tie: Tie) -> None:
    seen: set[str] = set()
    delays: set[int] = set()
    for index, line in enumerate(tie.lines):
        if tie.scored[index].status != x1_cells.STATUS_OK:
            continue
        names = m.expected_books(line)
        for settlements in (False, True):
            for corrupted in (None, *names[:2]):
                outcomes = []
                for which, module in (("m", m), ("c1m", c1m)):
                    args = rebuild_args(tie, index, which)
                    if corrupted is not None:
                        corrupt_book(
                            module,
                            args["base"],
                            tie.funding,
                            args["grid"],
                            tie.panel,
                            args["parts"],
                            corrupted,
                            int(args["result"].start),
                        )
                    outcomes.append(
                        without_line_id(outcome_of(lambda a=args, mod=module, s=settlements: call_rebuild(mod, a, s)))
                    )
                assert outcomes[0] == outcomes[1], (index, corrupted, settlements)
                delays.add(line.delay)
                if outcomes[0].startswith("returned"):
                    seen.add("returned")
                elif "the gross rebuilt" in outcomes[0]:
                    seen.add("gross")
                elif "the testedGross rebuilt" in outcomes[0]:
                    seen.add("testedGross")
                else:
                    seen.add(outcomes[0])
    assert seen == {"returned", "gross", "testedGross"}
    assert delays == {0, 1}


# The `small` fixture


@dataclass(frozen=True)
class Small:
    prep: xs2_cells.XS2Prepared
    funding: dict[str, pd.DataFrame]
    lines: list[decl.XS2Cell]
    controls: tuple[str, ...]
    scored: list[Any]
    signs: np.ndarray
    blocks: np.ndarray


@pytest.fixture(scope="module")
def small() -> Small:
    """Random score matrices on a 200-day panel with gaps. The line on `clv` at L = 30 has an all-NaN score, so it has
    no figure. A `tbi` and a `clv` line with equal other fields share a carrier."""
    panel = ct.make_market(200, 40, seed=4, gap_prob=0.02)
    funding = ct.funding_frames(panel)
    matrices = xt.random_matrices(panel, seed=11)
    matrices[("clv", 30)] = np.full(panel.open.shape, np.nan)
    prep = xs2_cells.prepare_xs2(panel, funding, xt.to_scores(matrices), scores_panel=panel)
    zero = [
        decl.XS2Cell("tbi", 7, "mom", 7, 30, "q5", 0),
        decl.XS2Cell("clv", 7, "mom", 7, 30, "q5", 0),
        decl.XS2Cell("clv", 30, "mom", 1, 30, "q5", 0),
        decl.XS2Cell("tbi", 14, "rev", 1, 50, "q5", 0),
    ]
    lines = [*zero, *(dataclasses.replace(c, delay=1) for c in zero)]
    controls = ("xs2-eqw-H7-U30", decl.BASELINE_FLAT_ID)
    scored = xs2_cells.score_all(
        prep,
        lines,
        controls,
        module_seed=SMALL_SEEDS[0],
        sign_seed=SMALL_SEEDS[1],
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    signs, blocks = x1_cells.sign_matrix(panel.days, SMALL_SEEDS[1], DRAWS)
    return Small(prep, funding, lines, controls, scored, signs, blocks)


def write_small(small: Small, run_dir: Path, **kwargs: Any) -> Any:
    return m.write_book_artifacts(
        small.prep, small.funding, small.lines, small.controls, small.scored, run_dir, **kwargs
    )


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


FIGURES = (0, 1, 3, 4, 5, 7)  # the positions of `small.lines` that have a figure


# 8. What each line writes


def test_08_the_lines_write_the_books_the_brief_names_and_a_line_with_no_figure_writes_nothing(
    small: Small, tmp_path: Path
) -> None:
    assert [r.status for r in small.scored[:8]] == ["ok", "ok", "no-figure", "ok", "ok", "ok", "no-figure", "ok"]
    # the fixture's three delay-0 lines with a figure hold rows in all four books
    for i in (0, 1, 3):
        rows = m.book_line_rows(small.prep, small.lines[i], small.scored[i])
        assert [r.book for r in rows] == list(m.expected_books(small.lines[i])) and len(rows) == 4
        assert all(len(r.weights["day"]) > 0 and len(r.funding["day"]) > 0 for r in rows), i
    report = write_small(small, tmp_path)
    ids = [decl.line_id(line) for line in small.lines]
    daily = groups_of(tmp_path / "daily.parquet", "cell")
    assert [g[0] for g in daily] == [ids[i] for i in FIGURES] + list(small.controls)
    weights = groups_of(tmp_path / "weights.parquet", "cell", "book")
    funding = groups_of(tmp_path / "funding.parquet", "cell", "book")
    for groups in (weights, funding):
        assert len(set(groups)) == len(groups)  # at most one group for each cell and book
        assert {c for c, _ in groups} == {ids[i] for i in FIGURES}
        assert not any(c in small.controls or c in (ids[2], ids[6]) for c, _ in groups)
        for i in (0, 1, 3):  # a delay-0 line: exactly one group for each of its four books
            assert sorted(b for c, b in groups if c == ids[i]) == sorted(m.expected_books(small.lines[i]))
        for i in (4, 5, 7):  # a delay-1 line: its own book only
            assert [b for c, b in groups if c == ids[i]] == ["cell"]
    daily_frame = frame_of(tmp_path / "daily.parquet")
    controls_rows = daily_frame[daily_frame["cell"].isin(small.controls)]
    assert controls_rows["testedGross"].isna().all() and controls_rows["testedNet"].isna().all()
    schema, tables = read_groups(tmp_path / "daily.parquet")
    for g, table in zip(daily, tables, strict=True):
        if g[0] in small.controls:
            assert table.column("testedGross").null_count == table.num_rows
            assert table.column("testedNet").null_count == table.num_rows
        else:
            assert table.column("testedGross").null_count == 0 or g[0].endswith("-d1")
    flat = controls_rows[controls_rows["cell"] == decl.BASELINE_FLAT_ID]
    assert len(flat) == small.prep.panel.open.shape[0] and (flat["gross"] == 0.0).all() and (flat["held"] == 0).all()
    assert report.check.lines == 8 and report.check.cells_rebuilt == 6
    assert report.names == m.BOOK_FILES and sorted(p.name for p in tmp_path.iterdir()) == sorted(m.BOOK_FILES)


def test_08_b_a_series_that_starts_while_its_book_is_invested_stores_the_weights_of_the_day_before(
    small: Small, tmp_path: Path
) -> None:
    """The weights are written from the day before the series starts and the funding from its first day. In the
    fixture's lines the book first invests on the first day of the series, so that rule is seen only on a series that
    starts later: the weights of the day before carry the funding of the first 00:00 settlement."""
    line = small.lines[0]
    start = int(small.scored[0].start) + 5
    later = xs2_cells.score_book_cell(
        small.prep,
        line,
        module_seed=SMALL_SEEDS[0],
        sign_signs=small.signs,
        sign_blocks=small.blocks,
        draws=DRAWS,
        start=start,
    )
    assert later.status == x1_cells.STATUS_OK and int(later.start) == start
    report = m.write_book_artifacts(small.prep, small.funding, [line], (), [later], tmp_path)
    assert report.check.cells_rebuilt == 1 and report.check.funding_cells_checked == 1
    day_before = int(small.prep.panel.days[start - 1])
    weights = frame_of(tmp_path / "weights.parquet")
    own = weights[weights["book"] == "cell"]
    assert int(own["day"].min()) == day_before
    assert (own.loc[own["day"] == day_before, "weight"] != 0.0).any()
    funding = frame_of(tmp_path / "funding.parquet")
    assert int(funding["day"].min()) == int(small.prep.panel.days[start])


# 9. The delay arm's start


def test_09_a_delay_one_line_starts_on_the_day_of_its_delay_zero_line_and_another_start_is_refused(
    small: Small, tmp_path: Path
) -> None:
    write_small(small, tmp_path / "ok")
    first = {
        g[0]: t.column("day")[0].as_py()
        for g, t in zip(
            groups_of(tmp_path / "ok" / "daily.parquet", "cell"),
            read_groups(tmp_path / "ok" / "daily.parquet")[1],
            strict=True,
        )
    }
    for i in (0, 1, 3):
        assert first[decl.line_id(small.lines[i])] == first[decl.line_id(small.lines[i + 4])]
    line = small.lines[4]
    start0 = int(small.scored[0].start)
    shifted = xs2_cells.score_book_cell(
        small.prep,
        line,
        module_seed=SMALL_SEEDS[0],
        sign_signs=small.signs,
        sign_blocks=small.blocks,
        draws=DRAWS,
        start=start0 + 1,
    )
    assert shifted.status == x1_cells.STATUS_OK and int(shifted.start) == start0 + 1
    bad = list(small.scored)
    bad[4] = shifted
    # the writer's own check reaches the start rule and names the line
    with pytest.raises(m.ArtifactError, match=f"{decl.line_id(line)}: a delay-1 line must start on the day of its"):
        m.write_book_artifacts(small.prep, small.funding, small.lines, small.controls, bad, tmp_path / "bad")
    assert list((tmp_path / "bad").iterdir()) == []


# 10. Names must be free


def test_10_the_names_must_be_free_and_nothing_that_was_there_is_removed(small: Small, tmp_path: Path) -> None:
    (tmp_path / "weights.parquet").write_bytes(b"mine")
    with pytest.raises(m.ArtifactError, match="exists already"):
        write_small(small, tmp_path)
    assert (tmp_path / "weights.parquet").read_bytes() == b"mine"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["weights.parquet"]
    other = tmp_path / "partial"
    other.mkdir()
    (other / "daily.parquet.partial").write_bytes(b"x")
    with pytest.raises(m.ArtifactError, match="exists already"):
        write_small(small, other)
    assert (other / "daily.parquet.partial").read_bytes() == b"x"
    assert sorted(p.name for p in other.iterdir()) == ["daily.parquet.partial"]


# 11. keep=False and misplaced results


def test_11_keep_false_leaves_no_file_and_a_result_in_the_wrong_place_is_refused(small: Small, tmp_path: Path) -> None:
    report = write_small(small, tmp_path / "gone", keep=False)
    assert report.check.lines == 8 and list((tmp_path / "gone").iterdir()) == []
    swapped = [small.scored[1], small.scored[0], *small.scored[2:]]
    with pytest.raises(ValueError, match="result 0 is"):
        m.write_book_artifacts(small.prep, small.funding, small.lines, small.controls, swapped, tmp_path / "swapped")
    with pytest.raises(ValueError, match="one result is needed"):
        m.write_book_artifacts(
            small.prep, small.funding, small.lines, small.controls, small.scored[:-1], tmp_path / "short"
        )
    assert not (tmp_path / "swapped").exists() or list((tmp_path / "swapped").iterdir()) == []


# 12. No file after a failure


def test_12_a_failure_in_the_check_or_a_sigterm_leaves_no_partial_and_no_final_file(
    small: Small, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at_check: list[list[str]] = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        # the check reads the partial names: no final name exists while it runs
        at_check.append(sorted(p.name for p in (tmp_path / "check").iterdir()))
        raise m.ArtifactError("refused here")

    with monkeypatch.context() as patch:
        patch.setattr(m, "check_book_artifacts", refuse)
        with pytest.raises(m.ArtifactError, match="refused here"):
            write_small(small, tmp_path / "check")
    assert at_check == [sorted(f"{name}{m.PARTIAL_SUFFIX}" for name in m.BOOK_FILES)]
    assert list((tmp_path / "check").iterdir()) == []

    # a failure between two renames: the final name of the first rename is removed too
    real_rename = Path.rename
    renames = {"n": 0}

    def second_rename_fails(self: Path, target: Any) -> Any:
        renames["n"] += 1
        if renames["n"] == 2:
            raise OSError("the second rename failed")
        return real_rename(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", second_rename_fails)
        with pytest.raises(OSError, match="the second rename failed"):
            write_small(small, tmp_path / "rename")
    assert renames["n"] == 2 and list((tmp_path / "rename").iterdir()) == []

    # the features writer on its own: its check reads the partial name, and a failure leaves no file
    features_at_check: list[list[str]] = []

    def refuse_features(*args: Any, **kwargs: Any) -> Any:
        features_at_check.append(sorted(p.name for p in (tmp_path / "features").iterdir()))
        raise m.ArtifactError("features refused here")

    with monkeypatch.context() as patch:
        patch.setattr(m, "check_features", refuse_features)
        with pytest.raises(m.ArtifactError, match="features refused here"):
            m.write_features(small.prep.scores, small.prep.panel, tmp_path / "features")
    assert features_at_check == [[f"{m.FEATURES_FILE}{m.PARTIAL_SUFFIX}"]]
    assert list((tmp_path / "features").iterdir()) == []

    real = m._rows_of
    seen = {"n": 0}

    def term_after_some(*args: Any, **kwargs: Any) -> Any:
        seen["n"] += 1
        if seen["n"] == 5:
            raise m.Terminated(m.TERMINATE_CODE)
        return real(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(m, "_rows_of", term_after_some)
        with pytest.raises(m.Terminated):
            write_small(small, tmp_path / "term")
    assert seen["n"] == 5 and list((tmp_path / "term").iterdir()) == []


# 13. The sealed span is refused


@pytest.mark.parametrize("to_the_end", [True, False])
def test_13_the_book_writer_refuses_a_day_in_the_sealed_span_and_writes_nothing(
    small: Small, tmp_path: Path, to_the_end: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_writer(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a parquet writer was opened before the sealed day was refused")

    # the refusal comes before any file is opened: no sealed day reaches the disk, not even under a partial name
    monkeypatch.setattr(pq, "ParquetWriter", no_writer)
    bad = list(small.scored)
    shift = EXPLORE_END_MS - int(bad[0].days.max()) if to_the_end else SEALED_SHIFT
    bad[0] = dataclasses.replace(bad[0], days=bad[0].days + shift)
    assert int(bad[0].days.max()) >= EXPLORE_END_MS
    with pytest.raises(m.ArtifactError, match="sealed span"):
        m.write_book_artifacts(small.prep, small.funding, small.lines, small.controls, bad, tmp_path / "a")
    assert list((tmp_path / "a").iterdir()) == []
    assert int(small.prep.panel.days[-1]) < EXPLORE_END_MS
    late = dataclasses.replace(small.prep.panel, days=small.prep.panel.days + shift)
    late_prep = dataclasses.replace(small.prep, base=dataclasses.replace(small.prep.base, panel=late))
    with pytest.raises(m.ArtifactError, match="sealed span"):
        m.write_book_artifacts(late_prep, small.funding, small.lines, small.controls, small.scored, tmp_path / "b")
    assert list((tmp_path / "b").iterdir()) == []


@pytest.fixture
def written(small: Small, tmp_path: Path) -> Path:
    write_small(small, tmp_path / "w")
    return tmp_path / "w"


# 14. The check accepts the writer


def test_14_the_check_accepts_what_the_writer_wrote_and_counts_what_it_rebuilt(small: Small, written: Path) -> None:
    summary = check_small(small, written)
    assert summary.lines == 8 and summary.cells_rebuilt == 6
    assert summary.books_rebuilt == sum(len(m.expected_books(small.lines[i])) for i in FIGURES) == 4 * 3 + 1 * 3
    assert summary.funding_stride == 1 and summary.funding_cells_checked == summary.cells_rebuilt
    assert summary.funding_seed == m.FUNDING_CHECK_SEED


# 15. A corrupted value is refused


@pytest.mark.parametrize(
    ("file", "column", "row", "new"),
    [
        ("daily.parquet", "gross", 3, lambda v: v + 1e-3),
        ("daily.parquet", "cost", 3, lambda v: v + 1e-3),
        ("daily.parquet", "funding", 3, lambda v: v + 1e-3),
        ("daily.parquet", "netExFunding", 5, lambda v: v + 1e-3),
        ("daily.parquet", "net", 5, lambda v: v + 1e-3),
        ("daily.parquet", "testedGross", 6, lambda v: v + 1e-3),
        ("daily.parquet", "testedNet", 6, lambda v: v + 1e-3),
        ("daily.parquet", "held", 4, lambda v: v + 1),
        ("weights.parquet", "weight", 3, lambda v: v + 0.01),
        ("weights.parquet", "traded", 3, lambda v: v + 0.01),
        ("weights.parquet", "cost", 3, lambda v: v + 1e-4),
        ("funding.parquet", "funding", 0, lambda v: v + 1e-4),
    ],
)
def test_15_a_corrupted_value_in_a_book_file_is_refused(
    small: Small, written: Path, file: str, column: str, row: int, new: Callable[[Any], Any]
) -> None:
    assert check_small(small, written).cells_rebuilt == 6
    corrupt(written / file, 0, column, row, new)
    with pytest.raises(m.ArtifactError):
        check_small(small, written)


def test_15_b_corrupted_values_that_no_rebuild_guards_are_refused(small: Small, written: Path) -> None:
    """The columns that only the comparison with the result guards: a control's figures (changed consistently, so that
    the identities hold), a control's coins held, a control's tested columns (null), a day, and the tested columns of a
    delay-1 line, which the scan reads as its drift-free series and which no rebuild covers."""
    ids = [decl.line_id(line) for line in small.lines]
    daily_groups = [g[0] for g in groups_of(written / "daily.parquet", "cell")]
    control = daily_groups.index(small.controls[0])
    delay_one = daily_groups.index(ids[4])
    tested = small.scored[4].tested_net
    finite = int(np.flatnonzero(np.isfinite(tested))[len(np.flatnonzero(np.isfinite(tested))) // 2])
    saved = {name: (written / name).read_bytes() for name in m.BOOK_FILES}

    def consistent(path: Path) -> None:
        for column in ("gross", "netExFunding", "net"):
            corrupt(path, control, column, 3, lambda v: v + 1e-3)

    cases: list[tuple[str, Callable[[Path], None]]] = [
        ("a control's gross, netExFunding and net", consistent),
        # less than the tolerance of the identities (1e-12): only the exact comparison with the result sees it
        (
            "a control's gross by less than the tolerance",
            lambda p: corrupt(p, control, "gross", 3, lambda v: v + 1e-13),
        ),
        ("a control's coins held", lambda p: corrupt(p, control, "held", 3, lambda v: v + 1)),
        ("a value in a control's null testedGross", lambda p: corrupt(p, control, "testedGross", 3, lambda v: 0.5)),
        ("a value in a control's null testedNet", lambda p: corrupt(p, control, "testedNet", 3, lambda v: 0.5)),
        ("a control's last day", lambda p: corrupt(p, control, "day", -1, lambda v: v + DAY_MS)),
        ("a line's first day", lambda p: corrupt(p, 0, "day", 0, lambda v: v - DAY_MS)),
        ("a delay-1 line's testedGross", lambda p: corrupt(p, delay_one, "testedGross", finite, lambda v: v + 1e-3)),
        ("a delay-1 line's testedNet", lambda p: corrupt(p, delay_one, "testedNet", finite, lambda v: v + 1e-3)),
    ]
    for label, change in cases:
        change(written / "daily.parquet")
        with pytest.raises(m.ArtifactError, match="differs from the result|must be null"):
            check_small(small, written)
        for name, data in saved.items():
            (written / name).write_bytes(data)
        assert check_small(small, written).cells_rebuilt == 6, label


def test_15_c_a_result_whose_net_is_not_gross_less_cost_less_funding_is_refused(small: Small, tmp_path: Path) -> None:
    """The identities of the check, on a control (no rebuild covers it): a result whose net, or whose netExFunding and
    net, are off by 1e-6 is written as it is and refused by the writer's own check."""
    k = len(small.lines)  # the equal-weight control
    control = small.scored[k]
    assert isinstance(control, x1_cells.ControlResult) and control.status == "ok"
    for name, changed, match in (
        ("net", {"net": control.net + 1e-6}, "net is not gross less cost less funding"),
        (
            "netExFunding",
            {"net_ex_funding": control.net_ex_funding + 1e-6, "net": control.net + 1e-6},
            "netExFunding is not gross less cost",
        ),
    ):
        bad = list(small.scored)
        bad[k] = dataclasses.replace(control, **changed)
        with pytest.raises(m.ArtifactError, match=match):
            write_small_with(small, bad, tmp_path / name)
        assert list((tmp_path / name).iterdir()) == []


def write_small_with(small: Small, scored: list[Any], run_dir: Path) -> Any:
    return m.write_book_artifacts(small.prep, small.funding, small.lines, small.controls, scored, run_dir)


# 16, 17 and 18. A corrupted book whose funding was regenerated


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
def test_16_a_corrupted_cell_book_with_consistent_funding_is_refused_by_the_gross_rebuild(small: Small, k: int) -> None:
    """A delay-0 line (k 0) and a delay-1 line (k 4) of the fixture. The accept path first, with the settlements on."""
    clean = small_rebuild_args(small, k)
    assert call_rebuild(m, clean, True) == len(m.expected_books(clean["line"]))
    bad = small_rebuild_args(small, k)
    corrupt_small(small, bad, "cell")
    # the funding of the corrupted weights passes the settlements, so the rebuild is what refuses
    for settlements in (False, True):
        with pytest.raises(m.ArtifactError, match="the gross rebuilt from the stored books differs from daily.parquet"):
            call_rebuild(m, bad, settlements)


@pytest.mark.parametrize("twin_index", [0, 1, 2])
def test_17_a_corrupted_twin_book_with_consistent_funding_is_refused_by_the_tested_series_rebuild(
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
            call_rebuild(m, bad, settlements)
    # the own book and the other twins still rebuild: only the corrupted twin is refused, and not the cell's own series
    assert call_rebuild(m, clean, True) == 4


@pytest.mark.parametrize("k", [0, 4])
def test_17_b_the_rebuild_refuses_each_daily_column_that_its_stored_books_do_not_give(small: Small, k: int) -> None:
    """The scan calls `_rebuild_line` with the columns of `daily.parquet` and no result, so each comparison of the
    rebuild is the scan's only guard of that column: one value changed in each column is refused, naming the column.
    A delay-1 line's tested columns are not rebuilt (its twins are not stored)."""
    line = small.lines[k]
    names = ["gross", "cost", "funding", "netExFunding", "net"]
    if line.delay == 0:
        names += ["testedGross", "testedNet"]
    for name in [*names, "held"]:
        args = small_rebuild_args(small, k)
        column = np.array(args["daily"][name], copy=True)
        at = len(column) // 2
        column[at] = column[at] + (1 if name == "held" else 1e-6)
        args["daily"] = {**args["daily"], name: column}
        match = "the coins held rebuilt" if name == "held" else f"the {name} rebuilt from the stored books differs"
        with pytest.raises(m.ArtifactError, match=match):
            call_rebuild(m, args, False)
    if line.delay == 1:
        args = small_rebuild_args(small, k)
        args["daily"] = {
            **args["daily"],
            "testedGross": np.full(len(args["daily"]["gross"]), 7.0),
            "testedNet": np.full(len(args["daily"]["gross"]), 7.0),
        }
        assert call_rebuild(m, args, True) == 1


def test_17_c_the_rebuild_refuses_a_weights_row_before_the_day_before_the_start_and_an_early_funding_row(
    small: Small,
) -> None:
    """A stored row of zero value still is not a row of this line: a weights row two days before the start and a
    funding row on the day before it are refused (the series alone would not see them)."""
    k = 0
    start = int(small.scored[k].start)
    assert start >= 2
    symbol = np.asarray(small.prep.panel.symbols)[0]
    day0 = int(small.prep.panel.days[0])
    for which, day, match in (
        ("weights", day0 + (start - 2) * DAY_MS, "a weights row lies before"),
        ("funding", day0 + (start - 1) * DAY_MS, "a funding row lies before"),
    ):
        args = small_rebuild_args(small, k)
        w_cols, f_cols = args["parts"]["cell"]
        cols = w_cols if which == "weights" else f_cols
        extra = {
            name: np.concatenate([np.array([day if name == "day" else (symbol if name == "symbol" else 0.0)]), v])
            for name, v in cols.items()
        }
        extra["day"] = extra["day"].astype(np.int64)
        extra["symbol"] = extra["symbol"].astype(object)
        args["parts"]["cell"] = (extra, f_cols) if which == "weights" else (w_cols, extra)
        assert call_rebuild(m, small_rebuild_args(small, k), True) == 4
        with pytest.raises(m.ArtifactError, match=match):
            call_rebuild(m, args, True)


def test_17_d_settlements_off_the_hour_are_rounded_to_the_hour_as_c1ms_are(tie: Tie) -> None:
    """The settlement times of the pull are rounded to the hour: a settlement 20 minutes after or 25 minutes before an
    hour is charged as at that hour, on the same weight, and C1m's copy gives the same array."""
    base, c_base = tie.prep.base, tie.c1m_prep.base
    index = next(i for i, r in enumerate(tie.scored[: len(tie.lines)]) if r.status == x1_cells.STATUS_OK)
    line = tie.lines[index]
    own = m._own_book(base, feat.signal_matrix(tie.prep.scores, line.signal, line.L), decl.carrier(line))
    start = int(tie.scored[index].start)
    on_hour = m._settlement_funding(base, tie.funding, own.W, start)
    assert np.any(on_hour != 0.0)
    for shift in (20 * 60_000, -25 * 60_000, 1):
        moved = {s: f.assign(time=f["time"] + shift) for s, f in tie.funding.items()}
        mine = m._settlement_funding(base, moved, own.W, start)
        assert np.array_equal(mine, c1m._settlement_funding(c_base, moved, own.W, start)), shift
        assert np.array_equal(mine, on_hour), shift


def test_19_b_another_column_in_the_weights_or_the_funding_file_is_refused(small: Small, written: Path) -> None:
    """A schema change that keeps every value (one more column) is refused for each of the three files."""
    for name in m.BOOK_FILES:
        target = written.parent / f"schema-{name}"
        shutil.copytree(written, target)
        schema, tables = read_groups(target / name)
        wider = schema.append(pa.field("extra", pa.float64()))
        write_groups(target / name, wider, [t.append_column("extra", pa.array(np.zeros(t.num_rows))) for t in tables])
        with pytest.raises(m.ArtifactError, match="differ from the expected schema"):
            check_small(small, target)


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
def test_18_the_whole_check_refuses_weights_whose_funding_rows_were_regenerated(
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


# 19. The group rules


def test_19_the_group_rules_of_the_book_check(small: Small, written: Path) -> None:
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

    # a duplicate daily group
    target = fresh("dup")
    rewrite(target / "daily.parquet", lambda tables: [*tables, tables[0]])
    with pytest.raises(m.ArtifactError, match="more than one row group"):
        check_small(small, target)
    # a daily group of a line that is not planned
    target = fresh("unplanned")
    rewrite(target / "daily.parquet", lambda tables: [retag(tables[0], cell="xs2-nope"), *tables[1:]])
    with pytest.raises(m.ArtifactError, match="not a planned line"):
        check_small(small, target)
    # a line with a figure and no daily group
    target = fresh("missing")
    rewrite(target / "daily.parquet", lambda tables: tables[1:])
    with pytest.raises(m.ArtifactError, match="has no rows"):
        check_small(small, target)
    # a daily group of the line with no figure
    target = fresh("nofigure")
    rewrite(target / "daily.parquet", lambda tables: [*tables, retag(tables[0], cell=ids[2])])
    with pytest.raises(m.ArtifactError, match="has no figure but has rows"):
        check_small(small, target)
    # a weights group of a control, of an id that is not planned, of a twin a delay-1 line does not write, and of a
    # twin that no line writes
    weights = groups_of(written / "weights.parquet", "cell", "book")
    delay_one = weights.index((ids[4], "cell"))
    for case, index, values, match in (
        ("control", 0, {"cell": small.controls[0]}, "not a cell with a figure"),
        ("unplanned-w", 0, {"cell": "xs2-nope"}, "not a planned line"),
        ("twin-15-delay-1", delay_one, {"book": "twin-15"}, "does not write"),
        ("twin-99", 0, {"book": "twin-99"}, "does not write"),
    ):
        target = fresh(case)
        rewrite(target / "weights.parquet", lambda tables, v=values, i=index: [*tables, retag(tables[i], **v)])
        with pytest.raises(m.ArtifactError, match=match):
            check_small(small, target)
    # a row group that holds two values of `cell`
    target = fresh("two-cells")

    def two_values(tables: list[pa.Table]) -> list[pa.Table]:
        table = tables[0]
        index = table.schema.get_field_index("cell")
        cells = table.column("cell").to_pylist()
        cells[0] = ids[1]
        return [table.set_column(index, "cell", pa.array(cells, pa.string())), *tables[1:]]

    rewrite(target / "weights.parquet", two_values)
    with pytest.raises(m.ArtifactError, match="exactly one value"):
        check_small(small, target)
    # another dtype of a column is refused
    target = fresh("schema")
    schema, tables = read_groups(target / "daily.parquet")
    wide = pa.schema([pa.field("held", pa.int64()) if f.name == "held" else f for f in schema])
    write_groups(target / "daily.parquet", wide, [t.cast(wide) for t in tables])
    with pytest.raises(m.ArtifactError, match="differ from the expected schema"):
        check_small(small, target)


# 20. One carrier, two lines


def test_20_two_lines_of_one_carrier_have_their_own_groups(small: Small, written: Path) -> None:
    tbi, clv = small.lines[0], small.lines[1]
    assert decl.carrier(tbi) == decl.carrier(clv) and decl.line_id(tbi) != decl.line_id(clv)
    planned = {decl.line_id(line) for line in small.lines} | set(small.controls)
    carrier_ids = {book.cell_id(decl.carrier(line)) for line in small.lines}
    for name in m.BOOK_FILES:
        cells = set(frame_of(written / name)["cell"])
        assert decl.line_id(tbi) in cells and decl.line_id(clv) in cells, name
        assert cells <= planned, name
        assert not cells & carrier_ids, name
    weights = frame_of(written / "weights.parquet")
    own = weights[weights["book"] == "cell"]
    first = own[own["cell"] == decl.line_id(tbi)].reset_index(drop=True)
    second = own[own["cell"] == decl.line_id(clv)].reset_index(drop=True)
    assert len(first) > 0 and len(second) > 0
    assert len(first) != len(second) or not np.array_equal(first["weight"].to_numpy(), second["weight"].to_numpy())


# 21. rev mirrors mom


def test_21_a_rev_book_is_the_mom_book_with_the_weights_turned_over(small: Small, tmp_path: Path) -> None:
    mom = decl.XS2Cell("tbi", 7, "mom", 7, 30, "q5", 0)
    rev = dataclasses.replace(mom, direction="rev")
    scored = xs2_cells.score_all(
        small.prep,
        [mom, rev],
        (),
        module_seed=SMALL_SEEDS[0],
        sign_seed=SMALL_SEEDS[1],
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
    assert np.array_equal(first["traded"].to_numpy(), second["traded"].to_numpy())
    assert np.array_equal(first["cost"].to_numpy(), second["cost"].to_numpy())


# 22 to 24. The features file


def test_22_the_features_file_holds_every_matrix_one_row_group_per_coin_and_nulls_for_nan(
    small: Small, tmp_path: Path
) -> None:
    scores, panel = small.prep.scores, small.prep.panel
    report = m.write_features(scores, panel, tmp_path)
    n_days, n_coins = panel.open.shape
    columns = [f"{name}_{length}" for name in ("tbi", "clv") for length in (1, 3, 7, 14, 30)]
    assert columns == ["tbi_1", "tbi_3", "tbi_7", "tbi_14", "tbi_30", "clv_1", "clv_3", "clv_7", "clv_14", "clv_30"]
    assert report.matrices == 10 and report.columns == 12 and report.names == (m.FEATURES_FILE,)
    assert report.rows[m.FEATURES_FILE] == n_days * n_coins and report.values_checked == 10 * n_days * n_coins
    file = pq.ParquetFile(tmp_path / m.FEATURES_FILE)
    assert file.schema_arrow.names == ["coin", "day", *columns]
    assert file.schema_arrow.field("coin").type == pa.string() and file.schema_arrow.field("day").type == pa.int64()
    assert all(file.schema_arrow.field(i).type == pa.float64() for i in range(2, 12))
    assert file.metadata.num_row_groups == n_coins
    assert [g[0] for g in groups_of(tmp_path / m.FEATURES_FILE, "coin")] == list(panel.symbols)
    assert file.metadata.row_group(0).column(0).compression == "ZSTD"
    assert file.schema_arrow.metadata[b"mark"] == MARK.encode("utf-8")
    table = pq.read_table(tmp_path / m.FEATURES_FILE)
    for column in columns:
        name, length = column.split("_")
        want = np.concatenate([scores.matrices[(name, int(length))][:, j] for j in range(n_coins)])
        got = table.column(column)
        assert got.null_count == int(np.isnan(want).sum())
        assert np.array_equal(got.to_numpy(), want, equal_nan=True)
        assert not np.isnan(got.drop_null().to_numpy()).any()  # NaN is a null, never a stored NaN
    assert table.column("clv_30").null_count == n_days * n_coins  # the fixture's all-NaN matrix is all nulls
    assert table.column("day").to_numpy()[:n_days].tolist() == panel.days.tolist()
    # scores built for `tbi` alone give five score columns
    only = feat.FlowScores({key: matrix for key, matrix in scores.matrices.items() if key[0] == "tbi"})
    one = m.write_features(only, panel, tmp_path / "tbi")
    assert one.matrices == 5 and one.columns == 7 and one.values_checked == 5 * n_days * n_coins
    assert pq.ParquetFile(tmp_path / "tbi" / m.FEATURES_FILE).schema_arrow.names == [
        "coin",
        "day",
        "tbi_1",
        "tbi_3",
        "tbi_7",
        "tbi_14",
        "tbi_30",
    ]


def test_23_a_corrupted_feature_a_null_that_is_not_a_nan_or_a_nan_that_is_not_a_null_is_refused(
    small: Small, tmp_path: Path
) -> None:
    scores, panel = small.prep.scores, small.prep.panel
    m.write_features(scores, panel, tmp_path)
    path = tmp_path / m.FEATURES_FILE
    assert m.check_features(scores, panel, path) == 10 * panel.open.size
    column = "tbi_7"
    matrix = scores.matrices[("tbi", 7)]
    finite_row = int(np.flatnonzero(np.isfinite(matrix[:, 0]))[0])
    nan_row = int(np.flatnonzero(np.isnan(matrix[:, 0]))[0])
    saved = path.read_bytes()
    # one value changed, and a null written where the score is finite
    for row, new, match in (
        (finite_row, lambda v: v + 1e-9, "differs from the score matrix"),
        (finite_row, lambda v: np.nan, "nulls where the score is not NaN"),
        (nan_row, lambda v: 0.0, "nulls where the score is not NaN"),
    ):
        corrupt(path, 0, column, row, new)
        with pytest.raises(m.ArtifactError, match=match):
            m.check_features(scores, panel, path)
        path.write_bytes(saved)
    # a NaN stored (not a null) where a null belongs, and a stored NaN where the score is finite
    for row in (nan_row, finite_row):
        schema, tables = read_groups(path)
        table = tables[0]
        values = table.column(column).to_numpy(zero_copy_only=False).copy()
        values[row] = np.nan
        tables[0] = table.set_column(table.schema.get_field_index(column), column, pa.array(values, pa.float64()))
        write_groups(path, schema, tables)
        with pytest.raises(m.ArtifactError):
            m.check_features(scores, panel, path)
        path.write_bytes(saved)
    # a null and the value beside it change places: the number of nulls and the sequence of the stored values are the
    # score's, only the place of the null differs
    edges = np.flatnonzero(np.isnan(matrix[:-1, 0]) != np.isnan(matrix[1:, 0]))
    assert edges.size
    edge = int(edges[0])
    schema, tables = read_groups(path)
    table = tables[0]
    stored = table.column(column).to_pylist()
    assert (stored[edge] is None) != (stored[edge + 1] is None)
    stored[edge], stored[edge + 1] = stored[edge + 1], stored[edge]
    tables[0] = table.set_column(table.schema.get_field_index(column), column, pa.array(stored, pa.float64()))
    write_groups(path, schema, tables)
    with pytest.raises(m.ArtifactError, match="nulls where the score is not NaN"):
        m.check_features(scores, panel, path)
    path.write_bytes(saved)
    # one coin written as a null: the statistics of a group ignore nulls, so only the coin column check sees it
    schema, tables = read_groups(path)
    table = tables[0]
    coins = table.column("coin").to_pylist()
    coins[3] = None
    tables[0] = table.set_column(table.schema.get_field_index("coin"), "coin", pa.array(coins, pa.string()))
    write_groups(path, schema, tables)
    with pytest.raises(m.ArtifactError, match="names another coin"):
        m.check_features(scores, panel, path)
    path.write_bytes(saved)
    # a shifted day, a missing group, another schema
    corrupt(path, 0, "day", 3, lambda v: v + DAY_MS)
    with pytest.raises(m.ArtifactError, match="days of"):
        m.check_features(scores, panel, path)
    path.write_bytes(saved)
    rewrite(path, lambda tables: tables[1:])
    with pytest.raises(m.ArtifactError, match="not the coins of the panel"):
        m.check_features(scores, panel, path)
    path.write_bytes(saved)
    fewer = feat.FlowScores({key: value for key, value in scores.matrices.items() if key != ("tbi", 7)})
    with pytest.raises(m.ArtifactError, match="differ from the expected schema"):
        m.check_features(fewer, panel, path)
    assert m.check_features(scores, panel, path) == 10 * panel.open.size  # the untouched file still passes


def test_24_the_features_writer_refuses_a_sealed_day_a_bad_matrix_and_an_existing_name(
    small: Small, tmp_path: Path
) -> None:
    scores, panel = small.prep.scores, small.prep.panel
    last = dataclasses.replace(panel, days=panel.days + (EXPLORE_END_MS - int(panel.days[-1])))
    assert int(last.days[-1]) == EXPLORE_END_MS

    def no_writer(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a parquet writer was opened before the sealed day was refused")

    with pytest.MonkeyPatch.context() as patch:
        # the refusal comes before any file is opened: no sealed day reaches the disk under a partial name
        patch.setattr(pq, "ParquetWriter", no_writer)
        with pytest.raises(m.ArtifactError, match="sealed span"):
            m.write_features(scores, last, tmp_path / "a")
    float32 = feat.FlowScores({**scores.matrices, ("tbi", 7): scores.matrices[("tbi", 7)].astype(np.float32)})
    with pytest.raises(m.ArtifactError, match="float64"):
        m.write_features(float32, panel, tmp_path / "b")
    wrong_shape = feat.FlowScores({**scores.matrices, ("tbi", 7): scores.matrices[("tbi", 7)][:-1]})
    with pytest.raises(m.ArtifactError, match="shape"):
        m.write_features(wrong_shape, panel, tmp_path / "c")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / m.FEATURES_FILE).write_bytes(b"x")
    with pytest.raises(m.ArtifactError, match="exists already"):
        m.write_features(scores, panel, tmp_path / "d")
    assert (tmp_path / "d" / m.FEATURES_FILE).read_bytes() == b"x"
    for name in "abcd":
        folder = tmp_path / name
        assert not folder.exists() or sorted(p.name for p in folder.iterdir()) in ([], [m.FEATURES_FILE])
        assert not list(folder.glob("*.partial"))
    assert m.write_features(scores, panel, tmp_path / "e", keep=False).matrices == 10
    assert list((tmp_path / "e").iterdir()) == []


# The run: the four files together


@dataclass(frozen=True)
class RunCase:
    output: Any
    run_dir: Path
    prep: xs2_cells.XS2Prepared
    market: m.XS2Market
    cells: tuple[decl.XS2Cell, ...]
    controls: tuple[str, ...]
    scored: list[Any]
    seeds: tuple[int, int]


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> st.W:
    return st.build_world(tmp_path_factory.mktemp("xs2_artifacts_world"), start="2024-06-15", n_days=200)


@pytest.fixture(scope="module")
def run_case(world: st.W, tmp_path_factory: pytest.TempPathFactory) -> RunCase:
    tmp_path = tmp_path_factory.mktemp("xs2_artifacts_run")
    seen: dict[str, Any] = {}
    real = m.score_part

    def recording(market: Any, *args: Any, **kwargs: Any) -> Any:
        scored = real(market, *args, **kwargs)
        seen["market"], seen["scored"] = market, scored
        return scored

    with pytest.MonkeyPatch.context() as mp:
        st.activate(mp, world)
        assert decl.MODULE_SEED not in (*RESERVED_BY_THE_BRIEF, *decl.SEEDS_IN_USE)
        assert decl.SIGN_SEED not in (*RESERVED_BY_THE_BRIEF, *decl.SEEDS_IN_USE)
        mp.setattr(m, "lines", lambda kept: st.CUT_LINES)
        mp.setattr(m, "controls", lambda: st.CUT_CONTROLS)
        mp.setattr(m, "NULL_RESAMPLES", st.DRAWS)
        mp.setattr(m, "SIGN_DRAWS", st.SIGN_DRAWS_CUT)
        mp.setattr(m, "score_part", recording)
        m._MARKET.clear()
        config = st.make_config(world)
        assert config["seed"] == decl.MODULE_SEED and config["sign_seed"] == decl.SIGN_SEED
        context = st.make_context(config, tmp_path / "run")
        planned = m.plan(context)
        output = m.run(context, planned)
        seeds = (decl.MODULE_SEED, decl.SIGN_SEED)
    market = seen["market"]
    return RunCase(
        output, tmp_path / "run", m.book_prepared(market), market, st.CUT_LINES, st.CUT_CONTROLS, seen["scored"], seeds
    )


# 25. The run writes four files


def test_25_the_run_writes_the_four_files_and_lists_them_in_order(run_case: RunCase) -> None:
    assert run_case.output.artifacts == FOUR_FILES == list(m.ARTIFACT_FILES)
    on_disk = sorted(p.name for p in run_case.run_dir.iterdir())
    assert on_disk == sorted(FOUR_FILES)  # four files, no partial one
    assert all((run_case.run_dir / name).stat().st_size > 0 for name in FOUR_FILES)
    section = run_case.output.sections[-1]
    assert section.startswith("## Artifacts")
    for name in FOUR_FILES:
        assert f"| {name} |" in section
    assert "10 matrices" in section and "The scan does not read it" in section
    assert "every line with a figure" in section
    cells = [r for r in run_case.scored[: len(run_case.cells)] if r.status == x1_cells.STATUS_OK]
    rebuilt = sum(
        len(m.expected_books(line))
        for line, r in zip(run_case.cells, run_case.scored, strict=False)
        if r.status == "ok"
    )
    assert f"{len(cells)} cells and {rebuilt} books were rebuilt" in section
    daily_rows = pq.ParquetFile(run_case.run_dir / "daily.parquet").metadata.num_rows
    assert f"| daily.parquet | {daily_rows} |" in section
    for name in FOUR_FILES:
        assert pq.ParquetFile(run_case.run_dir / name).schema_arrow.metadata[b"mark"] == MARK.encode("utf-8")


# 26. The run's files pass again


def check_all(case: RunCase, directory: Path) -> None:
    m.check_book_artifacts(
        case.prep,
        case.market.universe.funding,
        case.cells,
        case.controls,
        case.scored,
        directory / "daily.parquet",
        directory / "weights.parquet",
        directory / "funding.parquet",
    )
    m.check_features(case.market.scores, case.market.panel, directory / m.FEATURES_FILE)


def test_26_the_run_files_pass_every_check_again_with_a_fresh_prepared_object(run_case: RunCase) -> None:
    fresh = dataclasses.replace(run_case, prep=m.book_prepared(run_case.market))
    assert fresh.prep is not run_case.prep
    check_all(fresh, run_case.run_dir)
    assert [g[0] for g in groups_of(run_case.run_dir / "daily.parquet", "cell")] == [
        *(decl.line_id(c) for c in run_case.cells),
        *run_case.controls,
    ]
    assert [r.status for r in run_case.scored] == ["ok"] * len(run_case.scored)


# 27. A corrupted value in each of the four


def test_27_a_corrupted_value_in_each_of_the_four_files_is_refused_by_its_check(
    run_case: RunCase, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(run_case.run_dir, copy)
    feature_values = pq.read_table(copy / m.FEATURES_FILE, columns=["tbi_3"]).column("tbi_3").to_numpy()
    finite = int(np.flatnonzero(np.isfinite(feature_values[: run_case.market.panel.open.shape[0]]))[0])
    cases: list[tuple[str, str, int, int, Callable[[Any], Any]]] = [
        ("daily.parquet", "net", 0, 5, lambda v: v + 1e-3),
        ("weights.parquet", "weight", 0, 3, lambda v: v + 0.01),
        ("funding.parquet", "funding", 0, 0, lambda v: v + 1e-4),
        (m.FEATURES_FILE, "tbi_3", 0, finite, lambda v: v + 1e-6),
    ]
    for file, column, group, row, new in cases:
        saved = (copy / file).read_bytes()
        corrupt(copy / file, group, column, row, new)
        with pytest.raises(m.ArtifactError):
            check_all(run_case, copy)
        (copy / file).write_bytes(saved)
        check_all(run_case, copy)  # the untouched files of the same copy pass: only the corrupted file is refused


# 28. One failure removes all four


def test_28_a_failure_after_the_book_files_were_renamed_removes_all_four(
    run_case: RunCase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = (run_case.prep, run_case.market, run_case.cells, run_case.controls, run_case.scored)
    target = tmp_path / "fails"
    renamed: list[list[str]] = []

    def boom(*a: Any, **k: Any) -> Any:
        renamed.append(sorted(p.name for p in target.iterdir()))
        raise m.ArtifactError("the features failed")

    with monkeypatch.context() as patch:
        patch.setattr(m, "write_features", boom)
        with pytest.raises(m.ArtifactError, match="the features failed"):
            m.write_artifacts(*args, target)
    # at the moment of the failure the three book files were final
    assert renamed == [sorted(m.BOOK_FILES)]
    assert list(target.iterdir()) == []

    target = tmp_path / "term"
    real = pq.ParquetWriter.write_table
    seen = {"n": 0}

    def terminate(self: Any, table: Any, *a: Any, **k: Any) -> Any:
        if table.schema.names[0] == "coin":
            seen["n"] += 1
            if seen["n"] == 3:
                raise m.Terminated(m.TERMINATE_CODE)
        return real(self, table, *a, **k)

    with monkeypatch.context() as patch:
        patch.setattr(pq.ParquetWriter, "write_table", terminate)
        with pytest.raises(m.Terminated):
            m.write_artifacts(*args, target)
    assert seen["n"] == 3 and list(target.iterdir()) == []


# 29. The whole write refuses an existing name


def test_29_the_whole_write_refuses_a_name_that_exists_and_removes_nothing(run_case: RunCase, tmp_path: Path) -> None:
    target = tmp_path / "exists"
    target.mkdir()
    (target / m.FEATURES_FILE).write_bytes(b"keep me")
    args = (run_case.prep, run_case.market, run_case.cells, run_case.controls, run_case.scored)
    with pytest.raises(m.ArtifactError, match="exists already"):
        m.write_artifacts(*args, target)
    assert sorted(p.name for p in target.iterdir()) == [m.FEATURES_FILE]
    assert (target / m.FEATURES_FILE).read_bytes() == b"keep me"
    # `keep=False` writes, checks and removes the four
    again = tmp_path / "gone"
    report = m.write_artifacts(*args, again, keep=False)
    assert report.names == tuple(FOUR_FILES) and list(again.iterdir()) == []


# 30. A failed run through the runner


def test_30_a_run_whose_artifacts_fail_through_the_runner_logs_no_ok_row_and_leaves_no_file(
    world: st.W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Driven by `runner.run_study` on the synthetic world with a revision file and an output folder: the intent is
    charged, the artifacts fail at the last step (the features check), every row of the run log is `failed`, no `ok`
    row, no `result.json` and no `report.md` exist, and the run folder holds no file."""
    st.activate(monkeypatch, world)
    monkeypatch.setattr(m, "lines", lambda kept: st.CUT_LINES)
    monkeypatch.setattr(m, "controls", lambda: st.CUT_CONTROLS)
    monkeypatch.setattr(m, "NULL_RESAMPLES", st.DRAWS)
    monkeypatch.setattr(m, "SIGN_DRAWS", st.SIGN_DRAWS_CUT)
    m._MARKET.clear()
    config = st.make_config(world)
    revision = tmp_path / "REVISION"
    revision.write_text(st.COMMIT + "\n", encoding="utf-8")
    out = tmp_path / "out"

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise m.ArtifactError("the features differ")

    monkeypatch.setattr(m, "check_features", refuse)
    with pytest.raises(m.ArtifactError, match="the features differ"):
        runner.run_study(
            m,
            "sandbox.studies.xs2_flow_activity",
            config,
            out,
            revision_file=revision,
            now=lambda: datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
        )
    intents = [json.loads(line) for line in (out / "intents.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(intents) == 1 and len(intents[0]["planned"]) == len(st.CUT_LINES) + len(st.CUT_CONTROLS)
    rows = [json.loads(line) for line in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == len(intents[0]["planned"])
    assert {row["status"] for row in rows} == {"failed"}
    assert all("the features differ" in row["error"] for row in rows)
    (run_dir,) = (out / "runs" / "sandbox.studies.xs2_flow_activity").iterdir()
    assert list(run_dir.iterdir()) == []  # no artifact, no result.json, no report.md


# 31. No sealed day in a run


def test_31_no_day_written_by_the_run_is_on_or_after_the_end_of_exploration(run_case: RunCase) -> None:
    for name in FOUR_FILES:
        days = pq.read_table(run_case.run_dir / name, columns=["day"]).column("day").to_numpy()
        assert len(days) and int(days.max()) < EXPLORE_END_MS, name
    assert run_case.seeds[0] not in RESERVED_BY_THE_BRIEF and run_case.seeds[1] not in RESERVED_BY_THE_BRIEF


# 32. No carrier id and no C1m import


def test_32_no_carrier_id_is_called_and_no_c1m_module_is_imported_by_the_module_itself() -> None:
    source = inspect.getsource(m)
    assert st.cell_id_violations(source) == []
    # the check has its own self-tests in the study test file (`test_22_the_check_has_self_tests`); here the two forms
    # that matter for the copied code are shown to be caught
    assert st.cell_id_violations("from sandbox import book\nbook.cell_id(carrier)")
    assert st.cell_id_violations("from sandbox.studies import c1m_carry_positioning")
    assert "c1m_carry_positioning" not in [name for name in dir(m) if name == "c1m_carry_positioning"]
    # a line id is the key of every group: a file written for a line holds its XS2 id and never its carrier's
    assert "book.cell_id" not in "".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
