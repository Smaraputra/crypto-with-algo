"""Tests for sandbox.runner validation, causality gate, ledger intent, and reporting."""

from __future__ import annotations

import json
import runpy
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from r4 import data as r4_data
from r4 import stats as r4_stats
from sandbox import EXPLORE_END_MS, HISTORY_END, HISTORY_END_MS, runner
from sandbox.bars import read_funding_file
from sandbox.causality import CausalCase, CausalityError
from sandbox.runlog import INTENTS_FILE, MARK, RUNS_FILE, LedgerCount, funnel, ledger_count, read_jsonl
from sandbox.runner import (
    Context,
    Planned,
    Result,
    RunnerError,
    Segment,
    StudyOutput,
    Year,
    config_hash,
    fingerprint,
    r4_digest,
    run_study,
    validate_plan,
)

START_MS = 1_700_000_000_000
END_MS = 1_735_689_600_000
HOUR_MS = 3_600_000
COMMIT_HEX = "a" * 40
FIXED_NOW = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_NOW


def _causal_frame() -> pd.DataFrame:
    n = 20
    return pd.DataFrame(
        {
            "openTime": START_MS + np.arange(n, dtype=np.int64) * HOUR_MS,
            "close": 100.0 + np.arange(n, dtype=np.float64),
        }
    )


def _good_causal_cases(_context: Context) -> list[CausalCase]:
    frame = _causal_frame()
    return [
        CausalCase(
            name="rolling_close",
            build=lambda f: pd.DataFrame({"rm3": f["close"].rolling(3).mean()}, index=f.index),
            frame=frame,
        )
    ]


class _Study:
    """Minimal study double for runner tests."""

    def __init__(
        self,
        plan_fn: Callable[[Context], list[Planned]],
        cases_fn: Callable[[Context], list[CausalCase]],
        run_fn: Callable[[Context, list[Planned]], StudyOutput],
    ) -> None:
        self._plan_fn = plan_fn
        self._cases_fn = cases_fn
        self._run_fn = run_fn

    def plan(self, context: Context) -> list[Planned]:
        return self._plan_fn(context)

    def causal_cases(self, context: Context) -> list[CausalCase]:
        return self._cases_fn(context)

    def run(self, context: Context, planned: list[Planned]) -> StudyOutput:
        return self._run_fn(context, planned)


def _setup_inputs(tmp_path: Path) -> tuple[Path, Path, dict[str, Any]]:
    data_file = tmp_path / "data.bin"
    data_file.write_bytes(b"sandbox-data-v1")
    rev_file = tmp_path / "REVISION"
    rev_file.write_text(f"{COMMIT_HEX}\n", encoding="utf-8")
    cfg: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": False,
        "seed": 7,
        "datasets": [{"id": "ds1", "path": str(data_file), "kind": "file"}],
    }
    return data_file, rev_file, cfg


def _base_planned(
    record_id: str = "trial-1",
    kind: str = "trial",
    *,
    universe: str = "BTCUSDT",
    span: tuple[int, int] = (START_MS, END_MS),
    inp: str = "price-ohlcv",
    horizon: str = "1h",
    target: str = "direction",
    configurations: int = 1,
) -> Planned:
    return Planned(
        record_id=record_id,
        kind=kind,
        universe=universe,
        span=span,
        input=inp,
        horizon=horizon,
        target=target,
        configurations=configurations,
    )


def _trial_result(record_id: str = "trial-1") -> Result:
    return Result(
        record_id=record_id,
        cost="perp-taker",
        segments=(
            Segment(
                label="full",
                years=(Year(year=2025, n=12, gross=0.25, net=0.20),),
                gross=0.25,
                net=0.20,
                observed=2.0,
                null_draws=np.linspace(-0.5, 0.5, 199),
                null_name="block-shuffle",
                extra={"sharpe": 1.8},
            ),
        ),
        notes="ok",
    )


