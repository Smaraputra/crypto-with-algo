"""Tests for the AB1 entry of the scan's registry and for the scan of an AB1 run (build brief 37i), on synthetic data
only.

THIS FILE NEEDS THE REGISTRY ENTRY `ab1_absorption_retest` in `scan.STUDIES` (its cells, its planned count of 195 and
its reader `sandbox.scan_ab1`), which the research lead adds to `sandbox/scan.py` in a later edit. Until then its tests
fail. The tests are written as they must hold once the entry is in; none is marked, skipped or guarded.

The world is the one of T1's scan tests: ten coins of hourly bars from 2021-05-03 to 2024-12-31 with a planted regime of
drift, in fake pull folders and a fake export. The study is stood in for by a small module that has the three functions
the runner calls: it scores four AB1 cells at 1d and the three baselines with the study's own code (`prepare`,
`score_prepared`, `scored_from_results`) and writes the study's own artifacts (`write_artifacts`), and it gives the
nulls a fixed spread of draws instead of 200 surrogates of ten coins of hourly bars. The scan never reads the nulls, it
reads the stored figure and the artifacts. The run goes through the runner, so `runs.jsonl`, `result.json` and
`report.md` are the runner's own.

# CHOICE: the cell that must qualify is `ab1-rt20-t10-1d-f-d0`, and the signals of its entry id `rt20` are replaced for
# the run by a trend rule (the sign of the 20-bar return) on the planted drift, because a failed push or a retest of a
# random walk earns nothing and the synthetic world holds no flow. The scan does not recompute entry signals, it takes
# the trades from the file, so a run made from another rule is read exactly as one made from the real signals. The
# plain cell, `ab1-fp20-t10-1d-f-d0`, keeps the study's own signals.

Seeds: 37,900 to 37,999 only, each a literal, never the result of arithmetic. The run draws on 37,940 (module seed,
which the causal check of the runner uses) and 37,941 (sign seed), put into the declaration for the time of the run; the
study's causal cases are made from 37,930; the ten planted coins from 37,920 to 37,929. No registered or reserved seed
reaches anything that draws. The scan itself draws on its own seed, which is not AB1's.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import runpy
import shutil
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_scan_ab1 as sa
import test_sandbox_t1_bars as bt

from sandbox import EXPLORE_END_MS, ab1_declaration, pulls, runlog, runner, scan, scan_ab1, scan_t1, t1_signals
from sandbox.bars import DAY_MS, INTERVAL_MS
from sandbox.measures import HOUR_MS
from sandbox.studies import ab1_absorption_retest as m
from sandbox.studies import t1_time_series as t1_study

Cell = ab1_declaration.Cell
STUDY = "ab1_absorption_retest"
LOGGED = "sandbox.studies.ab1_absorption_retest"
COMMIT = "b" * 40
SCAN_NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
FAST_RESAMPLES = 100
E2E_DRAWS = 200
TIMEFRAMES = ("1h", "4h", "1d")
PLANTED_SEEDS = (37_920, 37_921, 37_922, 37_923, 37_924, 37_925, 37_926, 37_927, 37_928, 37_929)
CASE_SEED_TEST = 37_930
RUN_MODULE_SEED = 37_940
RUN_SIGN_SEED = 37_941


# 1. The registry entry


def test_the_registry_entry_validates_and_names_the_study() -> None:
    spec = scan.STUDIES[STUDY]

    scan.check_registry_counts(scan.STUDIES)
    assert spec.name == STUDY and spec.logged_name == m.__name__ == LOGGED
    assert spec.planned_cells == 195 == ab1_declaration.N_CHARGED == ab1_declaration.N_TRIAL_LINES + 3
    assert (spec.fitted, spec.fitted_keys, spec.eras) == (False, (), ("perp",))
    assert spec.timeframes == ("1h", "4h", "1d")
    assert (spec.book, spec.extra_charged_ids, spec.reader) == (False, (), "sandbox.scan_ab1")
    assert scan_ab1.__name__ == "sandbox.scan_ab1"
    assert len(spec.cells) == 96 == ab1_declaration.N_CELLS
    trial_ids = {ab1_declaration.cell_id(c) for c in ab1_declaration.trial_lines()}
    assert {cell.record_id for cell in spec.cells} | {cell.arm_id for cell in spec.cells} == trial_ids
    delay_zero = {ab1_declaration.cell_id(c) for c in ab1_declaration.expand_cells()}
    assert {cell.record_id for cell in spec.cells} == delay_zero
    assert {cell.baseline_id for cell in spec.cells} == set(ab1_declaration.control_ids())
    assert all(cell.record_id.endswith("-d0") and cell.arm_id == cell.record_id[:-1] + "1" for cell in spec.cells)
    assert spec.charged_ids == trial_ids | set(ab1_declaration.control_ids()) and len(spec.charged_ids) == 195


def test_a_cell_names_its_arm_and_the_baseline_of_its_own_timeframe() -> None:
    by_id = {cell.record_id: cell for cell in scan.STUDIES[STUDY].cells}

    cell = by_id["ab1-abs20-s2tp4-4h-f-d0"]

    assert cell.arm_id == "ab1-abs20-s2tp4-4h-f-d1" and cell.baseline_id == "ab1-baseline-4h"
    assert cell.timeframe == "4h"
    assert by_id["ab1-fp20-t10-1h-f-d0"].baseline_id == "ab1-baseline-1h"
    assert by_id["ab1-rt55-s2t40-1d-f-d0"].baseline_id == "ab1-baseline-1d"
    for record_id, spec_cell in by_id.items():
        cell_of_id = ab1_declaration.parse_cell_id(record_id)
        assert spec_cell.timeframe == cell_of_id.timeframe
        assert spec_cell.baseline_id == ab1_declaration.BASELINE_ID_FORM.format(tf=cell_of_id.timeframe)


def test_the_planned_count_is_23421_and_ab1_is_counted_once(tmp_path: Path) -> None:
    registry, briefs = scan.planned_parts()

    assert registry == {
        "m1_atlas": 52,
        "x1_cross_section": 3_370,
        "t1_time_series": 675,
        "c1m_carry_positioning": 1_272,
        "xs2_flow_activity": 329,
        "k1_combinations": 53,
        STUDY: 195,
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
    assert STUDY not in scan.PLANNED_BRIEFS and ab1_declaration.PLANNED_KEY == STUDY
    with pytest.raises(scan.ScanError, match="both PLANNED_BRIEFS and STUDIES"):
        scan.check_briefs_not_registered({STUDY: 195}, scan.STUDIES)
    scan.check_briefs_not_registered({}, scan.STUDIES)


def test_the_logged_name_is_the_name_the_runner_logs() -> None:
    assert scan.STUDIES[STUDY].logged_name == "sandbox.studies." + m.__name__.rsplit(".", 1)[1]


def test_the_entry_reads_its_config_and_its_market_through_the_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """# CHOICE: the entry's functions are tested by what they do (they route to `sandbox.scan_ab1`), not by the
    name of the private function of `scan.py` that the lead gives them."""
    spec = scan.STUDIES[STUDY]
    (tmp_path / scan_t1.CONFIG_FILE).write_text('{"a": 2}', encoding="utf-8")
    assert spec.config_of(tmp_path) == scan_ab1.config_of(tmp_path) == {"a": 2}
    (tmp_path / "report.md").write_text('# Run\n\n## Config\n\n```json\n{"a": 1}\n```\n', encoding="utf-8")
    assert spec.config_of(tmp_path) == {"a": 1}

    seen: list[tuple[Any, Any]] = []
    monkeypatch.setattr(scan_ab1, "load", lambda config, row: seen.append((config, row)) or "market")
    assert spec.load({"x": 1}, {"y": 2}) == "market" and seen == [({"x": 1}, {"y": 2})]


# 2. The world of a run, and the run through the runner


E2E_START_MS = (1_620_000_000_000 // DAY_MS) * DAY_MS  # 2021-05-03 00:00 UTC, about 3.7 years of bars
PLANTED_ENTRY = "rt20"
TREND_BARS = 20
PLANTED = "ab1-rt20-t10-1d-f-d0"
PLAIN = "ab1-fp20-t10-1d-f-d0"
E2E_LINES = (
    Cell("rt20", "t10", "1d", "f", 0),
    Cell("rt20", "t10", "1d", "f", 1),
    Cell("fp20", "t10", "1d", "f", 0),
    Cell("fp20", "t10", "1d", "f", 1),
)
E2E_EXTRA = ("ab1-baseline-1h", "ab1-baseline-4h")


def _planted_hourly(seed: int, price: float, count: int) -> pd.DataFrame:
    """Hourly bars whose daily drift follows a persistent regime (an AR(1) of 0.97 with a daily step of 0.0012 over a
    daily noise of about 0.02): a trend rule that follows it earns, a rule on a short lookback does not."""
    rng = np.random.default_rng(seed)
    days = count // 24 + 1
    drift = np.zeros(days)
    for day in range(1, days):
        drift[day] = 0.97 * drift[day - 1] + rng.normal(0.0, 0.0012)
    returns = np.repeat(drift, 24)[:count] / 24 + rng.normal(0.0, 0.004, count)
    close = price * np.exp(np.cumsum(returns))
    opens = np.concatenate(([price], close[:-1]))
    frame = bt.hourly(seed, price, count, E2E_START_MS)
    frame["open"], frame["close"] = opens, close
    frame["high"] = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.001, count)))
    frame["low"] = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.001, count)))
    return frame


def _build_planted_world(base: Path) -> dict[str, Path]:
    """The five inputs of the study: the pulls of the bars and of the funding (to the end of 2024), the export, and a
    `um-1m` folder that holds nothing but an empty `SHA256SUMS` (the reader never opens it)."""
    count = (EXPLORE_END_MS - E2E_START_MS) // HOUR_MS
    perp = {s: _planted_hourly(PLANTED_SEEDS[i], 10.0 * (i + 1), count) for i, s in enumerate(m.SIGNAL_COINS)}
    first = ((E2E_START_MS + 7 * HOUR_MS) // (8 * HOUR_MS)) * 8 * HOUR_MS
    settlements = bt.settle_rows(first, (EXPLORE_END_MS - 8 * HOUR_MS - first) // (8 * HOUR_MS) + 1)
    paths = bt.make_world(base, perp, funding={symbol: settlements for symbol in perp})
    minutes = base / "um-1m"
    minutes.mkdir()
    (minutes / "SHA256SUMS").write_text("", encoding="utf-8")
    paths["um-1m"] = minutes
    return paths


def _config_of(paths: dict[str, Path]) -> dict[str, Any]:
    """The config of the run, with the declaration hash that the study rebuilds from the fingerprints of the pulls."""
    datasets = [{"id": name, "path": str(paths[name]), "kind": kind} for name, kind in m.DATASET_KINDS.items()]
    _, declaration_hash = m.rebuild_declaration(runner.fingerprint(datasets))
    return {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": ab1_declaration.MODULE_SEED,
        "sign_seed": ab1_declaration.SIGN_SEED,
        "datasets": datasets,
        "declarationHash": declaration_hash,
    }


def _trend_signals(real: Any) -> Any:
    """`Prepared.signals` with the entry `rt20` replaced by a trend rule: long while the 20-bar return is positive,
    short while it is negative, on the bars where the unit is finite. Every other entry is the study's own."""

    def signals(self: Any, symbol: str, entry_id: str) -> Any:
        if entry_id != PLANTED_ENTRY:
            return real(self, symbol, entry_id)
        a = self.arrays[symbol]
        n = len(a.close)
        lead = np.full(n, np.nan)
        lead[TREND_BARS:] = a.close[TREND_BARS:] / a.close[:-TREND_BARS] - 1.0
        defined = np.isfinite(lead) & np.isfinite(a.unit)
        long = defined & (lead > 0.0)
        short = defined & (lead < 0.0)
        state = t1_signals.EntryState(
            defined=defined,
            long=long,
            short=short,
            exit_long=np.zeros(n, dtype=bool),
            exit_short=np.zeros(n, dtype=bool),
            first_defined=int(np.argmax(defined)) if defined.any() else None,
        )
        return state, long, short

    return signals


