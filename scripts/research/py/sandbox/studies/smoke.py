"""A study that scores nothing, run first on a new server. SANDBOX, exploration, no claim.

It shows that `python -m sandbox.runner` loads a study, checks its records and writes the logs before any
real study or the test suite depends on it. Its one record is descriptive, so nothing is charged.

    python -m sandbox.runner --study sandbox.studies.smoke --config CONFIG.json --out OUT

The config names any one file as its dataset, for example the synced tree's `sandbox/REVISION` as kind `file`.
"""

from __future__ import annotations

from sandbox import EXPLORE_END_MS
from sandbox.causality import CausalCase
from sandbox.runner import Context, Planned, Result, StudyOutput

DAY_MS = 86_400_000
RECORD_ID = "smoke"


def plan(context: Context) -> list[Planned]:
    """One descriptive record over the last day before the end of exploration."""
    return [
        Planned(
            record_id=RECORD_ID,
            kind="descriptive",
            universe="none",
            span=(EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS),
            input="synthetic-control",
            horizon="mixed",
            target="direction",
            configurations=0,
        )
    ]


def causal_cases(context: Context) -> list[CausalCase]:
    """No feature is built, so there is nothing to check for look-ahead."""
    return []


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Report that the command line ran."""
    note = "The command line loaded a study, validated its records and wrote the logs."
    return StudyOutput(results=[Result(record_id=RECORD_ID, notes=note)], header=[note])