def test_full_run_writes_logs_report_and_charges_configurations(tmp_path: Path) -> None:
    data_file, rev_file, cfg = _setup_inputs(tmp_path)
    out_dir = tmp_path / "out"
    expected_ds_sha = r4_data.sha256_file(data_file)

    plans = [
        _base_planned("desc-1", "descriptive", configurations=0),
        _base_planned("trial-1", "trial", configurations=2),
        _base_planned("trial-2", "trial", configurations=3),
        _base_planned("ctrl-1", "control", target="control", configurations=4),
    ]

    def run_fn(context: Context, planned: list[Planned]) -> StudyOutput:
        assert planned == plans
        artifact_path = context.run_dir / "notes.txt"
        artifact_path.write_text("artifact-body", encoding="utf-8")
        return StudyOutput(
            results=[
                Result(record_id="desc-1", notes="summary"),
                _trial_result("trial-1"),
                Result(
                    record_id="trial-2",
                    cost="perp-taker",
                    segments=(
                        Segment(
                            label="s1",
                            years=(Year(year=2025, n=5, gross=0.1, net=0.05),),
                            gross=0.1,
                            net=0.05,
                            observed=0.0,
                            null_draws=np.linspace(-1.0, 1.0, 100),
                            null_name="block-shuffle",
                        ),
                    ),
                ),
                Result(
                    record_id="ctrl-1",
                    cost="perp-taker",
                    segments=(
                        Segment(
                            label="c1",
                            years=(Year(year=2025, n=8, gross=0.02, net=0.0),),
                            gross=0.02,
                            net=0.0,
                            observed=0.1,
                            null_draws=np.linspace(-1.0, 1.0, 100),
                            null_name="shuffle",
                        ),
                    ),
                ),
            ],
            sections=["## Extra Section\n\nObserved details."],
            artifacts=["notes.txt"],
            header=["Header line for the reader."],
        )

    study = _Study(lambda _ctx: plans, _good_causal_cases, run_fn)
    record = run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)

    run_rows, run_bad = read_jsonl(out_dir / RUNS_FILE)
    intent_rows, intent_bad = read_jsonl(out_dir / INTENTS_FILE)
    assert (run_bad, intent_bad) == (0, 0)
    assert len(intent_rows) == 1
    assert len(run_rows) == 4
    assert [row["recordId"] for row in run_rows] == ["desc-1", "trial-1", "trial-2", "ctrl-1"]

    expected_cfg_hash = config_hash(cfg)
    expected_r4 = r4_digest()
    for row in run_rows:
        assert row["mark"] == MARK
        assert row["runId"] == record.run_id
        assert row["study"] == "sandbox.studies.demo"
        assert row["status"] == "ok"
        assert row["time"] == "2026-12-01T10:00:00Z"
        assert row["finished"] == "2026-12-01T10:00:00Z"
        assert row["commit"] == COMMIT_HEX
        assert row["r4Digest"] == expected_r4
        assert row["configHash"] == expected_cfg_hash
        assert row["datasets"] == [{"id": "ds1", "sha256": expected_ds_sha}]
        assert row["include_holdout_a"] is True
        assert row["include_lockbox"] is False
        assert row["span"] == [START_MS, END_MS]
        assert row["historyEnd"] == HISTORY_END
        assert row["afterEndRows"] == {"ds1": 0}
        assert row["error"] is None

    assert run_rows[1]["figures"][0]["p"] == pytest.approx(0.005)
    assert run_rows[1]["figures"][0]["nullDraws"] == 199

    intent = intent_rows[0]
    assert intent["mark"] == MARK
    assert intent["runId"] == record.run_id
    assert intent["historyEnd"] == "2026-11-01T00:00:00Z"
    assert intent["planned"] == [
        {"recordId": "desc-1", "kind": "descriptive", "configurations": 0},
        {"recordId": "trial-1", "kind": "trial", "configurations": 2},
        {"recordId": "trial-2", "kind": "trial", "configurations": 3},
        {"recordId": "ctrl-1", "kind": "control", "configurations": 4},
    ]

    report_lines = (record.run_dir / "report.md").read_text(encoding="utf-8").splitlines()
    assert report_lines[0] == f"# Sandbox run {record.run_id}"
    assert MARK in report_lines
    assert f"| history end (exclusive) | {HISTORY_END} |" in report_lines
    assert "## Extra Section" in report_lines
    # The header comes before the first record, the sections after the records.
    assert report_lines.index("Header line for the reader.") < report_lines.index("## desc-1")
    assert report_lines.index("## desc-1") < report_lines.index("## Extra Section")

    result_json = json.loads((record.run_dir / "result.json").read_text(encoding="utf-8"))
    assert result_json["mark"] == MARK
    assert result_json["runId"] == record.run_id
    assert len(result_json["rows"]) == 4
    assert result_json["artifacts"][0]["path"] == "notes.txt"

    assert ledger_count(out_dir, "2026-12") == LedgerCount(
        month="2026-12",
        configurations=9,
        trial_configurations=5,
        control_configurations=4,
        unfinished_run_ids=(),
        bad_lines=0,
    )