def _stand_in_study(paths: dict[str, Path]) -> Any:
    """The three functions the runner calls, for the four cells of the run and the three baselines."""
    market = t1_study.load_market({name: Path(paths[name]) for name in m.DATASET_KINDS})
    basis = m.Basis(
        frames={tf: m.bars_of(market, tf) for tf in TIMEFRAMES},
        funding={symbol: coin.funding for symbol, coin in market.items()},
        costs={symbol: m.cost_of(symbol) for symbol in market},
    )
    universe = ",".join(sorted(m.SIGNAL_COINS))

    def span_of(timeframe: str) -> tuple[int, int]:
        frames = list(basis.frames[timeframe].values())
        return (
            min(int(f["openTime"].iloc[0]) for f in frames),
            max(int(f["openTime"].iloc[-1]) + INTERVAL_MS[timeframe] for f in frames),
        )

    def plan(context: runner.Context) -> list[runner.Planned]:
        planned = [
            runner.Planned(
                record_id=ab1_declaration.cell_id(line),
                kind="trial",
                universe=universe,
                span=span_of(line.timeframe),
                input=m.INPUT_OF_ENTRY[line.entry],
                horizon=m.HORIZONS[line.timeframe],
                target="direction",
                configurations=1,
            )
            for line in E2E_LINES
        ]
        planned.extend(
            runner.Planned(
                record_id=control_id,
                kind="control",
                universe=universe,
                span=span_of(timeframe),
                input=m.CONTROL_INPUT,
                horizon=m.HORIZONS[timeframe],
                target="control",
                configurations=1,
            )
            for timeframe, control_id in zip(ab1_declaration.TIMEFRAMES, ab1_declaration.control_ids(), strict=True)
        )
        return planned

    def causal_cases(context: runner.Context) -> Any:
        return m.cases_for(CASE_SEED_TEST)

    def run(context: runner.Context, planned: list[runner.Planned]) -> runner.StudyOutput:
        scored: dict[str, m.Scored] = {}
        for timeframe in TIMEFRAMES:
            lines = [line for line in E2E_LINES if line.timeframe == timeframe]
            prep = m.prepare(basis.frames[timeframe], timeframe, basis.costs, basis.funding, profiles_by_symbol=None)
            for line in m.scored_from_results(basis, timeframe, m.score_prepared(prep, lines=lines)):
                scored[line.record_id] = line
        # CHOICE: the nulls are a fixed spread of draws, half the planted cell's own figure either way, the same for
        # every trial line and for both nulls. The planted cell lies above all of them (p of 1 in 201), a plain cell
        # near zero lies in the middle of them. No generator is used.
        spread = 0.5 * abs(scored[PLANTED].figure)
        draws = np.linspace(-spread, spread, E2E_DRAWS)
        cost = m.cost_text(list(basis.costs))
        results = []
        for item in planned:
            block = draws if item.kind == "trial" else None
            result, _, _ = m.to_result(item, scored[item.record_id], block, block, "", cost)
            results.append(result)
        report = m.write_artifacts([scored[item.record_id] for item in planned], basis, context.run_dir)
        return runner.StudyOutput(results=results, sections=[], artifacts=list(report.names), header=[])

    return types.SimpleNamespace(plan=plan, causal_cases=causal_cases, run=run)


