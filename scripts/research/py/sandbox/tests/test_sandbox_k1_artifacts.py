"""Tests for the artifacts of the K1 study module (build brief 33f2, section 15.3). SANDBOX, exploration, no claim.

The file builds on the helpers of the core test file (`test_sandbox_k1_study`, imported flat as `kt`): the synthetic
world, the K1 environment, the scored run and the `refused` helper. Every test that scores a world goes through
`kt.make_env` and `kt.scored_env`, so it inherits the core's patched seeds and draw counts. This file has no seed
literal of its own and builds no generator: the seeds are the core file's (4101 to 4108, 4111 to 4113 and 4115, none of
them in `k1_seeds.RESERVED_SEEDS`). No test makes a registered run.

The numbering continues from the core file, whose tests end at T57 (T83 is in the core file, beside the real-run
fixtures that it reuses). Group G holds T58 to T80, Group H holds T81 and T82.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import shutil
import signal
import threading
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_k1_study as kt

from sandbox import EXPLORE_END_MS, book, calibrate_k1, k1_components, k1_seeds, runlog, runner
from sandbox.bars import DAY_MS
from sandbox.studies import k1_combinations as k1
from sandbox.studies import x1_cross_section as x1_study

DAILY_COLUMNS = ("day", "gross", "cost", "funding", "netExFunding", "net", "testedGross", "testedNet", "held")
# The eight limit sentences of section 11.3, copied here so that the test pins the text and not only the constant.
LIMIT_SENTENCES = (
    "Cost: each line charges the average of its cells' own costs and funding. Trades of two cells in opposite "
    "directions in one coin are not netted, so the cost of the combined position is overstated.",
    "Divisor: a cell with no figure stays in the divisor of its family and adds zero. A family with few figures is a "
    "diluted line.",
    "Dependence: a family line is an average of series that its component study already scored. It is not an "
    "independent test of those cells.",
    "Calibration: the calibration design of the K1 study brief (draft 8 and its addendum 1) builds, for each part, "
    "family books of the sizes in the table below. The real families are larger, so the level of the nulls for them is "
    "not calibrated and may be above nominal. This report does not say which parts of that design were registered, "
    "run or passed.",
    "Arms: the two p values of a delay-1 arm are not calibrated. The calibration design computes no null for an arm.",
    "Held: the coins held are the coins whose net weight over the family is not zero. This is not the coverage count "
    "that the scan judges.",
    "Twin: the tested series of a line is the average of its cells' tested series. It is a mixture of stale-score "
    "twins whose lags differ by cell, not one twin.",
    "Funding: the calibration design holds no family book of a real signal to a level line with funding that is not "
    "zero. A small p value of a line does not exclude that its tested mean comes from a persistent funding lean of its "
    "cells.",
)
OLD_COST_START = (
    "Each K1 line charges the fixed-divisor average of its component cells' own costs and funding, as each component "
    "study charged them (the cost model of each module is in its own run log)."
)


@pytest.fixture(scope="module", autouse=True)
def seeds() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        kt.apply_seeds(patch)
        yield


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    k1._STATE.clear()
    yield
    k1._STATE.clear()


def written_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, weights: bool = False, **world_kw: Any
) -> tuple[kt.Env, k1.Rebuilt, k1.ScoredRun, Path]:
    """A K1 environment, its scored run and the run folder `tmp_path / "run"` (not made)."""
    env = kt.make_env(tmp_path, monkeypatch, weights=weights, **world_kw)
    rebuilt, scored = kt.scored_env(env)
    return env, rebuilt, scored, tmp_path / "run"


def read_group(file: pq.ParquetFile, group: int) -> dict[str, np.ndarray]:
    table = file.read_row_group(group)
    return {name: table.column(name).to_numpy() for name in DAILY_COLUMNS if table.column(name).null_count == 0}


def expected_columns(scored: k1.ScoredRun, group: int) -> dict[str, np.ndarray]:
    """The nine columns of a row group as the scored run holds them (the baseline is the last group)."""
    if group == len(scored.lines):
        zeros = np.zeros(len(scored.grid))
        return {
            "day": scored.grid,
            "gross": zeros,
            "cost": zeros,
            "funding": zeros,
            "netExFunding": zeros,
            "net": zeros,
            "held": np.zeros(len(scored.grid), dtype=np.int64),
        }
    one = scored.lines[group]
    line = one.line
    assert line is not None and one.held is not None
    return {
        "day": scored.grid[line.start :],
        "gross": line.gross,
        "cost": line.cost,
        "funding": line.funding,
        "netExFunding": line.net_ex_funding,
        "net": line.net,
        "testedGross": line.tested_gross,
        "testedNet": line.tested_net,
        "held": one.held,
    }


def plan_ids(scored: k1.ScoredRun) -> list[str]:
    return [one.line_id for one in scored.lines] + [k1_seeds.BASELINE_ID]


def section_rows(section: str, table: int = 0) -> list[list[str]]:
    """The data rows of the `table`-th markdown table of a report section, as lists of cell texts."""
    blocks = [block for block in section.split("\n\n") if block.startswith("| ")]
    lines = blocks[table].splitlines()
    return [line[2:-2].split(" | ") for line in lines[2:]]


# Group G: schema, writer, check


def test_58_the_constants_and_the_schema_are_x1_s() -> None:
    assert k1.DAILY_SCHEMA.equals(x1_study.DAILY_SCHEMA)
    assert k1.DAILY_SCHEMA.names == [
        "cell",
        "day",
        "gross",
        "cost",
        "funding",
        "netExFunding",
        "net",
        "testedGross",
        "testedNet",
        "held",
    ]
    assert [field.type for field in k1.DAILY_SCHEMA] == [field.type for field in x1_study.DAILY_SCHEMA]
    assert k1.DAILY_FILE == "daily.parquet" and k1.ARTIFACT_FILES == ("daily.parquet",)
    assert k1.PARTIAL_SUFFIX == ".partial" and k1.PARQUET_COMPRESSION == "zstd"
    assert k1.TERMINATE_CODE == 143 == x1_study.TERMINATE_CODE
    assert issubclass(k1.ArtifactError, k1.StudyError)
    assert issubclass(k1.Terminated, SystemExit)


def test_59_one_write_gives_one_row_group_per_line_and_the_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    report = k1.write_artifacts(scored, run_dir)
    final = run_dir / "daily.parquet"
    assert final.is_file() and not (run_dir / "daily.parquet.partial").exists()
    file = pq.ParquetFile(final)
    groups = len(scored.lines) + 1
    assert file.metadata.num_row_groups == groups
    cell_column = file.schema_arrow.get_field_index("cell")
    keys = [file.metadata.row_group(g).column(cell_column).statistics.min for g in range(groups)]
    assert keys == plan_ids(scored)
    assert file.schema_arrow.metadata[b"mark"] == kt.MARK[b"mark"] == runlog.MARK.encode("utf-8")
    for g in range(groups):
        for c in range(file.metadata.num_columns):
            assert file.metadata.row_group(g).column(c).compression == "ZSTD"
    total = sum(len(one.line.net) for one in scored.lines if one.line is not None) + len(scored.grid)
    assert report.names == ("daily.parquet",)
    assert report.rows == {"daily.parquet": total}
    assert report.file_bytes == {"daily.parquet": final.stat().st_size}
    assert report.check == k1.CheckSummary(lines=groups, rows=total)
    assert report.check.lines == len(scored.lines) + 1


def test_60_the_file_is_the_scored_series_and_the_first_line_is_the_hand_sum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, rebuilt, scored, run_dir = written_run(tmp_path, monkeypatch)
    k1.write_artifacts(scored, run_dir)
    file = pq.ParquetFile(run_dir / "daily.parquet")
    for g in range(len(scored.lines)):
        got = read_group(file, g)
        want = expected_columns(scored, g)
        assert set(got) == set(DAILY_COLUMNS)
        for name in DAILY_COLUMNS:
            assert np.array_equal(got[name], want[name]), (g, name)
        assert np.array_equal(got["day"], rebuilt.grid[scored.lines[g].line.start :])  # type: ignore[union-attr]
    cells = env.world.families["x1"][0].cells
    start, hand = kt.hand_line(env.world, cells)
    first = read_group(file, 0)
    assert scored.lines[0].line_id == env.world.families["x1"][0].line_id(0)
    assert scored.lines[0].line.start == start  # type: ignore[union-attr]
    for name in ("gross", "cost", "funding", "net"):
        assert np.allclose(first[name], hand[name], rtol=0, atol=1e-12), name
    assert np.allclose(first["netExFunding"], hand["gross"] - hand["cost"], rtol=0, atol=1e-12)
    assert np.allclose(first["testedGross"], hand["gross"], rtol=0, atol=1e-12)
    assert np.allclose(first["testedNet"], hand["gross"] - hand["cost"], rtol=0, atol=1e-12)


def test_60b_a_line_that_starts_after_the_first_day_is_written_from_its_start_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every line of the default world starts on the first day of the grid, so the slice of a later start is pinned
    # here: each cell of a family starts on day 3, 5 or 9, so every line and every arm starts on day 3.
    _, rebuilt, scored, run_dir = written_run(tmp_path, monkeypatch, starts=(3, 5, 9))
    k1.write_artifacts(scored, run_dir)
    file = pq.ParquetFile(run_dir / "daily.parquet")
    for g, one in enumerate(scored.lines):
        assert one.line is not None and one.line.start == 3, one.line_id
        got, want = read_group(file, g), expected_columns(scored, g)
        assert np.array_equal(got["day"], rebuilt.grid[3:]), one.line_id
        for name in DAILY_COLUMNS:
            assert np.array_equal(got[name], want[name]), (one.line_id, name)
    rows = section_rows(k1._lines_section(scored))
    later = str(np.datetime64(int(rebuilt.grid[3]), "ms").astype("datetime64[D]"))
    first = str(np.datetime64(int(rebuilt.grid[0]), "ms").astype("datetime64[D]"))
    assert len(rows) == len(scored.lines) + 1
    assert all(row[4] == later for row in rows[:-1]) and rows[-1][4] == first


def test_60c_the_tested_columns_hold_the_tested_series_and_not_the_untested_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # In the world the tested series equal the untested ones, so T60 cannot tell testedGross from gross.
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    line = scored.lines[1].line
    assert line is not None and line.tested_gross is not None and line.tested_net is not None
    tested_gross, tested_net = line.tested_gross + 0.5, line.tested_net - 0.25
    k1.write_artifacts(_replace_series(scored, 1, tested_gross=tested_gross, tested_net=tested_net), run_dir)
    got = read_group(pq.ParquetFile(run_dir / "daily.parquet"), 1)
    assert np.array_equal(got["testedGross"], tested_gross) and np.array_equal(got["testedNet"], tested_net)
    assert not np.array_equal(got["testedGross"], got["gross"])
    assert not np.array_equal(got["testedNet"], got["netExFunding"])


def test_61_the_day_statistics_are_on_and_the_writer_is_called_plainly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    real_writer = pq.ParquetWriter

    class Recording(real_writer):  # type: ignore[valid-type, misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            calls.append(("init", args, kwargs))
            super().__init__(*args, **kwargs)

        def write_table(self, *args: Any, **kwargs: Any) -> Any:
            calls.append(("write", args, kwargs))
            return super().write_table(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pq, "ParquetWriter", Recording)
        k1.write_artifacts(scored, run_dir)
    groups = len(scored.lines) + 1
    inits = [call for call in calls if call[0] == "init"]
    writes = [call for call in calls if call[0] == "write"]
    assert len(inits) == 1 and len(writes) == groups
    assert inits[0][2] == {"compression": "zstd"}
    assert all(len(args) == 1 and not kwargs for _, args, kwargs in writes)
    file = pq.ParquetFile(run_dir / "daily.parquet")
    day = file.schema_arrow.get_field_index("day")
    for g in range(groups):
        days = expected_columns(scored, g)["day"]
        stats = file.metadata.row_group(g).column(day).statistics
        assert stats is not None and stats.has_min_max
        assert int(stats.min) == int(days[0]) and int(stats.max) == int(days[-1])


def test_62_an_arm_starts_on_the_day_of_its_line_with_zeros_before_its_cells(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, rebuilt, scored, run_dir = written_run(tmp_path, monkeypatch, starts=kt.STARTS)
    k1.write_artifacts(scored, run_dir)
    file = pq.ParquetFile(run_dir / "daily.parquet")
    line, arm = scored.lines[0], scored.lines[1]
    assert line.line is not None and arm.line is not None and arm.delay == 1
    first, second = read_group(file, 0), read_group(file, 1)
    assert int(second["day"][0]) == int(rebuilt.grid[line.line.start]) and len(second["day"]) == len(first["day"])
    cells = env.world.families["x1"][0].cells
    start, hand = kt.hand_line(env.world, cells, delay=1)
    assert start == line.line.start == 0
    for name in ("gross", "cost", "funding", "net"):
        assert np.allclose(second[name], hand[name], rtol=0, atol=1e-12), name
    # The first arm cell starts one day after the first line cell, so the rows before it are zeros.
    before = min(env.world.starts[cell] for cell in cells) + 1 - start
    assert before >= 1
    for name in ("gross", "cost", "funding", "netExFunding", "net", "testedGross", "testedNet"):
        assert np.all(second[name][:before] == 0.0), name
    assert not np.all(second["gross"][before : before + 3] == 0.0)


def test_63_the_baseline_group_is_flat_with_null_tested_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, rebuilt, scored, run_dir = written_run(tmp_path, monkeypatch)
    k1.write_artifacts(scored, run_dir)
    file = pq.ParquetFile(run_dir / "daily.parquet")
    last = file.metadata.num_row_groups - 1
    table = file.read_row_group(last)
    assert set(table.column("cell").to_pylist()) == {k1_seeds.BASELINE_ID}
    assert np.array_equal(table.column("day").to_numpy(), rebuilt.grid)
    for name in ("gross", "cost", "funding", "netExFunding", "net"):
        values = table.column(name).to_numpy()
        assert len(values) == len(rebuilt.grid) and np.all(values == 0.0), name
    held = table.column("held").to_numpy()
    assert len(held) == len(rebuilt.grid) and np.all(held == 0)
    for name in ("testedGross", "testedNet"):
        assert table.column(name).null_count == len(rebuilt.grid), name


def _replace_line(scored: k1.ScoredRun, index: int, **fields: Any) -> k1.ScoredRun:
    lines = list(scored.lines)
    lines[index] = dataclasses.replace(lines[index], **fields)
    return dataclasses.replace(scored, lines=tuple(lines))


def _replace_series(scored: k1.ScoredRun, index: int, **fields: Any) -> k1.ScoredRun:
    line = scored.lines[index].line
    assert line is not None
    return _replace_line(scored, index, line=dataclasses.replace(line, **fields))


SERIES_ATTRS = {
    "gross": "gross",
    "cost": "cost",
    "funding": "funding",
    "netExFunding": "net_ex_funding",
    "net": "net",
    "testedGross": "tested_gross",
    "testedNet": "tested_net",
}


def _nan_in(scored: k1.ScoredRun, attr: str) -> k1.ScoredRun:
    line = scored.lines[0].line
    assert line is not None
    values = getattr(line, attr).copy()
    values[0] = np.nan
    return _replace_series(scored, 0, **{attr: values})


def refusal_cases(scored: k1.ScoredRun) -> dict[str, tuple[k1.ScoredRun, str]]:
    """One bad scored run and the regular expression of its message for each row R1 to R14 of section 8 (R2, R10 and
    R13 have two cases, R14 one for each series column)."""
    first = scored.lines[0]
    line = first.line
    assert line is not None and first.held is not None
    wid = re.escape(first.line_id)
    grid = scored.grid
    negative = first.held.copy()
    negative[0] = -1
    large = first.held.copy()
    large[0] = 2**31
    gap = grid.copy()
    gap[3:] += DAY_MS
    on_end = grid + (EXPLORE_END_MS - int(grid[-1]))
    cases: dict[str, tuple[k1.ScoredRun, str]] = {
        "R1": (dataclasses.replace(scored, lines=()), "^scored run holds no line$"),
        "R2a": (
            dataclasses.replace(scored, grid=grid.astype(np.int32)),
            "^the grid must be a non-empty one-dimensional int64 array of consecutive days$",
        ),
        "R2b": (
            dataclasses.replace(scored, grid=gap),
            "^the grid must be a non-empty one-dimensional int64 array of consecutive days$",
        ),
        "R3": (
            dataclasses.replace(scored, grid=on_end),
            "^the grid holds a day on or after the end of exploration, the sealed span is not written$",
        ),
        "R4": (
            dataclasses.replace(scored, baseline=k1.ScoredBaseline("k1-baseline-other", grid.copy())),
            "^the baseline id differs from the declared baseline id$",
        ),
        "R5": (
            dataclasses.replace(scored, baseline=k1.ScoredBaseline(k1_seeds.BASELINE_ID, grid + DAY_MS)),
            "^the baseline days differ from the grid$",
        ),
        "R6": (
            dataclasses.replace(scored, lines=(first, first)),
            f"^line id appears twice: {wid}$",
        ),
        "R7": (_replace_line(scored, 0, line=None, figures=None), f"^{wid}: the line has no series$"),
        "R8": (_replace_line(scored, 0, held=None), f"^{wid}: the line has no held counts$"),
        "R9": (_replace_series(scored, 0, tested_gross=None), f"^{wid}: the line has no tested series$"),
        "R10a": (
            _replace_series(scored, 0, start=True),
            f"^{wid}: the line start must be a plain int inside the grid$",
        ),
        "R10b": (
            _replace_series(scored, 0, start=len(grid)),
            f"^{wid}: the line start must be a plain int inside the grid$",
        ),
        "R11": (
            _replace_series(scored, 0, gross=line.gross[:-1]),
            f"^{wid}: a series must hold one value per day of the line$",
        ),
        "R12": (
            _replace_line(scored, 0, held=first.held.astype(np.float64)),
            f"^{wid}: held must be an integer array with one count per day of the line$",
        ),
        "R13a": (_replace_line(scored, 0, held=negative), f"^{wid}: held holds a count that is negative or too large$"),
        "R13b": (_replace_line(scored, 0, held=large), f"^{wid}: held holds a count that is negative or too large$"),
        "R6b": (
            _replace_line(scored, 0, line_id=k1_seeds.BASELINE_ID),
            f"^line id appears twice: {re.escape(k1_seeds.BASELINE_ID)}$",
        ),
        "R9b": (_replace_series(scored, 0, tested_net=None), f"^{wid}: the line has no tested series$"),
        "R11b": (
            _replace_series(scored, 0, gross=line.gross.astype(np.float32)),
            f"^{wid}: a series must hold one value per day of the line$",
        ),
        "R12b": (
            _replace_line(scored, 0, held=first.held[:-1]),
            f"^{wid}: held must be an integer array with one count per day of the line$",
        ),
    }
    for name, attr in SERIES_ATTRS.items():
        cases[f"R14-{name}"] = (_nan_in(scored, attr), f"^{wid}: column {name} holds a value that is not finite$")
    return cases


REFUSAL_IDS = (
    "R1 R2a R2b R3 R4 R5 R6 R6b R7 R8 R9 R9b R10a R10b R11 R11b R12 R12b R13a R13b "
    "R14-gross R14-cost R14-funding R14-netExFunding R14-net R14-testedGross R14-testedNet"
).split()


@pytest.mark.parametrize("case", REFUSAL_IDS)
def test_64_the_writer_refuses_a_scored_run_that_cannot_be_written_and_touches_nothing(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    bad, message = refusal_cases(scored)[case]
    kt.refused(k1.write_artifacts, bad, run_dir, root=tmp_path, match=message, error=k1.ArtifactError)
    assert not run_dir.exists()


def test_64b_an_existing_artifact_or_partial_is_refused_and_left_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, scored, _ = written_run(tmp_path, monkeypatch)
    final_dir, partial_dir = tmp_path / "with-final", tmp_path / "with-partial"
    final_dir.mkdir()
    partial_dir.mkdir()
    (final_dir / "daily.parquet").write_bytes(b"x")
    (partial_dir / "daily.parquet.partial").write_bytes(b"x")
    kt.refused(
        k1.write_artifacts,
        scored,
        final_dir,
        root=tmp_path,
        match=r"^daily\.parquet exists already: the artifacts are written once$",
        error=k1.ArtifactError,
    )
    assert (final_dir / "daily.parquet").read_bytes() == b"x"
    assert not (final_dir / "daily.parquet.partial").exists()
    kt.refused(
        k1.write_artifacts,
        scored,
        partial_dir,
        root=tmp_path,
        match=r"^daily\.parquet\.partial exists already: the artifacts are written once$",
        error=k1.ArtifactError,
    )
    assert (partial_dir / "daily.parquet.partial").read_bytes() == b"x"
    assert not (partial_dir / "daily.parquet").exists()


def test_64c_the_allowed_side_of_r3_r10_and_r13_is_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, scored, _ = written_run(tmp_path, monkeypatch)
    # R3: a grid whose last day closes exactly at the end of exploration is written.
    grid = scored.grid + (EXPLORE_END_MS - DAY_MS - int(scored.grid[-1]))
    at_end = dataclasses.replace(scored, grid=grid, baseline=k1.ScoredBaseline(k1_seeds.BASELINE_ID, grid.copy()))
    k1.write_artifacts(at_end, tmp_path / "at-end")
    baseline = pq.ParquetFile(tmp_path / "at-end" / "daily.parquet").read_row_group(len(scored.lines))
    assert int(baseline.column("day").to_numpy()[-1]) + DAY_MS == EXPLORE_END_MS
    # R10 and R13: a line that starts on the last day of the grid and holds the largest count an int32 holds.
    first = scored.lines[0]
    assert first.line is not None and first.held is not None and first.line.start == 0
    end = len(scored.grid) - 1
    series = {attr: getattr(first.line, attr)[end:] for attr in SERIES_ATTRS.values()}
    top = first.held[end:].copy()
    top[0] = 2**31 - 1
    last = _replace_line(_replace_series(scored, 0, start=end, **series), 0, held=top)
    k1.write_artifacts(last, tmp_path / "last-day")
    got = read_group(pq.ParquetFile(tmp_path / "last-day" / "daily.parquet"), 0)
    assert got["day"].tolist() == [int(scored.grid[-1])] and got["held"].tolist() == [2**31 - 1]


def test_65_a_failure_of_any_kind_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, scored, _ = written_run(tmp_path, monkeypatch)

    def raise_runtime(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the check failed")

    def raise_interrupt(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    def raise_os(*args: Any, **kwargs: Any) -> Any:
        raise OSError("the rename failed")

    real_rename = Path.rename

    def rename_then_fail(self: Path, target: Any) -> Any:
        real_rename(self, target)
        raise OSError("the rename failed after the move")

    cases: list[tuple[str, Callable[[pytest.MonkeyPatch], None], type[BaseException]]] = [
        ("check", lambda patch: patch.setattr(k1, "check_artifacts", raise_runtime), RuntimeError),
        ("interrupt", lambda patch: patch.setattr(k1, "check_artifacts", raise_interrupt), KeyboardInterrupt),
        ("rename", lambda patch: patch.setattr(Path, "rename", raise_os), OSError),
        ("moved", lambda patch: patch.setattr(Path, "rename", rename_then_fail), OSError),
    ]
    for name, patcher, error in cases:
        run_dir = tmp_path / f"run-{name}"
        with monkeypatch.context() as patch:
            patcher(patch)
            with pytest.raises(error):
                k1.write_artifacts(scored, run_dir)
        assert not (run_dir / "daily.parquet").exists(), name
        assert not (run_dir / "daily.parquet.partial").exists(), name


def test_66_keep_false_measures_the_size_and_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    report = k1.write_artifacts(scored, run_dir, keep=False)
    assert report.file_bytes["daily.parquet"] > 0
    assert not (run_dir / "daily.parquet").exists()
    assert not (run_dir / "daily.parquet.partial").exists()


def rewrite_file(
    path: Path,
    edit: Callable[[int, pa.Table], pa.Table | None],
    *,
    metadata: dict[bytes, bytes] | None = kt.MARK,
    statistics: bool | list[str] = True,
) -> None:
    """Rewrite a written file after `edit(group, table)` of every row group (None drops the group). The schema is the
    one of the first edited table with its metadata removed, so an edit that changes a type changes it in every
    group."""
    file = pq.ParquetFile(path)
    tables: list[pa.Table] = []
    for g in range(file.metadata.num_row_groups):
        table = edit(g, file.read_row_group(g))
        if table is not None:
            tables.append(table)
    schema = tables[0].schema.remove_metadata()
    if metadata is not None:
        schema = schema.with_metadata(metadata)
    temp = path.with_name(path.name + ".rewrite")
    with pq.ParquetWriter(temp, schema, compression="zstd", write_statistics=statistics) as writer:
        for table in tables:
            writer.write_table(table)
    temp.replace(path)


def _set(table: pa.Table, name: str, values: Any, *, mask: Any = None) -> pa.Table:
    field = table.schema.field(name)
    return table.set_column(table.schema.get_field_index(name), name, pa.array(values, field.type, mask=mask))


def _bump(table: pa.Table, name: str) -> pa.Table:
    values = table.column(name).to_numpy().copy()
    values[0] = values[0] + (1 if name in ("day", "held") else 0.25)
    return _set(table, name, values)


def test_67_the_check_refuses_a_file_that_is_not_the_scored_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    base = tmp_path / "base"
    base.mkdir()
    k1.write_artifacts(scored, base)
    good = base / "daily.parquet"
    last = len(scored.lines)
    first_id, baseline_id = scored.lines[0].line_id, k1_seeds.BASELINE_ID
    second_id = scored.lines[1].line_id

    def refuses(label: str, path: Path, message: str, against: k1.ScoredRun = scored) -> None:
        with pytest.raises(k1.ArtifactError) as info:
            k1.check_artifacts(against, path)
        text = str(info.value)
        kt.check_plain(text, tmp_path)
        assert re.search(message, text) is not None, (label, text)

    def fresh(label: str) -> Path:
        # The message starts with the file name, so every case file is named `daily.parquet` in a folder of its own.
        folder = tmp_path / f"case-{label}"
        folder.mkdir()
        path = folder / "daily.parquet"
        shutil.copy(good, path)
        return path

    assert k1.check_artifacts(scored, good).lines == last + 1
    prefix = r"^daily\.parquet: "

    # C1: one column cast to float32 in every group
    path = fresh("c1")
    narrow = pa.schema([pa.field(f.name, pa.float32() if f.name == "gross" else f.type) for f in k1.DAILY_SCHEMA])
    rewrite_file(path, lambda g, t: t.cast(narrow))
    refuses("C1", path, prefix + "the schema differs from the declared one$")

    # C2: no mark, another mark
    path = fresh("c2a")
    rewrite_file(path, lambda g, t: t, metadata=None)
    refuses("C2a", path, prefix + "the mark is missing or differs$")
    path = fresh("c2b")
    rewrite_file(path, lambda g, t: t, metadata={b"mark": b"other"})
    refuses("C2b", path, prefix + "the mark is missing or differs$")

    # C3: two groups swapped (their ids), one group dropped
    def swap(g: int, t: pa.Table) -> pa.Table:
        other = {0: second_id, 1: first_id}.get(g)
        return t if other is None else _set(t, "cell", [other] * t.num_rows)

    path = fresh("c3a")
    rewrite_file(path, swap)
    refuses("C3a", path, prefix + "the row groups differ from the scored lines in number or order$")
    path = fresh("c3b")
    rewrite_file(path, lambda g, t: None if g == 0 else t)
    refuses("C3b", path, prefix + "the row groups differ from the scored lines in number or order$")

    # C4: a group sliced short
    path = fresh("c4")
    rewrite_file(path, lambda g, t: t.slice(0, t.num_rows - 1) if g == 0 else t)
    refuses("C4", path, prefix + re.escape(first_id) + ": the row count differs$")

    # C5: one value of each of the nine columns changed in one line group
    for name in DAILY_COLUMNS:
        path = fresh(f"c5-{name}")
        rewrite_file(path, lambda g, t, name=name: _bump(t, name) if g == 0 else t)
        refuses(f"C5-{name}", path, prefix + re.escape(first_id) + f": column {name} differs from the scored value$")

    # C6: no statistics for the day column (the key column keeps its statistics, so that C3 can still read the groups)
    path = fresh("c6")
    rewrite_file(path, lambda g, t: t, statistics=["cell"])
    refuses("C6", path, prefix + re.escape(first_id) + ": the day statistics are missing or differ$")

    # C7: a null in a line's tested column, a value in the baseline's
    for name in ("testedGross", "testedNet"):
        path = fresh(f"c7a-{name}")

        def with_null(g: int, t: pa.Table, name: str = name) -> pa.Table:
            if g != 0:
                return t
            mask = np.zeros(t.num_rows, dtype=bool)
            mask[0] = True
            return _set(t, name, t.column(name).to_numpy(), mask=mask)

        rewrite_file(path, with_null)
        refuses(
            f"C7a-{name}", path, prefix + re.escape(first_id) + ": the tested columns hold nulls where they must not$"
        )
    path = fresh("c7b")
    rewrite_file(
        path,
        lambda g, t: _set(t, "testedGross", np.zeros(t.num_rows)) if g == last else t,
    )
    refuses("C7b", path, prefix + re.escape(baseline_id) + ": the tested columns must hold only nulls$")

    # C8: a net that breaks the identity by 1e-9, with the same change in the in-memory run so that C5 passes
    path = fresh("c8")
    line = scored.lines[0].line
    assert line is not None
    changed = line.net.copy()
    changed[0] = changed[0] + 1e-9

    def tie(g: int, t: pa.Table) -> pa.Table:
        return _set(t, "net", changed) if g == 0 else t

    rewrite_file(path, tie)
    refuses(
        "C8",
        path,
        prefix + re.escape(first_id) + ": the series do not tie to each other within the tolerance$",
        against=_replace_series(scored, 0, net=changed),
    )

    # C8 on the other identity: netExFunding off by 1e-9, in the file and in memory
    path = fresh("c8-ex")
    changed_ex = line.net_ex_funding.copy()
    changed_ex[0] = changed_ex[0] + 1e-9
    rewrite_file(path, lambda g, t: _set(t, "netExFunding", changed_ex) if g == 0 else t)
    refuses(
        "C8-ex",
        path,
        prefix + re.escape(first_id) + ": the series do not tie to each other within the tolerance$",
        against=_replace_series(scored, 0, net_ex_funding=changed_ex),
    )

    # C8 at the tolerance: ten times it is refused, half of it passes
    tol = k1.k1_rules.TOL
    for label, step, passes in (("c8-near", 10 * tol, False), ("c8-under", tol / 2, True)):
        path = fresh(label)
        moved = line.net.copy()
        moved[0] = moved[0] + step
        rewrite_file(path, lambda g, t, moved=moved: _set(t, "net", moved) if g == 0 else t)
        against = _replace_series(scored, 0, net=moved)
        if passes:
            assert k1.check_artifacts(against, path).lines == last + 1, label
        else:
            message = prefix + re.escape(first_id) + ": the series do not tie to each other within the tolerance$"
            refuses(label, path, message, against=against)

    # A file that is not parquet at all
    path = fresh("unreadable")
    path.write_bytes(b"x")
    refuses("unreadable", path, prefix + "the file cannot be read$")


def test_68_a_series_that_breaks_the_identity_is_refused_on_the_writer_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    line = scored.lines[0].line
    assert line is not None
    changed = line.net.copy()
    changed[0] = changed[0] + 1e-9
    bad = _replace_series(scored, 0, net=changed)
    kt.refused(
        k1.write_artifacts,
        bad,
        run_dir,
        root=tmp_path,
        match=r"^daily\.parquet: " + re.escape(scored.lines[0].line_id) + ": the series do not tie to each other",
        error=k1.ArtifactError,
    )
    assert not (run_dir / "daily.parquet").exists() and not (run_dir / "daily.parquet.partial").exists()


def _snapshot(scored: k1.ScoredRun) -> list[tuple[bytes, bool]]:
    arrays: list[np.ndarray] = [scored.grid, scored.baseline.days]
    for one in scored.lines:
        assert one.line is not None and one.held is not None
        line = one.line
        arrays += [
            line.gross,
            line.cost,
            line.funding,
            line.net_ex_funding,
            line.net,
            line.tested_gross,  # type: ignore[list-item]
            line.tested_funding,  # type: ignore[list-item]
            line.tested_net,  # type: ignore[list-item]
            one.held,
        ]
    return [(array.tobytes(), bool(array.flags.writeable)) for array in arrays]


def test_69_the_writer_and_the_check_change_no_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    before = _snapshot(scored)
    k1.write_artifacts(scored, run_dir)
    assert _snapshot(scored) == before
    k1.check_artifacts(scored, run_dir / "daily.parquet")
    assert _snapshot(scored) == before


@pytest.fixture
def sigterm_guard() -> Iterator[None]:
    """A Python handler for SIGTERM for the life of one test. A signal that no wrapper turns into `Terminated`
    raises a RuntimeError here instead of ending the test process, and a wrapper that restores the default action
    instead of the previous handler is seen by (a)."""
    original = signal.getsignal(signal.SIGTERM)

    def fallback(signum: int, frame: Any) -> None:
        raise RuntimeError("SIGTERM reached the fallback handler of the test")

    signal.signal(signal.SIGTERM, fallback)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL if original is None else original)


@pytest.mark.usefixtures("sigterm_guard")
def test_70_a_sigterm_ends_the_run_as_terminated_and_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def term(*args: Any, **kwargs: Any) -> Any:
        signal.raise_signal(signal.SIGTERM)

    # (a) the wrapper turns the signal into `Terminated` and restores the old handler
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(k1.Terminated) as info:
        with k1._sigterm_raises():
            signal.raise_signal(signal.SIGTERM)
    assert info.value.code == 143
    assert signal.getsignal(signal.SIGTERM) is before

    # (b) outside the main thread the handler is left alone and the block runs
    seen: list[bool] = []

    def in_thread() -> None:
        outer = signal.getsignal(signal.SIGTERM)
        with k1._sigterm_raises():
            seen.append(signal.getsignal(signal.SIGTERM) is outer)
        seen.append(True)

    thread = threading.Thread(target=in_thread)
    thread.start()
    thread.join()
    assert seen == [True, True]

    # (c) a SIGTERM inside the writer unwinds through it and removes its files
    _, _, scored, run_dir = written_run(tmp_path, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(k1, "check_artifacts", term)
        with pytest.raises(k1.Terminated), k1._sigterm_raises():
            k1.write_artifacts(scored, run_dir)
    assert not (run_dir / "daily.parquet").exists() and not (run_dir / "daily.parquet.partial").exists()

    # (d) through the runner: the exit code is 143, every row of the log for the run is not ok, no file is left
    folder = tmp_path / "runner"
    folder.mkdir()
    env = kt.make_env(folder, monkeypatch)
    monkeypatch.setattr(k1, "score_run", term)
    revision = folder / "REVISION"
    revision.write_text(kt.COMMIT + "\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        runner.run_study(
            k1,
            k1.LOGGED_NAME,
            env.config,
            env.out,
            revision_file=revision,
            now=lambda: datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
        )
    assert exit_info.value.code == 143
    rows = [json.loads(line) for line in (env.out / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    rows = [row for row in rows if row["study"] == k1.LOGGED_NAME]
    assert rows and all(row["status"] != "ok" for row in rows)
    for run_folder in (env.out / "runs" / k1.LOGGED_NAME).iterdir():
        assert not (run_folder / "daily.parquet").exists() and not (run_folder / "daily.parquet.partial").exists()


def test_71_the_sections_are_built_before_the_write_and_a_failure_before_it_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = kt.make_env(tmp_path, monkeypatch)
    order: list[str] = []
    names = ("_declaration_section", "_lines_section", "_limits_section", "write_artifacts", "_artifact_section")

    def recording(patch: pytest.MonkeyPatch, name: str) -> None:
        real = getattr(k1, name)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            order.append(name)
            return real(*args, **kwargs)

        patch.setattr(k1, name, wrapper)

    planned = k1.plan(env.context)
    with monkeypatch.context() as patch:
        for name in names:
            recording(patch, name)
        output = k1.run(env.context, planned)
    assert order == list(names)
    assert len(output.sections) == 4 and (env.context.run_dir / "daily.parquet").is_file()
    other = tmp_path / "other"
    other.mkdir()
    env = kt.make_env(other, monkeypatch)

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the lines section failed")

    planned = k1.plan(env.context)
    with monkeypatch.context() as patch:
        patch.setattr(k1, "_lines_section", fail)
        with pytest.raises(RuntimeError):
            k1.run(env.context, planned)
    assert not (env.context.run_dir / "daily.parquet").exists()
    assert not (env.context.run_dir / "daily.parquet.partial").exists()


def test_72_the_report_holds_the_declared_counts_and_nothing_the_scan_judges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The world with weights: the held counts change over the days, so first, last and mean are told apart.
    env = kt.make_env(tmp_path, monkeypatch, weights=True)
    rebuilt, scored = kt.scored_env(env)
    planned = k1.plan(env.context)
    output = k1.run(env.context, planned)
    assert output.header == list(k1.HEADER_LINES)
    sections = output.sections
    assert [section.split("\n", 1)[0] for section in sections] == [
        "## Declaration",
        "## Lines",
        "## Limits",
        "## Artifacts",
    ]
    # The Lines table: one row per line, arm and the baseline, each the formatted in-memory values.
    rows = section_rows(sections[1])
    assert len(rows) == len(scored.lines) + 1
    for row, one in zip(rows, scored.lines, strict=False):
        line = one.line
        assert line is not None and one.held is not None
        values = [
            one.line_id,
            one.delay,
            line.n,
            line.with_figure,
            str(np.datetime64(int(rebuilt.grid[line.start]), "ms").astype("datetime64[D]")),
            len(line.net),
            int(one.held[0]),
            int(one.held[-1]),
            float(np.mean(one.held)),
            float(np.sum(line.net_ex_funding)),
        ]
        assert row == [value if isinstance(value, str) else k1._fmt(value) for value in values], one.line_id
    first_day = str(np.datetime64(int(rebuilt.grid[0]), "ms").astype("datetime64[D]"))
    assert rows[-1] == [
        k1_seeds.BASELINE_ID,
        "n/a",
        "n/a",
        "n/a",
        first_day,
        str(len(rebuilt.grid)),
        "0",
        "0",
        "0",
        "0",
    ]
    # The counts of the declaration table and the component-run table.
    counts = env.document["counts"]
    declared = {key: value for key, value in section_rows(sections[0], 0)}
    assert declared["families"] == str(counts["f"])
    assert declared["delay-0 lines"] == str(counts["delay0Lines"])
    assert declared["delay-1 arms"] == str(counts["armLines"])
    assert declared["baselines"] == str(counts["baselines"])
    assert declared["charged"] == str(counts["charged"])
    assert declared["held planned count"] == str(counts["planned"])
    assert declared["declaration hash"] == env.declaration_hash
    assert declared["code digest"] == env.document["codeDigest"]
    assert declared["modules in"] == "x1, c1m" and declared["kept XS2 signals"] == "n/a"
    runs = {row[0]: row[1:] for row in section_rows(sections[0], 1)}
    assert list(runs) == ["x1", "c1m"]
    for module, (lines, cells, figures) in runs.items():
        mine = [one.line for one in scored.lines if one.module == module and one.delay == 0 and one.line is not None]
        assert lines == str(len(mine))
        assert cells == str(sum(line.n for line in mine)) and figures == str(sum(line.with_figure for line in mine))
    assert declared["module seed"] == str(k1_seeds.MODULE_SEED) != str(k1_seeds.SIGN_SEED)
    assert declared["sign seed"] == str(k1_seeds.SIGN_SEED)
    assert declared["bootstrap resamples"] == str(kt.x1_declaration.NULL_RESAMPLES) == str(kt.DRAWS)
    assert declared["sign draws"] == str(kt.x1_declaration.SIGN_DRAWS) == str(kt.DRAWS)
    assert declared["null mean block"] == repr(kt.x1_declaration.NULL_MEAN_BLOCK)
    assert declared["days"] == str(len(rebuilt.grid)) == str(kt.N_DAYS)
    assert declared["first day"] == first_day
    assert declared["last day"] == str(np.datetime64(int(rebuilt.grid[-1]), "ms").astype("datetime64[D]"))
    daily = env.context.run_dir / "daily.parquet"
    total = sum(len(one.line.net) for one in scored.lines if one.line is not None) + len(rebuilt.grid)
    assert section_rows(sections[3]) == [["daily.parquet", str(total), str(daily.stat().st_size)]]
    # Cells declared and cells with a figure are equal in the world, so one line is thinned here.
    line0 = scored.lines[0].line
    assert line0 is not None and scored.lines[0].module == "x1" and scored.lines[0].delay == 0
    assert line0.with_figure > 2
    thinner = _replace_series(scored, 0, with_figure=2)
    thin = {row[0]: row[1:] for row in section_rows(k1._declaration_section(rebuilt, thinner), 1)}
    assert thin["x1"] == [runs["x1"][0], runs["x1"][1], str(int(runs["x1"][2]) - line0.with_figure + 2)]
    assert section_rows(k1._lines_section(thinner))[0][2:4] == [str(line0.n), "2"]
    # Nothing the lead keeps to itself, no path, no hash but the two of the declaration.
    text = "\n".join(sections)
    allowed = {env.declaration_hash, kt.CODE_DIGEST, env.document["codeDigest"]}
    assert set(re.findall(r"[0-9a-f]{64}", text)) <= allowed
    # "n/a" is the one place where the text holds a slash, a path would hold others.
    assert str(tmp_path) not in text and "/" not in text.replace("n/a", "")
    for word in ("qualif", "status", "eligib", "nominat", "extra"):
        assert word not in text.lower(), word
    assert "read back" in sections[3] and "rebuilt" in sections[3]
    # A scored line with no held counts, and a declaration with no counts, are refused with one plain line.
    broken = dataclasses.replace(scored, lines=(dataclasses.replace(scored.lines[0], held=None),))
    kt.refused(k1._lines_section, broken, root=tmp_path, match="the line has no series$")
    bare = dataclasses.replace(
        rebuilt, document={key: value for key, value in rebuilt.document.items() if key != "counts"}
    )
    kt.refused(k1._declaration_section, bare, scored, root=tmp_path, match="^declaration document is malformed$")


def test_73_the_limits_are_the_eight_sentences_and_the_table_of_calibrated_sizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert k1._LIMIT_SENTENCES == LIMIT_SENTENCES and len(LIMIT_SENTENCES) == 8
    assert k1._CALIBRATED_SIZES == {"x1": "13 and 8", "c1m": "5 and 8", "xs2": "4 and 8"}
    for module, key in (("x1", "x1"), ("c1m", "c1m-A"), ("xs2", "xs2")):
        numbers = {int(number) for number in re.findall(r"\d+", k1._CALIBRATED_SIZES[module])}
        assert numbers == set(calibrate_k1._EXPECTED_N[key]), module
    for kept, modules in (((), ["x1", "c1m"]), (kt.KEPT_TWO, ["x1", "c1m", "xs2"])):
        folder = tmp_path / f"kept-{len(kept)}"
        folder.mkdir()
        env, _, scored, _ = written_run(folder, monkeypatch, kept=kept)
        section = k1._limits_section(scored)
        assert section.startswith("## Limits\n\n")
        for sentence in LIMIT_SENTENCES:
            assert sentence in section
        rows = section_rows(section)
        assert [row[0] for row in rows] == modules
        for row in rows:
            families = sum(1 for one in scored.lines if one.module == row[0] and one.delay == 0)
            assert row[1] == k1._CALIBRATED_SIZES[row[0]] and row[2] == str(families)
            assert row[3] == row[4] == str(len(env.world.families[row[0]][0].cells))
    # Every family of the world has the same size, so one line is widened here.
    assert scored.lines[0].module == "x1"
    x1_row = section_rows(k1._limits_section(_replace_series(scored, 0, n=5)))[0]
    assert x1_row[0] == "x1" and x1_row[3:] == [str(len(env.world.families["x1"][0].cells)), "5"]


def test_74_the_cost_text_says_that_opposite_trades_are_not_netted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "not netted" in k1.cost_text() and k1.cost_text().startswith(OLD_COST_START)
    record, output, _ = kt.run_end_to_end(tmp_path, monkeypatch)
    report = (record.run_dir / "report.md").read_text(encoding="utf-8")
    assert report.count(k1.cost_text()) == len(output.results)


def test_75_two_runs_give_equal_files_and_equal_sections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # If the bytes differ and the columns are equal, report it and do not loosen this test (section 19 item 4).
    kept = []
    for tag in ("first", "second"):
        folder = tmp_path / tag
        folder.mkdir()
        record, output, _ = kt.run_end_to_end(folder, monkeypatch)
        kept.append((record.run_dir / "daily.parquet", output))
    (left, left_output), (right, right_output) = kept
    assert hashlib.sha256(left.read_bytes()).hexdigest() == hashlib.sha256(right.read_bytes()).hexdigest()
    assert left.read_bytes() == right.read_bytes()
    assert left_output.sections == right_output.sections


def test_76_the_runner_hashes_the_one_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record, _, _ = kt.run_end_to_end(tmp_path, monkeypatch)
    path = record.run_dir / "daily.parquet"
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    payload = json.loads((record.run_dir / "result.json").read_text(encoding="utf-8"))
    assert payload["artifacts"] == [{"path": "daily.parquet", "sha256": sha, "bytes": path.stat().st_size}]
    assert sha in (record.run_dir / "report.md").read_text(encoding="utf-8")


def test_77_a_failure_after_the_write_leaves_the_artifact_in_the_run_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The documented limit of section 12: the runner never deletes artifacts, so a folder of a failed run is not clean.
    env = kt.make_env(tmp_path, monkeypatch)

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the report failed")

    monkeypatch.setattr(runner, "_render_report", fail)
    revision = tmp_path / "REVISION"
    revision.write_text(kt.COMMIT + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        runner.run_study(
            k1,
            k1.LOGGED_NAME,
            env.config,
            env.out,
            revision_file=revision,
            now=lambda: datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
        )
    (folder,) = list((env.out / "runs" / k1.LOGGED_NAME).iterdir())
    assert (folder / "daily.parquet").is_file() and not (folder / "daily.parquet.partial").exists()


def test_78_nothing_is_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kt.run_end_to_end(tmp_path, monkeypatch)
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_79_the_group_helpers_refuse_what_x1_s_refuse_and_agree_with_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = pa.schema([("cell", pa.string()), ("day", pa.int64())])

    def write(name: str, groups: list[list[str]], *, statistics: bool = True) -> pq.ParquetFile:
        path = tmp_path / name
        with pq.ParquetWriter(path, schema, write_statistics=statistics) as writer:
            for cells in groups:
                writer.write_table(pa.table({"cell": cells, "day": list(range(len(cells)))}, schema=schema))
        return pq.ParquetFile(path)

    twice = write("twice.parquet", [["a", "a"], ["a"]])
    with pytest.raises(k1.ArtifactError, match=r"^label: more than one row group for"):
        k1._unique_groups(twice, ("cell",), "label")
    two_values = write("two-values.parquet", [["a", "b"]])
    with pytest.raises(k1.ArtifactError, match="^a row group must hold exactly one value of each key column$"):
        k1._group_keys(two_values, ("cell",))
    # Unverified (section 19 item 19): the statistics of a column written without them are None.
    bare = write("bare.parquet", [["a"]], statistics=False)
    with pytest.raises(k1.ArtifactError, match="^a row group must hold exactly one value of each key column$"):
        k1._group_keys(bare, ("cell",))
    world_dir = tmp_path / "world"
    world_dir.mkdir()
    _, _, scored, run_dir = written_run(world_dir, monkeypatch)
    k1.write_artifacts(scored, run_dir)
    good = pq.ParquetFile(run_dir / "daily.parquet")
    assert k1._group_keys(good, ("cell",)) == x1_study._group_keys(good, ("cell",))
    assert k1._unique_groups(good, ("cell",), "x") == x1_study._unique_groups(good, ("cell",), "x")


def test_80_the_copied_helpers_equal_x1_s() -> None:
    for value in (None, 0, 3, np.int64(4), 0.1, 1e-9, 123456789.0, float("nan")):
        assert k1._fmt(value) == x1_study._fmt(value), value
    headers = ("a", "b", "c")
    rows = [("x", 1, 0.1), ("y", np.int64(2), None), ("z", 123456789.0, float("nan"))]
    assert k1._md_table(headers, rows) == x1_study._md_table(headers, rows)
    assert k1.TERMINATE_CODE == x1_study.TERMINATE_CODE


# Group H: held counts on a world with weights (ruling 265 item 4)


def open_module_store(env: kt.Env, module: str) -> k1_components.ComponentStore:
    """The store of one module's run opened as the real run opens it: bind, check the hashes of `result.json`, open."""
    bound = k1_components.bind_run(env.world.out, module, env.world.runs[module])
    listed = json.loads((bound.run_dir / "result.json").read_text(encoding="utf-8"))["artifacts"]
    k1_components.check_hashes(bound, {entry["path"]: entry["sha256"] for entry in listed})
    return k1_components.ComponentStore(bound.module, bound.run_dir)