def test_second_identical_execution_appends_lines_without_recharging(tmp_path: Path) -> None:
    _data_file, rev_file, cfg = _setup_inputs(tmp_path)
    out_dir = tmp_path / "out"
    plans = [
        _base_planned("desc-1", "descriptive", configurations=0),
        _base_planned("trial-1", "trial", configurations=2),
        _base_planned("trial-2", "trial", configurations=3),
        _base_planned("ctrl-1", "control", target="control", configurations=4),
    ]

    def run_fn(_context: Context, _planned: list[Planned]) -> StudyOutput:
        return StudyOutput(
            results=[
                Result(record_id="desc-1"),
                _trial_result("trial-1"),
                _trial_result("trial-2"),
                Result(
                    record_id="ctrl-1",
                    cost="perp-taker",
                    segments=(
                        Segment(
                            label="c1",
                            years=(Year(year=2025, n=5, gross=0.1, net=0.05),),
                            gross=0.1,
                            net=0.05,
                        ),
                    ),
                ),
            ]
        )

    study = _Study(lambda _ctx: plans, _good_causal_cases, run_fn)
    run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)
    run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)

    run_rows, run_bad = read_jsonl(out_dir / RUNS_FILE)
    intent_rows, intent_bad = read_jsonl(out_dir / INTENTS_FILE)
    assert (run_bad, intent_bad) == (0, 0)
    assert len(run_rows) == 8
    assert len(intent_rows) == 2
    assert ledger_count(out_dir, "2026-12").configurations == 9


@pytest.mark.parametrize("rev_content", [None, "z" * 40, "A" * 40, "a" * 39])
def test_missing_or_non_hex_revision_refuses_without_creating_out(tmp_path: Path, rev_content: str | None) -> None:
    _data_file, _rev_file, cfg = _setup_inputs(tmp_path)
    rev_path = tmp_path / "BAD_REVISION"
    if rev_content is not None:
        rev_path.write_text(rev_content, encoding="utf-8")
    out_dir = tmp_path / "out"

    study = _Study(
        lambda _ctx: [_base_planned()],
        _good_causal_cases,
        lambda _ctx, _p: StudyOutput(results=[_trial_result()]),
    )
    with pytest.raises(RunnerError, match="the tree this code was synced from is not named"):
        run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_path, now=_fixed_clock)
    assert not out_dir.exists()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.pop("include_holdout_a"),
        lambda c: c.__setitem__("include_lockbox", 1),
        lambda c: c.__setitem__("datasets", []),
        lambda c: c.pop("seed"),
        lambda c: c["datasets"][0].__setitem__("extra", 1),
    ],
)
def test_bad_config_refuses_without_writing(tmp_path: Path, mutate: Callable[[dict[str, Any]], Any]) -> None:
    _data_file, rev_file, cfg = _setup_inputs(tmp_path)
    mutate(cfg)
    out_dir = tmp_path / "out"

    study = _Study(
        lambda _ctx: [_base_planned()],
        _good_causal_cases,
        lambda _ctx, _p: StudyOutput(results=[_trial_result()]),
    )
    with pytest.raises(RunnerError):
        run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)
    assert not out_dir.exists()


@pytest.mark.parametrize(
    "bad_plan",
    [
        [_base_planned("dup"), _base_planned("dup")],
        [_base_planned(inp="unknown-input")],
        [_base_planned(kind="control", target="direction")],
        [_base_planned(kind="trial", target="control")],
        [_base_planned(kind="trial", configurations=0)],
        [_base_planned(kind="descriptive", configurations=1)],
        [_base_planned(span=(END_MS, START_MS))],
        [_base_planned(span=(START_MS, HISTORY_END_MS + 1))],
    ],
)
def test_bad_plan_refuses_without_writing(tmp_path: Path, bad_plan: list[Planned]) -> None:
    _data_file, rev_file, cfg = _setup_inputs(tmp_path)
    out_dir = tmp_path / "out"

    study = _Study(
        lambda _ctx: bad_plan,
        _good_causal_cases,
        lambda _ctx, _p: StudyOutput(results=[_trial_result()]),
    )
    with pytest.raises(RunnerError):
        run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)
    assert not out_dir.exists()


