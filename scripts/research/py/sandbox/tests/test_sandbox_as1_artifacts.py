"""Tests for the artifacts of study AS1 (build part 62f2): the three book files, the features file, the transaction
around the four, the three layers of the seal and the run that plugs them in.

Synthetic and hand-made data only: panels and score matrices drawn here (the helpers of the C1m and AS1 cell test files
and of the AS1 study test file), no file under `data/`, no pull, no network. Nothing is dated 2025-01-01 or later except
the frames that test the refusal of it. Every seed of this file is one of `SEEDS` (49201 to 49207), none is reserved,
and every test that builds a config or runs patches the declaration's two seeds to the small test seeds of the study
test file (`st.activate`). Each test name carries a number, and a letter after the number marks a further function of
the same row.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import io
import json
import re
import shutil
import tokenize
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_as1_cells as at
import test_sandbox_as1_study as st
import test_sandbox_c1m_cells as ct

from sandbox import EXPLORE_END_MS, as1_cells, book, runner, x1_cells
from sandbox import as1_artifacts as art
from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox.runlog import MARK
from sandbox.studies import as1_activity_states as m
from sandbox.studies import x1_cross_section as x1s
from sandbox.studies import xs2_flow_activity as xs2s

DAY_MS = 86_400_000
DRAWS = 100
SEALED_SHIFT = 5_000 * DAY_MS
FOUR_FILES = ["daily.parquet", "weights.parquet", "funding.parquet", "features.parquet"]
TEST_SOURCE = Path(__file__)
ART_SOURCE = Path(art.__file__)

# The seven seeds of this file, all in 49200 to 49229 and none reserved (test 34).
SEED_MODULE_TIE = 49201
SEED_SIGN_TIE = 49202
SEED_MODULE_SMALL = 49203
SEED_SIGN_SMALL = 49204
SEED_MARKET_SMALL = 49205
SEED_MARKET_TIE = 49206
SEED_DATA = 49207
SEEDS = (
    SEED_MODULE_TIE,
    SEED_SIGN_TIE,
    SEED_MODULE_SMALL,
    SEED_SIGN_SMALL,
    SEED_MARKET_SMALL,
    SEED_MARKET_TIE,
    SEED_DATA,
)


# Helpers on parquet files (as the XS2 artifact tests)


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


def outcome_of(call: Callable[[], Any]) -> str:
    """The return value, or the refusal's message (the modules' errors are different classes of one name)."""
    try:
        return f"returned {call()}"
    except (art.ArtifactError, xs2s.ArtifactError, x1s.ArtifactError) as exc:
        return f"refused {exc}"


def without_line_id(outcome: str) -> str:
    """An outcome with the line id before the first colon of a refusal's message removed."""
    return outcome if not outcome.startswith("refused") else "refused " + outcome.split(": ", 1)[1]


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


# 1. Names and public surface


def test_01_the_file_names_are_the_four_in_order_and_the_surface_is_the_brief_s() -> None:
    assert art.ARTIFACT_FILES == ("daily.parquet", "weights.parquet", "funding.parquet", "features.parquet")
    assert art.BOOK_FILES == art.ARTIFACT_FILES[:3] == x1s.ARTIFACT_FILES
    assert (art.DAILY_FILE, art.WEIGHTS_FILE, art.FUNDING_FILE, art.FEATURES_FILE) == art.ARTIFACT_FILES
    assert len(set(art.ARTIFACT_FILES)) == 4
    for name in (
        "expected_books",
        "book_line_rows",
        "write_book_artifacts",
        "check_book_artifacts",
        "write_features",
        "check_features",
        "write_artifacts",
        "remove_artifacts",
    ):
        assert callable(getattr(art, name)), name
    assert issubclass(art.ArtifactError, ValueError)
    assert set(art.__all__) <= set(dir(art))
    assert (art.__doc__ or "").splitlines()[0] == (
        "AS1 artifacts: the four files of the study, written and read back. SANDBOX, exploration, no claim."
    )
    report = art.ArtifactsReport(book=None, features=None)  # type: ignore[arg-type]
    assert dataclasses.is_dataclass(report) and [f.name for f in dataclasses.fields(report)] == ["book", "features"]


# 2. The constants, the schemas and the classes copied or imported


def test_02_the_constants_equal_x1s_and_xs2s_and_the_imported_objects_are_x1s() -> None:
    for module in (x1s, xs2s):
        assert art.PARTIAL_SUFFIX == module.PARTIAL_SUFFIX
        assert art.PARQUET_COMPRESSION == module.PARQUET_COMPRESSION
        assert art.CONSISTENCY_TOL == module.CONSISTENCY_TOL
        assert art.HOUR_MS == module.HOUR_MS
        assert (art.BOOK_CELL, art.TWIN_PREFIX) == (module.BOOK_CELL, module.TWIN_PREFIX)
    assert (art.DAILY_FILE, art.WEIGHTS_FILE, art.FUNDING_FILE) == (x1s.DAILY_FILE, x1s.WEIGHTS_FILE, x1s.FUNDING_FILE)
    assert art.FEATURES_FILE == xs2s.FEATURES_FILE
    assert art.DAY_MS == book.DAY_MS == DAY_MS
    assert art.BOOK_DAILY_COLUMNS == x1s.DAILY_COLUMNS == xs2s.BOOK_DAILY_COLUMNS
    assert art.BOOK_DAILY_SCHEMA is x1s.DAILY_SCHEMA
    assert art.BOOK_WEIGHTS_SCHEMA is x1s.WEIGHTS_SCHEMA
    assert art.BOOK_FUNDING_SCHEMA is x1s.FUNDING_SCHEMA
    assert art.ArtifactReport is x1s.ArtifactReport
    assert art.BookRows is x1s.BookRows
    assert art.CheckSummary is x1s.CheckSummary
    assert art.x1_expected_books is x1s.expected_books
    # an error class of its own, and no sampler: the stride is fixed at 1
    assert art.ArtifactError is not x1s.ArtifactError and art.ArtifactError is not xs2s.ArtifactError
    assert not [name for name in dir(art) if name.startswith("FUNDING_CHECK")]
    assert not hasattr(art, "_funding_sample")


# 3. The expected books


def test_03_the_expected_books() -> None:
    # Hand values (UNVERIFIED): the first stale lag is k = L + H + delay + 1 + 60 and the lags are k, k + L, k + 2 L.
    zero = decl.AS1Cell("avol", 7, "mom", 7, 30, "q5", 0)
    assert art.expected_books(zero) == ("cell", "twin-75", "twin-82", "twin-89")
    assert art.expected_books(dataclasses.replace(zero, delay=1)) == ("cell",)
    assert art.expected_books(decl.AS1Cell("avol", 1, "mom", 1, 30, "q5", 0)) == (
        "cell",
        "twin-63",
        "twin-64",
        "twin-65",
    )
    assert art.expected_books(decl.AS1Cell("vret", 30, "rev", 28, 100, "q5", 0)) == (
        "cell",
        "twin-119",
        "twin-149",
        "twin-179",
    )
    for line in decl.trial_lines():
        assert art.expected_books(line) == x1s.expected_books(decl.carrier(line)), decl.line_id(line)
        assert art.expected_books(line)[0] == "cell"
        if line.delay == 1:
            assert art.expected_books(line) == ("cell",)
        else:
            assert art.expected_books(line) == ("cell", *(f"twin-{lag}" for lag in decl.stale_lags(line)))


# The `tie` fixture: one matrix as the AS1 `(signal, L)` matrix and as X1's `res` score of the carrier


TIE_SPECS = (
    # (signal, L, direction, H), all at U 30 and q5, each at both delays. Only two matrices, avol at L 7 and at L 1.
    ("avol", 7, "mom", 7),
    ("avol", 1, "rev", 1),
    ("avol", 7, "rev", 7),
    ("avol", 1, "mom", 7),
)


@dataclass(frozen=True)
class Tie:
    funding: dict[str, pd.DataFrame]
    prep: as1_cells.AS1Prepared
    x1_prep: x1_cells.Prepared
    lines: list[decl.AS1Cell]
    x1_lines: list[book.Cell]
    controls: tuple[str, ...]
    x1_controls: tuple[str, ...]
    scored: list[Any]
    x1_scored: list[Any]

    @property
    def ids(self) -> dict[str, str]:
        """The X1 id of each line and control to its AS1 id."""
        out = {book.cell_id(c): decl.line_id(line) for c, line in zip(self.x1_lines, self.lines, strict=True)}
        out.update(zip(self.x1_controls, self.controls, strict=True))
        return out


@pytest.fixture(scope="module")
def tie() -> Tie:
    """A panel where each AS1 matrix is X1's `res` score of the carrier, so X1's engine and writer are the originals of
    AS1's. The two engines see the same series, whatever the id of the line."""
    # no missing bar: a `res` score needs a bar on each of its L + 60 days (`book.signal`), so with gaps almost no coin
    # is a candidate on the fresh day and on all three stale lags (with gaps, 2 of the 10 tie results had a figure)
    panel = ct.make_market(200, 40, seed=SEED_MARKET_TIE)
    funding = ct.funding_frames(panel, seed=SEED_DATA)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    lines = [decl.AS1Cell(s, L, d, H, 30, "q5", delay) for delay in (0, 1) for s, L, d, H in TIE_SPECS]
    matrices = at.random_matrices(panel, SEED_DATA)
    for line in lines:
        matrices[(line.signal, line.L)] = x1_prep.score("res", line.L, 0)
    prep = as1_cells.prepare_as1(panel, funding, at.to_scores(matrices), scores_panel=panel)
    x1_lines = [decl.carrier(line) for line in lines]
    controls = ("as1-eqw-H7-U30", decl.BASELINE_FLAT_ID)
    x1_controls = ("x1-ew-H7-U30", x1_cells.BASELINE_FLAT_ID)
    kwargs: dict[str, Any] = {
        "module_seed": SEED_MODULE_TIE,
        "sign_seed": SEED_SIGN_TIE,
        "workers": 1,
        "draws": DRAWS,
        "sign_draws": DRAWS,
    }
    scored = as1_cells.score_all(prep, lines, controls, **kwargs)
    x1_scored = x1_cells.score_all(x1_prep, x1_lines, x1_controls, **kwargs)
    assert [r.status for r in scored] == [r.status for r in x1_scored]
    assert sum(r.status == x1_cells.STATUS_OK for r in scored) >= 6
    return Tie(funding, prep, x1_prep, lines, x1_lines, controls, x1_controls, scored, x1_scored)


def write_tie(tie: Tie, directory: Path) -> None:
    art.write_book_artifacts(tie.prep, tie.funding, tie.lines, tie.controls, tie.scored, directory / "mine")
    x1s.write_artifacts(tie.x1_prep, tie.funding, tie.x1_lines, tie.x1_controls, tie.x1_scored, directory / "theirs")


def compare_files(tie: Tie, directory: Path, names: Sequence[str]) -> None:
    """The files of AS1's writer equal X1's writer's, value for value, group by group, but for the line ids."""
    mine_dir, theirs_dir = directory / "mine", directory / "theirs"
    ids = tie.ids
    for name in names:
        mine, theirs = frame_of(mine_dir / name), frame_of(theirs_dir / name)
        assert list(mine.columns) == list(theirs.columns) and len(mine) == len(theirs) > 0, name
        assert (theirs["cell"].map(ids) == mine["cell"]).all(), name
        pd.testing.assert_frame_equal(mine.drop(columns="cell"), theirs.drop(columns="cell"), check_exact=True)
        a, b = pq.ParquetFile(mine_dir / name), pq.ParquetFile(theirs_dir / name)
        assert a.schema_arrow.remove_metadata().equals(b.schema_arrow.remove_metadata())
        assert a.metadata.num_row_groups == b.metadata.num_row_groups
        for g in range(a.metadata.num_row_groups):
            mine_group, theirs_group = a.read_row_group(g).to_pandas(), b.read_row_group(g).to_pandas()
            assert (theirs_group["cell"].map(ids) == mine_group["cell"]).all(), (name, g)
            pd.testing.assert_frame_equal(
                mine_group.drop(columns="cell"), theirs_group.drop(columns="cell"), check_exact=True
            )


# 4. The small fixture


@dataclass(frozen=True)
class Small:
    prep: as1_cells.AS1Prepared
    funding: dict[str, pd.DataFrame]
    lines: list[decl.AS1Cell]
    controls: tuple[str, ...]
    scored: list[Any]
    signs: np.ndarray
    blocks: np.ndarray