@pytest.fixture(scope="module")
def planted_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, runner.RunRecord, dict[str, Any]]:
    """The four cells (a trend cell and a plain cell, each with its delay arm) and the three baselines, run once
    through the runner on ten coins of hourly bars from 2021-05-03 to 2024-12-31, with funding to the end."""
    base = tmp_path_factory.mktemp("scan-ab1-run")
    revision = base / "REVISION"
    revision.write_text(COMMIT + "\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ab1_declaration, "MODULE_SEED", RUN_MODULE_SEED)
        patch.setattr(ab1_declaration, "SIGN_SEED", RUN_SIGN_SEED)
        patch.setattr(m.Prepared, "signals", _trend_signals(m.Prepared.signals))
        paths = _build_planted_world(base)
        config = _config_of(paths)
        record = runner.run_study(
            _stand_in_study(paths),
            LOGGED,
            config,
            base / "out",
            revision_file=revision,
            now=lambda: datetime(2026, 12, 13, 11, 0, tzinfo=UTC),
        )
    return base / "out", record, config


def _cut_spec() -> scan.StudySpec:
    """The AB1 entry cut to the two cells of the run: 2 cells, 2 arms, the baseline of their timeframe and the two
    baselines of the others, 7 records in all."""
    full = scan.STUDIES[STUDY]
    cells = tuple(cell for cell in full.cells if cell.record_id in (PLANTED, PLAIN))
    spec = dataclasses.replace(full, planned_cells=7, cells=cells, extra_charged_ids=E2E_EXTRA)
    assert len(spec.charged_ids) == spec.planned_cells == 7
    return spec


@pytest.fixture
def cut_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cut registry, and the seeds of the run in the declaration (the reader's `parse_config` compares the config's
    seeds with the declared ones)."""
    monkeypatch.setattr(ab1_declaration, "MODULE_SEED", RUN_MODULE_SEED)
    monkeypatch.setattr(ab1_declaration, "SIGN_SEED", RUN_SIGN_SEED)
    monkeypatch.setattr(scan, "STUDIES", {STUDY: _cut_spec()})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {})
    monkeypatch.setattr(scan, "RESAMPLES", FAST_RESAMPLES)


@pytest.fixture
def root(planted_run: Any, tmp_path: Path, cut_registry: None) -> Path:
    """A fresh copy of the run's output root, with the config file copied into the run folder (the report of an AB1 run
    prints no config, see `scan_t1.config_of`)."""
    target = tmp_path / "out"
    shutil.copytree(planted_run[0], target)
    (run_dir,) = (target / "runs" / LOGGED).iterdir()
    (run_dir / scan_t1.CONFIG_FILE).write_text(json.dumps(planted_run[2]), encoding="utf-8")
    return target


def _run_dir(root: Path) -> Path:
    (path,) = (root / "runs" / LOGGED).iterdir()
    return path


# 3. A scan of the run


def test_a_scan_of_an_ab1_run_names_the_planted_cell_and_not_the_plain_one(root: Path) -> None:
    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    text = paths[1].read_text(encoding="utf-8")
    assert [p.name for p in paths] == ["scan.json", "scan.md"] and paths[0].parent == root / "scans" / STUDY
    cells = {cell["recordId"]: cell for cell in record["cells"]}
    planted, plain = cells[PLANTED], cells[PLAIN]
    assert planted["status"] == plain["status"] == "eligible"
    assert {number: planted["items"][number]["outcome"] for number in "123456"} == dict.fromkeys("123456", "pass")
    assert planted["qualifies"] is True and plain["qualifies"] is False
    assert [entry["recordId"] for entry in record["qualifying"]] == [PLANTED]
    assert record["nominee"]["recordId"] == PLANTED and f"Nominated for a sealed read: {PLANTED}" in text
    assert planted["delayArm"] == "ab1-rt20-t10-1d-f-d1" and planted["baseline"] == "ab1-baseline-1d"
    assert planted["series"]["heldCoinDays"] > 0 and planted["series"]["uncoveredCoinDays"] == 0
    assert planted["series"]["coins"] == 10 and planted["baselineSeries"]["heldCoinDays"] > 0
    assert planted["series"]["firstDay"] == "2021-05-03" and planted["series"]["lastDay"] == "2024-12-31"
    assert record["counts"] == {"cells": 2, "excluded": 0, "ineligible": 0, "eligible": 2, "qualifying": 1}
    assert (
        record["trials"]["plannedInRegistry"] == {STUDY: 7} and record["trials"]["plannedInBriefsNotRegistered"] == {}
    )
    assert record["loggedStudy"] == LOGGED and record["fitted"] is False


def test_the_scan_record_of_ab1_has_the_fields_of_the_record_of_m1(root: Path) -> None:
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
    assert len(record["fundingRowChecks"]) == 10
    assert set(record["cells"][0]) >= {"recordId", "delayArm", "baseline", "series", "delayArmSeries", "items"}
    assert record["nominee"]["power"]["days"] == scan.SEALED_DAYS


def test_a_cell_with_a_figure_and_no_p_sign_reads_n_a_as_in_m1_and_is_not_failed_for_it(root: Path) -> None:
    rows = [json.loads(line) for line in (root / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row["recordId"] == PLANTED:
            del row["figures"][0]["extra"]["pSign"]
    (root / runlog.RUNS_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    run_dir = _run_dir(root)
    result = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    result["rows"] = rows
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(result), encoding="utf-8")

    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    planted = next(cell for cell in record["cells"] if cell["recordId"] == PLANTED)
    assert planted["items"]["5"]["outcome"] == "n/a"
    assert planted["qualifies"] is True and record["nominee"]["recordId"] == PLANTED


def test_a_run_with_a_row_that_is_not_ok_yields_no_cell(root: Path) -> None:
    rows = [json.loads(line) for line in (root / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    rows[1]["status"] = "failed"
    (root / runlog.RUNS_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    assert scan.complete_runs(root, LOGGED) == []
    with pytest.raises(scan.ScanError, match="no run of ab1_absorption_retest"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    assert not (root / "scans").exists()


def test_the_ab1_reader_never_reads_the_run_log_and_run_scan_picks_runs_through_complete_runs(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = ast.parse(Path(scan_ab1.__file__).read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    assert not names & {"RUNS_FILE", "INTENTS_FILE", "read_jsonl", "_read_log", "complete_runs", "_load_logs"}
    strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert not {"runs.jsonl", "intents.jsonl"} & strings

    calls: list[str] = []
    real = scan.complete_runs
    monkeypatch.setattr(scan, "complete_runs", lambda *a, **k: calls.append(a[1]) or real(*a, **k))
    scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    assert calls == [LOGGED]


def test_the_reader_opens_no_file_of_the_sealed_span_and_no_network_module() -> None:
    tree = ast.parse(Path(scan_ab1.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    } | {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert not imported & {"socket", "urllib", "http", "requests", "subprocess", "ftplib"}
    assert EXPLORE_END_MS == int(datetime(2025, 1, 1, tzinfo=UTC).timestamp() * 1000)


def test_a_scan_never_opens_the_minute_pull(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Path] = []
    real = pulls.open_pull

    def spy(directory: Any) -> Any:
        opened.append(Path(directory))
        return real(directory)

    monkeypatch.setattr(pulls, "open_pull", spy)

    scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    names = {path.name for path in opened}
    assert names == {"um-1h", "um-1d", "um-funding"}


def test_the_registry_entry_loads_the_same_market_as_the_reader(planted_run: Any, cut_registry: None) -> None:
    config = planted_run[2]

    market = scan.STUDIES[STUDY].load(config, {})

    again = scan_ab1.load(config, {})
    assert market.hour_span == again.hour_span and set(market.bars) == set(TIMEFRAMES)
    assert set(market.funding) == set(m.SIGNAL_COINS)


def test_the_scan_refuses_a_hash_that_does_not_match_and_names_the_artifact(root: Path) -> None:
    run_dir = _run_dir(root)
    with open(run_dir / m.TRADES_FILE, "ab") as handle:
        handle.write(b"x")

    with pytest.raises(scan.ScanError, match=r"artifact trades\.parquet of run .* does not match its hash"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


def test_verify_artifacts_of_ab1_agrees_with_the_scan_where_both_apply_and_adds_the_weight_refusal(root: Path) -> None:
    run_dir = _run_dir(root)
    (pick,) = scan.complete_runs(root, LOGGED)

    checked = scan_ab1.verify_artifacts(run_dir, pick)

    assert [entry["path"] for entry in checked] == list(m.ARTIFACT_FILES)
    assert scan.verify_artifacts(run_dir, pick) == checked  # the same files, the same hashes, the same order

    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    with open(run_dir / m.DAILY_FILE, "ab") as handle:
        handle.write(b"x")
    for check in (scan.verify_artifacts, scan_ab1.verify_artifacts):
        with pytest.raises(scan.ScanError, match=r"artifact daily\.parquet of run .* does not match its hash"):
            check(run_dir, pick)
    (run_dir / m.DAILY_FILE).unlink()
    for check in (scan.verify_artifacts, scan_ab1.verify_artifacts):
        with pytest.raises(scan.ScanError, match=r"artifact daily\.parquet of run .* is missing"):
            check(run_dir, pick)
    payload["rows"] = payload["rows"][:-1]
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")
    for check in (scan.verify_artifacts, scan_ab1.verify_artifacts):
        with pytest.raises(scan.ScanError, match="disagrees with the rows of run"):
            check(run_dir, pick)


def test_a_result_that_lists_only_one_of_the_two_artifacts_is_refused(root: Path) -> None:
    run_dir = _run_dir(root)
    (pick,) = scan.complete_runs(root, LOGGED)
    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    payload["artifacts"] = [entry for entry in payload["artifacts"] if entry["path"] != m.TRADES_FILE]
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(scan.ScanError, match="lists no artifact trades.parquet"):
        scan_ab1.verify_artifacts(run_dir, pick)


def test_a_trades_file_with_a_weight_column_is_refused_by_verify_artifacts_when_its_hash_is_listed(
    root: Path,
) -> None:
    run_dir = _run_dir(root)
    (pick,) = scan.complete_runs(root, LOGGED)
    path = run_dir / m.TRADES_FILE
    source = pq.ParquetFile(path)
    tables = [
        source.read_row_group(g).append_column("weight", pa.array(np.ones(source.metadata.row_group(g).num_rows)))
        for g in range(source.metadata.num_row_groups)
    ]
    path.unlink()
    with pq.ParquetWriter(path, tables[0].schema) as writer:
        for table in tables:
            writer.write_table(table)
    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    for entry in payload["artifacts"]:
        if entry["path"] == m.TRADES_FILE:
            entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")

    scan.verify_artifacts(run_dir, pick)  # the scan's own check reads no schema
    with pytest.raises(scan.ScanError, match="holds a weight column"):
        scan_ab1.verify_artifacts(run_dir, pick)


def test_a_run_that_plans_other_records_than_the_registry_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = dataclasses.replace(scan.STUDIES[STUDY], extra_charged_ids=())
    monkeypatch.setattr(scan, "STUDIES", {STUDY: dataclasses.replace(spec, planned_cells=5)})

    with pytest.raises(scan.ScanError, match="planned 7 charged configurations"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_run_as_a_module_the_scan_catches_the_errors_of_the_ab1_reader(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`python -m sandbox.scan` runs the file as `__main__` and the reader imports it again as `sandbox.scan`: the
    error of the reader must still be the one `main` catches."""
    run_dir = _run_dir(root)
    with open(run_dir / m.TRADES_FILE, "ab") as handle:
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
    assert captured.err.startswith("scan refused: artifact trades.parquet of run ")


