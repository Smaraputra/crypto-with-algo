"""The scan of clause C1 of the sandbox confirmation rule. SANDBOX, exploration, no claim.

At the end of a module the scan reads a finished run and lists, in a fixed order, the cells that meet the conditions
of C1. It names the nominee mechanically so that no person picks a candidate after looking at results. It runs once
per study. The rule text is `.superpowers/research/reports/2026-12-02 sandbox confirmation rule draft.md` (draft 5),
and where this module and that text differ the text decides.

    python -m sandbox.scan --out-root OUT --study m1_atlas --program-count N [--replacement RUNID --defect-note TEXT]

The scan writes `OUT/scans/STUDY/scan.json` and `scan.md`, never overwrites them and prints only their two paths and
the line "scan written". Every bar and funding row it reads comes from the study's own loaders, which cut at the end
of exploration (`sandbox.EXPLORE_END_MS`). Nothing here opens the sealed span, and nothing outside the code changes
that. `HISTORY_END_MS` is used only to count how many complete bars a timeframe gives inside the sealed span, never to
load anything.

The scan refuses to run when `OUT/scans/STUDY/scan.json` or `scan.md` exists. It never nominates a cell that an earlier
scan record in `OUT/scans/*/scan.json` listed, nor one whose record id matches an entry of `OUT/scans/STUDY/closed.json`
(a JSON list of record ids or `fnmatch` patterns that a person writes after a sealed read closes a neighbour set).

The study registry `STUDIES` is the one part that later briefs extend, before their study runs.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib
import json
import math
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from r4 import data as r4_data
from r4 import stats as r4_stats
from sandbox import (
    EXPLORE_END_MS,
    HISTORY_END_MS,
    ab1_declaration,
    as1_declaration,
    briefcount,
    c1m_declaration,
    k1_declaration,
    runlog,
    runner,
    sh1_declaration,
    t1_declaration,
    t1_signals,
    x1_declaration,
    xs2_declaration,
)
from sandbox import book as book_engine
from sandbox.atlas import bar_returns
from sandbox.bars import DAY_MS, INTERVAL_MS, MONDAY_OFFSET_MS, WEEK_MS
from sandbox.measures import DEFAULT_FUNDING_HOURS, HOUR_MS, trade_funding
from sandbox.studies import m1_atlas

SEED = 20261202
RESAMPLES = 10_000
MEAN_BLOCK_DAYS = 20
UNCOVERED_MAX_PERCENT = 1
NULL_P_MAX = 0.01
DEFLATED_MIN = 0.95
SELECTION_SIGNED = "signed"
SELECTION_MODULE = "module"
MODULE_LEVEL = 0.05  # Amendment 5, the owner's choice of 2026-12-13
MODULE_FLOOR = 200  # Amendment 5 A5.2
MODULE_CAP = 10  # Amendment 5 A5.1 item 3
# The studies that were registered before Amendment 5: the code refuses the module line for each of them by name.
SIGNED_ONLY = frozenset(
    {
        "m1_atlas",
        "x1_cross_section",
        "t1_time_series",
        "c1m_carry_positioning",
        "xs2_flow_activity",
        "k1_combinations",
        "ab1_absorption_retest",
    }
)
# Amendment 6 (A6.6 item 2). The studies of `SIGNED_ONLY` exist at the approval and the owner decided none of them for
# coverage, so each reads as not covered: the registry holds no value of `centered` for them. A study of
# `NEVER_CENTERED` is refused the corrected value by name: those seven, DR1 and DR2 (A6.6 item 2).
NOT_COVERED_AT_APPROVAL = frozenset(
    {
        "m1_atlas",
        "x1_cross_section",
        "t1_time_series",
        "c1m_carry_positioning",
        "xs2_flow_activity",
        "k1_combinations",
        "ab1_absorption_retest",
    }
)
NEVER_CENTERED = NOT_COVERED_AT_APPROVAL | frozenset({"dr1_depth_rank", "dr2_depth_fade_banded"})
IDENTITY_TOLERANCE = 1e-12  # Amendment 6, A6.2: the largest gap between the means of the two series
# CHOICE: the residual of the printed regression of A6.3 counts as zero when its sum of squares is at most this share
# of the sum of squares of the cell's values about their mean. A fit that is exact in the algebra leaves a residual of
# about 1e-32 of that sum in floating point, so a test of exactly 0.0 would never hold.
REGRESSION_FIT_TOLERANCE = 1e-20
SIGN_P_MAX = 0.05
BASELINE_P_MAX = 0.05
MIN_YEAR_DAYS = 180
MIN_YEARS = 3
SEALED_BARS_FLOOR = 250
SEALED_LEVEL_Z = 2.3263
SEALED_DAYS = (HISTORY_END_MS - EXPLORE_END_MS) // DAY_MS
ITEMS = (1, 2, 3, 4, 5, 6, 7)

SCANS_DIR = "scans"
SCAN_JSON = "scan.json"
SCAN_MD = "scan.md"
CLOSED_FILE = "closed.json"
RESULT_FILE = "result.json"
NO_CANDIDATE = "No cell qualifies. No candidate."
FUNDING_FRAME_NOTE = (
    "The funding frame charged belongs to the pull whose fingerprint the run logged: the fingerprint of every dataset "
    "(its SHA256SUMS file) was checked against the run log, and the zip files are not hashed again."
)
DOES_NOT_DECIDE = "does not decide"
INFORMS = "informs the owner, does not decide"
FORBIDDEN_WORDS = ("validated", "confirmed", "works", "proven", "edge found")

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_CONFIG_RE = re.compile(r"^## Config\n\n```json\n(.*?)\n```", re.DOTALL | re.MULTILINE)


class ScanError(Exception):
    """Raised when the scan cannot run or refuses to: the message is one line and names what is wrong."""


# The study registry.

# The charged cells (trials and controls) planned in module briefs that are written and whose study is not yet in
# `STUDIES`, by study name. Clause C1 counts them in N. When a brief's study registers, its entry moves from here to
# `STUDIES` (a key in both raises at import). X1's moved on registering: 3,360 trials and 10 controls (study brief
# `briefs/X1-cross-section.md`, section "Trials"), now `STUDIES["x1_cross_section"].planned_cells`.
PLANNED_BRIEFS: dict[str, int] = {
    # Module briefs written and not yet registered, counted in N by clause C1 ("written by the day of the scan").
    # T1's 336 cells x 2 + 3 controls (brief `T1-time-series-exits-draft4.md`, "The count") moved to `STUDIES` on
    # registering, 675 cells, and C1m's 632 cells x 2 + 8 controls (brief `C1m-carry-positioning-draft5.md`) moved to
    # `STUDIES` on registering, 1,272 charged records. When a brief's study registers, its entry moves to `STUDIES`.
    # XS2's 329 (brief `XS2-flow-activity-draft4.md`: 160 cells x 2 + 9 controls, `xs2_declaration.PLANNED_CHARGED`)
    # moved to `STUDIES` on registering, 329 charged records.
    # K1's 61 (brief `K1-combinations-draft6.md`, "The count": the largest charged count still possible on the day the
    # brief was final for its count, held and never lowered, K1 rulings 84 and 127) moved to `STUDIES` on registering,
    # at its real charged count of 53 (`k1_declaration.counts_for`). By the owner's answer of 2026-12-07 (K1 ruling
    # 319, "Keep N at 5,759") the difference to the held count stays here as `k1_combinations_unrun`: 61 - 53 = 8.
    # It is not a study, it is counted in N until K1's own scan, and `STUDIES` holds no key of this name.
    "k1_combinations_unrun": 8,
    # AB1's 195 (brief `AB1-absorption-and-retest-draft4.md`, final by the lead's ruling 28 of 2026-12-13 after Stage 0
    # removed nothing: 96 cells x 2 + 3 baselines) moved to `STUDIES` on registering, 195 charged records.
    # DR1's 4 (brief `DR1-depth-rank-draft5.md`, "The count and N": four charged trial cells, approved by the owner on
    # 2026-12-13). No scan reads that study, so its count never moves to `STUDIES`: it is a held count, as
    # `k1_combinations_unrun` is, and `STUDIES` holds no key of this name.
    "dr1_depth_rank": 4,
    # Counts of older drafts that were never run (owner 2026-12-13, "Count all of them": the brief-count rule of that
    # day reaches back to drafts written before it, the largest count over a module's drafts, once). A `_drafts` key
    # holds the largest count a draft of the module stated, less what this file already holds for the module. They are
    # held counts, as `k1_combinations_unrun` is: no scan reads them and `STUDIES` holds no key of these names.
    # T1: `T1-time-series-exits-draft1.md` planned 1,542 (675 registered, 867 for a held run that never ran).
    # C1m: `C1m-carry-positioning-draft1.md` planned 1,416 (1,272 registered). XS2: drafts 1 and 2 planned 745 (329
    # registered). K1: drafts 1 and 2 named up to 93 (53 registered and 8 held above, which stay as they are).
    "t1_time_series_drafts": 867,
    "c1m_carry_positioning_drafts": 144,
    "xs2_flow_activity_drafts": 416,
    "k1_combinations_drafts": 32,
    # Three drafts of 2026-12-01 that were never gated and never run: `M2-formation.md` 78 cells, `M3-reaction.md`
    # "about 380" and `M4-models.md` "about 260". No registered study bears their names.
    "m2_formation": 78,
    "m3_reaction": 380,
    "m4_models": 260,
    # DR2's 4 (brief `DR2-depth-fade-banded-draft1.md`, "Charged count: 4, study key dr2_depth_fade_banded": four
    # charged trial cells of a banded 4h depth fade, drafted on the owner's "Yes, draft it" of 2026-12-14). Counted
    # from the day its draft is in the briefs folder, approved or not (the brief-count rule). No scan reads it, so it
    # is a held count, as `dr1_depth_rank` is, and `STUDIES` holds no key of this name.
    "dr2_depth_fade_banded": 4,
    # SH1's 287 moved to `STUDIES` by brief 57e2 (2026-12-16).
    # PZ1's 6 (brief `PZ1-positioning-fade-banded-draft5.md`, "Charged count: 6, study key
    # pz1_positioning_fade_banded": three z windows times two bands of a banded 4h fade of the account long/short
    # ratio on the ten signal coins). Counted from the owner's approval of 2026-12-15 ("Approve draft 5
    # (Recommended)"). A diagnostic that never nominates: no scan reads it and `STUDIES` holds no key of this name,
    # so it is a held count, as `dr1_depth_rank` and `dr2_depth_fade_banded` are.
    "pz1_positioning_fade_banded": 6,
    # PM1's 25 (brief `PM1-positioning-module-draft11.md`, "Charged count: 25, study key pm1_positioning_module": a
    # banded 4h fade of two long/short ratios on the ten signal coins, 24 trial lines and one baseline). The archive
    # holds no top-trader ratio for most of 2022, so its 12 top-trader lines are dropped and never run (the held
    # `_unrun` key). The owner chose on 2026-12-16 "Run all-accounts half as diagnostic": 13 lines that never
    # nominate. No scan reads them and `STUDIES` holds no key of this name, so they are a held count.
    "pm1_positioning_module": 13,
    "pm1_positioning_module_unrun": 12,
    # TF1's 7 (brief `TF1-taker-flow-checks-draft4.md`, "Charged count: 7, study key tf1_taker_flow_checks": checks of
    # one fixed weekly taker flow rule on stored results before 2025). No scan reads that study and `STUDIES` holds no
    # key of this name, so it is a held count, as `dr1_depth_rank` is. One more figure of TF1, its tested Sharpe at the
    # charged cost, was worked out by formula beside the 7 and is held under its own key.
    "tf1_taker_flow_checks": 7,
    "tf1_charged_sharpe_extra": 1,
    # TF2's 3 (brief `TF2-taker-flow-spot-2018-2019`, "Charged count: 3, study key tf2_taker_flow_spot": TF1's fixed
    # rule on Binance spot prices of 2018 and 2019, before costs, after costs, and fresh less stale scores). No scan
    # reads that study and `STUDIES` holds no key of this name, so it is a held count.
    "tf2_taker_flow_spot": 3,
    # Scores that other sessions computed on stored results before 2025 outside any registered study (owner 2026-12-24,
    # "Count all 14,527 (Recommended)"): an upper count, closed by the note `count-closed.md` of TF1, and one more score
    # made after the closing, counted by the same rule. It is a held count, no brief states it and `STUDIES` holds no
    # key of this name.
    "edge_audit_scores": 14_528,
    # AS1's 425 moved to `STUDIES` by brief 62g (2026-12-22).
}


@dataclass(frozen=True)
class CellSpec:
    """A cell that may be nominated: a charged trial with a fill delay of zero bars, with its delay arm and baseline."""

    record_id: str
    family: str
    parameter: int
    timeframe: str
    arm_id: str
    baseline_id: str


@dataclass(frozen=True)
class Market:
    """What the run read, as the study's own loaders give it: perp bars and cost per side by timeframe and coin.

    `hour_span` holds, per coin, the open of its first perp 1h bar and the close of its last: the reference of the
    gaps of kinds (b) and (c), whatever the timeframe of the cell.
    """

    bars: Mapping[str, Mapping[str, pd.DataFrame]]
    costs: Mapping[str, Mapping[str, float]]
    funding: Mapping[str, pd.DataFrame]
    hour_span: Mapping[str, tuple[int, int]]


@dataclass(frozen=True)
class StudySpec:
    """What the scan knows about one study.

    `timeframes` are those that may be nominated, `cells` cover every timeframe the study can log. `load` reloads the
    run's bars, funding and cost per side from the run's config with the study's own code. `config_of` finds that
    config in the run's folder. `fitted_keys` are the config keys that hold the refit schedule, the penalty grid and
    the training window of a fitted model.

    A book study (Amendment 2) sets `book`: a cell with a figure and no `pSign` fails item 5. `extra_charged_ids` are
    charged records that no cell, arm or baseline names (X1's equal-weight controls). `reader` names a module for a
    study that writes no `trades.parquet`: it holds `verify_artifacts(run_dir, run)`, `judged_rows(rows)` and
    `series_reader(run_dir, market, rows)`, and is imported on use because it imports this module. A study with no
    `reader` is read as M1 is.

    `selection` names the line of item 2 (Amendment 5): `SELECTION_SIGNED`, the default, is the line of the signed
    rule, and `SELECTION_MODULE` is the module-wide line, which a module of A5.1 opts into. A module study lists in
    `neighbours` the registered studies of its brief (A5.1, sorted) and holds its `place` among the first ten.
    `check_selection` refuses a registry that breaks these rules.

    `centered` names the corrected item 2 of Amendment 6 (A6.6 item 2): None for a study that existed at the approval
    (`NOT_COVERED_AT_APPROVAL`), True for a covered study, False for a later study that is not covered. A later entry
    carries an explicit True or False, and `check_centered` refuses a registry that breaks the rules of its name.
    """

    name: str
    logged_name: str
    planned_cells: int
    fitted: bool
    fitted_keys: tuple[str, ...]
    eras: tuple[str, ...]
    timeframes: tuple[str, ...]
    cells: tuple[CellSpec, ...]
    config_of: Callable[[Path], dict[str, Any]]
    load: Callable[[dict[str, Any], Mapping[str, Any]], Market]
    book: bool = False
    extra_charged_ids: tuple[str, ...] = ()
    reader: str | None = None
    selection: str = SELECTION_SIGNED
    neighbours: tuple[str, ...] = ()
    place: int | None = None
    centered: bool | None = None

    @property
    def charged_ids(self) -> frozenset[str]:
        """Every charged record the study's cells rest on: each cell, its delay arm and its baseline, and the
        records that no cell names."""
        ids: set[str] = set(self.extra_charged_ids)
        for cell in self.cells:
            ids.update((cell.record_id, cell.arm_id, cell.baseline_id))
        return frozenset(ids)


def complete_bars_in_sealed_span(timeframe: str) -> int:
    """The complete bars of a timeframe that open at or after `EXPLORE_END_MS` and close by `HISTORY_END_MS`.

    Only the count is computed, from the two constants and the step. Weekly bars sit on the Monday grid.
    """
    step = INTERVAL_MS[timeframe]
    offset = MONDAY_OFFSET_MS if step == WEEK_MS else 0
    first = -((offset - EXPLORE_END_MS) // step) * step + offset
    return max(0, (HISTORY_END_MS - first) // step)


def _report_config(run_dir: Path) -> dict[str, Any]:
    """The config that the run printed in its report, which `config_hash` is then checked against."""
    try:
        text = (run_dir / "report.md").read_text(encoding="utf-8")
    except OSError as exc:
        raise ScanError(f"the report of the run is unreadable ({run_dir / 'report.md'}): {exc}") from exc
    found = _CONFIG_RE.search(text)
    if found is None:
        raise ScanError(f"the report {run_dir / 'report.md'} holds no Config section")
    try:
        config = json.loads(found.group(1))
    except json.JSONDecodeError as exc:
        raise ScanError(f"the Config section of {run_dir / 'report.md'} is not JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ScanError(f"the Config section of {run_dir / 'report.md'} is not an object")
    return config


def _m1_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The perp bars, funding and cost per side of an M1 run, from the study's own loading and segment code."""
    settings = m1_atlas.parse_config(config)
    datasets = tuple(dict(entry) for entry in row["datasets"])
    context = runner.Context(
        config=config,
        study=str(row["study"]),
        commit=str(row["commit"]),
        config_hash=str(row["configHash"]),
        datasets=datasets,
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=bool(config["include_holdout_a"]),
        include_lockbox=bool(config["include_lockbox"]),
        seed=int(config["seed"]),
        run_dir=Path("."),
    )
    # The study caches its last load. The scan reads the files again so that it holds what is on disk now.
    m1_atlas._load_coins.cache_clear()
    data = m1_atlas.load_market(context, settings)
    inputs = m1_atlas.draw_inputs(data, settings)
    perp = {timeframe: segment for (era, timeframe), segment in inputs.items() if era == "perp"}
    return Market(
        bars={timeframe: dict(segment.bars) for timeframe, segment in perp.items()},
        costs={timeframe: dict(segment.costs) for timeframe, segment in perp.items()},
        funding={symbol: coin.funding for symbol, coin in data.items()},
        hour_span={
            symbol: (
                int(coin.bars["perp"]["1h"]["openTime"].iloc[0]),
                int(coin.bars["perp"]["1h"]["openTime"].iloc[-1]) + HOUR_MS,
            )
            for symbol, coin in data.items()
        },
    )


def _m1_cells() -> tuple[CellSpec, ...]:
    """Every D2 and D4 rule with a fill delay of zero on every timeframe, with its delay arm and its baseline."""
    baseline = next(rule for rule in m1_atlas.RULES if rule.family == m1_atlas.BASELINE)
    cells = []
    for rule in m1_atlas.RULES:
        if rule.family == m1_atlas.BASELINE or rule.lag != 0:
            continue
        arm = next(
            other
            for other in m1_atlas.RULES
            if (other.family, other.parameter) == (rule.family, rule.parameter) and other.lag == 1
        )
        for timeframe in m1_atlas.TIMEFRAMES:
            cells.append(
                CellSpec(
                    record_id=rule.record_id(timeframe),
                    family=rule.family,
                    parameter=rule.parameter,
                    timeframe=timeframe,
                    arm_id=arm.record_id(timeframe),
                    baseline_id=baseline.record_id(timeframe),
                )
            )
    return tuple(cells)


X1_READER = "sandbox.scan_x1"


def _x1_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The market of an X1 run, from `sandbox.scan_x1` (imported on use: that module imports this one)."""
    return importlib.import_module(X1_READER).load(config, row)


def _x1_config(run_dir: Path) -> dict[str, Any]:
    """The config of an X1 run, from `sandbox.scan_x1`: its report prints none, see `scan_x1.config_of`."""
    return importlib.import_module(X1_READER).config_of(run_dir)


def _x1_cells() -> tuple[CellSpec, ...]:
    """The 1,680 delay-0 cells of X1, each with its delay-1 partner and the flat baseline `x1-baseline-flat`.

    The family of a cell is its signal and direction and its parameter the lookback (the study has more axes: the
    full id names them all).
    """
    cells = []
    for cell in x1_declaration.expand_cells():
        cells.append(
            CellSpec(
                record_id=book_engine.cell_id(cell),
                family=f"{cell.signal}-{cell.direction}",
                parameter=cell.L,
                timeframe="1d",
                arm_id=book_engine.cell_id(replace(cell, delay=1)),
                baseline_id=x1_declaration.BASELINE_FLAT_ID,
            )
        )
    return tuple(cells)


T1_READER = "sandbox.scan_t1"


def _t1_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The market of a T1 run, from `sandbox.scan_t1` (imported on use: that module imports this one)."""
    return importlib.import_module(T1_READER).load(config, row)


def _t1_config(run_dir: Path) -> dict[str, Any]:
    """The config of a T1 run, from `sandbox.scan_t1`: its report prints none, see `scan_t1.config_of`."""
    return importlib.import_module(T1_READER).config_of(run_dir)


def _t1_cells() -> tuple[CellSpec, ...]:
    """The 336 delay-0 cells of T1, each with its delay-1 partner and the baseline `t1-baseline-<tf>` of its timeframe.

    # CHOICE: the family of a cell is its entry and exit rule and its parameter the first number of the entry id (the
    # full id names the rest). Both are labels of the record only: no item reads them.
    """
    cells = []
    for cell in t1_declaration.expand_cells():
        cells.append(
            CellSpec(
                record_id=t1_declaration.cell_id(cell),
                family=f"{cell.entry}-{cell.exit}",
                parameter=t1_signals.parse_entry(cell.entry).params[0],
                timeframe=cell.timeframe,
                arm_id=t1_declaration.cell_id(replace(cell, delay=1)),
                baseline_id=t1_declaration.BASELINE_ID_FORM.format(tf=cell.timeframe),
            )
        )
    return tuple(cells)


C1M_READER = "sandbox.scan_c1m"


def _c1m_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The market of a C1m run, from `sandbox.scan_c1m` (imported on use: that module imports this one)."""
    return importlib.import_module(C1M_READER).load(config, row)


def _c1m_config(run_dir: Path) -> dict[str, Any]:
    """The config of a C1m run, from `sandbox.scan_c1m`: its report prints none, see `scan_c1m.config_of`."""
    return importlib.import_module(C1M_READER).config_of(run_dir)


def _c1m_cells() -> tuple[CellSpec, ...]:
    """The 632 delay-0 cells of C1m, each with its delay-1 partner and its baseline: the 576 book cells with the flat
    baseline `c1m-baseline-flat` and the 56 single-coin cells with `c1m1-baseline`.

    One study holds both kinds, so it has one entry and the scan names at most one nominee for the module. `book` is set
    on the entry: it only changes `item_5` for a cell that has a figure and no `pSign` (it fails instead of reading
    n/a), A2.2 requires that for book cells, and the study computes the second null for every single-coin line too, so a
    single-coin cell without `pSign` would be a defect of the run and failing it is the stricter reading. No code of
    `item_5` or `evaluate_run` changes.

    # CHOICE: the family of a cell is its signal and direction (a single-coin cell adds its level q) and its parameter
    # the lookback L (the full id names the rest). Both are labels of the record only: no item reads them.
    """
    cells = []
    for cell in c1m_declaration.expand_book_cells():
        cells.append(
            CellSpec(
                record_id=c1m_declaration.line_id(cell),
                family=f"{cell.signal}-{cell.direction}",
                parameter=cell.L,
                timeframe="1d",
                arm_id=c1m_declaration.line_id(replace(cell, delay=1)),
                baseline_id=c1m_declaration.BASELINE_FLAT_ID,
            )
        )
    for single in c1m_declaration.expand_single_cells():
        cells.append(
            CellSpec(
                record_id=c1m_declaration.line_id(single),
                family=f"{single.signal}-{single.direction}-q{single.q}",
                parameter=single.L,
                timeframe="1d",
                arm_id=c1m_declaration.line_id(replace(single, delay=1)),
                baseline_id=c1m_declaration.SINGLE_BASELINE_ID,
            )
        )
    return tuple(cells)


XS2_READER = "sandbox.scan_xs2"


def _xs2_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The market of an XS2 run, from `sandbox.scan_xs2` (imported on use: that module imports this one)."""
    return importlib.import_module(XS2_READER).load(config, row)


def _xs2_config(run_dir: Path) -> dict[str, Any]:
    """The config of an XS2 run, from `sandbox.scan_xs2`: its report prints none, see `scan_xs2.config_of`."""
    return importlib.import_module(XS2_READER).config_of(run_dir)


def _xs2_cells() -> tuple[CellSpec, ...]:
    """The 160 delay-0 cells of XS2, each with its delay-1 partner and the flat baseline `xs2-baseline-flat`.

    Every XS2 cell is a book cell in the sense of Amendment 2, so `book` is set on the entry: it only changes `item_5`
    for a cell that has a figure and no `pSign` (it fails instead of reading n/a), and the study writes `pSign` for
    every line with a figure. No code of `item_5` or `evaluate_run` changes.

    # CHOICE: the registry is fixed at import and holds the cells of both signals (`expand_cells()` with its default).
    # The declaration at `45172a0c` kept both. A run whose declaration kept one signal plans fewer than 329 charged
    # records, so the scan refuses it as a whole (`run_scan` compares the planned count and the planned ids with this
    # entry, and `evaluate_run` refuses a run with no row for a cell of the registry). Such a run needs its own
    # registry edit (the `xs2_flow_activity_unrun` key of the specification) before its scan, under the owner's leave.
    # The count stays 329 either way (XS2 ruling A12: never lowered in a tree).
    # CHOICE: the family of a cell is its signal and direction and its parameter the lookback L (the full id names the
    # rest). Both are labels of the record only: no item reads them (a test reads the tree of `scan.py` for it).
    """
    cells = []
    for cell in xs2_declaration.expand_cells():
        cells.append(
            CellSpec(
                record_id=xs2_declaration.line_id(cell),
                family=f"{cell.signal}-{cell.direction}",
                parameter=cell.L,
                timeframe="1d",
                arm_id=xs2_declaration.line_id(replace(cell, delay=1)),
                baseline_id=xs2_declaration.BASELINE_FLAT_ID,
            )
        )
    return tuple(cells)


K1_READER = "sandbox.scan_k1"
# Copied from K1's FIRST declaration (brief 33h, section 7 item 2). By ruling 316 the declaration of record is the only
# source: the lead compares this entry with it before the run, and a difference means this edit is made again.
K1_XS2_SIGNALS: tuple[str, ...] = ("tbi", "clv")
K1_EXTRA_PAIRS: tuple[tuple[str, str], ...] = ()


def _k1_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The skeleton market of a K1 run, from `sandbox.scan_k1` (imported on use: that module imports this one)."""
    return importlib.import_module(K1_READER).load(config, row)


def _k1_config(run_dir: Path) -> dict[str, Any]:
    """The config of a K1 run, from `sandbox.scan_k1`: its report prints none, see `scan_k1.config_of`."""
    return importlib.import_module(K1_READER).config_of(run_dir)


def _k1_cells() -> tuple[CellSpec, ...]:
    """The delay-0 line of every family pair of K1 that is not extra, each with its delay-1 arm and the flat baseline.

    The pairs are the (module, signal) pairs of `k1_declaration.family_keys(K1_XS2_SIGNALS)`, both directions of a pair
    one after the other. A pair of `K1_EXTRA_PAIRS` has no cell: its line and arm ids are charged and scored but never
    nominated, so they are in `extra_charged_ids` (see `_k1_extra_ids`).

    # CHOICE: the registry is fixed at import for ONE case of kept XS2 signals and extra pairs (`K1_XS2_SIGNALS` and
    # `K1_EXTRA_PAIRS`, copied from K1's first declaration). A run whose declaration differs plans other ids, and
    # `run_scan` refuses it as a whole (it compares the run's planned ids with `charged_ids`). Such a run needs its own
    # registry edit under the owner's leave. The held count of 61 is never lowered (K1 ruling 127).
    # CHOICE: the family of a cell is `module-signal-direction` and its parameter is 0 for every K1 cell (K1 ruling
    # 315): the number of cells of a family, which the declaration holds, is not known at import. Both are labels of
    # the record only: no item reads them (a test reads the tree of `scan.py` for it).
    """
    extra = set(K1_EXTRA_PAIRS)
    cells = []
    for (module, signal, direction), line, arm in zip(
        k1_declaration.family_keys(K1_XS2_SIGNALS), *k1_declaration.line_ids(K1_XS2_SIGNALS), strict=True
    ):
        if (module, signal) in extra:
            continue
        cells.append(
            CellSpec(
                record_id=line,
                family=f"{module}-{signal}-{direction}",
                parameter=0,
                timeframe="1d",
                arm_id=arm,
                baseline_id=k1_declaration.BASELINE_ID,
            )
        )
    return tuple(cells)


def _k1_extra_ids() -> tuple[str, ...]:
    """The charged ids of K1 that no cell names: the line id and then the arm id of each key of an extra pair, in the
    order of `family_keys` (the order of step 7 of `k1_declaration.build_declaration`), and the baseline id last.

    It iterates `family_keys`, not `K1_EXTRA_PAIRS`. It refuses an extra pair that is repeated or is not a
    (module, signal) pair of `family_keys(K1_XS2_SIGNALS)`. The baseline id is also each cell's `baseline_id`, so it is
    in `charged_ids` once, and `len(charged_ids)` is `4 * f + 1` in every case.
    """
    keys = k1_declaration.family_keys(K1_XS2_SIGNALS)
    pairs = {(module, signal) for module, signal, _direction in keys}
    extra = [tuple(pair) for pair in K1_EXTRA_PAIRS]
    if len(set(extra)) != len(extra):
        raise ScanError("K1_EXTRA_PAIRS repeats a (module, signal) pair")
    if any(pair not in pairs for pair in extra):
        raise ScanError("K1_EXTRA_PAIRS names a (module, signal) pair that K1's families do not hold")
    ids: list[str] = []
    for (module, signal, _direction), line, arm in zip(keys, *k1_declaration.line_ids(K1_XS2_SIGNALS), strict=True):
        if (module, signal) in extra:
            ids.extend((line, arm))
    ids.append(k1_declaration.BASELINE_ID)
    return tuple(ids)


AB1_READER = "sandbox.scan_ab1"


def _ab1_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The market of an AB1 run, from `sandbox.scan_ab1` (imported on use: that module imports this one)."""
    return importlib.import_module(AB1_READER).load(config, row)


def _ab1_config(run_dir: Path) -> dict[str, Any]:
    """The config of an AB1 run, from `sandbox.scan_ab1`: its report prints none, see `scan_t1.config_of`."""
    return importlib.import_module(AB1_READER).config_of(run_dir)


def _ab1_cells() -> tuple[CellSpec, ...]:
    """The 96 delay-0 cells of AB1, each with its delay-1 partner and the baseline `ab1-baseline-<tf>` of its timeframe.

    # CHOICE: as for T1, the family of a cell is its entry and exit rule and its parameter the number of the entry id
    # (the lookback n). Both are labels of the record only: no item reads them.
    """
    cells = []
    for cell in ab1_declaration.expand_cells():
        cells.append(
            CellSpec(
                record_id=ab1_declaration.cell_id(cell),
                family=f"{cell.entry}-{cell.exit}",
                parameter=int(cell.entry.lstrip("abcdefghijklmnopqrstuvwxyz")),
                timeframe=cell.timeframe,
                arm_id=ab1_declaration.cell_id(replace(cell, delay=1)),
                baseline_id=ab1_declaration.BASELINE_ID_FORM.format(tf=cell.timeframe),
            )
        )
    return tuple(cells)


SH1_READER = "sandbox.scan_sh1"


def _sh1_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The market of an SH1 run, from `sandbox.scan_sh1` (imported on use: that module imports this one)."""
    return importlib.import_module(SH1_READER).load(config, row)


def _sh1_config(run_dir: Path) -> dict[str, Any]:
    """The config of an SH1 run, from `sandbox.scan_sh1`: its report prints none, see `scan_t1.config_of`."""
    return importlib.import_module(SH1_READER).config_of(run_dir)


def _sh1_cells() -> tuple[CellSpec, ...]:
    """The 143 delay-0 cells of SH1, each with its delay-1 partner and the baseline `sh1-baseline-5m`.

    # CHOICE: the family of a cell is its entry and exit rule and its parameter is 0. Both are labels of the record
    # only: no item reads them.
    """
    return tuple(
        CellSpec(
            record_id=sh1_declaration.cell_id(entry, exit_id, 0),
            family=f"{entry}-{exit_id}",
            parameter=0,
            timeframe=sh1_declaration.TIMEFRAME,
            arm_id=sh1_declaration.cell_id(entry, exit_id, 1),
            baseline_id=sh1_declaration.BASELINE_ID,
        )
        for entry in sh1_declaration.ENTRIES
        for exit_id in sh1_declaration.EXITS
    )


AS1_READER = "sandbox.scan_as1"


def _as1_load(config: dict[str, Any], row: Mapping[str, Any]) -> Market:
    """The market of an AS1 run, from `sandbox.scan_as1` (imported on use: that module imports this one)."""
    return importlib.import_module(AS1_READER).load(config, row)


def _as1_config(run_dir: Path) -> dict[str, Any]:
    """The config of an AS1 run, from `sandbox.scan_as1`: its report prints none, see `scan_as1.config_of`."""
    return importlib.import_module(AS1_READER).config_of(run_dir)


def _as1_cells() -> tuple[CellSpec, ...]:
    """The 208 delay-0 cells of AS1, each with its delay-1 partner and the flat baseline `as1-baseline-flat`.

    Every AS1 cell is a book cell in the sense of Amendment 2, so `book` is set on the entry, as XS2's is. No code of
    `item_5` or `evaluate_run` changes.

    # CHOICE: as XS2's `_xs2_cells`, the registry is fixed at import and holds the cells of all three signals
    # (`expand_cells()` with its default). The family of a cell is its signal and direction and its parameter the
    # lookback L (the full id names the rest). Both are labels of the record only: no item reads them.
    """
    cells = []
    for cell in as1_declaration.expand_cells():
        cells.append(
            CellSpec(
                record_id=as1_declaration.line_id(cell),
                family=f"{cell.signal}-{cell.direction}",
                parameter=cell.L,
                timeframe="1d",
                arm_id=as1_declaration.line_id(replace(cell, delay=1)),
                baseline_id=as1_declaration.BASELINE_FLAT_ID,
            )
        )
    return tuple(cells)


def _nominable(timeframes: Sequence[str]) -> tuple[str, ...]:
    return tuple(tf for tf in timeframes if complete_bars_in_sealed_span(tf) >= SEALED_BARS_FLOOR)


STUDIES: Mapping[str, StudySpec] = MappingProxyType(
    {
        "m1_atlas": StudySpec(
            name="m1_atlas",
            logged_name="sandbox.studies.m1_atlas",
            planned_cells=52,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable(m1_atlas.TIMEFRAMES),
            cells=_m1_cells(),
            config_of=_report_config,
            load=_m1_load,
        ),
        "x1_cross_section": StudySpec(
            name="x1_cross_section",
            # The name the runner logs: the importable module of the study (`sandbox.studies.x1_cross_section`).
            logged_name="sandbox.studies.x1_cross_section",
            planned_cells=3_370,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable(("1d",)),
            cells=_x1_cells(),
            config_of=_x1_config,
            load=_x1_load,
            book=True,
            extra_charged_ids=x1_declaration.control_ids(),
            reader=X1_READER,
        ),
        "t1_time_series": StudySpec(
            name="t1_time_series",
            # The name the runner logs: the importable module of the study (`sandbox.studies.t1_time_series`).
            logged_name="sandbox.studies.t1_time_series",
            planned_cells=675,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable(t1_declaration.TIMEFRAMES),
            cells=_t1_cells(),
            config_of=_t1_config,
            load=_t1_load,
            reader=T1_READER,
        ),
        "c1m_carry_positioning": StudySpec(
            name="c1m_carry_positioning",
            # The name the runner logs: the importable module of the study (`sandbox.studies.c1m_carry_positioning`).
            logged_name="sandbox.studies.c1m_carry_positioning",
            planned_cells=1_272,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable(("1d",)),
            cells=_c1m_cells(),
            config_of=_c1m_config,
            load=_c1m_load,
            book=True,
            extra_charged_ids=tuple(
                control
                for control in c1m_declaration.control_ids()
                if control not in (c1m_declaration.BASELINE_FLAT_ID, c1m_declaration.SINGLE_BASELINE_ID)
            ),
            reader=C1M_READER,
        ),
        "xs2_flow_activity": StudySpec(
            name="xs2_flow_activity",
            # The name the runner logs: the importable module of the study (`sandbox.studies.xs2_flow_activity`).
            logged_name="sandbox.studies.xs2_flow_activity",
            planned_cells=329,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable(("1d",)),
            cells=_xs2_cells(),
            config_of=_xs2_config,
            load=_xs2_load,
            book=True,
            extra_charged_ids=tuple(
                control for control in xs2_declaration.control_ids() if control != xs2_declaration.BASELINE_FLAT_ID
            ),
            reader=XS2_READER,
        ),
        "k1_combinations": StudySpec(
            name="k1_combinations",
            # The name the runner logs: the importable module of the study (`sandbox.studies.k1_combinations`).
            logged_name="sandbox.studies.k1_combinations",
            planned_cells=53,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable(("1d",)),
            cells=_k1_cells(),
            config_of=_k1_config,
            load=_k1_load,
            book=True,
            extra_charged_ids=_k1_extra_ids(),
            reader=K1_READER,
        ),
        "ab1_absorption_retest": StudySpec(
            name="ab1_absorption_retest",
            # The name the runner logs: the importable module of the study (`sandbox.studies.ab1_absorption_retest`).
            logged_name="sandbox.studies.ab1_absorption_retest",
            planned_cells=195,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable(ab1_declaration.TIMEFRAMES),
            cells=_ab1_cells(),
            config_of=_ab1_config,
            load=_ab1_load,
            reader=AB1_READER,
        ),
        # SH1 (brief `SH1-short-holds-draft8.md`, sha256 `4f63b309...071065`, approved by the owner on 2026-12-15).
        # It holds place 1, the first of Amendment 5's ten, by the order of entry in the scan edit log, and m is 6,233
        # (its 287 and the 5,946 of the seven studies below). Every registered study is a neighbour (draft 8,
        # "Neighbour list": every study in `STUDIES`, a study in doubt listed). Its universe is the ten signal coins at
        # weight 1 / N, not chosen by rank, so it is covered by Amendment 6 (`centered`).
        "sh1_short_holds": StudySpec(
            name="sh1_short_holds",
            # The name the runner logs: the importable module of the study (`sandbox.studies.sh1_short_holds`).
            logged_name="sandbox.studies.sh1_short_holds",
            planned_cells=287,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable((sh1_declaration.TIMEFRAME,)),
            cells=_sh1_cells(),
            config_of=_sh1_config,
            load=_sh1_load,
            reader=SH1_READER,
            book=False,
            extra_charged_ids=(),
            selection=SELECTION_MODULE,
            neighbours=(
                "ab1_absorption_retest",
                "c1m_carry_positioning",
                "k1_combinations",
                "m1_atlas",
                "t1_time_series",
                "x1_cross_section",
                "xs2_flow_activity",
            ),
            place=1,
            centered=True,
        ),
        # AS1 (brief `AS1-activity-states-draft7.md`, sha256 `26b4407f...`, approved by the owner on 2026-12-19,
        # "Approve draft 7 (Recommended)"). It holds place 2 by the order of entry in the scan edit log (SH1 holds
        # place 1), and m is 6,658 (its 425 and the 6,233 of the eight studies above). Every registered study is a
        # neighbour. It is a book study whose universe is chosen by rank (the top 30, 50 or 100 by quote volume), so
        # Amendment 6 cannot cover it and `centered` is False.
        "as1_activity_states": StudySpec(
            name="as1_activity_states",
            # The name the runner logs: the importable module of the study (`sandbox.studies.as1_activity_states`).
            logged_name="sandbox.studies.as1_activity_states",
            planned_cells=425,
            fitted=False,
            fitted_keys=(),
            eras=("perp",),
            timeframes=_nominable(("1d",)),
            cells=_as1_cells(),
            config_of=_as1_config,
            load=_as1_load,
            book=True,
            extra_charged_ids=tuple(
                control for control in as1_declaration.control_ids() if control != as1_declaration.BASELINE_FLAT_ID
            ),
            reader=AS1_READER,
            selection=SELECTION_MODULE,
            neighbours=(
                "ab1_absorption_retest",
                "c1m_carry_positioning",
                "k1_combinations",
                "m1_atlas",
                "sh1_short_holds",
                "t1_time_series",
                "x1_cross_section",
                "xs2_flow_activity",
            ),
            place=2,
            centered=False,
        ),
    }
)


# The series of a cell.


@dataclass(frozen=True)
class SeriesBuild:
    """A cell's daily series, its drift-free series and the gaps of the funding data under its held coin-days.

    `days` are the UTC day starts in ms, increasing. The other arrays hold the mean over the coins of the coin's
    net simple return of that day at 1x, after fee, slippage and settled funding. `uncovered_coin_days` counts a
    coin-day once however many gaps meet it, `uncovered_by_kind` counts it once per kind of gap ("a", "b", "c").
    `funding_flags` lists the coins of the series whose funding rows lack a stated interval or lie closer than their
    stated interval to the previous row, with both counts.

    `centered` is the centered series of Amendment 6 (A6.2) on the same days, None unless the reader of a covered study
    forms it with `centered_series`. `build_series` and the readers of the closed studies leave it at None.
    `centered_days` is the day list the reader passed to `centered_series` when it formed `centered`, set together
    with it, and None when `centered` is None. `check_identity` refuses a covered study whose centered series was not
    formed on the days of its series.
    """

    coins: tuple[str, ...]
    days: np.ndarray
    values: np.ndarray
    drift_free: np.ndarray
    held_coin_days: int
    uncovered_coin_days: int
    uncovered_by_kind: Mapping[str, int] = field(default_factory=dict)
    funding_flags: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    centered: np.ndarray | None = None
    centered_days: np.ndarray | None = None

    @property
    def n_coins(self) -> int:
        return len(self.coins)

    @property
    def has_series(self) -> bool:
        """At most 1% of the held coin-days lie inside a gap of the coin's funding data."""
        return self.uncovered_coin_days * 100 <= self.held_coin_days * UNCOVERED_MAX_PERCENT

    @property
    def uncovered_share(self) -> float:
        return self.uncovered_coin_days / self.held_coin_days if self.held_coin_days else 0.0


@dataclass(frozen=True)
class _Charges:
    """Funding settlements assigned to trades: trade row, rounded settlement time (ms), charge (sign times rate)."""

    trade: np.ndarray
    time: np.ndarray
    charge: np.ndarray


def _day_iso(day_ms: int) -> str:
    return (_EPOCH_UTC + timedelta(milliseconds=int(day_ms))).strftime("%Y-%m-%d")


def _agree(mine: np.ndarray, theirs: np.ndarray) -> np.ndarray:
    """Element-wise `math.isclose` with the tolerances of the study's own consistency check."""
    scale = np.maximum(np.abs(mine), np.abs(theirs))
    bound = np.maximum(m1_atlas.CONSISTENCY_REL_TOL * scale, m1_atlas.CONSISTENCY_ABS_TOL)
    return np.abs(mine - theirs) <= bound


def _sum_by_day(day: np.ndarray, *columns: np.ndarray) -> tuple[np.ndarray, list[np.ndarray]]:
    """Sums of columns over each run of equal days, in bar order. The bars increase in time, so a day is one run."""
    if len(day) == 0:
        return np.empty(0, np.int64), [np.empty(0, np.float64) for _ in columns]
    starts = np.flatnonzero(np.concatenate(([True], day[1:] != day[:-1])))
    return day[starts], [np.add.reduceat(column, starts) for column in columns]


def settlement_charges(trades: pd.DataFrame, funding: pd.DataFrame) -> _Charges:
    """The settlement-by-settlement assignment behind `measures.trade_funding`, for every trade.

    Settlement times are rounded to the hour (half hours up), a trade takes the settlements in (entryTime, exitTime],
    and each costs the trade's sign times the rate. This holds whatever the trade's `covered` flag: a trade the study
    flags uncovered still pays the settlements that exist (Amendment 1, A1.1).
    """
    entry = trades["entryTime"].to_numpy(dtype=np.int64)
    leave = trades["exitTime"].to_numpy(dtype=np.int64)
    sign = trades["sign"].to_numpy(dtype=np.int64)
    rounded = ((funding["time"].to_numpy(dtype=np.int64) + HOUR_MS // 2) // HOUR_MS) * HOUR_MS
    order = np.argsort(rounded, kind="mergesort")
    times = rounded[order]
    rates = funding["rate"].to_numpy(dtype=np.float64)[order]
    first = np.searchsorted(times, entry, side="right")
    stop = np.searchsorted(times, leave, side="right")
    rows: list[int] = []
    settled: list[int] = []
    amounts: list[float] = []
    for k in range(len(trades)):
        for j in range(int(first[k]), int(stop[k])):
            rows.append(k)
            settled.append(int(times[j]))
            amounts.append(float(sign[k]) * float(rates[j]))
    return _Charges(
        trade=np.array(rows, dtype=np.int64),
        time=np.array(settled, dtype=np.int64),
        charge=np.array(amounts, dtype=np.float64),
    )


def _funding_matches(trades: pd.DataFrame, funding: pd.DataFrame, record_id: str, symbol: str) -> _Charges:
    """Rebuild a coin's trade funding from the reloaded funding rows, check it against `trades.parquet`, assign it.

    Every trade is assigned its settlements. The sum is compared with `fundingPaid` only where `covered` is true,
    because the study gives no figure to the other trades.
    """
    where = f"{record_id} {symbol}"
    core = trades[["sign", "entryTime", "exitTime"]]
    try:
        fresh = trade_funding(core, funding)
    except ValueError as exc:
        raise ScanError(f"funding: the reloaded funding of {where} cannot be assigned to its trades: {exc}") from exc
    covered = trades["covered"].to_numpy(dtype=bool)
    if not np.array_equal(fresh["covered"].to_numpy(dtype=bool), covered):
        raise ScanError(f"funding: the reloaded funding of {where} gives other `covered` flags than trades.parquet")
    changes = trades["atIntervalChange"].to_numpy(dtype=bool)
    if not np.array_equal(fresh["atIntervalChange"].to_numpy(dtype=bool), changes):
        raise ScanError(f"funding: the reloaded funding of {where} gives other `atIntervalChange` than trades.parquet")
    paid = trades["fundingPaid"].to_numpy(dtype=np.float64)
    reloaded = fresh["fundingPaid"].to_numpy(dtype=np.float64)
    if not np.array_equal(np.isnan(paid), ~covered) or not np.array_equal(np.isnan(reloaded), ~covered):
        raise ScanError(f"funding: `fundingPaid` of {where} is not missing exactly where `covered` is false")
    if not _agree(reloaded[covered], paid[covered]).all():
        raise ScanError(f"funding: the reloaded funding of {where} gives other `fundingPaid` than trades.parquet")

    charges = settlement_charges(trades, funding)
    per_trade = np.zeros(len(trades), dtype=np.float64)
    bounds = np.searchsorted(charges.trade, np.arange(len(trades) + 1))
    for k in np.flatnonzero(covered).tolist():
        mine = charges.charge[bounds[k] : bounds[k + 1]]
        # `trade_funding` pays 0.0 for a total rate of exactly 0, never a signed zero.
        per_trade[k] = math.fsum(mine.tolist()) if mine.size else 0.0
    if not _agree(per_trade[covered], paid[covered]).all():
        bad = int(np.flatnonzero(covered & ~_agree(per_trade, np.where(covered, paid, 0.0)))[0])
        raise ScanError(
            f"funding: the settlements assigned to trade {bad} of {where} do not sum to `fundingPaid` of trades.parquet"
        )
    if charges.time.size and int(charges.time.max()) // DAY_MS * DAY_MS >= EXPLORE_END_MS:
        raise ScanError(f"funding: a settlement of {where} lies on or after the end of exploration")
    return charges


def _holding(n: int, entry: np.ndarray, leave: np.ndarray, marked: np.ndarray, sign: np.ndarray | None) -> np.ndarray:
    """Trades held on each bar, each counted once (or by its sign), as `atlas.bar_returns` holds them.

    A trade holds from its entry bar up to the bar before its exit bar. A trade marked open at the end holds its last
    bar too, which closes it.
    """
    weight = np.ones(len(entry), dtype=np.int64) if sign is None else sign.astype(np.int64)
    change = np.zeros(n, dtype=np.int64)
    np.add.at(change, entry, weight)
    np.add.at(change, leave, -weight)
    held = np.zeros(n, dtype=np.int64)
    held[:-1] = np.cumsum(change)[:-1]
    held[-1] = int(weight[marked].sum())
    return held


def _check_daily(
    where: str,
    days: np.ndarray,
    gross: np.ndarray,
    cost: np.ndarray,
    bar_count: np.ndarray,
    daily: pd.DataFrame,
) -> None:
    """The rebuilt per day log figures must equal `gross`, `cost`, `net` and `bars` of `daily.parquet`."""
    theirs_days = daily["day"].to_numpy(dtype=np.int64)
    if not np.array_equal(days, theirs_days):
        different = np.setxor1d(days, theirs_days)
        raise ScanError(
            f"reconstruction: {where} has other days than daily.parquet, first difference {_day_iso(int(different[0]))}"
        )
    checks = (
        ("bars", bar_count, daily["bars"].to_numpy(dtype=np.float64)),
        ("gross", gross, daily["gross"].to_numpy(dtype=np.float64)),
        ("cost", cost, daily["cost"].to_numpy(dtype=np.float64)),
        ("net", gross - cost, daily["net"].to_numpy(dtype=np.float64)),
    )
    for name, mine, theirs in checks:
        agree = _agree(mine, theirs)
        if not agree.all():
            at = int(np.flatnonzero(~agree)[0])
            raise ScanError(
                f"reconstruction: {where} day {_day_iso(int(days[at]))} {name} rebuilt differs from daily.parquet"
            )


GAP_KINDS = ("a", "b", "c")


@dataclass(frozen=True)
class Gap:
    """A stretch of time in which a coin's funding holds no settlement although one was due.

    `first` and `last` are the first and the last millisecond of the gap, both inside it. A gap that the text of
    Amendment 1 closes at one end and opens at the other is given here by the nearest millisecond inside.
    """

    kind: str
    first: int
    last: int


def _funding_times(funding: pd.DataFrame) -> tuple[list[int], list[int | None]]:
    """The settlement times rounded to the hour as `measures.trade_funding` rounds them, increasing, with the stated
    interval of each row in ms (None when the row states none)."""
    rounded = ((funding["time"].to_numpy(dtype=np.int64) + HOUR_MS // 2) // HOUR_MS) * HOUR_MS
    order = np.argsort(rounded, kind="mergesort")
    hours = funding["intervalHours"].to_numpy(dtype=np.float64)[order]
    stated = [None if math.isnan(h) else int(round(h * HOUR_MS)) for h in hours.tolist()]
    return rounded[order].tolist(), stated


def funding_gaps(funding: pd.DataFrame, first_open_ms: int, last_close_ms: int) -> list[Gap]:
    """The gaps of one coin's funding frame (Amendment 1, A1.1). This function alone decides what a gap is.

    `first_open_ms` is the open of the coin's first perp 1h bar in the run and `last_close_ms` the close of its last.
    Settlement times are rounded to the hour. A row without a stated interval has `DEFAULT_FUNDING_HOURS`.
    (a) Consecutive settlements s1 < s2 with s2 - s1 longer than L, the longer of their two intervals: [s1 + L, s2).
    (b) The first settlement f lies more than its interval I after the first open B: (B, f - I].
    (c) The last close C lies at least the interval I of the last settlement s after s: [s + I, C], except that when
    C is the end of exploration the instant C is not part of the gap. A frame with no row is one gap of kind (b) over
    the whole span of the bars, a case the text does not name.
    """
    if len(funding) == 0:
        return [Gap("b", first_open_ms + 1, last_close_ms)]
    times, stated = _funding_times(funding)
    default = DEFAULT_FUNDING_HOURS * HOUR_MS
    intervals = [default if value is None else value for value in stated]

    gaps: list[Gap] = []
    if times[0] - first_open_ms > intervals[0]:
        gaps.append(Gap("b", first_open_ms + 1, times[0] - intervals[0]))
    for i in range(1, len(times)):
        longer = max(intervals[i - 1], intervals[i])
        if times[i] - times[i - 1] > longer:
            gaps.append(Gap("a", times[i - 1] + longer, times[i] - 1))
    if last_close_ms - times[-1] >= intervals[-1]:
        end = last_close_ms - 1 if last_close_ms == EXPLORE_END_MS else last_close_ms
        if times[-1] + intervals[-1] <= end:
            gaps.append(Gap("c", times[-1] + intervals[-1], end))
    return gaps


def funding_flags(funding: pd.DataFrame) -> dict[str, int]:
    """Rows with no stated interval, and rows that lie closer than their stated interval to the previous row."""
    if len(funding) == 0:
        return {"noInterval": 0, "tooClose": 0}
    times, stated = _funding_times(funding)
    return {
        "noInterval": sum(value is None for value in stated),
        "tooClose": sum(
            value is not None and times[i] - times[i - 1] < value for i, value in enumerate(stated) if i > 0
        ),
    }


def _held_days(bar_open: np.ndarray, held: np.ndarray) -> np.ndarray:
    """The UTC days of the opens of the held bars, as sorted unique day starts in ms."""
    return np.unique(bar_open[held] // DAY_MS * DAY_MS)


def _gap_days(
    gaps: Sequence[Gap], bar_open: np.ndarray, bar_close: np.ndarray, held: np.ndarray
) -> dict[str, np.ndarray]:
    """By kind, the days of the held bars whose (open, close] meets a gap."""
    found: dict[str, list[np.ndarray]] = {kind: [] for kind in GAP_KINDS}
    for gap in gaps:
        meets = held & (np.maximum(bar_open + 1, gap.first) <= np.minimum(bar_close, gap.last))
        found[gap.kind].append(_held_days(bar_open, meets))
    return {kind: np.unique(np.concatenate(parts)) if parts else np.empty(0, np.int64) for kind, parts in found.items()}


@dataclass(frozen=True)
class _CoinDays:
    """One coin: its days, net and drift-free net per day, its held days and its uncovered days by kind of gap."""

    days: np.ndarray
    net: np.ndarray
    net_free: np.ndarray
    held_days: np.ndarray
    uncovered_days: dict[str, np.ndarray]
    flags: dict[str, int]


def _coin_days(
    record_id: str,
    symbol: str,
    bars: pd.DataFrame,
    cost: float,
    rows: pd.DataFrame,
    funding: pd.DataFrame,
    daily: pd.DataFrame,
    step_ms: int,
    span: tuple[int, int],
) -> _CoinDays:
    where = f"{record_id} {symbol}"
    try:
        logged = bar_returns(rows, bars, cost)
    except ValueError as exc:
        # The message of the study's own check can hold a cost: only the kind of error is shown.
        raise ScanError(f"reconstruction: the trades of {where} do not fit the bars ({type(exc).__name__})") from exc

    n = len(bars)
    open_time = bars["openTime"].to_numpy(dtype=np.int64)
    opens = bars["open"].to_numpy(dtype=np.float64)
    closes = bars["close"].to_numpy(dtype=np.float64)
    # A bar's log return is open to open, and for the last bar open to close: the return `bar_returns` charges a
    # trade that is marked open at the end of the data.
    r = np.empty(n, dtype=np.float64)
    r[:-1] = np.log(opens[1:] / opens[:-1])
    r[-1] = np.log(closes[-1] / opens[-1])
    sign = rows["sign"].to_numpy(dtype=np.int64)
    entry = rows["entryIdx"].to_numpy(dtype=np.int64)
    leave = rows["exitIdx"].to_numpy(dtype=np.int64)
    marked = rows["markedOpen"].to_numpy(dtype=bool)
    position = _holding(n, entry, leave, marked, sign)
    side_cost = np.zeros(n, dtype=np.float64)
    np.add.at(side_cost, entry, float(cost))
    np.add.at(side_cost, leave, float(cost))
    log_gross = position * r

    # The rebuild must equal the study's own per bar figures, and then the daily rows that it wrote.
    for name, mine, theirs in (
        ("gross", log_gross, logged["gross"].to_numpy(dtype=np.float64)),
        ("cost", side_cost, logged["cost"].to_numpy(dtype=np.float64)),
    ):
        agree = _agree(mine, theirs)
        if not agree.all():
            bar = int(np.flatnonzero(~agree)[0])
            raise ScanError(
                f"reconstruction: {where} bar {bar} ({_day_iso(int(open_time[bar]) // DAY_MS * DAY_MS)}) {name} "
                "rebuilt differs from atlas.bar_returns"
            )
    day = open_time // DAY_MS * DAY_MS
    days, (gross_sum, cost_sum, bar_count) = _sum_by_day(day, log_gross, side_cost, np.ones(n, dtype=np.float64))
    _check_daily(where, days, gross_sum, cost_sum, bar_count, daily)

    # exp(r) - 1 as `expm1`, the same number. Drift-free: each bar's return less the coin's mean over all its bars.
    simple = np.expm1(r)
    drift = float(np.mean(simple))
    _, (term, term_free) = _sum_by_day(day, position * simple - side_cost, position * (simple - drift) - side_cost)

    charges = _funding_matches(rows, funding, record_id, symbol)
    charge_day = charges.time // DAY_MS * DAY_MS
    paid_days, inverse = np.unique(charge_day, return_inverse=True)
    paid = np.bincount(inverse, weights=charges.charge, minlength=len(paid_days)).astype(np.float64)

    coin_days = np.union1d(days, paid_days)
    net = np.zeros(len(coin_days), dtype=np.float64)
    net_free = np.zeros(len(coin_days), dtype=np.float64)
    at = np.searchsorted(coin_days, days)
    net[at] += term
    net_free[at] += term_free
    at_paid = np.searchsorted(coin_days, paid_days)
    net[at_paid] -= paid
    net_free[at_paid] -= paid

    # A bar is (open, open + step]: it closes at the next open, or one step after its own open when bars are missing
    # (Amendment 1, A1.1), so a missing bar never stretches the bar before it over a gap. It is held when a trade
    # holds it.
    bar_close = np.empty(n, dtype=np.int64)
    bar_close[:-1] = np.minimum(open_time[1:], open_time[:-1] + step_ms)
    bar_close[-1] = open_time[-1] + step_ms
    held = _holding(n, entry, leave, marked, None) > 0
    gaps = funding_gaps(funding, span[0], span[1])
    return _CoinDays(
        coin_days,
        net,
        net_free,
        _held_days(open_time, held),
        _gap_days(gaps, open_time, bar_close, held),
        funding_flags(funding),
    )


def build_series(
    record_id: str,
    bars: Mapping[str, pd.DataFrame],
    costs: Mapping[str, float],
    funding: Mapping[str, pd.DataFrame],
    trades: pd.DataFrame,
    daily: pd.DataFrame,
    step_ms: int,
    hour_span: Mapping[str, tuple[int, int]],
) -> SeriesBuild:
    """The series of one record on its perp segment, rebuilt from the run's bars, trades and funding.

    `trades` and `daily` hold the rows of this record and era only, as `trades.parquet` and `daily.parquet` wrote
    them. The segment's coins, N and the days come from `daily`: a coin with no trade is absent from `trades` and is
    still one of the N. The rebuilt log figures are checked against `daily` coin by coin and day by day, so a series
    that does not match the way the study scored the record is never returned. `step_ms` is the bar length and
    `hour_span` gives each coin's first perp 1h open and last perp 1h close, the reference of the funding gaps.
    """
    coins = tuple(sorted(str(symbol) for symbol in daily["symbol"].unique()))
    if not coins:
        raise ScanError(f"reconstruction: daily.parquet holds no row of {record_id}")
    if set(coins) != set(bars):
        raise ScanError(
            f"reconstruction: the coins of {record_id} in daily.parquet {list(coins)} are not the coins of the "
            f"reloaded segment {sorted(bars)}"
        )
    parts: dict[str, _CoinDays] = {}
    for symbol in coins:
        parts[symbol] = _coin_days(
            record_id,
            symbol,
            bars[symbol],
            float(costs[symbol]),
            trades[trades["symbol"] == symbol].reset_index(drop=True),
            funding[symbol],
            daily[daily["symbol"] == symbol].reset_index(drop=True),
            step_ms,
            hour_span[symbol],
        )
    days = np.unique(np.concatenate([part.days for part in parts.values()]))
    values = np.zeros(len(days), dtype=np.float64)
    free = np.zeros(len(days), dtype=np.float64)
    for part in parts.values():
        at = np.searchsorted(days, part.days)
        values[at] += part.net / len(coins)
        free[at] += part.net_free / len(coins)
    return SeriesBuild(
        coins=coins,
        days=days,
        values=values,
        drift_free=free,
        held_coin_days=sum(len(part.held_days) for part in parts.values()),
        uncovered_coin_days=sum(
            len(np.unique(np.concatenate(list(p.uncovered_days.values())))) for p in parts.values()
        ),
        uncovered_by_kind={kind: sum(len(p.uncovered_days[kind]) for p in parts.values()) for kind in GAP_KINDS},
        funding_flags={
            symbol: dict(part.flags)
            for symbol, part in parts.items()
            if part.flags["noInterval"] or part.flags["tooClose"]
        },
    )


# The centered series of Amendment 6.


@dataclass(frozen=True)
class CoinTerms:
    """One coin's inputs of the centered series of Amendment 6 (A6.2), each array on `days`.

    `days` are the coin's UTC day starts in ms, strictly increasing. `net` is the coin's term of the series of clause
    C1 on each of those days, after fee, slippage and funding, before the division by N. `simple` is the sum of
    exp(r) - 1 over the coin's bars that open on that day, 0.0 on a day with a funding charge and no bar. `pbar` is
    the mean of w over the bars over which the coin's m is taken (A6.2).
    """

    days: np.ndarray
    net: np.ndarray
    simple: np.ndarray
    pbar: float


def centered_series(days: np.ndarray, coins: Mapping[str, CoinTerms], n_coins: int) -> np.ndarray:
    """The centered series of Amendment 6 (A6.2) on `days`: the one place where it is formed.

    Its entry on a day is the sum over the coins of `net - pbar * simple` on that day, divided by `n_coins` (the N of
    the cell: a coin of the N with no bar in `coins` adds nothing). A builder of a covered study supplies the
    `CoinTerms` and calls this function. The errors name a coin and never hold a figure.
    """
    if isinstance(n_coins, bool) or not isinstance(n_coins, (int, np.integer)) or n_coins < max(1, len(coins)):
        raise ScanError("centered series: n_coins must be a whole number of at least 1 and at least the coins given")
    base = np.asarray(days)
    if base.ndim != 1 or (len(base) > 1 and not bool(np.all(np.diff(base) > 0))):
        raise ScanError("centered series: the days are not strictly increasing")
    total = np.zeros(len(base), dtype=np.float64)
    for symbol in sorted(coins):
        terms = coins[symbol]
        coin_days = np.asarray(terms.days)
        net = np.asarray(terms.net, dtype=np.float64)
        simple = np.asarray(terms.simple, dtype=np.float64)
        if not (coin_days.ndim == net.ndim == simple.ndim == 1 and len(coin_days) == len(net) == len(simple)):
            raise ScanError(f"centered series: the days, net and simple arrays of {symbol} differ in length")
        if len(coin_days) > 1 and not bool(np.all(np.diff(coin_days) > 0)):
            raise ScanError(f"centered series: the days of {symbol} are not strictly increasing")
        at = np.searchsorted(base, coin_days)
        if len(coin_days) and (int(at.max()) >= len(base) or not bool(np.all(base[at] == coin_days))):
            raise ScanError(f"centered series: {symbol} holds a day that is not one of the days of the series")
        if not (
            math.isfinite(float(terms.pbar)) and bool(np.all(np.isfinite(net))) and bool(np.all(np.isfinite(simple)))
        ):
            raise ScanError(f"centered series: a pbar or an entry of {symbol} is not finite")
        total[at] += net - float(terms.pbar) * simple
    return total / int(n_coins)


# The conditions of C1.


@dataclass(frozen=True)
class Item:
    """One condition for one cell: `pass`, `fail` or `n/a`, with its figure and, where useful, a note."""

    outcome: str
    figure: dict[str, Any] = field(default_factory=dict)
    note: str = ""

    def as_json(self) -> dict[str, Any]:
        return {"outcome": self.outcome, "figure": _clean(self.figure), "note": self.note}


def _clean(value: Any) -> Any:
    """JSON-safe copy: NaN and infinite numbers become None, numpy numbers become Python numbers."""
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    return value


def _sign(value: float) -> int:
    return int(np.sign(value))


def _no_series(series: SeriesBuild, name: str) -> str:
    return (
        f"{name} has no series: {series.uncovered_coin_days} of {series.held_coin_days} held coin-days "
        f"({series.uncovered_share:.2%}) lie inside gaps of the funding data, over the "
        f"{UNCOVERED_MAX_PERCENT}% limit"
    )


def item_1(p: float | None) -> Item:
    """The cell's `p` against its registered null on the perp segment is at most 0.01."""
    if p is None or not math.isfinite(p):
        return Item("fail", {"p": p}, "the run logged no p for the perp segment")
    return Item("pass" if p <= NULL_P_MAX else "fail", {"p": p, "max": NULL_P_MAX})


def probability_qualifies(probability: float) -> bool:
    """A deflated Sharpe probability of at least 0.95 qualifies. A probability that is not a number does not."""
    return not math.isnan(probability) and probability >= DEFLATED_MIN


@dataclass(frozen=True)
class ModuleLine:
    """The module-wide line of item 2 for one study (Amendment 5, A5.2): `count` is m, `level` is the scan level a_s,
    `neighbours` and `place` are the study's registry entries. Built by `module_line`, None for a signed study."""

    count: int
    level: float
    neighbours: tuple[str, ...]
    place: int


def item_2(drift_free: np.ndarray, trials: int, program_count: int) -> tuple[Item, float | None]:
    """Selection: the deflated Sharpe probability of the drift-free series, and the Sharpe minus the benchmark.

    Called in daily units with the variance of Amendment 4.2 of lock M, as clause C1 states. The second figure
    is the order key of the qualifying cells, None when the call cannot be made.
    """
    length = len(drift_free)
    if length < 2:
        return Item("fail", {"days": length}, "the drift-free series is shorter than 2 days"), None
    sharpe = r4_stats.per_period_sharpe(drift_free)
    skewness = r4_stats.sample_skewness(drift_free)
    kurtosis = r4_stats.sample_kurtosis(drift_free)
    lam = r4_stats.long_run_variance_factor(drift_free)
    return item_2_from_moments(sharpe, length, skewness, kurtosis, lam, trials, program_count)


def item_2_from_moments(
    sharpe: float,
    length: int,
    skewness: float,
    kurtosis: float,
    lam: float,
    trials: int,
    program_count: int,
) -> tuple[Item, float | None]:
    """The signed item 2 from the moments of the drift-free series: its daily Sharpe, length, skewness, kurtosis, lam.

    The rest of `item_2`, unchanged: the deflated Sharpe probability at N decides, and the second figure is the order
    key of the qualifying cells. It is split out so that the check of Amendment 5 can recompute a stored item.
    """
    if length < 2:
        raise ScanError("item 2 needs a series of at least 2 days")
    variance = lam / (length - 1)

    def call(num_trials: int) -> tuple[float, float]:
        return r4_stats.deflated_sharpe(
            observed_sharpe=sharpe,
            num_trials=num_trials,
            variance_of_trial_sharpes=variance,
            n_observations=length,
            skewness=skewness,
            kurtosis=kurtosis,
            lam=lam,
        )

    benchmark, probability = call(trials)
    program_benchmark, program_probability = call(program_count + trials)
    figure = {
        "observedSharpe": sharpe,
        "benchmark": benchmark,
        "sharpeMinusBenchmark": sharpe - benchmark,
        "probability": probability,
        "minProbability": DEFLATED_MIN,
        "numTrials": trials,
        "days": length,
        "skewness": skewness,
        "kurtosis": kurtosis,
        "lam": lam,
        "varianceOfTrialSharpes": variance,
        "programCount": program_count,
        "probabilityAtProgramCount": program_probability,
        "benchmarkAtProgramCount": program_benchmark,
        "programCountNote": f"the probability at the program count plus N {DOES_NOT_DECIDE}",
    }
    note = "" if not math.isnan(probability) else "the probability is not a number, so the cell does not qualify"
    outcome = "pass" if probability_qualifies(probability) else "fail"
    return Item(outcome, figure, note), sharpe - benchmark


def module_z(sharpe: float, length: int, skewness: float, kurtosis: float, lam: float) -> float:
    """z of Amendment 5 (A5.2): the daily Sharpe in null standard errors, NaN when it cannot be formed."""
    radicand = r4_stats.psr_radicand(sharpe, skewness, kurtosis)
    if length < 2 or not radicand > 0 or not lam > 0:
        return math.nan
    return sharpe * math.sqrt(length - 1) / math.sqrt(radicand * lam)


def item_2_module(
    drift_free: np.ndarray, trials: int, program_count: int, module: ModuleLine
) -> tuple[Item, float | None]:
    """Item 2 of a module study (Amendment 5, A5.2): z against the one-sided normal quantile at 1 - level / count.

    The signed item is computed first and its figure is kept whole, with the moments it printed, so that the
    probability at N stays beside the deciding figure. `z`, `line`, `radicand` and the module's fields follow it. The
    order key is the signed one (A5.5). A series under 2 days returns the signed result unchanged.
    """
    signed, order = item_2(drift_free, trials, program_count)
    if order is None:
        return signed, order
    printed = signed.figure
    sharpe, length = printed["observedSharpe"], printed["days"]
    skewness, kurtosis, lam = printed["skewness"], printed["kurtosis"], printed["lam"]
    z = module_z(sharpe, length, skewness, kurtosis, lam)
    line = r4_stats.normal_quantile(1.0 - module.level / module.count)
    figure = dict(printed)
    figure.update(
        {
            "selection": SELECTION_MODULE,
            "z": z,
            "line": line,
            "moduleCount": module.count,
            "moduleLevel": module.level,
            "moduleFloor": MODULE_FLOOR,
            "neighbours": list(module.neighbours),
            "place": module.place,
            "radicand": r4_stats.psr_radicand(sharpe, skewness, kurtosis),
            "signedNote": f"the deflated Sharpe probability at N {DOES_NOT_DECIDE}",
        }
    )
    note = "z is not a number, so the cell does not qualify" if math.isnan(z) else ""
    outcome = "pass" if not math.isnan(z) and z >= line else "fail"
    return Item(outcome, figure, note), order


def _item_2_call(
    series: np.ndarray, trials: int, program_count: int, line: ModuleLine | None
) -> tuple[Item, float | None]:
    """`item_2` on a series, or `item_2_module` under a module line."""
    if line is None:
        return item_2(series, trials, program_count)
    return item_2_module(series, trials, program_count, line)


def _standard_error(figure: Mapping[str, Any], values: np.ndarray) -> float | None:
    """The standard error of the mean that an item 2 figure implies for its series (Amendment 6, A6.2).

    The sample standard deviation of the series (ddof 1, as `per_period_sharpe` takes it) times
    sqrt(radicand * lam / (days - 1)), with the radicand and lam of the figure's own printed moments. It is the
    figure's Sharpe over its z turned into the units of the mean, so the ratio of two of them on series of one mean is
    the ratio of the two spreads of the mean. None when it cannot be formed: fewer than 2 days, or a radicand, a lam
    or a standard deviation that is not above zero.
    """
    if "observedSharpe" not in figure or int(figure["days"]) < 2 or len(values) < 2:
        return None
    radicand = r4_stats.psr_radicand(figure["observedSharpe"], figure["skewness"], figure["kurtosis"])
    lam = figure["lam"]
    spread = float(np.std(values, ddof=1))
    if not radicand > 0 or not lam > 0 or not spread > 0:
        return None
    return spread * math.sqrt(radicand * lam / (int(figure["days"]) - 1))


def item_2_of(
    spec: StudySpec, series: SeriesBuild, trials: int, program_count: int, line: ModuleLine | None
) -> tuple[Item, float | None]:
    """The item 2 of a cell, for every study (Amendment 6, A6.2 and A6.6 items 3 and 5).

    `line` is `module_line(spec, STUDIES)`. A study that is not covered gets today's call on the drift-free series,
    untouched. For a covered study the deciding call is on the centered series, and its second return is the order
    key. A second call on the drift-free series gives the printed figure, and the ratio of the two standard errors
    of the mean (centered over drift-free, each with its own radicand and lam) is printed beside it. Both are marked
    as not deciding. The spec is read through `is_covered` and its name only, never looked up in `STUDIES`, so a spec
    that is not registered is accepted.
    """
    if not is_covered(spec):
        return _item_2_call(series.drift_free, trials, program_count, line)
    if series.centered is None:
        raise ScanError(f"the reader of {spec.name} returns no centered series for a covered cell")
    deciding, order = _item_2_call(series.centered, trials, program_count, line)
    printed, _ = _item_2_call(series.drift_free, trials, program_count, line)
    centered_error = _standard_error(deciding.figure, series.centered)
    free_error = _standard_error(printed.figure, series.drift_free)
    ratio = None if centered_error is None or free_error is None else centered_error / free_error
    on_drift_free = dict(printed.figure)
    on_drift_free["note"] = f"item 2 on the drift-free series {DOES_NOT_DECIDE}"
    # CHOICE: the new keys follow the deciding figure in the order series, ratio, ratio note, onDriftFree, and the ratio
    # gets a note of its own (`standardErrorRatioNote`), because A6.2 marks both printed figures as not deciding and
    # the brief names a note for `onDriftFree` only.
    figure = dict(deciding.figure)
    figure["series"] = "centered"
    figure["standardErrorRatio"] = ratio
    figure["standardErrorRatioNote"] = f"the ratio of the standard errors, centered over drift-free {DOES_NOT_DECIDE}"
    figure["onDriftFree"] = on_drift_free
    return Item(deciding.outcome, figure, deciding.note), order


def item_3(values: np.ndarray, arm: SeriesBuild | None) -> Item:
    """The mean of the series has the same sign as the mean of the series of the one-bar delay arm."""
    if arm is None:
        return Item("fail", {}, "the run holds no delay arm of this cell")
    if not arm.has_series:
        return Item("fail", {"uncoveredShare": arm.uncovered_share}, _no_series(arm, "the delay arm"))
    mine, theirs = float(np.mean(values)), float(np.mean(arm.values))
    figure = {"meanCell": mine, "meanDelayArm": theirs}
    same = _sign(mine) != 0 and _sign(mine) == _sign(theirs)
    return Item("pass" if same else "fail", figure)


def _years(days: np.ndarray) -> np.ndarray:
    return days.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970


def item_4(days: np.ndarray, values: np.ndarray) -> Item:
    """The mean keeps its sign in two thirds (rounded up) of the calendar years with 180 days, three years at least."""
    years = _years(days)
    overall = _sign(float(np.mean(values)))
    kept = [int(y) for y in np.unique(years) if int((years == y).sum()) >= MIN_YEAR_DAYS]
    means = {y: float(np.mean(values[years == y])) for y in kept}
    agree = sum(1 for y in kept if overall != 0 and _sign(means[y]) == overall)
    needed = (2 * len(kept) + 2) // 3
    figure = {
        "years": {str(y): {"days": int((years == y).sum()), "mean": means[y]} for y in kept},
        "yearsHeld": len(kept),
        "yearsAgreeing": agree,
        "yearsNeeded": needed,
        "minYears": MIN_YEARS,
    }
    if len(kept) < MIN_YEARS:
        return Item("fail", figure, f"fewer than {MIN_YEARS} calendar years hold {MIN_YEAR_DAYS} days")
    if overall == 0:
        return Item("fail", figure, "the overall mean is zero")
    return Item("pass" if agree >= needed else "fail", figure)


def item_5(p_sign: float | None, book: bool = False) -> Item:
    """Where the study gives a sign surrogate figure: `pSign` is at most 0.05. Where it gives none: not applicable.

    For a book study (`book`, Amendment 2, A2.2) a cell that has a figure and no `pSign` fails.
    """
    if p_sign is None:
        if book:
            return Item(
                "fail", {}, "the study gives no pSign for this cell, which a book study must (Amendment 2, A2.2)"
            )
        return Item("n/a", {}, "the study gives no sign surrogate figure for this cell")
    return Item("pass" if p_sign <= SIGN_P_MAX else "fail", {"pSign": p_sign, "max": SIGN_P_MAX})


def bootstrap_p(difference: np.ndarray, resamples: int | None = None) -> tuple[float, float]:
    """One-sided p of the mean of `difference` and that mean, by the stationary bootstrap of its centred values.

    One generator is made from `SEED` and passed to every call of `stationary_bootstrap_indices` in order, so the
    resamples differ. p is (1 + the count of resampled means at or above the observed mean) / (resamples + 1).
    """
    count_draws = RESAMPLES if resamples is None else resamples
    n = len(difference)
    observed = float(np.mean(difference))
    centred = difference - observed
    rng = np.random.default_rng(SEED)
    at_or_above = 0
    for _ in range(count_draws):
        indices = r4_stats.stationary_bootstrap_indices(n, MEAN_BLOCK_DAYS, rng)
        if float(np.mean(centred[indices])) >= observed:
            at_or_above += 1
    return (1 + at_or_above) / (count_draws + 1), observed


def sharpe_difference_p(
    cell: np.ndarray, baseline: np.ndarray, resamples: int | None = None, seed: int = SEED
) -> tuple[float, float, float, float]:
    """One-sided p of the difference of two Sharpe ratios on paired days (Amendment 6, A6.3 part (a)).

    The two arrays have one length n of at least 2. D is the Sharpe of `cell` less the Sharpe of `baseline`
    (`r4_stats.per_period_sharpe`). One generator is made from `seed` on every call and passed to every call of
    `stationary_bootstrap_indices` in order. Each resample picks the same days from both series and D* is the
    difference of the two Sharpes on them. p is (1 + the count of resamples with D* less D at or above D) /
    (resamples + 1). Returns (p, D, Sharpe of the cell, Sharpe of the baseline). `bootstrap_p` is not edited.
    """
    cell_values = np.asarray(cell, dtype=np.float64)
    base_values = np.asarray(baseline, dtype=np.float64)
    n = len(cell_values)
    if cell_values.ndim != 1 or base_values.ndim != 1 or len(base_values) != n or n < 2:
        raise ScanError("the Sharpe comparison needs two series of one length of at least 2 days")
    count_draws = RESAMPLES if resamples is None else resamples
    s_cell = r4_stats.per_period_sharpe(cell_values)
    s_base = r4_stats.per_period_sharpe(base_values)
    observed = s_cell - s_base
    rng = np.random.default_rng(seed)
    at_or_above = 0
    for _ in range(count_draws):
        indices = r4_stats.stationary_bootstrap_indices(n, MEAN_BLOCK_DAYS, rng)
        resampled = r4_stats.per_period_sharpe(cell_values[indices]) - r4_stats.per_period_sharpe(base_values[indices])
        if resampled - observed >= observed:
            at_or_above += 1
    return (1 + at_or_above) / (count_draws + 1), observed, s_cell, s_base


def item_6(cell: SeriesBuild, baseline: SeriesBuild | None) -> Item:
    """The daily difference from the baseline of the same timeframe and era has a one-sided p of at most 0.05."""
    if baseline is None:
        return Item("fail", {}, "the run holds no baseline of this timeframe")
    if not baseline.has_series:
        return Item("fail", {"uncoveredShare": baseline.uncovered_share}, _no_series(baseline, "the baseline"))
    _, mine, theirs = np.intersect1d(cell.days, baseline.days, return_indices=True)
    if len(mine) < 2:
        return Item("fail", {"commonDays": len(mine)}, "fewer than 2 common days with the baseline")
    p, observed = bootstrap_p(cell.values[mine] - baseline.values[theirs])
    figure = {
        "p": p,
        "max": BASELINE_P_MAX,
        "meanDifference": observed,
        "commonDays": len(mine),
        "resamples": RESAMPLES,
        "meanBlockDays": MEAN_BLOCK_DAYS,
        "seed": SEED,
    }
    return Item("pass" if p <= BASELINE_P_MAX else "fail", figure)


def _regression(cell: np.ndarray, baseline: np.ndarray) -> dict[str, float | None]:
    """Ordinary least squares of the cell's values on the baseline's values with an intercept (A6.3, printed only).

    The t is the plain one: the intercept over its standard error, the residual variance on n - 2. The slope and
    the intercept are None when n is under 3 or the baseline's values have no spread. The t is also None when the
    residual variance is zero.
    """
    n = len(cell)
    if n < 3 or float(np.ptp(baseline)) == 0.0:
        return {"slope": None, "intercept": None, "interceptT": None}
    mean_x, mean_y = float(np.mean(baseline)), float(np.mean(cell))
    spread_x = float(np.sum((baseline - mean_x) ** 2))
    slope = float(np.sum((baseline - mean_x) * (cell - mean_y))) / spread_x
    intercept = mean_y - slope * mean_x
    residual = cell - intercept - slope * baseline
    residual_sum = float(np.sum(residual**2))
    # CHOICE: "the residual variance is zero" is read with REGRESSION_FIT_TOLERANCE (floating point never gives an
    # exact 0.0), and the brief's "each None" is read as: slope and intercept None for n under 3 or a baseline with no
    # spread, the t also None for a zero residual variance (the brief's own test of a cell equal to 2 * baseline +
    # 0.001 wants slope 2 and intercept 0.001 beside a t of None).
    if residual_sum <= REGRESSION_FIT_TOLERANCE * float(np.sum((cell - mean_y) ** 2)):
        return {"slope": slope, "intercept": intercept, "interceptT": None}
    error = math.sqrt(residual_sum / (n - 2) * (1.0 / n + mean_x**2 / spread_x))
    return {"slope": slope, "intercept": intercept, "interceptT": intercept / error}


def item_6_sharpe(cell: SeriesBuild, baseline: SeriesBuild | None) -> Item:
    """Item 6 of a covered study (Amendment 6, A6.3): the Sharpe comparison and made money, both must hold.

    (a) On the common days with the baseline of the same timeframe and era, the one-sided p of the difference of the
    two Sharpe ratios is at most 0.05. (b) The mean of the cell's series is above zero. The signed item 6 and the
    regression of the cell's values on the baseline's are printed beside, marked as not deciding.
    """
    if baseline is None:
        return Item("fail", {}, "the run holds no baseline of this timeframe")
    if not baseline.has_series:
        return Item("fail", {"uncoveredShare": baseline.uncovered_share}, _no_series(baseline, "the baseline"))
    _, mine, theirs = np.intersect1d(cell.days, baseline.days, return_indices=True)
    if len(mine) < 2:
        return Item("fail", {"commonDays": len(mine)}, "fewer than 2 common days with the baseline")
    own, other = cell.values[mine], baseline.values[theirs]
    p, difference, s_cell, s_base = sharpe_difference_p(own, other)
    mean_of_series = float(np.mean(cell.values))
    part_a = bool(p <= BASELINE_P_MAX)
    part_b = bool(mean_of_series > 0.0)
    figure = {
        "form": "sharpe",
        "p": p,
        "max": BASELINE_P_MAX,
        "sharpeDifference": difference,
        "cellSharpe": s_cell,
        "baselineSharpe": s_base,
        "commonDays": len(mine),
        "resamples": RESAMPLES,
        "meanBlockDays": MEAN_BLOCK_DAYS,
        "seed": SEED,
        "partA": part_a,
        "partB": part_b,
        "meanOfSeries": mean_of_series,
        "printed": {
            "note": DOES_NOT_DECIDE,
            "signed": item_6(cell, baseline).figure,
            "regression": _regression(own, other),
        },
    }
    return Item("pass" if part_a and part_b else "fail", figure)


def item_7(spec: StudySpec, config: Mapping[str, Any]) -> Item:
    """A fitted model has its refit schedule, penalty grid and training window in the config that the run hashes."""
    if not spec.fitted:
        return Item("n/a", {}, "not a fitted model: there is no refit schedule, penalty grid or training window")
    missing = [key for key in spec.fitted_keys if key not in config]
    return Item("pass" if not missing else "fail", {"keys": list(spec.fitted_keys), "missing": missing})


def sealed_power(sharpe: float) -> float:
    """Normal-approximation power of one sealed read at level 0.01 on the sealed days, at a daily Sharpe."""
    return r4_stats.normal_cdf(sharpe * math.sqrt(SEALED_DAYS) - SEALED_LEVEL_Z)


# Which run.


@dataclass(frozen=True)
class RunPick:
    """A complete run of a study: its rows in the run log, in order."""

    run_id: str
    rows: tuple[dict[str, Any], ...]
    planned_configurations: int = 0
    planned_ids: frozenset[str] = frozenset()

    @property
    def commit(self) -> str:
        return str(self.rows[0]["commit"])

    @property
    def config_hash(self) -> str:
        return str(self.rows[0]["configHash"])


def complete_runs(out_root: Path, logged_name: str) -> list[RunPick]:
    """The runs of a study, in the order of `runs.jsonl`, that scored every charged cell at one commit.

    A run is complete when every row is ok, all rows share one commit, and every planned record of kind trial or
    control (as its intent line wrote them) has a row.
    """
    rows = _read_log(out_root, runlog.RUNS_FILE)
    intents = _read_log(out_root, runlog.INTENTS_FILE)
    planned = {
        str(line.get("runId")): {
            str(item.get("recordId"))
            for item in line.get("planned", [])
            if isinstance(item, dict) and item.get("kind") in runlog.CHARGED_KINDS
        }
        for line in intents
        if line.get("study") == logged_name
    }
    configurations = {
        str(line.get("runId")): sum(
            item["configurations"]
            for item in line.get("planned", [])
            if isinstance(item, dict)
            and item.get("kind") in runlog.CHARGED_KINDS
            and isinstance(item.get("configurations"), int)
        )
        for line in intents
        if line.get("study") == logged_name
    }
    by_run: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("study") == logged_name:
            by_run.setdefault(str(row.get("runId")), []).append(row)
    picked = []
    for run_id, run_rows in by_run.items():
        charged = {str(row.get("recordId")) for row in run_rows if row.get("status") == "ok"}
        ok = all(row.get("status") == "ok" for row in run_rows)
        one_commit = len({row.get("commit") for row in run_rows}) == 1
        if ok and one_commit and run_id in planned and planned[run_id] <= charged:
            picked.append(RunPick(run_id, tuple(run_rows), configurations[run_id], frozenset(planned[run_id])))
    return picked


def _read_log(out_root: Path, name: str) -> list[dict[str, Any]]:
    """The rows of one run log file. A file with an unreadable line is refused: its lines would drop out of N."""
    rows, bad_lines = runlog.read_jsonl(out_root / name)
    if bad_lines:
        raise ScanError(
            f"{out_root / name} holds {bad_lines} unreadable line(s): the scan does not run on a damaged log"
        )
    return rows


def charged_in_logs(out_root: Path) -> int:
    """The run-log count of charged configurations, trials and controls, over every month that appears in the logs."""
    _read_log(out_root, runlog.RUNS_FILE)
    _read_log(out_root, runlog.INTENTS_FILE)
    runs, planned, _ = runlog._load_logs(out_root)
    months = sorted({entry.time[:7] for entry in (*runs, *planned)})
    return sum(runlog.ledger_count(out_root, month).configurations for month in months)


def check_briefs_not_registered(briefs: Mapping[str, int], studies: Mapping[str, StudySpec]) -> None:
    """A brief whose study is in the registry is counted there: a key in both would be counted twice."""
    both = sorted(set(briefs) & set(studies))
    if both:
        raise ScanError(f"{both} are in both PLANNED_BRIEFS and STUDIES: move the count out of PLANNED_BRIEFS")


def check_registry_counts(studies: Mapping[str, StudySpec]) -> None:
    """The registry's count of charged configurations must equal the charged records its cells rest on."""
    for name, spec in studies.items():
        if len(spec.charged_ids) != spec.planned_cells:
            raise ScanError(
                f"the study {name} says {spec.planned_cells} planned cells in the registry "
                f"but its cells rest on {len(spec.charged_ids)} charged records"
            )


def check_selection(studies: Mapping[str, StudySpec]) -> None:
    """The line of item 2 of every registry entry (Amendment 5, A5.1 and A5.6) must be one the code can run.

    Raises `ScanError`, naming the study, when: `selection` is neither of the two values, a name of `SIGNED_ONLY` is
    missing or opts into the module line, a signed study lists neighbours or holds a place, a module study has no place
    or a place that is not a whole number from 1 to `MODULE_CAP` (a bool is refused) or a place that another entry
    holds, a module study's neighbours name itself, name a study that is not registered, repeat a name or are not
    sorted, or a module study reads the runs of another entry (the same logged name) or holds a charged record id of
    another entry. The last rule keeps a closed module from being scanned again under a new registry name.

    Not coded, because the registry cannot know it: that the registry entry is committed after the approval and the run
    starts after that commit (A5.1 item 1), that the module's brief states the line it runs under (A5.1 item 4), that
    the component studies of a combination study and the studies in doubt are on the list of neighbours, and that no
    cell of a module re-runs a closed cell under a new id. The gate of the module's brief checks these (A5.1). The code
    sees one tree only: between trees the order of entry in the scan edit log decides the places (A5.1 item 3).
    """
    for name in sorted(SIGNED_ONLY):
        if name not in studies:
            raise ScanError(f"the study {name} is in SIGNED_ONLY and is missing from the registry")
        if studies[name].selection != SELECTION_SIGNED:
            raise ScanError(f"the study {name} is in SIGNED_ONLY and may not use the module line of Amendment 5")
    holders: dict[int, str] = {}
    for name, spec in studies.items():
        if spec.selection not in (SELECTION_SIGNED, SELECTION_MODULE):
            raise ScanError(
                f"the study {name} has selection {spec.selection!r}, which is neither {SELECTION_SIGNED!r} "
                f"nor {SELECTION_MODULE!r}"
            )
        if spec.selection == SELECTION_SIGNED:
            if spec.neighbours:
                raise ScanError(f"the study {name} runs under the signed line and lists neighbours")
            if spec.place is not None:
                raise ScanError(f"the study {name} runs under the signed line and holds a place")
            continue
        place = spec.place
        if place is None:
            raise ScanError(f"the study {name} uses the module line and holds no place")
        if isinstance(place, bool) or not isinstance(place, int) or not 1 <= place <= MODULE_CAP:
            raise ScanError(f"the study {name} holds a place that is not a whole number from 1 to {MODULE_CAP}")
        if place in holders:
            raise ScanError(f"the study {name} holds place {place}, which {holders[place]} holds already")
        holders[place] = name
        neighbours = spec.neighbours
        if name in neighbours:
            raise ScanError(f"the study {name} lists itself as a neighbour")
        unknown = [other for other in neighbours if other not in studies]
        if unknown:
            raise ScanError(f"the study {name} lists a neighbour that is not registered: {unknown[0]}")
        if len(set(neighbours)) != len(neighbours):
            raise ScanError(f"the study {name} lists a neighbour twice")
        if list(neighbours) != sorted(neighbours):
            raise ScanError(f"the study {name} lists its neighbours out of order")
        for other, entry in studies.items():
            if other == name:
                continue
            if entry.logged_name == spec.logged_name:
                raise ScanError(f"the study {name} uses the module line and reads the runs of {other}")
            if entry.charged_ids & spec.charged_ids:
                raise ScanError(f"the study {name} uses the module line and holds a charged record id of {other}")


def module_count(spec: StudySpec, studies: Mapping[str, StudySpec]) -> int:
    """m of Amendment 5 (A5.2): the larger of the floor and the planned cells of the study and of its neighbours."""
    if spec.selection != SELECTION_MODULE:
        raise ScanError(f"the study {spec.name} runs under the signed line and has no module count")
    missing = [other for other in spec.neighbours if other not in studies]
    if missing:
        raise ScanError(f"the study {spec.name} lists a neighbour that is not registered: {missing[0]}")
    return max(MODULE_FLOOR, spec.planned_cells + sum(studies[other].planned_cells for other in spec.neighbours))


def module_line(spec: StudySpec, studies: Mapping[str, StudySpec]) -> ModuleLine | None:
    """The line that item 2 judges a study's cells on: None for a signed study, else its `ModuleLine`."""
    if spec.selection == SELECTION_SIGNED:
        return None
    if spec.place is None:
        raise ScanError(f"the study {spec.name} uses the module line and holds no place")
    return ModuleLine(module_count(spec, studies), MODULE_LEVEL, spec.neighbours, spec.place)


def is_covered(spec: StudySpec) -> bool:
    """A study is covered by Amendment 6 when its registry entry carries `centered` True (A6.6 item 2)."""
    return spec.centered is True


def check_centered(studies: Mapping[str, StudySpec]) -> None:
    """The `centered` field of every registry entry (Amendment 6, A6.6 item 2) must be one the code can run.

    Raises `ScanError`, naming the study, when: a name of `NOT_COVERED_AT_APPROVAL` carries a value other than None, a
    name outside it carries a value that is not exactly True or False (None is refused, and so is any value that is
    not a bool), `centered` is True for a name of `NEVER_CENTERED`, or `centered` is True and `book` is set (a book
    study's item 2 reads a tested series, A6.1 item 3).

    Not coded, because the registry cannot know it: that a combination study that is not flagged `book` still reads
    a tested series. The gate of its brief checks that (A6.1 item 3).

    Not coded either, for the same reason: whether a module's universe is chosen by rank. A6.1 item 3 admits only a
    module whose every cell trades only coins of the ten signal coins, each at weight 1 / N. The review text of every
    registry commit that sets `centered` True states by name that the module's universe is not chosen by rank.
    """
    for name, spec in studies.items():
        value = spec.centered
        if name in NOT_COVERED_AT_APPROVAL:
            if value is not None:
                raise ScanError(
                    f"the study {name} existed at the approval of Amendment 6 and carries a `centered` value"
                )
            continue
        if value is not True and value is not False:
            raise ScanError(f"the study {name} carries no explicit `centered` value of True or False")
        if value is True and name in NEVER_CENTERED:
            raise ScanError(f"the study {name} may not carry the corrected item 2 of Amendment 6")
        if value is True and spec.book:
            raise ScanError(f"the study {name} is a book study and may not carry the corrected item 2 of Amendment 6")


check_briefs_not_registered(PLANNED_BRIEFS, STUDIES)
check_registry_counts(STUDIES)
check_selection(STUDIES)
check_centered(STUDIES)


def planned_parts() -> tuple[dict[str, int], dict[str, int]]:
    """The two parts of the planned count, by name: the registered studies, and the module briefs written."""
    check_briefs_not_registered(PLANNED_BRIEFS, STUDIES)
    return (
        {name: spec.planned_cells for name, spec in STUDIES.items()},
        {name: count for name, count in PLANNED_BRIEFS.items() if name not in STUDIES},
    )


def trials_of(out_root: Path) -> tuple[int, int, int]:
    """N for item 2 (clause C1, item 2): the larger of the charged cells planned in the module briefs written (the
    registered studies and `PLANNED_BRIEFS`) and the logged count, with those two numbers."""
    studies, briefs = planned_parts()
    planned = sum(studies.values()) + sum(briefs.values())
    logged = charged_in_logs(out_root)
    return max(planned, logged), planned, logged


def verify_artifacts(run_dir: Path, run: RunPick) -> list[dict[str, Any]]:
    """Check `result.json` against the run log and every artifact against its hash. Names the file that fails."""
    path = run_dir / RESULT_FILE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ScanError(f"{path} is unreadable: {exc}") from exc
    if payload.get("runId") != run.run_id or payload.get("rows") != list(run.rows):
        raise ScanError(f"{path} disagrees with the rows of run {run.run_id} in runs.jsonl")
    artifacts = payload.get("artifacts")
    if not isinstance(artifacts, list):
        raise ScanError(f"{path} lists no artifacts")
    root = run_dir.resolve()
    checked = []
    for entry in artifacts:
        target = (run_dir / str(entry["path"])).resolve()
        if root not in target.parents or not target.is_file():
            raise ScanError(f"artifact {entry['path']} of run {run.run_id} is missing from {run_dir}")
        if r4_data.sha256_file(target) != entry["sha256"]:
            raise ScanError(f"artifact {entry['path']} of run {run.run_id} does not match its hash in {RESULT_FILE}")
        checked.append({"path": entry["path"], "sha256": entry["sha256"]})
    listed = {entry["path"] for entry in checked}
    for name in (m1_atlas.DAILY_FILE, m1_atlas.TRADES_FILE):
        if name not in listed:
            raise ScanError(f"run {run.run_id} lists no artifact {name}")
    return checked


# The scan of one run.


@dataclass
class CellOutcome:
    """One cell after the scan: `excluded` (never nominated), `ineligible` (no series) or `eligible` with its items."""

    spec: CellSpec
    status: str
    reason: str = ""
    items: dict[int, Item] = field(default_factory=dict)
    series: dict[str, Any] = field(default_factory=dict)
    arm_series: dict[str, Any] = field(default_factory=dict)
    baseline_series: dict[str, Any] = field(default_factory=dict)
    excess: float | None = None
    sharpe: float | None = None
    first_run_qualifies: bool | None = None
    blocked: str = ""

    @property
    def qualifies(self) -> bool:
        """Eligible, every applicable item passed, and, with a replacement run, qualifying in the first run too."""
        passed = all(item.outcome in ("pass", "n/a") for item in self.items.values())
        return self.status == "eligible" and passed and not self.blocked

    @property
    def first_failed(self) -> int | None:
        return next((number for number, item in sorted(self.items.items()) if item.outcome == "fail"), None)


@dataclass(frozen=True)
class RunEvaluation:
    run: RunPick
    artifacts: list[dict[str, Any]]
    datasets: list[dict[str, str]]
    outcomes: dict[str, CellOutcome]
    funding_checks: dict[str, dict[str, int]] = field(default_factory=dict)


def _figure_of(row: Mapping[str, Any]) -> Mapping[str, Any] | None:
    return next((fig for fig in row.get("figures", []) if fig.get("label") == "perp"), None)


def _series_figures(series: SeriesBuild) -> dict[str, Any]:
    return {
        "coins": series.n_coins,
        "days": len(series.days),
        "firstDay": _day_iso(int(series.days[0])) if len(series.days) else None,
        "lastDay": _day_iso(int(series.days[-1])) if len(series.days) else None,
        "mean": float(np.mean(series.values)) if len(series.days) else None,
        "dailySharpe": r4_stats.per_period_sharpe(series.values),
        "heldCoinDays": series.held_coin_days,
        "uncoveredCoinDays": series.uncovered_coin_days,
        "uncoveredCoinDaysByKind": dict(series.uncovered_by_kind),
        "fundingRowFlags": {symbol: dict(counts) for symbol, counts in series.funding_flags.items()},
        "uncoveredShare": series.uncovered_share,
    }


@dataclass(frozen=True)
class _OpenRun:
    """A run that is verified and reloaded, before any cell is judged: what `_open_run` returns.

    `rows` are the rows of the run by record id, `judged` the rows the cells are judged on (the reader's, when the
    study has one), and `series_of` builds the series of a record (and caches it).
    """

    run: RunPick
    artifacts: list[dict[str, Any]]
    config: dict[str, Any]
    datasets: list[dict[str, str]]
    market: Market
    rows: dict[str, dict[str, Any]]
    judged: Mapping[str, Mapping[str, Any]]
    series_of: Callable[[str, str], SeriesBuild]


def _open_run(out_root: Path, spec: StudySpec, run: RunPick) -> _OpenRun:
    """Verify one run, reload what it read and set up the series of every record. No cell is judged."""
    run_dir = out_root / "runs" / spec.logged_name / run.run_id
    reader = importlib.import_module(spec.reader) if spec.reader else None
    artifacts = verify_artifacts(run_dir, run) if reader is None else reader.verify_artifacts(run_dir, run)

    config = spec.config_of(run_dir)
    try:
        hashed = runner.config_hash(config)
    except runner.RunnerError as exc:
        raise ScanError(f"the config of run {run.run_id} is not a valid config: {exc}") from exc
    if hashed != run.config_hash:
        raise ScanError(f"the config printed in the report of run {run.run_id} does not give its configHash")
    try:
        datasets = runner.fingerprint(config["datasets"])
    except runner.RunnerError as exc:
        raise ScanError(f"dataset fingerprint of run {run.run_id}: {exc}") from exc
    recorded = [dict(entry) for entry in run.rows[0]["datasets"]]
    if datasets != recorded:
        changed = sorted({d["id"] for d in datasets} ^ {d["id"] for d in recorded}) or [
            d["id"] for d, r in zip(datasets, recorded, strict=True) if d != r
        ]
        raise ScanError(f"the datasets {changed} do not have the fingerprints that run {run.run_id} recorded")

    market = spec.load(config, run.rows[0])
    rows = {str(row["recordId"]): row for row in run.rows}
    if reader is not None:
        series_of = reader.series_reader(run_dir, market, rows)
    else:
        trades = pq.read_table(run_dir / m1_atlas.TRADES_FILE).to_pandas()
        daily = pq.read_table(run_dir / m1_atlas.DAILY_FILE).to_pandas()
        trades = trades[trades["era"] == "perp"]
        daily = daily[daily["era"] == "perp"]
        built: dict[str, SeriesBuild] = {}

        def series_of(record_id: str, timeframe: str) -> SeriesBuild:
            if record_id not in built:
                built[record_id] = build_series(
                    record_id,
                    market.bars[timeframe],
                    market.costs[timeframe],
                    market.funding,
                    trades[trades["recordId"] == record_id],
                    daily[daily["recordId"] == record_id],
                    INTERVAL_MS[timeframe],
                    market.hour_span,
                )
            return built[record_id]

    missing = sorted(cell.record_id for cell in spec.cells if cell.record_id not in rows)
    if missing:
        raise ScanError(
            f"run {run.run_id} has no row for {len(missing)} cell(s) of the registry, "
            f"the first: {', '.join(missing[:3])}"
        )
    judged = rows if reader is None else reader.judged_rows(rows)
    return _OpenRun(run, artifacts, config, datasets, market, rows, judged, series_of)


def _judge_run(
    spec: StudySpec,
    opened: _OpenRun,
    *,
    trials: int,
    program_count: int,
    listed_before: set[str],
    closed: Sequence[str],
) -> RunEvaluation:
    """Judge every cell of a run that `_open_run` has opened."""
    judged, market = opened.judged, opened.market
    outcomes: dict[str, CellOutcome] = {}
    for cell in spec.cells:
        outcome = _judge_cell(
            cell, spec, judged, opened.config, opened.series_of, market, trials, program_count, listed_before, closed
        )
        if spec.book and outcome.status == "eligible":
            figure = _figure_of(judged[cell.record_id]) or {}
            outcome.items[5] = item_5(figure.get("extra", {}).get("pSign"), book=True)
        outcomes[cell.record_id] = outcome
    checks = {symbol: funding_flags(frame) for symbol, frame in sorted(market.funding.items())}
    return RunEvaluation(opened.run, opened.artifacts, opened.datasets, outcomes, checks)


def evaluate_run(
    out_root: Path,
    spec: StudySpec,
    run: RunPick,
    *,
    trials: int,
    program_count: int,
    listed_before: set[str],
    closed: Sequence[str],
) -> RunEvaluation:
    """Verify one run, reload what it read, rebuild every series and judge every cell."""
    opened = _open_run(out_root, spec, run)
    return _judge_run(
        spec, opened, trials=trials, program_count=program_count, listed_before=listed_before, closed=closed
    )


def _not_judged(
    cell: CellSpec,
    spec: StudySpec,
    rows: Mapping[str, Mapping[str, Any]],
    market: Market,
    listed_before: set[str],
    closed: Sequence[str],
) -> CellOutcome | None:
    """The outcome of a cell that is never judged, or None when it is: not a trial, a timeframe that cannot be
    nominated, listed before, closed, or a run with no perp segment for it. `_judge_cell` returns it as it is."""
    row = rows[cell.record_id]
    if row.get("kind") != "trial":
        return CellOutcome(cell, "excluded", "not a record of kind trial")
    if cell.timeframe not in spec.timeframes:
        count = complete_bars_in_sealed_span(cell.timeframe)
        return CellOutcome(
            cell,
            "excluded",
            f"{cell.timeframe} gives {count} complete bars inside the sealed span, under the floor of "
            f"{SEALED_BARS_FLOOR}",
        )
    if cell.record_id in listed_before:
        return CellOutcome(cell, "excluded", "listed by an earlier scan record")
    if any(fnmatch.fnmatchcase(cell.record_id, pattern) for pattern in closed):
        return CellOutcome(cell, "excluded", "in a neighbour set that a sealed read closed (closed.json)")
    if _figure_of(row) is None or cell.timeframe not in market.bars:
        return CellOutcome(cell, "ineligible", "the run holds no perp segment for this cell")
    return None


def check_identity(spec: StudySpec, opened: _OpenRun, listed_before: set[str], closed: Sequence[str]) -> None:
    """The identity of Amendment 6 (A6.2) on every cell that the scan would judge, before any item is computed.

    For a covered study only. For every cell for which `_not_judged` returns None and whose series has a series, the
    reader must return a centered series formed by `centered_series` on exactly the days of the series (its
    `centered_days` and the series' `days` both plain int64 arrays, equal day by day), with finite entries, and
    its mean must equal the mean of the drift-free series to `IDENTITY_TOLERANCE`. A miss refuses the module as a
    whole. The errors name the study and the cell and hold no figure of the run.
    """
    if not is_covered(spec):
        raise ScanError(f"the identity check of Amendment 6 is for a covered study, and {spec.name} is not one")
    for cell in spec.cells:
        if _not_judged(cell, spec, opened.judged, opened.market, listed_before, closed) is not None:
            continue
        series = opened.series_of(cell.record_id, cell.timeframe)
        if not series.has_series:
            continue
        centered = series.centered
        if centered is None:
            raise ScanError(
                f"the reader of {spec.name} returns no centered series for {cell.record_id}: "
                "the module is refused as a whole"
            )
        formed_on = series.centered_days
        if formed_on is None:
            raise ScanError(
                f"the reader of {spec.name} gives no day list for the centered series of {cell.record_id}: "
                "the module is refused as a whole"
            )
        # Both day lists must be plain int64 arrays: an array of objects compares by its own equality, `np.asarray`
        # drops the mask of a masked array, and int64 against uint64 may compare through float64.
        series_days = series.days
        if (
            type(formed_on) is not np.ndarray
            or type(series_days) is not np.ndarray
            or formed_on.dtype != np.int64
            or series_days.dtype != np.int64
            or not np.array_equal(formed_on, series_days)
        ):
            raise ScanError(
                f"the centered series of {cell.record_id} of {spec.name} was not formed on the days of its series: "
                "the module is refused as a whole"
            )
        if len(centered) != len(series.days) or len(series.drift_free) != len(series.days):
            raise ScanError(
                f"the centered series of {cell.record_id} of {spec.name} does not have the days of its series: "
                "the module is refused as a whole"
            )
        if not bool(np.all(np.isfinite(centered))):
            raise ScanError(
                f"the centered series of {cell.record_id} of {spec.name} holds a value that is not finite: "
                "the module is refused as a whole"
            )
        # A series of no day has no mean: it counts as a miss, and so does a gap that is not a number.
        if (
            len(centered) == 0
            or not abs(float(np.mean(centered)) - float(np.mean(series.drift_free))) <= IDENTITY_TOLERANCE
        ):
            raise ScanError(f"the identity of Amendment 6 fails for {cell.record_id} of {spec.name}")


def _judge_cell(
    cell: CellSpec,
    spec: StudySpec,
    rows: Mapping[str, Mapping[str, Any]],
    config: Mapping[str, Any],
    series_of: Callable[[str, str], SeriesBuild],
    market: Market,
    trials: int,
    program_count: int,
    listed_before: set[str],
    closed: Sequence[str],
) -> CellOutcome:
    skipped = _not_judged(cell, spec, rows, market, listed_before, closed)
    if skipped is not None:
        return skipped
    figure = _figure_of(rows[cell.record_id]) or {}
    series = series_of(cell.record_id, cell.timeframe)
    figures = _series_figures(series)
    arm = series_of(cell.arm_id, cell.timeframe) if cell.arm_id in rows else None
    baseline = series_of(cell.baseline_id, cell.timeframe) if cell.baseline_id in rows else None
    arm_figures = _series_figures(arm) if arm is not None else {}
    baseline_figures = _series_figures(baseline) if baseline is not None else {}
    if not series.has_series:
        return CellOutcome(
            cell,
            "ineligible",
            _no_series(series, "the cell"),
            series=figures,
            arm_series=arm_figures,
            baseline_series=baseline_figures,
        )

    line = module_line(spec, STUDIES)
    two, excess = item_2_of(spec, series, trials, program_count, line)
    outcome = CellOutcome(cell, "eligible", series=figures, excess=excess, sharpe=figures["dailySharpe"])
    outcome.arm_series = arm_figures
    outcome.baseline_series = baseline_figures
    outcome.items = {
        1: item_1(figure.get("p")),
        2: two,
        3: item_3(series.values, arm),
        4: item_4(series.days, series.values),
        5: item_5(figure.get("extra", {}).get("pSign")),
        6: item_6_sharpe(series, baseline) if is_covered(spec) else item_6(series, baseline),
        7: item_7(spec, config),
    }
    return outcome


def combine(first: RunEvaluation, second: RunEvaluation) -> dict[str, CellOutcome]:
    """A cell qualifies only if it qualifies in both runs. The figures are those of the replacement."""
    combined: dict[str, CellOutcome] = {}
    for record_id, outcome in second.outcomes.items():
        before = first.outcomes.get(record_id)
        outcome.first_run_qualifies = bool(before is not None and before.qualifies)
        if outcome.qualifies and not outcome.first_run_qualifies:
            outcome.blocked = "qualifies in the replacement run but not in the first run"
        combined[record_id] = outcome
    return combined


def ordered_qualifying(outcomes: Mapping[str, CellOutcome]) -> list[CellOutcome]:
    """The qualifying cells, largest Sharpe minus benchmark first, ties by record id ascending."""
    qualifying = [outcome for outcome in outcomes.values() if outcome.qualifies]
    return sorted(qualifying, key=lambda o: (-(o.excess if o.excess is not None else -math.inf), o.spec.record_id))


# Earlier scans and exclusions.


def _listed_before(out_root: Path, study: str) -> set[str]:
    listed: set[str] = set()
    for path in sorted((out_root / SCANS_DIR).glob(f"*/{SCAN_JSON}")):
        if path.parent.name == study:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            listed.update(str(entry["recordId"]) for entry in payload["qualifying"])
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ScanError(f"the earlier scan record {path} is unreadable: {exc}") from exc
    return listed


def _closed_patterns(folder: Path) -> list[str]:
    path = folder / CLOSED_FILE
    if not path.exists():
        return []
    try:
        patterns = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ScanError(f"{path} is unreadable: {exc}") from exc
    if not isinstance(patterns, list) or not all(isinstance(item, str) for item in patterns):
        raise ScanError(f"{path} must be a JSON list of record id strings or fnmatch patterns")
    return patterns


# Output.


def _cell_json(outcome: CellOutcome) -> dict[str, Any]:
    cell = outcome.spec
    out: dict[str, Any] = {
        "recordId": cell.record_id,
        "family": cell.family,
        "parameter": cell.parameter,
        "timeframe": cell.timeframe,
        "delayArm": cell.arm_id,
        "baseline": cell.baseline_id,
        "status": outcome.status,
        "reason": outcome.reason,
        "qualifies": outcome.qualifies,
        "blockedByFirstRun": outcome.blocked or None,
        "series": _clean(outcome.series),
        "delayArmSeries": _clean(outcome.arm_series),
        "baselineSeries": _clean(outcome.baseline_series),
        "sharpeMinusBenchmark": _clean(outcome.excess),
        "items": {str(number): item.as_json() for number, item in sorted(outcome.items.items())},
    }
    if outcome.first_run_qualifies is not None:
        out["qualifiesInFirstRun"] = outcome.first_run_qualifies
    return out


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _named_counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{name} {count}" for name, count in counts.items()) or "none"


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [f"| {' | '.join(headers)} |", f"| {' | '.join('---' for _ in headers)} |"]
    lines.extend(f"| {' | '.join(_fmt(cell) for cell in row)} |" for row in rows)
    return lines


def _first_failure(outcome: CellOutcome) -> list[Any]:
    """The first item a cell failed and why, as two table cells."""
    number = outcome.first_failed
    if number is None:
        return ["replacement run", outcome.blocked]
    item = outcome.items[number]
    figure = "; ".join(f"{key} {_fmt(value)}" for key, value in item.figure.items() if isinstance(value, (int, float)))
    return [number, item.note or figure]


# CHOICE: `render_markdown` gets a keyword `covered` (default False) that `run_scan` passes from `is_covered`. The
# record and the outcomes do not say whether a study is covered when it has no eligible cell, and `scan.json` may hold
# nothing beyond the item figures (A6.6 item 5), so the flag is the one input added. The existing three-argument calls
# keep today's text byte for byte.
COVERED_SECTION = "Item 2 on the drift-free series and item 6 as signed (they do not decide)"


def _covered_section(module: Mapping[str, Any] | None, outcomes: Mapping[str, CellOutcome]) -> list[str]:
    """The section of a covered study (Amendment 6, A6.6 item 5): per eligible cell, what is printed beside the
    deciding item 2 and item 6 and decides nothing. It starts with its heading, after the blank line that ends the
    counts."""
    heads = ["Record", "Probability on the drift-free series"]
    if module is not None:
        heads.extend(["z on the drift-free series", "Line"])
    heads.extend(["Standard error ratio", "Item 6 as signed, p", "Slope", "Intercept", "Intercept t"])
    rows = []
    for outcome in sorted(outcomes.values(), key=lambda o: o.spec.record_id):
        if outcome.status != "eligible":
            continue
        two = outcome.items[2].figure
        free = two.get("onDriftFree") or {}
        printed = outcome.items[6].figure.get("printed") or {}
        regression = printed.get("regression") or {}
        row = [outcome.spec.record_id, free.get("probability")]
        if module is not None:
            row.extend([free.get("z"), free.get("line")])
        row.extend(
            [
                two.get("standardErrorRatio"),
                (printed.get("signed") or {}).get("p"),
                regression.get("slope"),
                regression.get("intercept"),
                regression.get("interceptT"),
            ]
        )
        rows.append(row)
    return [f"## {COVERED_SECTION}", "", *(_table(heads, rows) if rows else ["None."]), ""]


def render_markdown(
    record: Mapping[str, Any],
    outcomes: Mapping[str, CellOutcome],
    order: Sequence[CellOutcome],
    covered: bool = False,
) -> str:
    """The same record as `scan.json`, for a reader. Its first line is the mark.

    For a covered study (`covered`) one section follows the tables. Without it the text is the text it always was."""
    lines = [runlog.MARK, "", f"# Scan of {record['study']}", ""]
    nominee = record["nominee"]
    if nominee is None:
        lines.append(NO_CANDIDATE)
    else:
        lines.append(f"Nominated for a sealed read: {nominee['recordId']}")
        power = nominee["power"]
        lines.extend(
            [
                "",
                f"Power of one sealed read at level 0.01 on {SEALED_DAYS} days (normal approximation, {INFORMS}):",
                "",
                *_table(
                    ["Daily Sharpe", "Power"],
                    [
                        [power["sharpe"], power["power"]],
                        [power["halfSharpe"], power["halfPower"]],
                    ],
                ),
            ]
        )
    lines.extend(
        [
            "",
            "## Run read",
            "",
            *_table(
                ["Field", "Value"],
                [
                    ["run", record["runId"]],
                    ["commit", record["commit"]],
                    ["config hash", record["configHash"]],
                    ["replacement run", (record["replacement"] or {}).get("runId")],
                    ["defect note", (record["replacement"] or {}).get("defectNote")],
                    ["N (deciding)", record["trials"]["deciding"]],
                    ["N, planned (registry and briefs)", record["trials"]["planned"]],
                    [
                        "N, planned in the registry, by study",
                        _named_counts(record["trials"]["plannedInRegistry"]),
                    ],
                    [
                        "N, planned in module briefs not yet registered, by brief",
                        _named_counts(record["trials"]["plannedInBriefsNotRegistered"]),
                    ],
                    ["N, charged in the run logs", record["trials"]["logged"]],
                    ["program count given", record["programCount"]],
                    ["seed", record["seed"]],
                    ["time of the scan", record["time"]],
                ],
            ),
            "",
        ]
    )
    module = record.get("selection")
    if module is not None:
        quantile = module["quantile"]
        listed = ", ".join(module["neighbours"]) or "none"
        lines.extend(
            [
                f"Selection line (Amendment 5): item 2 qualifies a cell when z is at least {_fmt(quantile)}, the "
                f"one-sided normal quantile at 1 - {_fmt(module['level'])} / {module['count']}. Level "
                f"{_fmt(module['level'])}, m {module['count']} (the larger of the floor {module['floor']} and the "
                f"planned cells of this study and of the listed studies), listed studies {listed}, place "
                f"{module['place']} of {module['cap']}. The deflated Sharpe probability at N is printed beside it and "
                "does not decide (Amendment 5).",
                "",
            ]
        )
    lines.extend(["## Qualifying cells, in order", ""])
    if order:
        rows = []
        for rank, outcome in enumerate(order, start=1):
            two = outcome.items[2].figure
            row = [rank, outcome.spec.record_id, outcome.excess]
            if module is not None:
                row.append(two["z"])
            row.extend([two["probability"], two["probabilityAtProgramCount"], outcome.items[6].figure["p"]])
            rows.append(row)
        heads = ["Rank", "Record", "Sharpe minus benchmark"]
        if module is None:
            heads.append("Probability")
        else:
            heads.extend(["z", f"Probability ({DOES_NOT_DECIDE})"])
        heads.extend([f"Probability at the program count ({DOES_NOT_DECIDE})", "Baseline p"])
        lines.extend(_table(heads, rows))
    else:
        lines.append("None.")
    others = [o for o in outcomes.values() if o.status == "eligible" and not o.qualifies]
    lines.extend(["", "## Other eligible cells, with the first item each failed", ""])
    if others:
        lines.extend(
            _table(
                ["Record", "First item failed", "Reason"],
                [[o.spec.record_id, *_first_failure(o)] for o in sorted(others, key=lambda o: o.spec.record_id)],
            )
        )
    else:
        lines.append("None.")
    lines.extend(["", "## Cells with no series or never nominated", ""])
    rest = [o for o in outcomes.values() if o.status != "eligible"]
    if rest:
        lines.extend(
            _table(
                ["Record", "Status", "Reason"],
                [[o.spec.record_id, o.status, o.reason] for o in sorted(rest, key=lambda o: o.spec.record_id)],
            )
        )
    else:
        lines.append("None.")
    lines.extend(["", "## Held and uncovered coin-days, by kind of gap in the funding data", ""])
    coverage = []
    for outcome in sorted(outcomes.values(), key=lambda o: o.spec.record_id):
        for role, record_id, figures in (
            ("cell", outcome.spec.record_id, outcome.series),
            ("delay arm", outcome.spec.arm_id, outcome.arm_series),
            ("baseline", outcome.spec.baseline_id, outcome.baseline_series),
        ):
            if figures:
                kinds = figures["uncoveredCoinDaysByKind"]
                coverage.append(
                    [
                        outcome.spec.record_id,
                        role,
                        record_id,
                        figures["heldCoinDays"],
                        figures["uncoveredCoinDays"],
                        kinds["a"],
                        kinds["b"],
                        kinds["c"],
                        "; ".join(
                            f"{symbol} {c['noInterval']}/{c['tooClose']}"
                            for symbol, c in figures["fundingRowFlags"].items()
                        )
                        or None,
                    ]
                )
    lines.extend(
        _table(
            [
                "Cell",
                "Role",
                "Record",
                "Held",
                "Uncovered",
                "Kind a",
                "Kind b",
                "Kind c",
                "Flagged funding rows (no interval/too close)",
            ],
            coverage,
        )
        if coverage
        else ["None."]
    )
    lines.extend(["", "## Funding data of the run", "", record["fundingFrame"], ""])
    lines.extend(
        _table(
            ["Coin", "Rows without a stated interval", "Rows closer than their stated interval"],
            [[symbol, c["noInterval"], c["tooClose"]] for symbol, c in record["fundingRowChecks"].items()],
        )
        if record["fundingRowChecks"]
        else ["None."]
    )
    counts = record["counts"]
    lines.extend(
        [
            "",
            "## Counts",
            "",
            *_table(["Count", "Cells"], [[name, value] for name, value in counts.items()]),
            "",
            "Item 7 is not applicable: this study fits no model."
            if not record["fitted"]
            else "Item 7 was checked against the config of the run.",
            "",
        ]
    )
    if covered:
        lines.extend(_covered_section(module, outcomes))
    return "\n".join(lines)


def _read_replacement(
    picks: list[RunPick], first: RunPick, replacement: str | None, note: str | None
) -> RunPick | None:
    if replacement is None and note is None:
        return None
    if replacement is None or note is None or not note.strip():
        raise ScanError("--replacement and a non-empty --defect-note go together")
    ids = [pick.run_id for pick in picks]
    if replacement not in ids:
        raise ScanError(f"{replacement} is not a complete run of the study in runs.jsonl")
    if ids.index(replacement) <= ids.index(first.run_id):
        raise ScanError(f"{replacement} is not a later complete run than {first.run_id}")
    return picks[ids.index(replacement)]


def _picked_runs(
    root: Path, spec: StudySpec, study: str, replacement: str | None, defect_note: str | None
) -> tuple[RunPick, RunPick | None]:
    """The first complete run of a study and the later one that a replacement names, each checked against the
    registry's planned count and planned ids."""
    picks = complete_runs(root, spec.logged_name)
    if not picks:
        raise ScanError(f"no run of {study} in {root / runlog.RUNS_FILE} scored every charged cell at one commit")
    first = picks[0]
    later = _read_replacement(picks, first, replacement, defect_note)
    for pick in (first, later) if later is not None else (first,):
        if pick.planned_configurations != spec.planned_cells:
            raise ScanError(
                f"run {pick.run_id} planned {pick.planned_configurations} charged configurations, "
                f"the registry says {spec.planned_cells} for {study}"
            )
        if pick.planned_ids != spec.charged_ids:
            extra = sorted(pick.planned_ids - spec.charged_ids)
            absent = sorted(spec.charged_ids - pick.planned_ids)
            raise ScanError(
                f"run {pick.run_id} planned {len(extra)} charged record(s) the registry does not hold "
                f"(first: {', '.join(extra[:3]) or 'none'}) and did not plan {len(absent)} the registry holds "
                f"(first: {', '.join(absent[:3]) or 'none'}) for {study}"
            )
    return first, later


def check_only(
    out_root: str | Path, study: str, *, replacement: str | None = None, defect_note: str | None = None
) -> None:
    """The identity check of Amendment 6 (A6.2) alone: the same picks and the same check as `run_scan`, for a covered
    study. It computes no item, writes no file and returns nothing. A miss raises `ScanError`."""
    root = Path(out_root)
    if study not in STUDIES:
        raise ScanError(f"the study {study!r} is not in the registry of the scan {sorted(STUDIES)}")
    spec = STUDIES[study]
    if not is_covered(spec):
        raise ScanError(f"the study {study} is not covered by Amendment 6: there is no identity to check")
    first, later = _picked_runs(root, spec, study, replacement, defect_note)
    listed = _listed_before(root, study)
    closed = _closed_patterns(root / SCANS_DIR / study)
    for pick in (first, later) if later is not None else (first,):
        check_identity(spec, _open_run(root, spec, pick), listed, closed)


def run_scan(
    out_root: str | Path,
    study: str,
    program_count: int,
    *,
    replacement: str | None = None,
    defect_note: str | None = None,
    now: Callable[[], datetime] | None = None,
) -> tuple[Path, Path]:
    """Scan one study once and write `scan.json` and `scan.md`. Returns their paths."""
    root = Path(out_root)
    if study not in STUDIES:
        raise ScanError(f"the study {study!r} is not in the registry of the scan {sorted(STUDIES)}")
    spec = STUDIES[study]
    if isinstance(program_count, bool) or not isinstance(program_count, int) or program_count < 0:
        raise ScanError("--program-count must be a whole number of at least 0")
    folder = root / SCANS_DIR / study
    if (folder / SCAN_JSON).exists() or (folder / SCAN_MD).exists():
        raise ScanError(f"a scan record of {study} already exists in {folder}: the scan runs once per module")

    first, later = _picked_runs(root, spec, study, replacement, defect_note)

    trials, planned, logged = trials_of(root)
    registry_cells, brief_cells = planned_parts()
    listed = _listed_before(root, study)
    closed = _closed_patterns(folder)
    options = {"trials": trials, "program_count": program_count, "listed_before": listed, "closed": closed}
    if is_covered(spec):
        # Amendment 6, A6.2: every run the scan reads is opened and checked before any cell is judged.
        opened_first = _open_run(root, spec, first)
        opened_later = None if later is None else _open_run(root, spec, later)
        for opened in (opened_first, opened_later):
            if opened is not None:
                check_identity(spec, opened, listed, closed)
        evaluated_first = _judge_run(spec, opened_first, **options)
        read = evaluated_first if opened_later is None else _judge_run(spec, opened_later, **options)
        outcomes = evaluated_first.outcomes if opened_later is None else combine(evaluated_first, read)
    else:
        evaluated_first = evaluate_run(root, spec, first, **options)
        if later is None:
            outcomes = evaluated_first.outcomes
            read = evaluated_first
        else:
            read = evaluate_run(root, spec, later, **options)
            outcomes = combine(evaluated_first, read)

    order = ordered_qualifying(outcomes)
    nominee = order[0] if order else None
    status_counts = {
        "cells": len(outcomes),
        "excluded": sum(o.status == "excluded" for o in outcomes.values()),
        "ineligible": sum(o.status == "ineligible" for o in outcomes.values()),
        "eligible": sum(o.status == "eligible" for o in outcomes.values()),
        "qualifying": len(order),
    }
    clock = now if now is not None else (lambda: datetime.now(UTC))
    nominee_json = None
    if nominee is not None:
        sharpe = float(nominee.sharpe or 0.0)
        nominee_json = {
            "recordId": nominee.spec.record_id,
            "wording": "nominated for a sealed read",
            "power": {
                "sharpe": sharpe,
                "power": sealed_power(sharpe),
                "halfSharpe": sharpe / 2,
                "halfPower": sealed_power(sharpe / 2),
                "days": SEALED_DAYS,
                "level": 0.01,
                "note": INFORMS,
            },
        }
    record: dict[str, Any] = {
        "mark": runlog.MARK,
        "study": study,
        "loggedStudy": spec.logged_name,
        "runId": read.run.run_id,
        "commit": read.run.commit,
        "configHash": read.run.config_hash,
        "firstRun": {"runId": first.run_id, "commit": first.commit, "configHash": first.config_hash},
        "replacement": None
        if later is None
        else {
            "runId": later.run_id,
            "commit": later.commit,
            "configHash": later.config_hash,
            "defectNote": defect_note,
        },
        "artifactHashes": {
            "firstRun": evaluated_first.artifacts,
            "replacement": None if later is None else read.artifacts,
        },
        "datasetFingerprints": read.datasets,
        "fundingFrame": FUNDING_FRAME_NOTE,
        "fundingRowChecks": read.funding_checks,
        "trials": {
            "deciding": trials,
            "planned": planned,
            "plannedInRegistry": registry_cells,
            "plannedInBriefsNotRegistered": brief_cells,
            "logged": logged,
        },
        "programCount": program_count,
        "programCountNote": f"the figure at the program count plus N {DOES_NOT_DECIDE}",
        "seed": SEED,
        "resamples": RESAMPLES,
        "time": clock().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cells": [_cell_json(outcomes[cell.record_id]) for cell in spec.cells if cell.record_id in outcomes],
        "qualifying": [
            {"recordId": o.spec.record_id, "rank": rank, "sharpeMinusBenchmark": _clean(o.excess)}
            for rank, o in enumerate(order, start=1)
        ],
        "nominee": _clean(nominee_json),
        "counts": status_counts,
        "fitted": spec.fitted,
        "statement": NO_CANDIDATE if nominee is None else "A nominee is nominated for a sealed read, nothing more.",
    }
    line = module_line(spec, STUDIES)
    if line is not None:
        # Only a module study carries the block: the record of a signed study keeps the keys it always had.
        record["selection"] = {
            "kind": SELECTION_MODULE,
            "level": line.level,
            "count": line.count,
            "floor": MODULE_FLOOR,
            "quantile": r4_stats.normal_quantile(1.0 - line.level / line.count),
            "neighbours": list(line.neighbours),
            "place": line.place,
            "cap": MODULE_CAP,
        }
    text_json = json.dumps(record, indent=2, allow_nan=False) + "\n"
    text_md = render_markdown(record, outcomes, order, covered=is_covered(spec))
    folder.mkdir(parents=True, exist_ok=True)
    paths = (folder / SCAN_JSON, folder / SCAN_MD)
    for path, text in zip(paths, (text_json, text_md), strict=True):
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(text)
    return paths


def main(argv: Sequence[str] | None = None) -> int:
    """Run the scan. Prints the two paths, the path of the brief-count log and one line, and nothing else: no figure
    goes to the terminal. The brief-count check runs first, and its log is written beside the scan record once the scan
    is written."""
    parser = argparse.ArgumentParser(prog="python -m sandbox.scan")
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--study", required=True)
    parser.add_argument("--program-count", required=True, type=int)
    parser.add_argument("--briefs-dir", required=True)
    parser.add_argument("--replacement")
    parser.add_argument("--defect-note")
    args = parser.parse_args(argv)
    try:
        registered = {name: spec.planned_cells for name, spec in STUDIES.items()}
        try:
            log_record = briefcount.check(Path(args.briefs_dir), registered, PLANNED_BRIEFS)
        except briefcount.BriefCountError as exc:
            raise ScanError(str(exc)) from exc
        paths = run_scan(
            args.out_root,
            args.study,
            args.program_count,
            replacement=args.replacement,
            defect_note=args.defect_note,
        )
        # The log of the check made above is written only beside a scan record that was just written. A scan that is
        # refused or fails leaves no file, and a second scan is refused by run_scan, so the first scan's log stays.
        log_path = briefcount.write_log(paths[0].parent, log_record)
    except ScanError as exc:
        print(f"scan refused: {exc}".splitlines()[0], file=sys.stderr)
        return 2
    except Exception as exc:
        # The message of any other error can hold a figure of the run: only the kind of error is shown, with no
        # traceback.
        print(f"scan failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    for path in paths:
        print(path)
    print(log_path)
    print("scan written")
    return 0


if __name__ == "__main__":
    # Run as `python -m sandbox.scan`, a study's reader module imports `sandbox.scan` a second time: its errors must be
    # the ones `main` catches, so `main` is taken from that module and not from `__main__`.
    from sandbox.scan import main as _main

    raise SystemExit(_main())
