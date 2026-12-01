"""Tests for the smoke study."""

from __future__ import annotations

from pathlib import Path

from sandbox.runlog import INTENTS_FILE, RUNS_FILE, ledger_count, read_jsonl
from sandbox.runner import run_study
from sandbox.studies import smoke


def test_smoke_study_runs_and_charges_nothing(tmp_path: Path) -> None:
    revision = tmp_path / "REVISION"
    revision.write_text("b" * 40, encoding="utf-8")
    config = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": 0,
        "datasets": [{"id": "revision", "path": str(revision), "kind": "file"}],
    }
    out = tmp_path / "out"

    record = run_study(smoke, "sandbox.studies.smoke", config, out, revision_file=revision)

    rows, bad = read_jsonl(out / RUNS_FILE)
    assert bad == 0
    assert [(row["recordId"], row["status"], row["configurations"]) for row in rows] == [("smoke", "ok", 0)]
    assert len(read_jsonl(out / INTENTS_FILE)[0]) == 1
    assert (record.run_dir / "report.md").is_file()
    assert ledger_count(out, rows[0]["time"][:7]).configurations == 0