def hand_union(
    world: kt.World, cells: Sequence[str], *, delay: int, line_start: int, skip: Sequence[str] = ()
) -> np.ndarray:
    """The coins that any present cell holds (a nonzero weight of its own) on each day of the line, by hand."""
    out = np.zeros(kt.N_DAYS - line_start, dtype=np.int64)
    for d in range(line_start, kt.N_DAYS):
        for s in range(len(kt.SYMBOLS)):
            if any(
                kt.weight_rule(world.index[cell], d, s) != 0.0
                for cell in cells
                if cell not in skip and d >= world.starts[cell] + delay
            ):
                out[d - line_start] += 1
    return out


def test_81_the_held_count_of_a_line_and_of_an_arm_is_the_hand_count_the_loader_s_and_the_file_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, rebuilt, scored, run_dir = written_run(tmp_path, monkeypatch, weights=True)
    k1.write_artifacts(scored, run_dir)
    file = pq.ParquetFile(run_dir / "daily.parquet")
    families = {
        (f.module, f.signal, f.direction): f for module in env.world.families for f in env.world.families[module]
    }
    stores = {module: open_module_store(env, module) for module in env.world.runs}
    discriminates = False
    for j, entry in enumerate(env.document["families"]):
        family = families[(entry["module"], entry["signal"], entry["direction"])]
        for delay in (0, 1):
            position = 2 * j + delay
            one = scored.lines[position]
            assert one.delay == delay and one.line is not None and one.held is not None
            start = one.line.start
            hand = kt.hand_held(env.world, family.cells, delay=delay, line_start=start)
            assert np.array_equal(one.held, hand), (family.line_id(0), delay)
            dailies = k1_components.family_dailies(stores[family.module], family, rebuilt.grid, delay=delay)
            loader = k1_components.family_weights(
                stores[family.module], family, dailies, rebuilt.grid, kt.SYMBOLS, delay=delay, line_start=start
            ).held
            assert np.array_equal(loader, hand), (family.line_id(0), delay)
            assert np.array_equal(read_group(file, position)["held"], hand), (family.line_id(0), delay)
            union = hand_union(env.world, family.cells, delay=delay, line_start=start)
            discriminates = discriminates or bool(np.any(union > hand))
    # The fixture discriminates: a coin that cancels exists, and the weight files hold the rows the loader must drop.
    assert discriminates
    first_of: dict[str, int] = {}
    for family in families.values():
        for cell, arm in zip(family.cells, family.arms, strict=True):
            first_of[cell] = env.world.starts[cell]
            first_of[arm] = env.world.starts[cell] + 1
    zero_rows = early_rows = 0
    for module in env.world.runs:
        weights = pq.ParquetFile(env.world.info[module]["run_dir"] / x1_study.WEIGHTS_FILE)
        for g in range(weights.metadata.num_row_groups):
            table = weights.read_row_group(g)
            first = int(kt._grid(kt.N_DAYS)[first_of[table.column("cell")[0].as_py()]])
            zero_rows += int(np.sum(table.column("weight").to_numpy() == 0.0))
            early_rows += int(np.sum(table.column("day").to_numpy() < first))
    assert zero_rows > 0 and early_rows > 0