def test_the_config_is_checked_against_the_run_hash_whatever_the_file_says(root: Path, planted_run: Any) -> None:
    run_dir = _run_dir(root)
    config = planted_run[2]

    assert scan.STUDIES[STUDY].config_of(run_dir) == config
    assert runner.config_hash(scan_ab1.config_of(run_dir)) == planted_run[1].rows[0]["configHash"]

    (run_dir / scan_t1.CONFIG_FILE).write_text(json.dumps({**config, "declarationHash": "f" * 64}), encoding="utf-8")
    with pytest.raises(scan.ScanError, match="does not give its configHash"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    (run_dir / scan_t1.CONFIG_FILE).unlink()
    with pytest.raises(scan.ScanError, match="prints no config and .*config.json does not exist"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


def test_the_cli_of_the_scan_names_a_reader_error_in_one_line(
    root: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run_dir = _run_dir(root)
    with open(run_dir / m.TRADES_FILE, "ab") as handle:
        handle.write(b"x")
    briefs = tmp_path / "briefs"
    briefs.mkdir()

    code = scan.main(
        ["--out-root", str(root), "--study", STUDY, "--program-count", "4500", "--briefs-dir", str(briefs)]
    )

    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    assert captured.err.startswith("scan refused: artifact trades.parquet of run ") and captured.err.count("\n") == 1


# 4. Seeds


def test_this_file_draws_on_its_own_seeds_only() -> None:
    source = Path(__file__).read_text(encoding="utf-8")
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)

    assert sa.seed_problems(source, 37_900, 37_999) == []
    assert sa._int_literals(source).isdisjoint(forbidden)
    assert all(37_900 <= seed <= 37_999 for seed in (*PLANTED_SEEDS, CASE_SEED_TEST, RUN_MODULE_SEED, RUN_SIGN_SEED))
    assert len({*PLANTED_SEEDS, CASE_SEED_TEST, RUN_MODULE_SEED, RUN_SIGN_SEED}) == 13