def test_causality_gate_refuses_empty_and_lookahead_and_passes_causal(tmp_path: Path) -> None:
    _data_file, rev_file, cfg = _setup_inputs(tmp_path)
    out_dir = tmp_path / "out"
    plans = [_base_planned()]

    empty_cases_study = _Study(
        lambda _ctx: plans,
        lambda _ctx: [],
        lambda _ctx, _p: StudyOutput(results=[_trial_result()]),
    )
    with pytest.raises(RunnerError):
        run_study(empty_cases_study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)
    assert not out_dir.exists()

    lookahead_study = _Study(
        lambda _ctx: plans,
        lambda _ctx: [
            CausalCase(
                name="peeks_ahead",
                build=lambda f: pd.DataFrame({"next_close": f["close"].shift(-1)}, index=f.index),
                frame=_causal_frame(),
            )
        ],
        lambda _ctx, _p: StudyOutput(results=[_trial_result()]),
    )
    with pytest.raises(CausalityError):
        run_study(lookahead_study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)
    assert not out_dir.exists()

    passing_study = _Study(
        lambda _ctx: plans,
        _good_causal_cases,
        lambda _ctx, _p: StudyOutput(results=[_trial_result()]),
    )
    record = run_study(passing_study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)
    assert len(record.rows) == 1
    assert record.rows[0]["status"] == "ok"


def test_runtime_error_in_run_logs_failed_rows_and_charges_intent(tmp_path: Path) -> None:
    _data_file, rev_file, cfg = _setup_inputs(tmp_path)
    out_dir = tmp_path / "out"
    plans = [
        _base_planned("desc-1", "descriptive", configurations=0),
        _base_planned("trial-1", "trial", configurations=3),
        _base_planned("ctrl-1", "control", target="control", configurations=2),
    ]

    def failing_run(_context: Context, _planned: list[Planned]) -> StudyOutput:
        raise RuntimeError("boom in study")

    study = _Study(lambda _ctx: plans, _good_causal_cases, failing_run)
    with pytest.raises(RuntimeError, match="boom in study"):
        run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)

    intent_rows, intent_bad = read_jsonl(out_dir / INTENTS_FILE)
    run_rows, run_bad = read_jsonl(out_dir / RUNS_FILE)
    assert (intent_bad, run_bad) == (0, 0)
    assert len(intent_rows) == 1
    assert [row["recordId"] for row in run_rows] == ["desc-1", "trial-1", "ctrl-1"]
    for row in run_rows:
        assert row["status"] == "failed"
        assert row["figures"] == []
        assert row["cost"] is None
        assert row["error"] == "RuntimeError: boom in study"

    assert ledger_count(out_dir, "2026-12") == LedgerCount(
        month="2026-12",
        configurations=5,
        trial_configurations=3,
        control_configurations=2,
        unfinished_run_ids=(),
        bad_lines=0,
    )


@pytest.mark.parametrize(
    "bad_output",
    [
        StudyOutput(results=[]),
        StudyOutput(results=[_trial_result("trial-1"), _trial_result("extra")]),
        StudyOutput(
            results=[
                Result(
                    record_id="trial-1",
                    cost="perp-taker",
                    segments=(Segment(label="full", years=(Year(2025, 10, 0.1, 0.05),), gross=0.1, net=0.05),),
                )
            ]
        ),
        StudyOutput(
            results=[
                Result(
                    record_id="trial-1",
                    cost="perp-taker",
                    segments=(
                        Segment(
                            label="full",
                            years=(Year(2025, 10, 0.1, 0.05),),
                            gross=0.1,
                            net=0.05,
                            observed=0.5,
                            null_draws=np.zeros(99),
                            null_name="shuffle",
                        ),
                    ),
                )
            ]
        ),
        StudyOutput(
            results=[
                Result(
                    record_id="trial-1",
                    cost="perp-taker",
                    segments=(
                        Segment(
                            label="full",
                            years=(Year(2025, 10, 0.1, 0.05),),
                            gross=float("nan"),
                            net=0.05,
                            observed=0.5,
                            null_draws=np.zeros(100),
                            null_name="shuffle",
                        ),
                    ),
                )
            ]
        ),
        StudyOutput(
            results=[
                Result(
                    record_id="trial-1",
                    cost=None,
                    segments=(
                        Segment(
                            label="full",
                            years=(Year(2025, 10, 0.1, 0.05),),
                            gross=0.1,
                            net=0.05,
                            observed=0.5,
                            null_draws=np.zeros(100),
                            null_name="shuffle",
                        ),
                    ),
                )
            ]
        ),
        StudyOutput(results=[_trial_result("trial-1")], artifacts=["../outside.txt"]),
    ],
)
def test_bad_results_raise_runner_error_and_log_failed(tmp_path: Path, bad_output: StudyOutput) -> None:
    _data_file, rev_file, cfg = _setup_inputs(tmp_path)
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    out_dir = tmp_path / "out"
    plans = [_base_planned("trial-1")]

    study = _Study(lambda _ctx: plans, _good_causal_cases, lambda _ctx, _p: bad_output)
    with pytest.raises(RunnerError):
        run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)

    run_rows, run_bad = read_jsonl(out_dir / RUNS_FILE)
    assert run_bad == 0
    assert len(run_rows) == 1
    assert run_rows[0]["status"] == "failed"
    assert run_rows[0]["figures"] == []
    assert run_rows[0]["cost"] is None
    assert run_rows[0]["error"].startswith("RunnerError:")