def test_82_a_short_stored_arm_is_counted_in_held_and_left_out_of_the_average(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Section 10 item 2 of the brief: the arm's held count covers a stored arm that the average leaves out. A real run
    # cannot hold one (the component writers store a series only with a tested t, which needs the minimum number of
    # days), so this pins the difference on the core's late world, where the arm of the third cell has 29 days.
    starts = (0, 4, kt.N_DAYS - book.MIN_STAT_DAYS)
    env, _, scored, run_dir = written_run(tmp_path, monkeypatch, weights=True, starts=starts)
    k1.write_artifacts(scored, run_dir)
    family = env.world.families["x1"][0]
    cells = family.cells
    line, arm = scored.lines[0], scored.lines[1]
    assert line.line is not None and arm.line is not None and line.held is not None and arm.held is not None
    assert arm.line.with_figure == 2 and arm.line.n == 3
    assert np.array_equal(arm.held, kt.hand_held(env.world, cells, delay=1, line_start=arm.line.start))
    arm_start, arm_hand = kt.hand_line(env.world, cells, delay=1, skip=(cells[2],))
    assert arm.line.start == arm_start
    for name in kt.COLUMN_NAMES:
        assert np.array_equal(getattr(arm.line, name), arm_hand[name]), name
    assert line.line.with_figure == 3 and line.line.n == 3
    assert np.array_equal(line.held, kt.hand_held(env.world, cells, delay=0, line_start=line.line.start))
    line_start, line_hand = kt.hand_line(env.world, cells)
    assert line.line.start == line_start
    for name in kt.COLUMN_NAMES:
        assert np.array_equal(getattr(line.line, name), line_hand[name]), name
    file = pq.ParquetFile(run_dir / "daily.parquet")
    assert np.array_equal(read_group(file, 1)["held"], arm.held)