@pytest.fixture(scope="module")
def small() -> Small:
    """Random score matrices on a 200-day panel with gaps. The line on `vret` at L = 14 has an all-NaN score, so it has
    no figure. An `avol`, an `ats` and a `vret` line with equal other fields share a carrier (lines 0, 1 and 2)."""
    panel = ct.make_market(200, 40, seed=SEED_MARKET_SMALL, gap_prob=0.02)
    funding = ct.funding_frames(panel, seed=SEED_DATA)
    matrices = at.random_matrices(panel, SEED_DATA)
    matrices[("vret", 14)] = np.full(panel.open.shape, np.nan)
    prep = as1_cells.prepare_as1(panel, funding, at.to_scores(matrices), scores_panel=panel)
    zero = [
        decl.AS1Cell("avol", 7, "mom", 7, 30, "q5", 0),
        decl.AS1Cell("ats", 7, "mom", 7, 30, "q5", 0),
        decl.AS1Cell("vret", 7, "mom", 7, 30, "q5", 0),
        decl.AS1Cell("avol", 1, "mom", 1, 30, "q5", 0),
        decl.AS1Cell("ats", 1, "mom", 1, 30, "q5", 0),
        decl.AS1Cell("vret", 14, "mom", 7, 30, "q5", 0),
        decl.AS1Cell("avol", 7, "rev", 7, 30, "q5", 0),
    ]
    lines = [*zero, *(dataclasses.replace(c, delay=1) for c in zero)]
    controls = ("as1-eqw-H7-U30", decl.BASELINE_FLAT_ID)
    scored = as1_cells.score_all(
        prep,
        lines,
        controls,
        module_seed=SEED_MODULE_SMALL,
        sign_seed=SEED_SIGN_SMALL,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    signs, blocks = x1_cells.sign_matrix(panel.days, SEED_SIGN_SMALL, DRAWS)
    return Small(prep, funding, lines, controls, scored, signs, blocks)


def write_small(small: Small, run_dir: Path, **kwargs: Any) -> Any:
    return art.write_book_artifacts(
        small.prep, small.funding, small.lines, small.controls, small.scored, run_dir, **kwargs
    )


def write_small_with(small: Small, scored: list[Any], run_dir: Path) -> Any:
    return art.write_book_artifacts(small.prep, small.funding, small.lines, small.controls, scored, run_dir)


def check_small(small: Small, directory: Path, scored: list[Any] | None = None, funding: Any = None) -> Any:
    return art.check_book_artifacts(
        small.prep,
        small.funding if funding is None else funding,
        small.lines,
        small.controls,
        small.scored if scored is None else scored,
        directory / "daily.parquet",
        directory / "weights.parquet",
        directory / "funding.parquet",
    )


def write_all(small: Small, run_dir: Path, **kwargs: Any) -> Any:
    return art.write_artifacts(
        small.prep,
        small.funding,
        small.prep.scores,
        small.prep.panel,
        small.lines,
        small.controls,
        small.scored,
        run_dir,
        **kwargs,
    )


# Hand-derived (UNVERIFIED): every line has a figure but the all-NaN `vret` L14 line at 5 and its delay-1 line at 12.
FIGURES = (0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11, 13)  # the positions of `small.lines` that have a figure


@pytest.fixture
def written(small: Small, tmp_path: Path) -> Path:
    write_small(small, tmp_path / "w")
    return tmp_path / "w"


# 5. The daily file equals X1's


def test_05_the_daily_file_equals_x1s_value_for_value_with_the_line_ids_mapped(tie: Tie, tmp_path: Path) -> None:
    write_tie(tie, tmp_path)
    figures = [r.status == x1_cells.STATUS_OK for r in tie.scored]
    assert any(f and line.delay == 0 for f, line in zip(figures, tie.lines, strict=False))
    assert any(f and line.delay == 1 for f, line in zip(figures, tie.lines, strict=False))
    compare_files(tie, tmp_path, ["daily.parquet"])
    daily_ids = [g[0] for g in groups_of(tmp_path / "mine" / "daily.parquet", "cell")]
    assert any(i.endswith("-d0") for i in daily_ids) and any(i.endswith("-d1") for i in daily_ids)
    assert tie.controls[0] in daily_ids and tie.controls[1] in daily_ids
    # the id of a line is its AS1 id and never the id of its carrier
    assert not set(daily_ids) & {book.cell_id(c) for c in tie.x1_lines}
    assert not list((tmp_path / "mine").glob("*.partial"))


# 6. The weights and funding files equal X1's


def test_06_the_weights_and_funding_files_equal_x1s_value_for_value_with_the_line_ids_mapped(
    tie: Tie, tmp_path: Path
) -> None:
    write_tie(tie, tmp_path)
    compare_files(tie, tmp_path, ["weights.parquet", "funding.parquet"])
    for name in ("weights.parquet", "funding.parquet"):
        groups = groups_of(tmp_path / "mine" / name, "cell", "book")
        assert any(b.startswith("twin-") for _, b in groups) and any(b == "cell" for _, b in groups), name
    for name in art.BOOK_FILES:
        schema = pq.ParquetFile(tmp_path / "mine" / name).schema_arrow
        assert schema.metadata[b"mark"] == MARK.encode("utf-8"), name
    assert (
        pq.ParquetFile(tmp_path / "mine" / "weights.parquet").schema_arrow.remove_metadata().equals(x1s.WEIGHTS_SCHEMA)
    )


# 7. The row groups of each line


def test_07_a_the_lines_write_the_books_the_brief_names_and_a_line_with_no_figure_writes_nothing(
    small: Small, tmp_path: Path
) -> None:
    assert [r.status for r in small.scored[:14]] == [
        "ok" if i in FIGURES else "no-figure" for i in range(len(small.lines))
    ]
    for i in (0, 1, 3):
        rows = art.book_line_rows(small.prep, small.lines[i], small.scored[i])
        assert [r.book for r in rows] == list(art.expected_books(small.lines[i])) and len(rows) == 4
        assert all(len(r.weights["day"]) > 0 and len(r.funding["day"]) > 0 for r in rows), i
    report = write_small(small, tmp_path)
    ids = [decl.line_id(line) for line in small.lines]
    daily = groups_of(tmp_path / "daily.parquet", "cell")
    assert [g[0] for g in daily] == [ids[i] for i in FIGURES] + list(small.controls)
    weights = groups_of(tmp_path / "weights.parquet", "cell", "book")
    funding = groups_of(tmp_path / "funding.parquet", "cell", "book")
    for groups in (weights, funding):
        assert len(set(groups)) == len(groups)  # at most one group for each line and book
        assert {c for c, _ in groups} == {ids[i] for i in FIGURES}
        assert not any(c in small.controls or c in (ids[5], ids[12]) for c, _ in groups)
        for i in (0, 1, 2, 3, 4, 6):  # a delay-0 line: exactly one group for each of its four books
            assert sorted(b for c, b in groups if c == ids[i]) == sorted(art.expected_books(small.lines[i]))
        for i in (7, 8, 9, 10, 11, 13):  # a delay-1 line: its own book only
            assert [b for c, b in groups if c == ids[i]] == ["cell"]
    daily_frame = frame_of(tmp_path / "daily.parquet")
    controls_rows = daily_frame[daily_frame["cell"].isin(small.controls)]
    assert controls_rows["testedGross"].isna().all() and controls_rows["testedNet"].isna().all()
    _, tables = read_groups(tmp_path / "daily.parquet")
    for g, table in zip(daily, tables, strict=True):
        if g[0] in small.controls:
            assert table.column("testedGross").null_count == table.num_rows
            assert table.column("testedNet").null_count == table.num_rows
    flat = controls_rows[controls_rows["cell"] == decl.BASELINE_FLAT_ID]
    assert len(flat) == small.prep.panel.open.shape[0] and (flat["gross"] == 0.0).all() and (flat["held"] == 0).all()
    assert report.check.lines == 14 and report.check.cells_rebuilt == 12
    assert report.names == art.BOOK_FILES and sorted(p.name for p in tmp_path.iterdir()) == sorted(art.BOOK_FILES)


def test_07_b_a_series_that_starts_while_its_book_is_invested_stores_the_weights_of_the_day_before(
    small: Small, tmp_path: Path
) -> None:
    """The weights are written from the day before the series starts and the funding from its first day. In the
    fixture's lines the book first invests on the first day of the series, so that rule is seen only on a series that
    starts later: the weights of the day before carry the funding of the first 00:00 settlement."""
    line = small.lines[0]
    start = int(small.scored[0].start) + 5
    later = as1_cells.score_book_cell(
        small.prep,
        line,
        module_seed=SEED_MODULE_SMALL,
        sign_signs=small.signs,
        sign_blocks=small.blocks,
        draws=DRAWS,
        start=start,
    )
    assert later.status == x1_cells.STATUS_OK and int(later.start) == start
    report = art.write_book_artifacts(small.prep, small.funding, [line], (), [later], tmp_path)
    assert report.check.cells_rebuilt == 1 and report.check.funding_cells_checked == 1
    day_before = int(small.prep.panel.days[start - 1])
    weights = frame_of(tmp_path / "weights.parquet")
    own = weights[weights["book"] == "cell"]
    assert int(own["day"].min()) == day_before
    assert (own.loc[own["day"] == day_before, "weight"] != 0.0).any()
    funding = frame_of(tmp_path / "funding.parquet")
    assert int(funding["day"].min()) == int(small.prep.panel.days[start])


def test_07_the_group_rules_of_the_book_check(small: Small, written: Path) -> None:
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
    with pytest.raises(art.ArtifactError, match="more than one row group"):
        check_small(small, target)
    # a daily group of a line that is not planned
    target = fresh("unplanned")
    rewrite(target / "daily.parquet", lambda tables: [retag(tables[0], cell="as1-nope"), *tables[1:]])
    with pytest.raises(art.ArtifactError, match="not a planned line"):
        check_small(small, target)
    # a line with a figure and no daily group
    target = fresh("missing")
    rewrite(target / "daily.parquet", lambda tables: tables[1:])
    with pytest.raises(art.ArtifactError, match="has no rows"):
        check_small(small, target)
    # a daily group of the line with no figure
    target = fresh("nofigure")
    rewrite(target / "daily.parquet", lambda tables: [*tables, retag(tables[0], cell=ids[5])])
    with pytest.raises(art.ArtifactError, match="has no figure but has rows"):
        check_small(small, target)
    # a weights group of a control, of an id that is not planned, of a twin a delay-1 line does not write, and of a twin
    # that no line writes
    weights = groups_of(written / "weights.parquet", "cell", "book")
    delay_one = weights.index((ids[7], "cell"))
    for case, index, values, match in (
        ("control", 0, {"cell": small.controls[0]}, "not a line with a figure"),
        ("unplanned-w", 0, {"cell": "as1-nope"}, "not a planned line"),
        ("twin-75-delay-1", delay_one, {"book": "twin-75"}, "does not write"),
        ("twin-99", 0, {"book": "twin-99"}, "does not write"),
    ):
        target = fresh(case)
        rewrite(target / "weights.parquet", lambda tables, v=values, i=index: [*tables, retag(tables[i], **v)])
        with pytest.raises(art.ArtifactError, match=match):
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
    with pytest.raises(art.ArtifactError, match="exactly one value"):
        check_small(small, target)
    # another dtype of a column is refused, and so is one more column in each of the three files
    target = fresh("schema")
    schema, tables = read_groups(target / "daily.parquet")
    wide = pa.schema([pa.field("held", pa.int64()) if f.name == "held" else f for f in schema])
    write_groups(target / "daily.parquet", wide, [t.cast(wide) for t in tables])
    with pytest.raises(art.ArtifactError, match="differ from the expected schema"):
        check_small(small, target)
    for name in art.BOOK_FILES:
        target = fresh(f"extra-{name}")
        schema, tables = read_groups(target / name)
        wider = schema.append(pa.field("extra", pa.float64()))
        write_groups(target / name, wider, [t.append_column("extra", pa.array(np.zeros(t.num_rows))) for t in tables])
        with pytest.raises(art.ArtifactError, match="differ from the expected schema"):
            check_small(small, target)


def test_04_two_lines_of_one_carrier_have_their_own_groups(small: Small, written: Path) -> None:
    avol, ats, vret = small.lines[0], small.lines[1], small.lines[2]
    assert decl.carrier(avol) == decl.carrier(ats) == decl.carrier(vret)
    assert len({decl.line_id(line) for line in (avol, ats, vret)}) == 3
    planned = {decl.line_id(line) for line in small.lines} | set(small.controls)
    carrier_ids = {book.cell_id(decl.carrier(line)) for line in small.lines}
    for name in art.BOOK_FILES:
        cells = set(frame_of(written / name)["cell"])
        assert all(decl.line_id(line) in cells for line in (avol, ats, vret)), name
        assert cells <= planned, name
        assert not cells & carrier_ids, name
    weights = frame_of(written / "weights.parquet")
    own = weights[weights["book"] == "cell"]
    firsts = [own[own["cell"] == decl.line_id(line)].reset_index(drop=True) for line in (avol, ats, vret)]
    assert all(len(f) > 0 for f in firsts)
    for a, b in ((0, 1), (0, 2), (1, 2)):
        assert len(firsts[a]) != len(firsts[b]) or not np.array_equal(
            firsts[a]["weight"].to_numpy(), firsts[b]["weight"].to_numpy()
        )


# 8. The delay arm's start


def test_08_a_delay_one_line_starts_on_the_day_of_its_delay_zero_line_and_another_start_is_refused(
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
        assert first[decl.line_id(small.lines[i])] == first[decl.line_id(small.lines[i + 7])]
    line = small.lines[7]
    start0 = int(small.scored[0].start)
    shifted = as1_cells.score_book_cell(
        small.prep,
        line,
        module_seed=SEED_MODULE_SMALL,
        sign_signs=small.signs,
        sign_blocks=small.blocks,
        draws=DRAWS,
        start=start0 + 1,
    )
    assert shifted.status == x1_cells.STATUS_OK and int(shifted.start) == start0 + 1
    bad = list(small.scored)
    bad[7] = shifted
    with pytest.raises(
        art.ArtifactError, match=f"{decl.line_id(line)}: a delay-1 line must start on the day of its delay-0 line"
    ):
        write_small_with(small, bad, tmp_path / "bad")
    assert list((tmp_path / "bad").iterdir()) == []


# 9. Each copied helper beside its original


def test_09_each_book_helper_is_called_beside_xs2s(small: Small, tmp_path: Path) -> None:
    base = small.prep.base
    assert np.array_equal(art._growth(base), xs2s._growth(base))
    seen_delays = set()
    for index in FIGURES:
        line, result = small.lines[index], small.scored[index]
        carrier = decl.carrier(line)
        seen_delays.add(line.delay)
        score = feat.signal_matrix(small.prep.scores, line.signal, line.L)
        mine_book = art._own_book(base, score, carrier)
        theirs_book = xs2s._own_book(base, score, carrier)
        for field in ("gross", "cost", "funding", "W", "traded", "exits"):
            assert np.array_equal(getattr(mine_book, field), getattr(theirs_book, field)), (line, field)
        assert np.array_equal(art._funding_dense(base, mine_book.W), xs2s._funding_dense(base, mine_book.W))
        start = int(result.start)
        name = decl.line_id(line)
        mine_cost = art._cost_matrix(base, score, carrier, mine_book, name)
        theirs_cost = xs2s._cost_matrix(base, score, carrier, theirs_book, name)
        assert np.array_equal(mine_cost, theirs_cost)
        bad_book = dataclasses.replace(mine_book, cost=mine_book.cost + 1.0)
        mine_refusal = outcome_of(lambda b=bad_book, s=score, k=carrier: art._cost_matrix(base, s, k, b, "x"))
        assert mine_refusal.startswith("refused")
        assert mine_refusal == outcome_of(lambda b=bad_book, s=score, k=carrier: xs2s._cost_matrix(base, s, k, b, "x"))
        for mine_part, theirs_part in zip(
            art._trade_split(base, score, carrier), xs2s._trade_split(base, score, carrier), strict=True
        ):
            assert np.array_equal(mine_part, theirs_part)
        mine_rows = art._rows_of(base, "cell", mine_book, mine_cost, start)
        theirs_rows = xs2s._rows_of(base, "cell", theirs_book, theirs_cost, start)
        assert mine_rows.book == theirs_rows.book
        for mine_dict, theirs_dict in (
            (mine_rows.weights, theirs_rows.weights),
            (mine_rows.funding, theirs_rows.funding),
        ):
            assert list(mine_dict) == list(theirs_dict)
            for key in mine_dict:
                assert np.array_equal(mine_dict[key], theirs_dict[key]), key
    assert seen_delays == {0, 1}
    # the tables, the schema mark and the sealed-day and name guards
    mine_table = art._book_daily_table(decl.line_id(small.lines[0]), small.scored[0])
    theirs_table = xs2s._book_daily_table(decl.line_id(small.lines[0]), small.scored[0])
    assert mine_table.equals(theirs_table)
    for k in (len(small.lines), len(small.lines) + 1):  # the equal-weight control and the flat baseline
        assert art._book_daily_table("c", small.scored[k]).equals(xs2s._book_daily_table("c", small.scored[k]))
    columns = {"day": np.arange(3, dtype=np.int64) * DAY_MS, "symbol": np.array(["A", "B", "C"]), "funding": np.ones(3)}
    assert art._book_table(art.BOOK_FUNDING_SCHEMA, "x", "cell", columns).equals(
        xs2s._book_table(xs2s.BOOK_FUNDING_SCHEMA, "x", "cell", columns)
    )
    assert art._marked_schema(art.BOOK_DAILY_SCHEMA).equals(
        xs2s._marked_schema(xs2s.BOOK_DAILY_SCHEMA), check_metadata=True
    )
    for result in (small.scored[0], small.scored[len(small.lines)], small.scored[5]):
        assert art._is_written_cell(result) is xs2s._is_written_cell(result)
    days = np.array([EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS])
    for case in (days[:1], days, np.empty(0, dtype=np.int64)):
        assert outcome_of(lambda c=case: art._refuse_sealed_days(c, "w")) == outcome_of(
            lambda c=case: xs2s._refuse_sealed_days(c, "w")
        )
    write_small(small, tmp_path / "files")
    mine_dir = tmp_path / "files"
    for names in (("daily.parquet",), ("weights.parquet", "daily.parquet.partial"), ("features.parquet",), ()):
        folder = tmp_path / f"exists-{'-'.join(names) or 'none'}"
        folder.mkdir()
        for name in names:
            (folder / name).write_bytes(b"x")
        assert outcome_of(lambda f=folder: art._refuse_existing(f, art.BOOK_FILES)) == outcome_of(
            lambda f=folder: xs2s._refuse_existing(f, art.BOOK_FILES)
        ), names
    for name, keys in (("daily.parquet", ("cell",)), ("weights.parquet", ("cell", "book"))):
        mine_file = pq.ParquetFile(mine_dir / name)
        mine_keys, theirs_keys = art._group_keys(mine_file, keys), xs2s._group_keys(mine_file, keys)
        assert len(mine_keys) == len(theirs_keys) > 0 and mine_keys == theirs_keys
        assert art._unique_groups(mine_file, keys, name) == xs2s._unique_groups(mine_file, keys, name)
        art._check_schema(mine_file, x1s.DAILY_SCHEMA if name == "daily.parquet" else x1s.WEIGHTS_SCHEMA, name)
        assert outcome_of(lambda f=mine_file, n=name: art._check_schema(f, x1s.FUNDING_SCHEMA, n)) == outcome_of(
            lambda f=mine_file, n=name: xs2s._check_schema(f, x1s.FUNDING_SCHEMA, n)
        )
    assert art._bytes_by_cell(mine_dir / "weights.parquet") == xs2s._bytes_by_cell(mine_dir / "weights.parquet")
    assert len(art._bytes_by_cell(mine_dir / "weights.parquet")) == len(FIGURES)
    a, b = np.array([1.0, np.nan]), np.array([1.0, np.nan])
    assert art._same(a, b) is xs2s._same(a, b) is True
    assert art._same(a, np.array([1.0, 2.0])) is xs2s._same(a, np.array([1.0, 2.0])) is False
    one, other = np.array([1.0]), np.array([1.0])
    for gap in (5e-13, 5e-12):
        assert art._close(one, other + gap) is xs2s._close(one, other + gap)
    assert art._close(one, np.array([1.0, 1.0])) is xs2s._close(one, np.array([1.0, 1.0])) is False
    # the refusing inputs of the group helpers, beside XS2's: two values of `cell` in one group, and a duplicate group
    schema, tables = read_groups(mine_dir / "weights.parquet")
    cells = tables[0].column("cell").to_pylist()
    cells[0] = "other"
    two = tmp_path / "two-values.parquet"
    first = tables[0].set_column(tables[0].schema.get_field_index("cell"), "cell", pa.array(cells, pa.string()))
    write_groups(two, schema, [first, *tables[1:]])
    duplicate = tmp_path / "duplicate.parquet"
    write_groups(duplicate, schema, [*tables, tables[0]])
    for path in (two, duplicate):
        mine_outcome = outcome_of(lambda p=path: art._unique_groups(pq.ParquetFile(p), ("cell", "book"), "w"))
        assert mine_outcome.startswith("refused"), path.name
        assert mine_outcome == outcome_of(lambda p=path: xs2s._unique_groups(pq.ParquetFile(p), ("cell", "book"), "w"))
    assert outcome_of(lambda: art._group_keys(pq.ParquetFile(two), ("cell",))) == outcome_of(
        lambda: xs2s._group_keys(pq.ParquetFile(two), ("cell",))
    )


def test_09_a_the_settlement_funding_dense_and_cost_column_helpers_equal_xs2s(small: Small) -> None:
    base, panel = small.prep.base, small.prep.panel
    index = next(i for i in FIGURES if small.lines[i].delay == 1)
    line = small.lines[index]
    own = art._own_book(base, feat.signal_matrix(small.prep.scores, line.signal, line.L), decl.carrier(line))
    start = int(small.scored[index].start)
    assert np.array_equal(
        art._settlement_funding(base, small.funding, own.W, start),
        xs2s._settlement_funding(base, small.funding, own.W, start),
    )
    coins = pd.Index(panel.symbols)
    day0 = int(panel.days[0])
    grid, theirs_grid = art._Grid(day0, panel.open.shape, coins), xs2s._Grid(day0, panel.open.shape, coins)
    rows = art._rows_of(base, "cell", own, None, start).weights
    names = ("weight", "traded", "cost")
    mine, theirs = art._dense(grid, rows, names, "w"), xs2s._dense(theirs_grid, rows, names, "w")
    assert all(np.array_equal(mine[n], theirs[n]) for n in names)
    assert all(np.array_equal(art._dense(grid, None, names, "w")[n], np.zeros(grid.shape)) for n in names)
    refusals = 0
    for bad in (
        {**rows, "day": rows["day"] + 1},
        {**rows, "symbol": np.array(["NOPE"] * len(rows["day"]))},
        {k: np.concatenate([v[:1], v[:1], v[2:]]) for k, v in rows.items()},
    ):
        mine_outcome = outcome_of(lambda b=bad: art._dense(grid, b, names, "w"))
        assert mine_outcome == outcome_of(lambda b=bad: xs2s._dense(theirs_grid, b, names, "w"))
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
                    lambda c=column, d=delay, n=name: art._check_cost_column(base, d, n, traded, c, "w")
                )
                theirs_outcome = outcome_of(
                    lambda c=column, d=delay, n=name: xs2s._check_cost_column(base, d, n, traded, c, "w")
                )
                assert mine_outcome == theirs_outcome, (delay, name)
                outcomes.add(mine_outcome.split(" ")[0])
    assert outcomes == {"returned", "refused"}


def test_09_b_the_early_rows_and_the_group_columns_helpers_equal_xs2s(small: Small, tmp_path: Path) -> None:
    panel = small.prep.panel
    coins = pd.Index(panel.symbols)
    day0 = int(panel.days[0])
    grid, theirs_grid = art._Grid(day0, panel.open.shape, coins), xs2s._Grid(day0, panel.open.shape, coins)
    columns = {"day": panel.days[5:9].copy(), "symbol": np.array([panel.symbols[0]] * 4), "weight": np.ones(4)}
    empty = {"day": np.empty(0, dtype=np.int64)}
    cases: list[tuple[Any, int]] = [(None, 5), (empty, 5)] + [(columns, first) for first in (-3, 0, 4, 5, 6, 8)]
    refused_any = accepted_any = False
    for cols, first in cases:
        mine = outcome_of(lambda c=cols, f=first: art._refuse_early_rows(grid, c, f, "w", "weights"))
        theirs = outcome_of(lambda c=cols, f=first: xs2s._refuse_early_rows(theirs_grid, c, f, "w", "weights"))
        assert mine == theirs, (first, mine, theirs)
        refused_any |= mine.startswith("refused")
        accepted_any |= mine.startswith("returned")
    assert refused_any and accepted_any
    write_small(small, tmp_path)
    for name, names in (("weights.parquet", WEIGHT_NAMES), ("funding.parquet", FUNDING_NAMES)):
        file = pq.ParquetFile(tmp_path / name)
        assert file.metadata.num_row_groups > 2
        assert art._group_columns(file, None, names) is None and xs2s._group_columns(file, None, names) is None
        for group in range(file.metadata.num_row_groups):
            mine_cols, theirs_cols = art._group_columns(file, group, names), xs2s._group_columns(file, group, names)
            assert mine_cols is not None and theirs_cols is not None
            assert list(mine_cols) == list(theirs_cols)
            for key in mine_cols:
                assert mine_cols[key].dtype == theirs_cols[key].dtype, key
                assert np.array_equal(mine_cols[key], theirs_cols[key]), key


def test_09_c_the_features_writer_and_check_equal_xs2s_on_the_same_matrices(small: Small, tmp_path: Path) -> None:
    """A subset of the AS1 matrices is written and checked by AS1's functions and the XS2 functions read the same
    arrays, so the key order and the schema agree where the signal names are shared (`xs2s._feature_keys` orders by
    its own `SIGNALS`, so only the AS1 order is compared with a hand list)."""
    scores, panel = small.prep.scores, small.prep.panel
    subset = at.to_scores({key: scores.matrices[key] for key in (("vret", 14), ("avol", 7), ("ats", 7), ("avol", 1))})
    assert art._feature_keys(subset) == [("avol", 1), ("avol", 7), ("ats", 7), ("vret", 14)]
    assert art._feature_schema(art._feature_keys(subset)).names == [
        "coin",
        "day",
        "avol_1",
        "avol_7",
        "ats_7",
        "vret_14",
    ]
    one = at.to_scores({("avol", 7): scores.matrices[("avol", 7)]})
    art.write_features(one, panel, tmp_path / "mine")
    assert xs2s.FEATURES_FILE == art.FEATURES_FILE
    assert art._feature_schema([("avol", 7)]).equals(xs2s._feature_schema([("avol", 7)]))
    assert art.check_features(one, panel, tmp_path / "mine" / art.FEATURES_FILE) == panel.open.size


# 10. The rebuild beside X1's


def rebuild_args(tie: Tie, index: int, which: str) -> dict[str, Any]:
    """The arguments of the rebuild of line `index` of the tie fixture for AS1's module ("m") or X1's ("x1")."""
    panel = tie.prep.panel
    if which == "m":
        module, line, prep, result = art, tie.lines[index], tie.prep.base, tie.scored[index]
        rows = art.book_line_rows(tie.prep, line, result)
    else:
        module, line, prep, result = x1s, tie.x1_lines[index], tie.x1_prep, tie.x1_scored[index]
        rows = x1s.book_rows(prep, line, result)
    grid = module._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    parts = {
        r.book: ({n: v.copy() for n, v in r.weights.items()}, {n: v.copy() for n, v in r.funding.items()}) for r in rows
    }
    return {
        "base": prep,
        "frames": tie.funding,
        "grid": grid,
        "line": line,
        "result": result,
        "daily": daily_of(tie.lines[index], result),
        "parts": parts,
    }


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
    corrupted weights, so that the funding re-derivation passes. The row is one on a day of the series where the coin
    has a return, so that the bump changes the gross (a weight on a day without a return would not)."""
    w_cols, _ = parts[name]
    day = (np.asarray(w_cols["day"], dtype=np.int64) - grid.day0) // DAY_MS
    coin = grid.coins.get_indexer(w_cols["symbol"])
    usable = np.flatnonzero((day > start) & np.isfinite(base.R[day, coin]) & (base.R[day, coin] != 0.0))
    w_cols["weight"][int(usable[len(usable) // 2])] += bump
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


def test_10_rebuild_line_is_called_beside_x1s_on_the_same_books(tie: Tie) -> None:
    seen: set[str] = set()
    delays: set[int] = set()
    for index, line in enumerate(tie.lines):
        if tie.scored[index].status != x1_cells.STATUS_OK:
            continue
        names = art.expected_books(line)
        for settlements in (False, True):
            for corrupted in (None, *names[:2]):
                outcomes = []
                for which, module in (("m", art), ("x1", x1s)):
                    args = rebuild_args(tie, index, which)
                    if corrupted is not None:
                        corrupt_book(
                            module,
                            args["base"],
                            tie.funding,
                            args["grid"],
                            tie.prep.panel,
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


def test_10_a_a_tampered_copy_of_the_daily_net_is_refused_by_each_module_with_its_own_error(tie: Tie) -> None:
    index = next(i for i, r in enumerate(tie.scored[: len(tie.lines)]) if r.status == x1_cells.STATUS_OK)
    for which, module in (("m", art), ("x1", x1s)):
        args = rebuild_args(tie, index, which)
        assert call_rebuild(module, args, True) == len(art.expected_books(tie.lines[index]))
        daily = args["daily"]
        tampered = {**daily, "net": daily["net"].copy()}
        tampered["net"][len(tampered["net"]) // 2] += 1e-9
        assert not np.array_equal(tampered["net"], daily["net"])
        args["daily"] = tampered
        with pytest.raises(
            module.ArtifactError, match="the net rebuilt from the stored books differs from daily.parquet"
        ):
            call_rebuild(module, args, True)
    assert art.ArtifactError is not x1s.ArtifactError


# 11. The summary of the check


def test_11_the_check_accepts_what_the_writer_wrote_and_counts_what_it_rebuilt(small: Small, written: Path) -> None:
    summary = check_small(small, written)
    # Hand values (UNVERIFIED): 12 lines with a figure and the 2 controls, 12 lines rebuilt, 6 x 4 + 6 x 1 books.
    assert summary.lines == len(FIGURES) + len(small.controls) == 14
    assert summary.cells_rebuilt == len(FIGURES) == 12
    assert summary.books_rebuilt == sum(len(art.expected_books(small.lines[i])) for i in FIGURES) == 6 * 4 + 6 * 1
    assert summary.funding_stride == 1 and summary.funding_seed == 0
    assert summary.funding_cells_checked == summary.cells_rebuilt
    assert isinstance(summary, x1s.CheckSummary)


# 12. A corrupted value of the daily file is refused


@pytest.mark.parametrize(
    ("column", "row", "new"),
    [
        ("gross", 3, lambda v: v + 1e-9),
        ("cost", 3, lambda v: v + 1e-9),
        ("funding", 3, lambda v: v + 1e-9),
        ("netExFunding", 5, lambda v: v + 1e-9),
        ("net", 5, lambda v: v + 1e-9),
        ("testedGross", 6, lambda v: v + 1e-9),
        ("testedNet", 6, lambda v: v + 1e-9),
        ("held", 4, lambda v: v + 1),
    ],
)
def test_12_a_corrupted_value_in_the_daily_file_is_refused(
    small: Small, written: Path, column: str, row: int, new: Callable[[Any], Any]
) -> None:
    assert check_small(small, written).cells_rebuilt == 12
    # the row is the `row`-th finite value of the column (a NaN changed by a sum would stay a NaN and equal itself)
    values = read_groups(written / "daily.parquet")[1][0].column(column).to_numpy(zero_copy_only=False)
    corrupt(written / "daily.parquet", 0, column, int(np.flatnonzero(np.isfinite(values))[row]), new)
    with pytest.raises(art.ArtifactError, match="differs from the result"):
        check_small(small, written)


def test_12_a_a_daily_group_without_its_last_row_is_refused(small: Small, written: Path) -> None:
    rewrite(written / "daily.parquet", lambda tables: [tables[0].slice(0, tables[0].num_rows - 1), *tables[1:]])
    with pytest.raises(art.ArtifactError):
        check_small(small, written)


def test_12_a_the_group_of_a_control_dropped_from_the_daily_file_is_refused(small: Small, written: Path) -> None:
    at_group = [g[0] for g in groups_of(written / "daily.parquet", "cell")].index(small.controls[0])
    rewrite(written / "daily.parquet", lambda tables: [t for i, t in enumerate(tables) if i != at_group])
    with pytest.raises(art.ArtifactError, match="has no rows"):
        check_small(small, written)


def test_12_a_a_renamed_column_of_the_daily_file_is_refused(small: Small, written: Path) -> None:
    schema, tables = read_groups(written / "daily.parquet")
    names = ["grossX" if name == "gross" else name for name in schema.names]
    renamed = pa.schema([field.with_name(name) for field, name in zip(schema, names, strict=True)])
    write_groups(written / "daily.parquet", renamed, [t.rename_columns(names) for t in tables])
    with pytest.raises(art.ArtifactError, match="differ from the expected schema"):
        check_small(small, written)


def test_12_b_corrupted_values_that_no_rebuild_guards_are_refused(small: Small, written: Path) -> None:
    """The columns that only the comparison with the result guards: a control's figures (changed consistently, so that
    the identities hold), a control's coins held, a control's tested columns (null), a day, and the tested columns of a
    delay-1 line, which the scan reads as its drift-free series and which no rebuild covers."""
    ids = [decl.line_id(line) for line in small.lines]
    daily_groups = [g[0] for g in groups_of(written / "daily.parquet", "cell")]
    control = daily_groups.index(small.controls[0])
    delay_one = daily_groups.index(ids[7])
    tested = small.scored[7].tested_net
    finite = int(np.flatnonzero(np.isfinite(tested))[len(np.flatnonzero(np.isfinite(tested))) // 2])
    saved = {name: (written / name).read_bytes() for name in art.BOOK_FILES}

    def consistent(path: Path) -> None:
        for column in ("gross", "netExFunding", "net"):
            corrupt(path, control, column, 3, lambda v: v + 1e-3)

    cases: list[tuple[str, Callable[[Path], None]]] = [
        ("a control's gross, netExFunding and net", consistent),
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
        with pytest.raises(art.ArtifactError, match="differs from the result|must be null"):
            check_small(small, written)
        for name, data in saved.items():
            (written / name).write_bytes(data)
        assert check_small(small, written).cells_rebuilt == 12, label


def test_12_c_a_result_whose_net_is_not_gross_less_cost_less_funding_is_refused(small: Small, tmp_path: Path) -> None:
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
        with pytest.raises(art.ArtifactError, match=match):
            write_small_with(small, bad, tmp_path / name)
        assert list((tmp_path / name).iterdir()) == []


# 13. A corrupted value of the weights or funding file is refused


@pytest.mark.parametrize(
    ("file", "column", "row", "new", "match"),
    [
        ("weights.parquet", "weight", 3, lambda v: v + 0.01, "funding differs"),
        ("weights.parquet", "traded", 3, lambda v: v + 0.01, "cost column"),
        ("weights.parquet", "cost", 3, lambda v: v + 1e-4, "cost column"),
        ("funding.parquet", "funding", 0, lambda v: v + 1e-4, "funding differs"),
    ],
)
def test_13_a_corrupted_value_in_the_weights_or_funding_file_is_refused(
    small: Small, written: Path, file: str, column: str, row: int, new: Callable[[Any], Any], match: str
) -> None:
    assert check_small(small, written).cells_rebuilt == 12
    corrupt(written / file, 0, column, row, new)
    with pytest.raises(art.ArtifactError, match=match):
        check_small(small, written)


def test_13_a_the_first_twin_group_of_line_0_dropped_from_the_weights_file_is_refused(
    small: Small, written: Path
) -> None:
    line_id = decl.line_id(small.lines[0])
    groups = groups_of(written / "weights.parquet", "cell", "book")
    at_group = next(i for i, (cell, name) in enumerate(groups) if cell == line_id and name.startswith("twin-"))
    rewrite(written / "weights.parquet", lambda tables: [t for i, t in enumerate(tables) if i != at_group])
    with pytest.raises(art.ArtifactError):
        check_small(small, written)


def small_rebuild_args(small: Small, k: int) -> dict[str, Any]:
    line, result = small.lines[k], small.scored[k]
    assert result.status == "ok"
    panel = small.prep.panel
    rows = art.book_line_rows(small.prep, line, result)
    parts = {
        r.book: ({n: v.copy() for n, v in r.weights.items()}, {n: v.copy() for n, v in r.funding.items()}) for r in rows
    }
    grid = art._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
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
        art,
        args["base"],
        args["frames"],
        args["grid"],
        small.prep.panel,
        args["parts"],
        name,
        int(args["result"].start),
    )


@pytest.mark.parametrize("k", [0, 7])
def test_13_b_a_corrupted_own_book_with_consistent_funding_is_refused_by_the_gross_rebuild(
    small: Small, k: int
) -> None:
    """A delay-0 line (k 0) and a delay-1 line (k 7). The accept path first, with the settlements on."""
    clean = small_rebuild_args(small, k)
    assert call_rebuild(art, clean, True) == len(art.expected_books(clean["line"]))
    bad = small_rebuild_args(small, k)
    corrupt_small(small, bad, "cell")
    for settlements in (False, True):
        with pytest.raises(
            art.ArtifactError, match="the gross rebuilt from the stored books differs from daily.parquet"
        ):
            call_rebuild(art, bad, settlements)


@pytest.mark.parametrize("twin_index", [0, 1, 2])
def test_13_c_a_corrupted_twin_book_with_consistent_funding_is_refused_by_the_tested_series_rebuild(
    small: Small, twin_index: int
) -> None:
    clean = small_rebuild_args(small, 0)
    names = art.expected_books(clean["line"])
    assert len(names) == 4
    bad = small_rebuild_args(small, 0)
    corrupt_small(small, bad, names[1 + twin_index])
    for settlements in (False, True):
        with pytest.raises(
            art.ArtifactError, match="the testedGross rebuilt from the stored books differs from daily.parquet"
        ):
            call_rebuild(art, bad, settlements)
    assert call_rebuild(art, clean, True) == 4


@pytest.mark.parametrize("k", [0, 7])
def test_13_d_the_rebuild_refuses_each_daily_column_that_its_stored_books_do_not_give(small: Small, k: int) -> None:
    """The scan calls `_rebuild_line` with the columns of `daily.parquet` and no result, so each comparison of the
    rebuild is the scan's only guard of that column: one value changed in each column is refused, naming the column. A
    delay-1 line's tested columns are not rebuilt (its twins are not stored)."""
    line = small.lines[k]
    names = ["gross", "cost", "funding", "netExFunding", "net"]
    if line.delay == 0:
        names += ["testedGross", "testedNet"]
    for name in [*names, "held"]:
        args = small_rebuild_args(small, k)
        column = np.array(args["daily"][name], copy=True)
        at_row = len(column) // 2
        column[at_row] = column[at_row] + (1 if name == "held" else 1e-6)
        args["daily"] = {**args["daily"], name: column}
        match = "the coins held rebuilt" if name == "held" else f"the {name} rebuilt from the stored books differs"
        with pytest.raises(art.ArtifactError, match=match):
            call_rebuild(art, args, False)
    if line.delay == 1:
        args = small_rebuild_args(small, k)
        args["daily"] = {
            **args["daily"],
            "testedGross": np.full(len(args["daily"]["gross"]), 7.0),
            "testedNet": np.full(len(args["daily"]["gross"]), 7.0),
        }
        assert call_rebuild(art, args, True) == 1