def test_zero_n_trial_and_null_free_control_are_accepted(tmp_path: Path) -> None:
    _data_file, rev_file, cfg = _setup_inputs(tmp_path)
    out_dir = tmp_path / "out"
    plans = [
        _base_planned("trial-empty", "trial", configurations=1),
        _base_planned("ctrl-plain", "control", target="control", configurations=1),
    ]

    def run_fn(_context: Context, _planned: list[Planned]) -> StudyOutput:
        return StudyOutput(
            results=[
                Result(
                    record_id="trial-empty",
                    cost="perp-taker",
                    segments=(
                        Segment(
                            label="empty",
                            years=(Year(year=2025, n=0, gross=None, net=None),),
                        ),
                    ),
                ),
                Result(
                    record_id="ctrl-plain",
                    cost="perp-taker",
                    segments=(
                        Segment(
                            label="baseline",
                            years=(Year(year=2025, n=12, gross=0.12, net=0.08),),
                            gross=0.12,
                            net=0.08,
                        ),
                    ),
                ),
            ]
        )

    study = _Study(lambda _ctx: plans, _good_causal_cases, run_fn)
    record = run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)

    trial_fig = record.rows[0]["figures"][0]
    assert trial_fig["p"] is None
    assert trial_fig["gross"] is None
    assert trial_fig["net"] is None
    assert trial_fig["nullDraws"] is None

    ctrl_fig = record.rows[1]["figures"][0]
    assert ctrl_fig["p"] is None
    assert ctrl_fig["gross"] == pytest.approx(0.12)
    assert ctrl_fig["net"] == pytest.approx(0.08)

    summary = funnel(out_dir, "2026-12-01")
    assert summary.bad_lines == 0
    assert summary.tests == 0
    assert summary.control_tests == 0


def test_fingerprint_export_and_sums(tmp_path: Path) -> None:
    export_dir = tmp_path / "export"
    export_dir.mkdir()
    part = export_dir / "part.bin"
    part.write_bytes(b"payload-1")
    part_sha = r4_data.sha256_file(part)
    ds_hash = r4_data.dataset_hash_of([part_sha])
    (export_dir / "manifest.json").write_text(
        json.dumps({"files": [{"path": "part.bin", "sha256": part_sha}], "datasetHash": ds_hash}),
        encoding="utf-8",
    )

    assert fingerprint([{"id": "exp", "path": str(export_dir), "kind": "export"}]) == [{"id": "exp", "sha256": ds_hash}]

    part.write_bytes(b"payload-tampered")
    with pytest.raises(RunnerError):
        fingerprint([{"id": "exp", "path": str(export_dir), "kind": "export"}])

    sums_dir = tmp_path / "sums"
    sums_dir.mkdir()
    sums_file = sums_dir / "SHA256SUMS"
    sums_file.write_text(f"{part_sha}  part.bin\n", encoding="utf-8")
    sums_sha = r4_data.sha256_file(sums_file)

    assert fingerprint([{"id": "sums", "path": str(sums_dir), "kind": "sums"}]) == [{"id": "sums", "sha256": sums_sha}]


