"""Tests for sandbox.runlog JSONL persistence, the ledger charge and the funnel."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sandbox.runlog import (
    INTENTS_FILE,
    MARK,
    RUNS_FILE,
    Funnel,
    LedgerCount,
    append_jsonl,
    format_funnel,
    funnel,
    ledger_count,
    main,
    read_jsonl,
)


def _context(**changes: Any) -> dict[str, Any]:
    context: dict[str, Any] = {
        "study": "sandbox.studies.m1",
        "configHash": "h1",
        "commit": "c1",
        "datasets": [{"id": "p3c", "sha256": "d1"}, {"id": "spot", "sha256": "d2"}],
        "include_holdout_a": True,
        "include_lockbox": True,
    }
    context.update(changes)
    return context


def _run_row(
    run_id: str,
    record_id: str,
    time: str,
    kind: str = "trial",
    status: str = "ok",
    configurations: int = 1,
    figures: list[dict[str, Any]] | None = None,
    **changes: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "runId": run_id,
        "recordId": record_id,
        "time": time,
        "kind": kind,
        "status": status,
        "configurations": configurations,
        **_context(**changes),
    }
    if figures is not None:
        row["figures"] = figures
    return row


def _planned(record_id: str, kind: str = "trial", configurations: int = 1) -> dict[str, Any]:
    return {"recordId": record_id, "kind": kind, "configurations": configurations}


def _intent_row(run_id: str, time: str, planned: list[dict[str, Any]], **changes: Any) -> dict[str, Any]:
    return {"runId": run_id, "time": time, "planned": planned, **_context(**changes)}


def test_append_jsonl_writes_sorted_lines_appends_and_skips_empty(tmp_path: Path) -> None:
    target = tmp_path / "logs" / RUNS_FILE

    append_jsonl(target, [])
    assert not target.exists()
    assert not target.parent.exists()

    append_jsonl(target, [{"z": 1, "a": 2}, {"b": 3, "a": 4}])
    append_jsonl(target, [{"c": 5}])

    assert target.read_text(encoding="utf-8").splitlines() == ['{"a":2,"z":1}', '{"a":4,"b":3}', '{"c":5}']
    assert read_jsonl(target) == ([{"a": 2, "z": 1}, {"a": 4, "b": 3}, {"c": 5}], 0)


def test_append_jsonl_rejects_nan_and_non_dict_without_creating_folder(tmp_path: Path) -> None:
    nan_target = tmp_path / "missing_dir" / RUNS_FILE
    with pytest.raises(ValueError):
        append_jsonl(nan_target, [{"ok": 1}, {"bad": float("nan")}])
    assert not nan_target.parent.exists()

    type_target = tmp_path / "missing_dir_two" / RUNS_FILE
    bad_rows: list[Any] = ["not-a-dict"]
    with pytest.raises(TypeError):
        append_jsonl(type_target, bad_rows)
    assert not type_target.parent.exists()


def test_append_jsonl_recovers_from_torn_line_and_read_jsonl_counts_bad(tmp_path: Path) -> None:
    assert read_jsonl(tmp_path / "does_not_exist.jsonl") == ([], 0)

    target = tmp_path / RUNS_FILE
    target.write_bytes(b'{"a":1')
    append_jsonl(target, [{"b": 2}])

    assert read_jsonl(target) == ([{"b": 2}], 1)


def test_charge_sums_trial_and_control_keys_of_the_month(tmp_path: Path) -> None:
    append_jsonl(
        tmp_path / RUNS_FILE,
        [
            _run_row("r1", "a", "2026-11-01T10:00:00Z", configurations=4),
            _run_row("r1", "b", "2026-11-01T10:00:00Z", status="failed", configurations=3),
            _run_row("r2", "c", "2026-11-02T12:00:00Z", kind="control", configurations=2),
            _run_row("r2", "d", "2026-11-02T12:00:00Z", kind="control", status="failed", configurations=5),
            _run_row("r3", "e", "2026-11-03T08:00:00Z", kind="descriptive", configurations=0),
            _run_row("r4", "f", "2026-10-31T23:59:59Z", configurations=50),
            _run_row("r5", "g", "2026-12-01T00:00:00Z", kind="control", configurations=20),
        ],
    )

    assert ledger_count(tmp_path, "2026-11") == LedgerCount(
        month="2026-11",
        configurations=14,
        trial_configurations=7,
        control_configurations=7,
        unfinished_run_ids=(),
        bad_lines=0,
    )


def test_every_record_of_one_execution_is_charged(tmp_path: Path) -> None:
    rows = [_run_row("r1", f"trial-{i}", "2026-12-03T10:00:00Z") for i in range(48)]
    rows += [_run_row("r1", f"control-{i}", "2026-12-03T10:00:00Z", kind="control") for i in range(4)]
    append_jsonl(tmp_path / RUNS_FILE, rows)

    assert ledger_count(tmp_path, "2026-12").configurations == 52


def test_an_identical_reexecution_counts_once(tmp_path: Path) -> None:
    append_jsonl(
        tmp_path / RUNS_FILE,
        [
            _run_row("first", "a", "2026-12-03T10:00:00Z", configurations=3),
            _run_row("repeat", "a", "2026-12-04T10:00:00Z", configurations=3),
            # The order of the dataset list is not part of the key.
            _run_row(
                "reordered",
                "a",
                "2026-12-05T10:00:00Z",
                configurations=3,
                datasets=[{"id": "spot", "sha256": "d2"}, {"id": "p3c", "sha256": "d1"}],
            ),
        ],
    )

    assert ledger_count(tmp_path, "2026-12").configurations == 3


@pytest.mark.parametrize(
    "change",
    [
        {"commit": "c2"},
        {"configHash": "h2"},
        {"study": "sandbox.studies.m2"},
        {"datasets": [{"id": "p3c", "sha256": "other"}, {"id": "spot", "sha256": "d2"}]},
        {"include_holdout_a": False},
        {"include_lockbox": False},
    ],
)
def test_a_reexecution_with_another_key_counts_again(tmp_path: Path, change: dict[str, Any]) -> None:
    append_jsonl(
        tmp_path / RUNS_FILE,
        [
            _run_row("first", "a", "2026-12-03T10:00:00Z", configurations=3),
            _run_row("second", "a", "2026-12-04T10:00:00Z", configurations=3, **change),
        ],
    )

    assert ledger_count(tmp_path, "2026-12").configurations == 6


def test_an_unfinished_intent_counts_until_the_same_key_finishes_then_still_once(tmp_path: Path) -> None:
    append_jsonl(
        tmp_path / INTENTS_FILE,
        [_intent_row("killed", "2026-12-03T10:00:00Z", [_planned("a", configurations=2), _planned("b", "control")])],
    )
    before = ledger_count(tmp_path, "2026-12")
    assert (before.configurations, before.unfinished_run_ids) == (3, ("killed",))

    # Another commit finishing the same record is another key: both count and the first stays unfinished.
    append_jsonl(
        tmp_path / RUNS_FILE,
        [_run_row("fixed", "a", "2026-12-04T10:00:00Z", configurations=2, commit="c2")],
    )
    other = ledger_count(tmp_path, "2026-12")
    assert (other.configurations, other.unfinished_run_ids) == (5, ("killed",))

    append_jsonl(
        tmp_path / RUNS_FILE,
        [
            _run_row("again", "a", "2026-12-05T10:00:00Z", configurations=2),
            _run_row("again", "b", "2026-12-05T10:00:00Z", kind="control"),
        ],
    )
    after = ledger_count(tmp_path, "2026-12")
    assert (after.configurations, after.unfinished_run_ids) == (5, ())


def test_a_key_is_charged_in_the_month_of_its_first_appearance_only(tmp_path: Path) -> None:
    append_jsonl(tmp_path / INTENTS_FILE, [_intent_row("killed", "2026-11-30T23:00:00Z", [_planned("a")])])
    append_jsonl(tmp_path / RUNS_FILE, [_run_row("again", "a", "2026-12-02T10:00:00Z")])

    assert ledger_count(tmp_path, "2026-11").configurations == 1
    assert ledger_count(tmp_path, "2026-12").configurations == 0


@pytest.mark.parametrize(
    "rows",
    [
        [
            _run_row("dup-run", "dup", "2026-11-01T00:00:00Z"),
            _run_row("dup-run", "dup", "2026-11-01T00:01:00Z"),
        ],
        [
            _run_row("one", "same-key", "2026-11-01T00:00:00Z", configurations=1),
            _run_row("two", "same-key", "2026-11-01T00:01:00Z", configurations=2),
        ],
        [_run_row("neg", "a", "2026-11-01T00:00:00Z", configurations=-1)],
        [_run_row("bool", "a", "2026-11-01T00:00:00Z", configurations=True)],
        [_run_row("kind", "a", "2026-11-01T00:00:00Z", kind="unknown")],
        [_run_row("status", "a", "2026-11-01T00:00:00Z", status="running")],
        [_run_row("data", "a", "2026-11-01T00:00:00Z", datasets=[{"id": "p3c"}])],
        [_run_row("flag", "a", "2026-11-01T00:00:00Z", include_holdout_a=1)],
        [{key: value for key, value in _run_row("hash", "a", "2026-11-01").items() if key != "configHash"}],
    ],
)
def test_a_damaged_record_stops_both_counts(tmp_path: Path, rows: list[dict[str, Any]]) -> None:
    append_jsonl(tmp_path / RUNS_FILE, rows)

    with pytest.raises(ValueError):
        ledger_count(tmp_path, "2026-11")
    with pytest.raises(ValueError):
        funnel(tmp_path, "2026-11-01")


def test_funnel_counts_segments_of_distinct_keys_with_controls_apart(tmp_path: Path) -> None:
    append_jsonl(
        tmp_path / RUNS_FILE,
        [
            _run_row("r1", "a", "2026-11-10T00:00:00Z", configurations=4, figures=[{"p": 0.05}, {"p": 0.051}]),
            # A repeat of the same key: its segments are not counted a second time.
            _run_row("r2", "a", "2026-11-11T00:00:00Z", configurations=4, figures=[{"p": 0.05}, {"p": 0.051}]),
            _run_row("r2", "b", "2026-11-12T00:00:00Z", configurations=3, figures=[{"p": None}]),
            _run_row("r2", "c", "2026-11-15T00:00:00Z", status="failed", configurations=2),
            _run_row("r2", "d", "2026-11-16T00:00:00Z", kind="control", configurations=5, figures=[{"p": 0.01}]),
            _run_row("old", "e", "2026-11-09T23:59:59Z", configurations=10, figures=[{"p": 0.001}]),
        ],
    )
    append_jsonl(tmp_path / INTENTS_FILE, [_intent_row("killed", "2026-11-17T01:00:00Z", [_planned("f")])])

    assert funnel(tmp_path, "2026-11-10") == Funnel(
        since="2026-11-10",
        charged_configurations=15,
        records=4,
        trial_configurations=10,
        failed_records=1,
        tests=2,
        below_alpha=1,
        expected_by_chance=pytest.approx(0.1),
        control_records=1,
        control_tests=1,
        control_below_alpha=1,
        unfinished_run_ids=("killed",),
        bad_lines=0,
    )


def _funnel_value(unfinished: tuple[str, ...] = (), bad_lines: int = 0) -> Funnel:
    return Funnel(
        since="2026-11-01",
        charged_configurations=7,
        records=2,
        trial_configurations=5,
        failed_records=0,
        tests=3,
        below_alpha=1,
        expected_by_chance=0.15,
        control_records=1,
        control_tests=2,
        control_below_alpha=0,
        unfinished_run_ids=unfinished,
        bad_lines=bad_lines,
    )


def test_format_funnel_names_both_totals_and_warns_only_when_needed() -> None:
    lines = format_funnel(_funnel_value()).splitlines()
    assert lines[0] == "# Sandbox funnel since 2026-11-01"
    assert MARK in lines
    assert "ledger charge: 7 configurations" in lines
    assert "funnel: 1 of 3 segments at p <= 0.05, 0.15 expected by chance" in lines
    assert "controls: 0 of 2 segments at p <= 0.05, 0.10 expected by chance" in lines
    assert "| unfinished runs | none |" in lines
    assert not any(line.startswith("Check before charging:") for line in lines)

    unfinished = format_funnel(_funnel_value(unfinished=("run-a", "run-b"))).splitlines()
    assert "| unfinished runs | run-a, run-b |" in unfinished
    assert unfinished[-1].startswith("Check before charging:")
    assert format_funnel(_funnel_value(bad_lines=2)).splitlines()[-1].startswith("Check before charging:")


def test_cli_prints_the_charge_and_fails_on_a_bad_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    append_jsonl(tmp_path / RUNS_FILE, [_run_row("r1", "a", "2026-11-10T00:00:00Z", configurations=3)])

    assert main(["charge", "--out", str(tmp_path), "--month", "2026-11"]) == 0
    assert "ledger charge: 3 configurations (3 trial, 0 control)" in capsys.readouterr().out
    assert main(["funnel", "--out", str(tmp_path), "--since", "2026-11-01"]) == 0
    assert "ledger charge: 3 configurations" in capsys.readouterr().out

    with open(tmp_path / RUNS_FILE, "ab") as handle:
        handle.write(b"{torn")
    assert main(["charge", "--out", str(tmp_path), "--month", "2026-11"]) == 1


@pytest.mark.parametrize("bad_month", ["2026-00", "2026-13", "2026-1", "2026-11\n", "2026-11-01", "november"])
def test_ledger_count_rejects_bad_month(tmp_path: Path, bad_month: str) -> None:
    with pytest.raises(ValueError):
        ledger_count(tmp_path, bad_month)


@pytest.mark.parametrize("bad_since", ["2026-11", "2026-1-01", "2026-11-01\n", "2026/11/01", "not-a-date"])
def test_funnel_rejects_bad_since(tmp_path: Path, bad_since: str) -> None:
    with pytest.raises(ValueError):
        funnel(tmp_path, bad_since)