def test_13_e_the_rebuild_refuses_a_weights_row_before_the_day_before_the_start_and_an_early_funding_row(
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
        assert call_rebuild(art, small_rebuild_args(small, k), True) == 4
        with pytest.raises(art.ArtifactError, match=match):
            call_rebuild(art, args, True)


# 14. The funding is re-derived from the raw settlements


def test_14_funding_that_does_not_match_the_settlements_of_the_pull_is_refused(small: Small, written: Path) -> None:
    assert check_small(small, written).cells_rebuilt == 12
    moved = {s: f.assign(rate=f["rate"] + 1e-4) for s, f in small.funding.items()}
    with pytest.raises(art.ArtifactError, match="funding differs from the funding of the settlements"):
        check_small(small, written, funding=moved)
    # the check is the writer's own as well: the writer given the other frames refuses its own files
    with pytest.raises(art.ArtifactError, match="funding differs from the funding of the settlements"):
        art.write_book_artifacts(small.prep, moved, small.lines, small.controls, small.scored, written.parent / "moved")
    assert list((written.parent / "moved").iterdir()) == []


def test_14_a_settlements_off_the_hour_are_rounded_to_the_hour_as_xs2s_are(small: Small) -> None:
    """A settlement 20 minutes after or 25 minutes before an hour is charged as at that hour, on the same weight, and
    XS2's copy gives the same array."""
    base = small.prep.base
    index = FIGURES[0]
    line = small.lines[index]
    own = art._own_book(base, feat.signal_matrix(small.prep.scores, line.signal, line.L), decl.carrier(line))
    start = int(small.scored[index].start)
    on_hour = art._settlement_funding(base, small.funding, own.W, start)
    assert np.any(on_hour != 0.0)
    for shift in (20 * 60_000, -25 * 60_000, 1):
        moved = {s: f.assign(time=f["time"] + shift) for s, f in small.funding.items()}
        mine = art._settlement_funding(base, moved, own.W, start)
        assert np.array_equal(mine, xs2s._settlement_funding(base, moved, own.W, start)), shift
        assert np.array_equal(mine, on_hour), shift


def regenerate_stored_funding(small: Small, directory: Path, k: int, name: str) -> None:
    """Rewrite the funding group of a line's book in a written folder from the (corrupted) weights stored there."""
    line_id = decl.line_id(small.lines[k])
    panel = small.prep.panel
    grid = art._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    w_groups = groups_of(directory / "weights.parquet", "cell", "book")
    f_groups = groups_of(directory / "funding.parquet", "cell", "book")
    w_cols = art._group_columns(
        pq.ParquetFile(directory / "weights.parquet"), w_groups.index((line_id, name)), WEIGHT_NAMES
    )
    assert w_cols is not None
    start = int(small.scored[k].start)
    f_cols = regenerated_funding(art, small.prep.base, small.funding, grid, panel, w_cols, start)
    table = art._book_table(art.BOOK_FUNDING_SCHEMA, line_id, name, f_cols)
    at_group = f_groups.index((line_id, name))
    rewrite(directory / "funding.parquet", lambda tables: [*tables[:at_group], table, *tables[at_group + 1 :]])


@pytest.mark.parametrize(
    ("k", "book_name", "match"),
    [
        (0, "cell", "the gross rebuilt from the stored books differs"),
        (7, "cell", "the gross rebuilt from the stored books differs"),
        (0, "twin", "the testedGross rebuilt from the stored books differs"),
    ],
)
def test_14_b_the_whole_check_refuses_weights_whose_funding_rows_were_regenerated(
    small: Small, written: Path, k: int, book_name: str, match: str
) -> None:
    """Through `check_book_artifacts` and the files: the weights are corrupted in the file and the funding group is
    rewritten to match them, so the settlements agree and the rebuild is the check that refuses."""
    line_id = decl.line_id(small.lines[k])
    groups = groups_of(written / "weights.parquet", "cell", "book")
    name = next(
        b for c, b in groups if c == line_id and (b == "cell" if book_name == "cell" else b.startswith("twin-"))
    )
    at_group = groups.index((line_id, name))
    stored = art._group_columns(pq.ParquetFile(written / "weights.parquet"), at_group, WEIGHT_NAMES)
    assert stored is not None
    base, start = small.prep.base, int(small.scored[k].start)
    day = (np.asarray(stored["day"], dtype=np.int64) - int(small.prep.panel.days[0])) // DAY_MS
    coin = pd.Index(small.prep.panel.symbols).get_indexer(stored["symbol"])
    usable = np.flatnonzero((day > start) & np.isfinite(base.R[day, coin]) & (base.R[day, coin] != 0.0))
    corrupt(written / "weights.parquet", at_group, "weight", int(usable[len(usable) // 2]), lambda v: v + 0.02)
    with pytest.raises(art.ArtifactError, match="funding differs from the funding of the settlements"):
        check_small(small, written)
    regenerate_stored_funding(small, written, k, name)
    with pytest.raises(art.ArtifactError, match=match):
        check_small(small, written)


# 15 to 18. The features file


def test_15_the_features_file_has_the_columns_of_its_matrices_in_the_order_of_the_signals(
    small: Small, tmp_path: Path
) -> None:
    scores, panel = small.prep.scores, small.prep.panel
    keys = (("vret", 14), ("avol", 7), ("ats", 7), ("avol", 1), ("vret", 7))
    subset = at.to_scores({key: scores.matrices[key] for key in keys})
    report = art.write_features(subset, panel, tmp_path)
    n_days, n_coins = panel.open.shape
    columns = ["avol_1", "avol_7", "ats_7", "vret_7", "vret_14"]
    assert report.matrices == 5 and report.columns == 7 and report.names == (art.FEATURES_FILE,)
    assert report.rows[art.FEATURES_FILE] == n_days * n_coins and report.values_checked == 5 * n_days * n_coins
    file = pq.ParquetFile(tmp_path / art.FEATURES_FILE)
    assert file.schema_arrow.names == ["coin", "day", *columns]
    assert file.schema_arrow.field("coin").type == pa.string() and file.schema_arrow.field("day").type == pa.int64()
    assert all(file.schema_arrow.field(i).type == pa.float64() for i in range(2, 7))
    assert file.metadata.num_row_groups == n_coins
    assert [g[0] for g in groups_of(tmp_path / art.FEATURES_FILE, "coin")] == list(panel.symbols)
    assert file.metadata.row_group(0).column(0).compression == "ZSTD"
    assert file.schema_arrow.metadata[b"mark"] == MARK.encode("utf-8")
    assert report.file_bytes[art.FEATURES_FILE] == (tmp_path / art.FEATURES_FILE).stat().st_size


def test_16_the_features_hold_every_score_value_and_a_null_for_every_nan(small: Small, tmp_path: Path) -> None:
    scores, panel = small.prep.scores, small.prep.panel
    art.write_features(scores, panel, tmp_path)
    n_days, n_coins = panel.open.shape
    table = pq.read_table(tmp_path / art.FEATURES_FILE)
    for name, length in art._feature_keys(scores):
        want = np.concatenate([scores.matrices[(name, length)][:, j] for j in range(n_coins)])
        got = table.column(f"{name}_{length}")
        assert got.null_count == int(np.isnan(want).sum())
        assert np.array_equal(got.to_numpy(), want, equal_nan=True)
        assert not np.isnan(got.drop_null().to_numpy()).any()  # NaN is a null, never a stored NaN
    assert table.column("vret_14").null_count == n_days * n_coins  # the fixture's all-NaN matrix is all nulls
    assert table.column("day").to_numpy()[:n_days].tolist() == panel.days.tolist()
    assert art.check_features(scores, panel, tmp_path / art.FEATURES_FILE) == len(scores.matrices) * n_days * n_coins


def test_17_a_corrupted_feature_a_null_that_is_not_a_nan_or_a_nan_that_is_not_a_null_is_refused(
    small: Small, tmp_path: Path
) -> None:
    scores, panel = small.prep.scores, small.prep.panel
    art.write_features(scores, panel, tmp_path)
    path = tmp_path / art.FEATURES_FILE
    total = len(scores.matrices) * panel.open.size
    assert art.check_features(scores, panel, path) == total
    column = "avol_7"
    matrix = scores.matrices[("avol", 7)]
    finite_row = int(np.flatnonzero(np.isfinite(matrix[:, 0]))[0])
    nan_row = int(np.flatnonzero(np.isnan(matrix[:, 0]))[0])
    saved = path.read_bytes()
    for row, new, match in (
        (finite_row, lambda v: v + 1e-9, "differs from the score matrix"),
        (finite_row, lambda v: np.nan, "nulls where the score is not NaN"),
        (nan_row, lambda v: 0.0, "nulls where the score is not NaN"),
    ):
        corrupt(path, 0, column, row, new)
        with pytest.raises(art.ArtifactError, match=match):
            art.check_features(scores, panel, path)
        path.write_bytes(saved)
    # a NaN stored (not a null) where a null belongs, and a stored NaN where the score is finite
    for row in (nan_row, finite_row):
        schema, tables = read_groups(path)
        table = tables[0]
        original = table.column(column).to_numpy(zero_copy_only=False).copy()
        values = original.copy()
        values[row] = np.nan
        mask = np.isnan(original)
        mask[row] = False  # exactly one stored NaN: this row, every other null stays a null
        tables[0] = table.set_column(
            table.schema.get_field_index(column), column, pa.array(values, type=pa.float64(), mask=mask)
        )
        write_groups(path, schema, tables)
        with pytest.raises(art.ArtifactError):
            art.check_features(scores, panel, path)
        path.write_bytes(saved)
    # one coin written as a null: the statistics of a group ignore nulls, so only the coin column check sees it
    schema, tables = read_groups(path)
    table = tables[0]
    coins = table.column("coin").to_pylist()
    coins[3] = None
    tables[0] = table.set_column(table.schema.get_field_index("coin"), "coin", pa.array(coins, pa.string()))
    write_groups(path, schema, tables)
    with pytest.raises(art.ArtifactError, match="names another coin"):
        art.check_features(scores, panel, path)
    path.write_bytes(saved)
    # a coin renamed: every `coin` value of group 0 set to a name that is not in the panel
    schema, tables = read_groups(path)
    table = tables[0]
    tables[0] = table.set_column(
        table.schema.get_field_index("coin"), "coin", pa.array(["NOPE"] * table.num_rows, pa.string())
    )
    write_groups(path, schema, tables)
    with pytest.raises(art.ArtifactError, match="not the coins of the panel"):
        art.check_features(scores, panel, path)
    path.write_bytes(saved)
    # a shifted day, a missing group, another schema
    corrupt(path, 0, "day", 3, lambda v: v + DAY_MS)
    with pytest.raises(art.ArtifactError, match="days of"):
        art.check_features(scores, panel, path)
    path.write_bytes(saved)
    rewrite(path, lambda tables: tables[1:])
    with pytest.raises(art.ArtifactError, match="not the coins of the panel"):
        art.check_features(scores, panel, path)
    path.write_bytes(saved)
    fewer = at.to_scores({key: value for key, value in scores.matrices.items() if key != ("avol", 7)})
    with pytest.raises(art.ArtifactError, match="differ from the expected schema"):
        art.check_features(fewer, panel, path)
    assert art.check_features(scores, panel, path) == total  # the untouched file still passes


def test_18_all_thirteen_matrices_are_written_in_the_order_of_the_declaration(small: Small, tmp_path: Path) -> None:
    scores, panel = small.prep.scores, small.prep.panel
    expected = [f"{name}_{length}" for name in decl.SIGNALS for length in decl.LOOKBACKS_BY_SIGNAL[name]]
    assert len(expected) == 13 == as1_cells.N_MATRICES == len(scores.matrices)
    report = art.write_features(scores, panel, tmp_path)
    assert report.matrices == 13 and report.columns == 15
    assert pq.ParquetFile(tmp_path / art.FEATURES_FILE).schema_arrow.names == ["coin", "day", *expected]
    only = at.to_scores({key: matrix for key, matrix in scores.matrices.items() if key[0] == "avol"})
    one = art.write_features(only, panel, tmp_path / "avol")
    assert one.matrices == 5 and one.columns == 7
    assert pq.ParquetFile(tmp_path / "avol" / art.FEATURES_FILE).schema_arrow.names == [
        "coin",
        "day",
        "avol_1",
        "avol_3",
        "avol_7",
        "avol_14",
        "avol_30",
    ]


# 19. All four files


def test_19_the_four_files_are_written_in_order_and_a_result_in_the_wrong_place_is_refused(
    small: Small, tmp_path: Path
) -> None:
    report = write_all(small, tmp_path / "all")
    assert report.names == tuple(FOUR_FILES) == art.ARTIFACT_FILES
    assert sorted(p.name for p in (tmp_path / "all").iterdir()) == sorted(FOUR_FILES)
    assert report.book.check.cells_rebuilt == 12 and report.features.matrices == 13
    for name in art.BOOK_FILES:
        assert report.book.file_bytes[name] == (tmp_path / "all" / name).stat().st_size
    assert report.features.file_bytes[art.FEATURES_FILE] == (tmp_path / "all" / art.FEATURES_FILE).stat().st_size
    again = write_all(small, tmp_path / "gone", keep=False)
    assert again.names == tuple(FOUR_FILES) and list((tmp_path / "gone").iterdir()) == []
    kept = write_small(small, tmp_path / "book-gone", keep=False)
    assert kept.check.lines == 14 and list((tmp_path / "book-gone").iterdir()) == []
    swapped = [small.scored[1], small.scored[0], *small.scored[2:]]
    with pytest.raises(ValueError, match="result 0 is"):
        art.write_artifacts(
            small.prep,
            small.funding,
            small.prep.scores,
            small.prep.panel,
            small.lines,
            small.controls,
            swapped,
            tmp_path / "swapped",
        )
    with pytest.raises(ValueError, match="one result is needed"):
        art.write_artifacts(
            small.prep,
            small.funding,
            small.prep.scores,
            small.prep.panel,
            small.lines,
            small.controls,
            small.scored[:-1],
            tmp_path / "short",
        )
    for name in ("swapped", "short"):
        assert list((tmp_path / name).iterdir()) == []


# 20. No file after a failure


def listing(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name != "other.txt")


def test_20_a_failure_leaves_no_artifact_and_a_file_of_another_name_stays(
    small: Small, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def folder_of(name: str) -> Path:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "other.txt").write_bytes(b"mine")
        return folder

    def kept(folder: Path) -> None:
        assert [p.name for p in folder.iterdir()] == ["other.txt"]
        assert (folder / "other.txt").read_bytes() == b"mine"

    at_check: list[list[str]] = []
    check_folder = folder_of("check")

    def refuse(*args: Any, **kwargs: Any) -> Any:
        # the check reads the partial names: no final name exists while it runs
        at_check.append(listing(check_folder))
        raise art.ArtifactError("refused here")

    with monkeypatch.context() as patch:
        patch.setattr(art, "check_book_artifacts", refuse)
        with pytest.raises(art.ArtifactError, match="refused here"):
            write_all(small, check_folder)
    assert at_check == [sorted(f"{name}{art.PARTIAL_SUFFIX}" for name in art.BOOK_FILES)]
    kept(check_folder)

    # a failure of the features writer after the three book files were renamed removes all four
    features_folder = folder_of("features")
    at_features: list[list[str]] = []

    def refuse_features(*args: Any, **kwargs: Any) -> Any:
        at_features.append(listing(features_folder))
        raise art.ArtifactError("features refused here")

    with monkeypatch.context() as patch:
        patch.setattr(art, "check_features", refuse_features)
        with pytest.raises(art.ArtifactError, match="features refused here"):
            write_all(small, features_folder)
    assert at_features == [sorted([*art.BOOK_FILES, f"{art.FEATURES_FILE}{art.PARTIAL_SUFFIX}"])]
    kept(features_folder)

    # the second table written to one file fails, for each of daily, funding and features in turn: the writers were
    # open on partial names. Each case has its own counter and its own folder.
    real = pq.ParquetWriter.write_table
    cases: dict[str, Callable[[Any], bool]] = {
        "disk-daily": lambda table: "netExFunding" in table.schema.names,
        "disk-funding": lambda table: table.schema.names == art.BOOK_FUNDING_SCHEMA.names,
        "disk-features": lambda table: table.schema.names[0] == "coin",
    }
    for case, is_the_file in cases.items():
        disk_folder = folder_of(case)
        calls = {"n": 0}

        def second_fails(
            self: Any,
            table: Any,
            *args: Any,
            _is_the_file: Callable[[Any], bool] = is_the_file,
            _calls: Any = calls,
            **kwargs: Any,
        ) -> Any:
            if _is_the_file(table):
                _calls["n"] += 1
                if _calls["n"] == 2:
                    raise OSError("the disk is full")
            return real(self, table, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(pq.ParquetWriter, "write_table", second_fails)
            with pytest.raises(OSError, match="the disk is full"):
                write_all(small, disk_folder)
        assert calls["n"] == 2, case
        kept(disk_folder)

    # a failure between two renames: the final name of the first rename is removed too
    rename_folder = folder_of("rename")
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
            write_all(small, rename_folder)
    assert renames["n"] == 2
    kept(rename_folder)


# 21. A SIGTERM leaves no artifact


def test_21_a_sigterm_at_any_point_of_the_write_leaves_no_artifact(
    small: Small, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = art._rows_of
    seen = {"n": 0}

    def term_after_some(*args: Any, **kwargs: Any) -> Any:
        seen["n"] += 1
        if seen["n"] == 5:
            raise m.Terminated(m.TERMINATE_CODE)
        return real(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(art, "_rows_of", term_after_some)
        with pytest.raises(m.Terminated):
            write_all(small, tmp_path / "book")
    assert seen["n"] == 5 and list((tmp_path / "book").iterdir()) == []

    # in the features writer, after the three book files were renamed
    real_write = pq.ParquetWriter.write_table
    counted = {"n": 0}

    def terminate(self: Any, table: Any, *args: Any, **kwargs: Any) -> Any:
        if table.schema.names[0] == "coin":
            counted["n"] += 1
            if counted["n"] == 3:
                raise m.Terminated(m.TERMINATE_CODE)
        return real_write(self, table, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pq.ParquetWriter, "write_table", terminate)
        with pytest.raises(m.Terminated):
            write_all(small, tmp_path / "features")
    assert counted["n"] == 3 and list((tmp_path / "features").iterdir()) == []
    assert issubclass(m.Terminated, SystemExit) and m.TERMINATE_CODE == 143


# 22. Names must be free


def test_22_the_names_must_be_free_and_nothing_that_was_there_is_removed(small: Small, tmp_path: Path) -> None:
    (tmp_path / "weights.parquet").write_bytes(b"mine")
    with pytest.raises(art.ArtifactError, match="exists already"):
        write_small(small, tmp_path)
    assert (tmp_path / "weights.parquet").read_bytes() == b"mine"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["weights.parquet"]
    other = tmp_path / "partial"
    other.mkdir()
    (other / "daily.parquet.partial").write_bytes(b"x")
    with pytest.raises(art.ArtifactError, match="exists already"):
        write_small(small, other)
    assert (other / "daily.parquet.partial").read_bytes() == b"x"
    assert sorted(p.name for p in other.iterdir()) == ["daily.parquet.partial"]
    # the whole write refuses the name of the features file before it writes anything
    target = tmp_path / "exists"
    target.mkdir()
    (target / art.FEATURES_FILE).write_bytes(b"keep me")
    with pytest.raises(art.ArtifactError, match="exists already"):
        write_all(small, target)
    assert sorted(p.name for p in target.iterdir()) == [art.FEATURES_FILE]
    assert (target / art.FEATURES_FILE).read_bytes() == b"keep me"
    with pytest.raises(art.ArtifactError, match="exists already"):
        art.write_features(small.prep.scores, small.prep.panel, target)
    assert (target / art.FEATURES_FILE).read_bytes() == b"keep me"


# 23. The sealed span is refused before any file is opened


@pytest.mark.parametrize("to_the_end", [True, False])
def test_23_the_book_writer_refuses_a_day_in_the_sealed_span_and_writes_nothing(
    small: Small, tmp_path: Path, to_the_end: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_writer(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a parquet writer was opened before the sealed day was refused")

    monkeypatch.setattr(pq, "ParquetWriter", no_writer)
    bad = list(small.scored)
    shift = EXPLORE_END_MS - int(bad[0].days.max()) if to_the_end else SEALED_SHIFT
    bad[0] = dataclasses.replace(bad[0], days=bad[0].days + shift)
    assert int(bad[0].days.max()) >= EXPLORE_END_MS
    with pytest.raises(art.ArtifactError, match="sealed span"):
        write_small_with(small, bad, tmp_path / "a")
    assert list((tmp_path / "a").iterdir()) == []
    assert int(small.prep.panel.days[-1]) < EXPLORE_END_MS
    late = dataclasses.replace(small.prep.panel, days=small.prep.panel.days + shift)
    late_prep = dataclasses.replace(small.prep, base=dataclasses.replace(small.prep.base, panel=late))
    with pytest.raises(art.ArtifactError, match="sealed span"):
        art.write_book_artifacts(late_prep, small.funding, small.lines, small.controls, small.scored, tmp_path / "b")
    assert list((tmp_path / "b").iterdir()) == []


# 24. The features writer: a sealed day, a bad matrix, an existing name


def test_24_the_features_writer_refuses_a_sealed_day_a_bad_matrix_and_an_existing_name(
    small: Small, tmp_path: Path
) -> None:
    scores, panel = small.prep.scores, small.prep.panel
    last = dataclasses.replace(panel, days=panel.days + (EXPLORE_END_MS - int(panel.days[-1])))
    assert int(last.days[-1]) == EXPLORE_END_MS

    def no_writer(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a parquet writer was opened before the sealed day was refused")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pq, "ParquetWriter", no_writer)
        with pytest.raises(art.ArtifactError, match="sealed span"):
            art.write_features(scores, last, tmp_path / "a")
    # the last day of exploration is the day before the end and it is written
    inside = dataclasses.replace(panel, days=panel.days + (EXPLORE_END_MS - DAY_MS - int(panel.days[-1])))
    assert int(inside.days[-1]) == EXPLORE_END_MS - DAY_MS
    assert art.write_features(scores, inside, tmp_path / "inside").matrices == 13
    days = pq.read_table(tmp_path / "inside" / art.FEATURES_FILE, columns=["day"]).column("day").to_numpy()
    assert int(days.max()) == EXPLORE_END_MS - DAY_MS
    float32 = at.to_scores({**scores.matrices, ("avol", 7): scores.matrices[("avol", 7)].astype(np.float32)})
    with pytest.raises(art.ArtifactError, match="float64"):
        art.write_features(float32, panel, tmp_path / "b")
    wrong_shape = at.to_scores({**scores.matrices, ("avol", 7): scores.matrices[("avol", 7)][:-1]})
    with pytest.raises(art.ArtifactError, match="shape"):
        art.write_features(wrong_shape, panel, tmp_path / "c")
    for name in "abc":
        folder = tmp_path / name
        assert not folder.exists() or list(folder.iterdir()) == []
    assert art.write_features(scores, panel, tmp_path / "e", keep=False).matrices == 13
    assert list((tmp_path / "e").iterdir()) == []


# 25. The third layer of the seal: the statistics of the written files


def test_25_refuse_sealed_files_reads_the_day_statistics_of_each_of_the_four_files(
    small: Small, tmp_path: Path
) -> None:
    write_all(small, tmp_path / "w")
    folder = tmp_path / "w"
    art._refuse_sealed_files([folder / name for name in FOUR_FILES])  # the real files hold no sealed day
    for name in FOUR_FILES:
        target = tmp_path / f"sealed-{name}"
        shutil.copytree(folder, target)
        corrupt(target / name, 0, "day", -1, lambda v: EXPLORE_END_MS)
        with pytest.raises(art.ArtifactError, match=f"{name}: a day lies on or after 2025-01-01"):
            art._refuse_sealed_files([target / name])
        # the same file under a partial name is named by its final name
        renamed = target / f"{name}{art.PARTIAL_SUFFIX}"
        (target / name).rename(renamed)
        with pytest.raises(art.ArtifactError, match=f"{name}: a day lies on or after 2025-01-01"):
            art._refuse_sealed_files([renamed])
        # the day before the end of exploration is accepted
        inside = tmp_path / f"inside-{name}"
        shutil.copytree(folder, inside)
        corrupt(inside / name, 0, "day", -1, lambda v: EXPLORE_END_MS - DAY_MS)
        art._refuse_sealed_files([inside / name])
    # a refusal in the second file of two names that file
    target = tmp_path / "two"
    shutil.copytree(folder, target)
    corrupt(target / "funding.parquet", 0, "day", -1, lambda v: EXPLORE_END_MS)
    with pytest.raises(art.ArtifactError, match="funding.parquet: a day lies on or after"):
        art._refuse_sealed_files([target / "daily.parquet", target / "funding.parquet"])
    # a file whose statistics are missing, and a file with no day column, are refused as well
    table = pq.read_table(folder / "daily.parquet")
    no_stats = tmp_path / "no-stats.parquet"
    pq.write_table(table, no_stats, write_statistics=False)
    with pytest.raises(art.ArtifactError, match="no-stats.parquet: a day lies on or after 2025-01-01"):
        art._refuse_sealed_files([no_stats])
    no_day = tmp_path / "no-day.parquet"
    pq.write_table(pa.table({"x": pa.array([1, 2], pa.int64())}), no_day)
    with pytest.raises(art.ArtifactError, match="no day column"):
        art._refuse_sealed_files([no_day])
    art._refuse_sealed_files([])


# 26. No sealed day in a run, and the world of the study tests


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> st.W:
    w = st.build_world(tmp_path_factory.mktemp("as1_artifacts_world"), start=st.START, n_days=st.N_DAYS)
    with pytest.MonkeyPatch.context() as mp:
        st.activate(mp, w)
        st.finish_world(w)
    return w


def patch_cut(mp: pytest.MonkeyPatch) -> None:
    """The six cut lines, the two controls and a few draws, as the `cut` fixture of the study tests."""
    m._MARKET.clear()
    mp.setattr(m, "lines", lambda kept: st.CUT_LINES)
    mp.setattr(m, "controls", lambda: st.CUT_CONTROLS)
    mp.setattr(m, "NULL_RESAMPLES", st.DRAWS)
    mp.setattr(m, "SIGN_DRAWS", st.SIGN_DRAWS_CUT)
    mp.setattr(m, "check_charged", lambda planned, declaration: None)


@pytest.fixture
def cut_world(monkeypatch: pytest.MonkeyPatch, world: st.W) -> st.W:
    st.activate(monkeypatch, world)
    patch_cut(monkeypatch)
    return world


@dataclass(frozen=True)
class RunCase:
    output: Any
    run_dir: Path
    prep: as1_cells.AS1Prepared
    market: m.AS1Market
    cells: tuple[decl.AS1Cell, ...]
    controls: tuple[str, ...]
    scored: list[Any]


@pytest.fixture(scope="module")
def run_case(world: st.W, tmp_path_factory: pytest.TempPathFactory) -> RunCase:
    tmp_path = tmp_path_factory.mktemp("as1_artifacts_run")
    seen: dict[str, Any] = {}
    real = m.score_part

    def recording(market: Any, *args: Any, **kwargs: Any) -> Any:
        scored = real(market, *args, **kwargs)
        seen["market"], seen["scored"] = market, scored
        return scored

    with pytest.MonkeyPatch.context() as mp:
        st.activate(mp, world)
        patch_cut(mp)
        mp.setattr(m, "score_part", recording)
        config = st.make_config(world)
        (tmp_path / "run").mkdir()
        context = st.make_context(config, tmp_path / "run")
        planned = m.plan(context)
        output = m.run(context, planned)
    market = seen["market"]
    return RunCase(
        output, tmp_path / "run", m.book_prepared(market), market, st.CUT_LINES, st.CUT_CONTROLS, seen["scored"]
    )


def test_26_no_day_written_by_the_run_is_on_or_after_the_end_of_exploration(run_case: RunCase) -> None:
    for name in FOUR_FILES:
        days = pq.read_table(run_case.run_dir / name, columns=["day"]).column("day").to_numpy()
        assert len(days) and int(days.max()) < EXPLORE_END_MS, name
    art._refuse_sealed_files([run_case.run_dir / name for name in FOUR_FILES])


# 27. The run writes four files


def test_27_the_run_writes_the_four_files_and_lists_them_in_order(run_case: RunCase) -> None:
    assert run_case.output.artifacts == FOUR_FILES == list(art.ARTIFACT_FILES)
    on_disk = sorted(p.name for p in run_case.run_dir.iterdir())
    assert on_disk == sorted(FOUR_FILES)  # four files, no partial one
    assert all((run_case.run_dir / name).stat().st_size > 0 for name in FOUR_FILES)
    assert len(run_case.output.sections) == 7
    section = run_case.output.sections[-1]
    assert section.startswith("## Artifacts")
    for name in FOUR_FILES:
        assert f"| {name} |" in section
    n_matrices = len(run_case.market.scores.matrices)
    assert f"({n_matrices} matrices, {n_matrices + 2} columns with coin and day)" in section
    assert "The scan does not read it." in section
    assert "every line with a figure" in section
    assert "seeded sample" not in section
    lines = [r for r in run_case.scored[: len(run_case.cells)] if r.status == x1_cells.STATUS_OK]
    rebuilt = sum(
        len(art.expected_books(line))
        for line, r in zip(run_case.cells, run_case.scored, strict=False)
        if r.status == "ok"
    )
    assert f"{len(lines)} lines and {rebuilt} books were rebuilt" in section
    for name in FOUR_FILES:
        assert f"| {name} | {pq.ParquetFile(run_case.run_dir / name).metadata.num_rows} |" in section
    for name in FOUR_FILES:
        assert pq.ParquetFile(run_case.run_dir / name).schema_arrow.metadata[b"mark"] == MARK.encode("utf-8")


# 28. The run's files pass again


def check_all(case: RunCase, directory: Path) -> None:
    art.check_book_artifacts(
        case.prep,
        case.market.universe.funding,
        case.cells,
        case.controls,
        case.scored,
        directory / "daily.parquet",
        directory / "weights.parquet",
        directory / "funding.parquet",
    )
    art.check_features(case.market.scores, case.market.panel, directory / art.FEATURES_FILE)


def test_28_the_run_files_pass_every_check_again_with_a_fresh_prepared_object(run_case: RunCase) -> None:
    fresh = dataclasses.replace(run_case, prep=m.book_prepared(run_case.market))
    assert fresh.prep is not run_case.prep
    check_all(fresh, run_case.run_dir)
    assert [g[0] for g in groups_of(run_case.run_dir / "daily.parquet", "cell")] == [
        *(decl.line_id(c) for c, r in zip(run_case.cells, run_case.scored, strict=False) if r.status == "ok"),
        *run_case.controls,
    ]
    # a corrupted value in each of the four files is refused by its check, and the other files still pass
    copy = run_case.run_dir.parent / "copy"
    shutil.copytree(run_case.run_dir, copy)
    key = next(iter(run_case.market.scores.matrices))
    finite_row, finite_coin = (int(i) for i in np.argwhere(np.isfinite(run_case.market.scores.matrices[key]))[0])
    cases: list[tuple[str, str, int, int, Callable[[Any], Any]]] = [
        ("daily.parquet", "net", 0, 5, lambda v: v + 1e-3),
        ("weights.parquet", "weight", 0, 3, lambda v: v + 0.01),
        ("funding.parquet", "funding", 0, 0, lambda v: v + 1e-4),
        (art.FEATURES_FILE, f"{key[0]}_{key[1]}", finite_coin, finite_row, lambda v: v + 1e-6),
    ]
    for file, column, group, row, new in cases:
        saved = (copy / file).read_bytes()
        corrupt(copy / file, group, column, row, new)
        with pytest.raises(art.ArtifactError):
            check_all(run_case, copy)
        (copy / file).write_bytes(saved)
        check_all(run_case, copy)


# 29. A failure of the artifact section removes the files


@pytest.mark.parametrize("error", [RuntimeError("the section failed"), "terminated"])
def test_29_a_failure_of_the_artifact_section_after_the_write_removes_all_four_files(
    cut_world: st.W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Any
) -> None:
    on_disk: list[list[str]] = []
    out = tmp_path / "out"

    def failing(report: Any) -> str:
        on_disk.append(sorted(p.name for p in out.iterdir()))
        if error == "terminated":
            raise m.Terminated(m.TERMINATE_CODE)
        raise error

    monkeypatch.setattr(m, "_artifact_section", failing)
    expected: type[BaseException] = m.Terminated if error == "terminated" else RuntimeError
    with pytest.raises(expected):
        st.run_cut(cut_world, tmp_path)
    assert on_disk == [sorted(FOUR_FILES)]  # the four files were final when the section failed
    assert list(out.iterdir()) == []


def test_29_a_the_artifact_section_is_built_from_the_report_alone(run_case: RunCase) -> None:
    report = art.ArtifactsReport(
        book=x1s.ArtifactReport(
            names=art.BOOK_FILES,
            rows={"daily.parquet": 5, "weights.parquet": 6, "funding.parquet": 7},
            weights_bytes={},
            funding_bytes={},
            daily_bytes=10,
            file_bytes={"daily.parquet": 10, "weights.parquet": 11, "funding.parquet": 12},
            check=x1s.CheckSummary(
                lines=3, cells_rebuilt=2, books_rebuilt=5, funding_stride=1, funding_seed=0, funding_cells_checked=2
            ),
            write_seconds=0.0,
            check_seconds=0.0,
        ),
        features=art.FeaturesReport(
            names=(art.FEATURES_FILE,),
            rows={art.FEATURES_FILE: 8},
            columns=4,
            matrices=2,
            file_bytes={art.FEATURES_FILE: 13},
            values_checked=16,
            write_seconds=0.0,
            check_seconds=0.0,
        ),
    )
    section = m._artifact_section(report)
    assert section.startswith("## Artifacts\n\n")
    assert "2 lines and 5 books were rebuilt" in section
    assert "(2 matrices, 4 columns with coin and day)" in section
    assert "16 values were compared with the score matrices exactly" in section
    assert "| daily.parquet | 5 | 10 |" in section and "| features.parquet | 8 | 13 |" in section
    assert section.index("daily.parquet |") < section.index("weights.parquet |") < section.index("features.parquet |")
    assert run_case.output.sections[-1].startswith("## Artifacts")


# 30. The run through the runner


def test_30_a_run_whose_artifacts_fail_through_the_runner_logs_no_ok_row_and_leaves_no_file(
    world: st.W, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Driven by `runner.run_study` on the synthetic world with a revision file and an output folder: the intent is
    charged, the artifacts fail at the last step (the features check), every row of the run log is `failed`, no `ok`
    row, no `result.json` and no `report.md` exist, and the run folder holds no file."""
    st.activate(monkeypatch, world)
    patch_cut(monkeypatch)
    config = st.make_config(world)
    revision = tmp_path / "REVISION"
    revision.write_text(st.COMMIT + "\n", encoding="utf-8")
    out = tmp_path / "out"

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise art.ArtifactError("the features differ")

    with monkeypatch.context() as patch:
        patch.setattr(art, "check_features", refuse)
        with pytest.raises(art.ArtifactError, match="the features differ"):
            runner.run_study(
                m,
                "sandbox.studies.as1_activity_states",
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
    (run_dir,) = (out / "runs" / "sandbox.studies.as1_activity_states").iterdir()
    assert list(run_dir.iterdir()) == []  # no artifact, no result.json, no report.md
    # the same run without the failure writes the four files into its run folder
    m._MARKET.clear()
    record = runner.run_study(
        m,
        "sandbox.studies.as1_activity_states",
        config,
        tmp_path / "ok",
        revision_file=revision,
        now=lambda: datetime(2026, 12, 4, 13, 0, tzinfo=UTC),
    )
    assert set(FOUR_FILES) <= {p.name for p in record.run_dir.iterdir()}
    assert all(row["status"] != "failed" for row in record.rows)


# 31. The scan-facing rebuild


def test_31_the_rebuild_reads_what_a_scan_reads_from_the_files_and_no_result_object(
    small: Small, written: Path
) -> None:
    """`_rebuild_line` needs only `cell_id` and `start` of a result, so a scan that reads the daily columns from the
    file and the start from the first day of the series rebuilds every line with a figure."""
    panel = small.prep.panel
    grid = art._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    daily_file = pq.ParquetFile(written / "daily.parquet")
    w_file, f_file = pq.ParquetFile(written / "weights.parquet"), pq.ParquetFile(written / "funding.parquet")
    d_groups = art._unique_groups(daily_file, ("cell",), "daily")
    w_groups = art._unique_groups(w_file, ("cell", "book"), "weights")
    f_groups = art._unique_groups(f_file, ("cell", "book"), "funding")
    rebuilt = 0
    for index in FIGURES:
        line = small.lines[index]
        line_id = decl.line_id(line)
        table = daily_file.read_row_group(d_groups[(line_id,)])
        names = [*art.BOOK_DAILY_COLUMNS, *(("testedGross", "testedNet") if line.delay == 0 else ())]
        daily = {name: table.column(name).to_numpy() for name in names}
        start = int((daily["day"][0] - panel.days[0]) // DAY_MS)
        assert start == int(small.scored[index].start)
        parts = {
            name: (
                art._group_columns(w_file, w_groups.get((line_id, name)), WEIGHT_NAMES),
                art._group_columns(f_file, f_groups.get((line_id, name)), FUNDING_NAMES),
            )
            for name in art.expected_books(line)
        }
        result = SimpleNamespace(cell_id=line_id, start=start)
        count = art._rebuild_line(
            small.prep.base,
            small.funding,
            grid,
            line,
            result,  # type: ignore[arg-type]
            daily,
            parts,
            settlements=True,
            daily_name="daily.parquet",
        )
        assert count == len(art.expected_books(line))
        rebuilt += 1
    assert rebuilt == len(FIGURES)


# 32. rev mirrors mom


def test_32_a_rev_book_is_the_mom_book_with_the_weights_turned_over_in_every_book(small: Small, tmp_path: Path) -> None:
    mom = decl.AS1Cell("avol", 7, "mom", 7, 30, "q5", 0)
    rev = dataclasses.replace(mom, direction="rev")
    scored = as1_cells.score_all(
        small.prep,
        [mom, rev],
        (),
        module_seed=SEED_MODULE_SMALL,
        sign_seed=SEED_SIGN_SMALL,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    assert [r.status for r in scored[:2]] == ["ok", "ok"]
    frames = []
    for line, result in zip((mom, rev), scored[:2], strict=True):
        run_dir = tmp_path / line.direction
        art.write_book_artifacts(small.prep, small.funding, [line], (), [result], run_dir)
        frames.append(
            (
                frame_of(run_dir / "weights.parquet").reset_index(drop=True),
                frame_of(run_dir / "funding.parquet").reset_index(drop=True),
            )
        )
    (first_w, first_f), (second_w, second_f) = frames
    assert sorted(set(first_w["book"])) == sorted(art.expected_books(mom)) == sorted(set(second_w["book"]))
    assert len(first_w) == len(second_w) > 0 and len(first_f) == len(second_f) > 0
    assert (first_w["day"] == second_w["day"]).all() and (first_w["symbol"] == second_w["symbol"]).all()
    assert (first_w["book"] == second_w["book"]).all()
    assert np.allclose(first_w["weight"].to_numpy(), -second_w["weight"].to_numpy(), rtol=0, atol=1e-12)
    assert np.array_equal(first_w["traded"].to_numpy(), second_w["traded"].to_numpy())
    assert np.array_equal(first_w["cost"].to_numpy(), second_w["cost"].to_numpy())
    assert (first_f["day"] == second_f["day"]).all() and (first_f["book"] == second_f["book"]).all()
    assert np.allclose(first_f["funding"].to_numpy(), -second_f["funding"].to_numpy(), rtol=0, atol=1e-12)


# 33. The source rules


X1_NAMES = (
    "DAILY_SCHEMA",
    "FUNDING_SCHEMA",
    "WEIGHTS_SCHEMA",
    "ArtifactReport",
    "BookRows",
    "CheckSummary",
    "expected_books",
)
ALLOWED_IMPORTS: frozenset[tuple[str, str | None]] = frozenset(
    {
        ("time", None),
        ("numpy", None),
        ("pandas", None),
        ("pyarrow", None),
        ("pyarrow.parquet", None),
        ("__future__", "annotations"),
        ("collections.abc", "Mapping"),
        ("collections.abc", "Sequence"),
        ("dataclasses", "dataclass"),
        ("dataclasses", "replace"),
        ("pathlib", "Path"),
        ("typing", "Any"),
        ("sandbox", "EXPLORE_END_MS"),
        ("sandbox", "as1_cells"),
        ("sandbox", "book"),
        ("sandbox", "as1_declaration"),
        ("sandbox", "as1_features"),
        ("sandbox.runlog", "MARK"),
        ("sandbox.x1_cells", "STATUS_OK"),
        ("sandbox.x1_cells", "CellResult"),
        ("sandbox.x1_cells", "ControlResult"),
        ("sandbox.x1_cells", "Prepared"),
        *(("sandbox.studies.x1_cross_section", name) for name in X1_NAMES),
    }
)
FORBIDDEN_ATTRIBUTES = {
    "studies",
    "importlib",
    "import_module",
    "modules",
    "__globals__",
    "score",
    "residuals",
    "score_cell",
    "score_all",
    "score_book_cell",
    "prepare_panel",
}
BOOK_FORBIDDEN = {"signal", "residual_returns", "cell_id"}
RANDOM_NAMES = {"default_rng", "RandomState", "random"}


def choice_violations(source: str) -> list[str]:
    """Every `# CHOICE:` comment block must name an original (XS2, X1 or C1m) in its consecutive comment lines."""
    comments = [
        (tok.start[0], tok.string)
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT
    ]
    found: list[str] = []
    for position, (row, text) in enumerate(comments):
        if not text.startswith("# CHOICE:"):
            continue
        joined, last = text, row
        for next_row, next_text in comments[position + 1 :]:
            if next_row != last + 1:
                break
            joined += " " + next_text
            last = next_row
        if not any(name in joined for name in ("XS2", "X1", "C1m")):
            found.append(f"a CHOICE comment at line {row} names no original")
    return found


def source_violations(source: str) -> list[str]:
    """The import and carrier rules on a source text: a message per violation."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (alias.name, None) not in ALLOWED_IMPORTS:
                    found.append(f"import outside the allowed list: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                found.append("a relative import")
            for alias in node.names:
                if (module, alias.name) not in ALLOWED_IMPORTS:
                    found.append(f"import outside the allowed list: {module}.{alias.name}")
                if alias.name.startswith("_") and alias.name != "annotations":
                    found.append("an underscore name imported")
        elif isinstance(node, ast.Attribute):
            owner = node.value.id if isinstance(node.value, ast.Name) else None
            if node.attr in FORBIDDEN_ATTRIBUTES:
                found.append(f"a use of the attribute {node.attr}")
            if owner == "book" and node.attr in BOOK_FORBIDDEN:
                found.append(f"book.{node.attr} is not an allowed use of X1's book code")
            if node.attr in RANDOM_NAMES:
                found.append(f"a use of {node.attr}")
        elif isinstance(node, ast.Name):
            if node.id == "__import__":
                found.append("a use of __import__")
            if node.id in RANDOM_NAMES:
                found.append(f"a use of {node.id}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "print":
                found.append("a call of print")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.startswith("EXPLORE_END"):
                    found.append("a definition of EXPLORE_END")
        elif isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            if node.value in decl.OWN_SEEDS or decl.seed_is_reserved(node.value):
                found.append("an integer that is a reserved or own seed")
    return [*found, *choice_violations(source)]


def test_33_the_source_of_the_artifact_module_follows_the_import_and_carrier_rules() -> None:
    source = inspect.getsource(art)
    assert source_violations(source) == []
    tree = ast.parse(source)
    imported = {
        (node.module, alias.name)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if node.module == "sandbox.studies.x1_cross_section"
    }
    assert imported == {("sandbox.studies.x1_cross_section", name) for name in X1_NAMES}
    # the names the module takes from X1's cells file are these four and no other
    from_cells = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "sandbox.x1_cells"
        for alias in node.names
    }
    assert from_cells == {"STATUS_OK", "CellResult", "ControlResult", "Prepared"}
    # the module never calls the carrier's score builders, and it holds no attribute named score or residuals
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not attributes & {"score", "residuals"}
    assert "book.cell_id" not in "".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"5_?150_?707", source)


def test_33_a_the_check_has_self_tests() -> None:
    imports = (
        "from sandbox.studies.x1_cross_section import DAILY_SCHEMA as BOOK_DAILY_SCHEMA\n"
        "from sandbox.studies.x1_cross_section import FUNDING_SCHEMA as BOOK_FUNDING_SCHEMA\n"
        "from sandbox.studies.x1_cross_section import WEIGHTS_SCHEMA as BOOK_WEIGHTS_SCHEMA\n"
        "from sandbox.studies.x1_cross_section import ArtifactReport, BookRows, CheckSummary\n"
        "from sandbox.studies.x1_cross_section import expected_books as x1_expected_books\n"
    )
    assert source_violations(imports) == []
    bad = {
        "a score of the carrier": 'x = base.score("res", 7, 0)',
        "book.signal": "x = book.signal",
        "book.cell_id": "book.cell_id(c)",
        "book.residual_returns": "book.residual_returns(p)",
        "a study module": "from sandbox.studies import xs2_flow_activity",
        "a name X1 does not give": "from sandbox.studies.x1_cross_section import write_artifacts",
        "the whole X1 module": "from sandbox.studies import x1_cross_section",
        "an aliased X1 module": "import sandbox.studies.x1_cross_section as x1",
        "the package of studies": "from sandbox import studies",
        "a relative import of a study": "from .studies.x1_cross_section import write_artifacts",
        "a relative import": "from . import studies",
        "a dynamic import": '__import__("sandbox.studies.x1_cross_section")',
        "importlib": 'decl.importlib.import_module("x")',
        "the module table": "x = sys.modules",
        "a generator": "import numpy as np\nnp.random.default_rng(1)",
        "an import of random": "import random",
        "an import of sys": "import sys",
        "a print": 'print("x")',
        "a definition of EXPLORE_END": "EXPLORE_END_MS = 5",
        "an own seed": f"x = {decl.OWN_SEEDS[0]}",
        "a CHOICE that names no original": "# CHOICE: copy of something\nx = 1\n",
    }
    for name, snippet in bad.items():
        assert source_violations(snippet), name
    assert source_violations("def f(result):\n    return result.cell_id") == []
    assert source_violations("# CHOICE: copy of XS2's thing\nx = 1\n") == []
    assert source_violations("# CHOICE: first line\n# of the block, as C1m does\nx = 1\n") == []


def line_scan(text: str) -> list[str]:
    """The lines that name the end of exploration and let something other than the code set it."""
    return [
        line
        for line in text.splitlines()
        if re.search(r"EXPLORE_END|explore_end|exploreEnd", line)
        and re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line)
    ]


def test_33_b_the_text_rules() -> None:
    module_text = inspect.getsource(art)
    for text in (module_text, TEST_SOURCE.read_text(encoding="utf-8")):
        assert all(ord(char) < 128 for char in text)
        assert not re.search(r"^\s*-{3,}\s*$", text, flags=re.MULTILINE)
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                assert ";" not in tok.string, tok.string
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                doc = ast.get_docstring(node)
                assert doc is None or ";" not in doc, getattr(node, "name", "module")
    # the rules that name a word are applied to the module only (this file names the words to test them)
    assert line_scan(module_text) == []
    assert not re.search(r"^EXPLORE_END(_MS)?\s*=", module_text, flags=re.MULTILINE)
    assert "pins" + "=" not in module_text
    for dash in ("\u2013", "\u2014"):
        assert dash not in module_text
    # the judge has a self-test, on a line built here so that this file does not hold the two words together
    flagged = "x = " + "EXPLORE" + "_END_MS  # os." + "environ"
    assert line_scan(flagged) == [flagged]
    assert line_scan("x = EXPLORE" + "_END_MS") == []


# 34. The seeds of this file


def test_34_the_seeds_of_the_test_file_are_taken_and_not_reserved() -> None:
    assert len(SEEDS) == 7 and len(set(SEEDS)) == 7
    for seed in SEEDS:
        assert isinstance(seed, int) and 49200 <= seed <= 49229
        assert seed >= decl.TEST_SEED_FLOOR
        assert not decl.seed_is_reserved(seed)
        assert seed not in decl.OWN_SEEDS
    tree = ast.parse(TEST_SOURCE.read_text(encoding="utf-8"))
    own_names = {
        "MODULE_SEED",
        "SIGN_SEED",
        "CALIBRATION_SEED",
        "CALIBRATION_TIMING_SEED",
        "STUDY_TIMING_SEED",
        "VIEW_SEED",
        "TRIAL_SEED",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in own_names, node.attr
        if isinstance(node, ast.keyword) and node.arg in ("seed", "module_seed", "sign_seed"):
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, int):
                assert 49200 <= value.value <= 49229, value.value
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert not decl.seed_is_reserved(node.value), node.value
            assert node.value not in decl.OWN_SEEDS, node.value
    # the seven named seeds and the bounds written in this test are the only literals of this file near the block
    bounds = {49100, 49200, 49229, 49999}
    literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and 49100 <= node.value <= 49999
    }
    assert set(SEEDS) <= literals <= {*SEEDS, *bounds}


# 35. The study module calls the artifact writer once and the remover once


def test_35_the_study_module_calls_the_writer_once_and_the_remover_once() -> None:
    tree = ast.parse(inspect.getsource(m))
    calls = [
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "as1_artifacts"
    ]
    assert calls.count("write_artifacts") == 1 and calls.count("remove_artifacts") == 1
    assert sorted(set(calls)) == ["remove_artifacts", "write_artifacts"]
    # the section reads its report only: no name of the market, the prepared object, the panel or the scores in its code
    section_tree = ast.parse(inspect.getsource(m._artifact_section))
    used = {node.id for node in ast.walk(section_tree) if isinstance(node, ast.Name)}
    used |= {node.attr for node in ast.walk(section_tree) if isinstance(node, ast.Attribute)}
    assert not used & {"market", "prep", "panel", "scores", "universe", "context"}
    last = ast.parse(inspect.getsource(m.check_preflight)).body[0]
    assert isinstance(last, ast.FunctionDef) and isinstance(last.body[-1], ast.Try)


# 36. The three layers of the seal, one at a time


def test_36_the_third_layer_refuses_a_sealed_day_that_the_first_two_layers_did_not_see(
    small: Small, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(art, "_refuse_sealed_days", lambda days, where: None)
    bad = list(small.scored)
    shift = EXPLORE_END_MS - int(bad[0].days.max())
    bad[0] = dataclasses.replace(bad[0], days=bad[0].days + shift)
    assert int(bad[0].days.max()) == EXPLORE_END_MS
    with pytest.raises(art.ArtifactError, match="daily.parquet: a day lies on or after 2025-01-01"):
        write_small_with(small, bad, tmp_path / "book")
    assert list((tmp_path / "book").iterdir()) == []
    last = dataclasses.replace(
        small.prep.panel, days=small.prep.panel.days + (EXPLORE_END_MS - int(small.prep.panel.days[-1]))
    )
    with pytest.raises(art.ArtifactError, match="features.parquet: a day lies on or after 2025-01-01"):
        art.write_features(small.prep.scores, last, tmp_path / "features")
    assert list((tmp_path / "features").iterdir()) == []


def test_36_a_the_second_layer_refuses_a_stored_day_that_differs_from_the_result(small: Small, written: Path) -> None:
    corrupt(written / "daily.parquet", 0, "day", -1, lambda v: EXPLORE_END_MS)
    with pytest.raises(art.ArtifactError, match="sealed span"):
        check_small(small, written)


def test_36_b_a_file_written_without_statistics_is_refused_by_the_third_layer(
    small: Small, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_writer = pq.ParquetWriter

    def no_statistics(*args: Any, **kwargs: Any) -> Any:
        return real_writer(*args, write_statistics=False, **kwargs)

    stub = x1s.CheckSummary(
        lines=0, cells_rebuilt=0, books_rebuilt=0, funding_stride=1, funding_seed=0, funding_cells_checked=0
    )
    with monkeypatch.context() as patch:
        patch.setattr(pq, "ParquetWriter", no_statistics)
        patch.setattr(art, "check_book_artifacts", lambda *args, **kwargs: stub)
        with pytest.raises(art.ArtifactError, match="daily.parquet: a day lies on or after 2025-01-01"):
            write_small(small, tmp_path / "book")
    assert list((tmp_path / "book").iterdir()) == []
    with monkeypatch.context() as patch:
        patch.setattr(pq, "ParquetWriter", no_statistics)
        patch.setattr(art, "check_features", lambda *args, **kwargs: 0)
        with pytest.raises(art.ArtifactError, match="features.parquet: a day lies on or after 2025-01-01"):
            art.write_features(small.prep.scores, small.prep.panel, tmp_path / "features")
    assert list((tmp_path / "features").iterdir()) == []


def test_37_remove_artifacts_removes_every_final_and_partial_name_and_nothing_else(tmp_path: Path) -> None:
    for name in FOUR_FILES:
        (tmp_path / name).write_bytes(b"x")
        (tmp_path / f"{name}{art.PARTIAL_SUFFIX}").write_bytes(b"y")
    (tmp_path / "result.json").write_bytes(b"keep")
    art.remove_artifacts(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["result.json"]
    art.remove_artifacts(tmp_path)  # a name that is not there is skipped
    assert [p.name for p in tmp_path.iterdir()] == ["result.json"]