def test_config_hash_ignores_path_and_tracks_seed() -> None:
    cfg_a: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": False,
        "seed": 1,
        "datasets": [{"id": "ds1", "path": "/one/path/data.bin", "kind": "file"}],
    }
    cfg_b: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": False,
        "seed": 1,
        "datasets": [{"id": "ds1", "path": "/another/location/file.bin", "kind": "file"}],
    }
    cfg_c: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": False,
        "seed": 2,
        "datasets": [{"id": "ds1", "path": "/one/path/data.bin", "kind": "file"}],
    }

    assert config_hash(cfg_a) == config_hash(cfg_b)
    assert config_hash(cfg_a) != config_hash(cfg_c)


@pytest.mark.parametrize("fails", [False, True])
def test_rows_refused_at_the_history_end_are_logged_and_a_pulled_dataset_is_a_defect(
    tmp_path: Path, fails: bool
) -> None:
    _data_file, rev_file, cfg = _setup_inputs(tmp_path)
    pulled = tmp_path / "pulled"
    pulled.mkdir()
    (pulled / "SHA256SUMS").write_text("0  x\n", encoding="utf-8")
    late = pulled / "funding.csv"
    late.write_text(f"{HISTORY_END_MS - 1},8,0.0001\n{HISTORY_END_MS},8,0.0002\n", encoding="utf-8")
    stray = tmp_path / "stray.csv"
    stray.write_text(f"{HISTORY_END_MS + 1},8,0.0001\n", encoding="utf-8")
    cfg["datasets"].append({"id": "pulls", "path": str(pulled), "kind": "sums"})

    def run_fn(context: Context, _planned: list[Planned]) -> StudyOutput:
        read_funding_file(context.paths["pulls"] / "funding.csv")
        read_funding_file(late)  # the same file twice counts once
        read_funding_file(stray)
        if fails:
            raise ValueError("boom")
        return StudyOutput(results=[_trial_result()])

    study = _Study(lambda _ctx: [_base_planned()], _good_causal_cases, run_fn)
    out_dir = tmp_path / "out"
    expected = {"ds1": 0, "pulls": 1, "outside-datasets": 1}
    if fails:
        with pytest.raises(ValueError, match="boom"):
            run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)
    else:
        record = run_study(study, "sandbox.studies.demo", cfg, out_dir, revision_file=rev_file, now=_fixed_clock)
        report = (record.run_dir / "report.md").read_text(encoding="utf-8").splitlines()
        assert "| rows refused at the history end: pulls | 1 |" in report
        assert "| rows refused at the history end: ds1 | 0 |" in report
        assert f"PULL DEFECT: dataset pulls holds 1 rows at or after {HISTORY_END}." in report
        assert not any("PULL DEFECT: dataset outside-datasets" in line for line in report)

    rows, _bad = read_jsonl(out_dir / RUNS_FILE)
    assert [row["afterEndRows"] for row in rows] == [expected]


def test_command_line_entry_runs_the_imported_module(monkeypatch: pytest.MonkeyPatch) -> None:
    # `python -m sandbox.runner` must not score studies with its own `__main__` copy of the result classes.
    calls: list[object] = []

    def fake_main(argv: object = None) -> int:
        calls.append(argv)
        return 7

    monkeypatch.setattr(runner, "main", fake_main)
    with pytest.warns(RuntimeWarning), pytest.raises(SystemExit) as exit_info:
        runpy.run_module("sandbox.runner", run_name="__main__")
    assert exit_info.value.code == 7
    assert calls == [None]


def test_plan_accepts_a_span_ending_at_the_end_of_exploration() -> None:
    validate_plan([_base_planned(span=(START_MS, EXPLORE_END_MS))])


def test_random_series_passes_circular_block_null_at_nominal_rate() -> None:
    hits = 0
    for seed in range(400):
        rng = np.random.default_rng(seed)
        returns = rng.normal(0.0, 1.0, size=500)
        signal = rng.choice([-1.0, 1.0], size=500)
        observed = float(np.mean(signal * returns))
        null_draws = np.array(
            [float(np.mean(r4_stats.circular_block_shuffle(signal, 10, rng) * returns)) for _ in range(199)],
            dtype=float,
        )
        if r4_stats.p_value(observed, null_draws) <= 0.05:
            hits += 1

    share = hits / 400.0
    assert 0.02 <= share <= 0.09
