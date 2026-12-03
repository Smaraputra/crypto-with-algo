"""Study X1: cross-sectional momentum and reversal on every perp. SANDBOX, exploration, no claim.

This module plugs the cell engine (`sandbox.x1_cells`) into the runner: config, plan, look-ahead cases, run, artifacts,
report, and a timing and preflight command. It adds no statistic and no book rule. The book, the twin, the nulls and the
signals are the code the registered calibration certified (`book.py`, `costs.py`, `synth.py`), called through
`x1_cells`. The words of the study brief (`briefs/X1-cross-section.md`, draft 6) and of build briefs 28a to 28b2 govern.

The data are the `um-1d` and `um-funding` pulls and a classes file (the `x1-classes` dataset), read through
`sandbox.x1_universe`. Every bar and every funding row ends before `EXPLORE_END` (2025-01-01 00:00 UTC): the span from
there to the end of history is sealed (owner, 2026-12-02), and no figure of this module is a sealed read.

`sandbox.runner` runs the study. Look at the inputs first, from `scripts/research/py`. `--preflight` prints the counts
of the declaration and of the universe and the declaration hash that the config must hold. It computes no position,
no return and no score:

    python -m sandbox.studies.x1_cross_section --preflight --config CONFIG.json

`--timing` scores a sample of lines on a synthetic panel of the real panel's shape, writes their artifacts into a folder
that must be empty or absent, prints elapsed seconds, the peak memory and the projection of the size of the artifacts
of the whole run, and deletes the artifacts. It prints no figure of a cell:

    python -m sandbox.studies.x1_cross_section --timing --out TEMP_DIR [--lines N] [--days D] [--coins C]

The environment variable X1_WORKERS (default 1, at most 6) sets the number of worker processes, unless the config
holds `workers`. Neither changes a result. The registered study itself is only run by the runner.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import resource
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from sandbox import EXPLORE_END, book, costs, pulls, runner, synth, x1_cells, x1_preflight
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.x1_cells import ControlResult
from sandbox.x1_declaration import (
    FEE,
    FINGERPRINT_NAMES,
    MODULE_SEED,
    N_CELLS,
    N_CONTROLS,
    N_TRIAL_LINES,
    NULL_RESAMPLES,
    SIGN_DRAWS,
    SIGN_SEED,
    TAIL_BPS,
    VIEW_TAIL_BPS,
    Declaration,
    build_declaration,
    control_ids,
    declaration_hash,
    expand_cells,
    trial_lines,
)
from sandbox.x1_universe import UniverseData, iso_day, load_classes, load_universe

STUDY_ID = "x1-cross-section"
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
OPTIONAL_CONFIG_KEYS = ("workers",)
CLASSES_ID = "x1-classes"
BARS_ID = "um-1d"
FUNDING_ID = "um-funding"
DATASET_KINDS = {CLASSES_ID: "file", BARS_ID: "sums", FUNDING_ID: "sums"}
NULL_NAME = "studentized-block-bootstrap"
SEGMENT_LABEL = "book"
SEGMENT_BOOK = "cell"  # the `book` column of weights.parquet: only cell books are written
DAY_MS = book.DAY_MS
DAILY_FILE = "daily.parquet"
WEIGHTS_FILE = "weights.parquet"
FUNDING_FILE = "funding.parquet"
ARTIFACT_FILES = (DAILY_FILE, WEIGHTS_FILE, FUNDING_FILE)
PARTIAL_SUFFIX = ".partial"
CONSISTENCY_TOL = 1e-12
ROLLING_DAYS = 365
# The size check of build brief 28b2: above this the study does not run and the format goes back to the research lead.
SIZE_LIMIT_BYTES = 40 * 10**9
# CHOICE: the brief projects "1,680 cells x about 3,000 days", so the projection takes 3,000 days. The real panel of
# 2020-01-01 to 2024-12-31 holds about 1,830 days, so the projection is about 1.6 times too high.
PROJECTED_DAYS = 3_000
PARQUET_COMPRESSION = "zstd"
# Not a registered seed (the scan 20261202, the calibration 20261203, E2 20261204 and 20261205, X1 20261206 and
# 20261207): the timing panel only has to have the shape of the real one.
TIMING_SEED = 515_151
TIMING_DAYS = 2_900
TIMING_COINS = 400
SHARDS = 6
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_RE = re.compile(r"x1-ew-H([1-9][0-9]*)-U([1-9][0-9]*)")

DAILY_SCHEMA = pa.schema(
    [
        ("cell", pa.string()),
        ("day", pa.int64()),
        ("gross", pa.float64()),
        ("cost", pa.float64()),
        ("funding", pa.float64()),
        ("netExFunding", pa.float64()),
        ("net", pa.float64()),
        ("testedGross", pa.float64()),
        ("testedNet", pa.float64()),
        ("held", pa.int32()),
    ]
)
WEIGHTS_SCHEMA = pa.schema(
    [
        ("book", pa.string()),
        ("cell", pa.string()),
        ("day", pa.int64()),
        ("symbol", pa.string()),
        ("weight", pa.float64()),
        ("traded", pa.float64()),
        ("cost", pa.float64()),
    ]
)
FUNDING_SCHEMA = pa.schema(
    [("cell", pa.string()), ("day", pa.int64()), ("symbol", pa.string()), ("funding", pa.float64())]
)

HEADER_LINES = (
    f"{MARK}.",
    "History ends 2025-01-01 (exploration end, exclusive). No figure here is a sealed read.",
)

__all__ = [
    "ARTIFACT_FILES",
    "ArtifactReport",
    "BARS_ID",
    "CLASSES_ID",
    "CONFIG_KEYS",
    "FUNDING_ID",
    "NULL_NAME",
    "SIZE_LIMIT_BYTES",
    "ArtifactError",
    "ConfigError",
    "Settings",
    "SizeSample",
    "causal_cases",
    "check_artifacts",
    "controls",
    "cost_text",
    "funding_of",
    "lines",
    "main",
    "parse_config",
    "plan",
    "project_artifact_bytes",
    "rebuild_declaration",
    "rolling_sums",
    "run",
    "to_result",
    "write_artifacts",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


class ArtifactError(ValueError):
    """The artifacts do not add up to the figures of the run."""


# 1. Config


@dataclass(frozen=True)
class Settings:
    """The validated config. `workers` is None when the environment variable decides."""

    module_seed: int
    sign_seed: int
    declaration_hash: str
    workers: int | None
    classes_id: str
    bars_id: str
    funding_id: str


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_config(config: object) -> Settings:
    """Validate every key of this study's config and return it. Unknown or missing keys are refused, nothing is coerced.

    `seed` is the module seed and `sign_seed` the sign-draw seed: both must equal the declared constants, so no config
    can change the grid or a null. `include_holdout_a` and `include_lockbox` must be true: the study reads the whole
    history before 2025-01-01. `datasets` holds exactly the classes file (`x1-classes`, kind file) and the two pulls
    (`um-1d` and `um-funding`, kind sums). `workers` is optional (a whole number from 1 to 6).
    """
    if not isinstance(config, dict):
        raise ConfigError(f"config must be a dict, got {type(config).__name__}")
    allowed = (*CONFIG_KEYS, *OPTIONAL_CONFIG_KEYS)
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(set(config) - set(allowed))
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true: X1 reads the whole history before 2025-01-01")
    if not _plain_int(config["seed"]) or config["seed"] != MODULE_SEED:
        raise ConfigError(f"config['seed'] must be the module seed {MODULE_SEED}")
    if not _plain_int(config["sign_seed"]) or config["sign_seed"] != SIGN_SEED:
        raise ConfigError(f"config['sign_seed'] must be the sign seed {SIGN_SEED}")
    datasets = config["datasets"]
    if not (
        isinstance(datasets, list)
        and len(datasets) == len(DATASET_KINDS)
        and all(isinstance(d, dict) and isinstance(d.get("id"), str) for d in datasets)
        and {d["id"]: d.get("kind") for d in datasets} == DATASET_KINDS
    ):
        raise ConfigError(
            f"config['datasets'] must hold exactly the datasets {DATASET_KINDS} (id and kind), each once, "
            "each with a path"
        )
    declared = config["declarationHash"]
    if not isinstance(declared, str) or not _HEX64.fullmatch(declared):
        raise ConfigError("config['declarationHash'] must be 64 lowercase hex characters")
    workers = config.get("workers")
    if "workers" in config and (
        not _plain_int(workers) or not 1 <= workers <= x1_cells.MAX_WORKERS  # type: ignore[operator]
    ):
        raise ConfigError(f"config['workers'] must be a whole number from 1 to {x1_cells.MAX_WORKERS}")
    return Settings(
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        declaration_hash=declared,
        workers=workers,
        classes_id=CLASSES_ID,
        bars_id=BARS_ID,
        funding_id=FUNDING_ID,
    )


def lines() -> tuple[book.Cell, ...]:
    """The charged trial lines in declaration order. A function so that a test can shorten the run."""
    return trial_lines()


def controls() -> tuple[str, ...]:
    """The control lines. A function so that a test can shorten the run."""
    return control_ids()


# 2. Declaration and universe


def rebuild_declaration(paths: Mapping[str, Path], datasets: Sequence[Mapping[str, str]]) -> tuple[Declaration, str]:
    """The declaration of the grid for the classes file and the fingerprints of this run, and its hash.

    `datasets` is the runner's `[{id, sha256}]`. The classes file is hashed again and must equal its fingerprint.
    """
    classes = load_classes(paths[CLASSES_ID])
    sha = {str(d["id"]): str(d["sha256"]) for d in datasets}
    if sha.get(CLASSES_ID) != classes.file_sha256:
        raise ConfigError("the classes file changed after the runner fingerprinted it")
    declaration = build_declaration(classes, {name: sha[name] for name in FINGERPRINT_NAMES}, code_digest())
    return declaration, declaration_hash(declaration)


_MARKET: dict[str, UniverseData] = {}


def load_market(paths: Mapping[str, Path]) -> UniverseData:
    """The universe of the `um-1d` and `um-funding` pulls under the classes file. Reads files."""
    return load_universe(
        pulls.open_pull(paths[BARS_ID]), pulls.open_pull(paths[FUNDING_ID]), load_classes(paths[CLASSES_ID])
    )


def _market_key(context: Context) -> str:
    return f"{context.config_hash}:{context.commit}"


def _universe_label(U: int) -> str:
    return f"top-{U}-by-quote-volume"


def _line_universe(control_id: str) -> str:
    match = _CONTROL_RE.fullmatch(control_id)
    # CHOICE: the flat baseline holds no coin, so its universe reads "none".
    return "none" if match is None else _universe_label(int(match.group(2)))


# 3. Plan, look-ahead cases


def plan(context: Context) -> list[Planned]:
    """The trial lines (3,360), then the controls (10), each of configurations 1.

    Refused: a config that `parse_config` refuses, and a declaration hash that differs from the one rebuilt here from
    the classes file, the fingerprints of the two pulls and the code of `sandbox/`. The universe is read here, so the
    span of every record is the panel's first day to the end of its last day, which cannot pass the end of exploration.
    """
    settings = parse_config(context.config)
    if settings.workers is None:
        x1_cells.worker_count()  # a bad X1_WORKERS is refused before the runner charges the run
    _, rebuilt = rebuild_declaration(context.paths, context.datasets)
    if rebuilt != settings.declaration_hash:
        raise ConfigError(
            f"the declaration hash of the config ({settings.declaration_hash}) differs from the rebuilt one ({rebuilt})"
        )
    # The runner has just reset its count of refused rows, so this run has to read the files itself.
    _MARKET.clear()
    universe = load_market(context.paths)
    _MARKET[_market_key(context)] = universe
    span = (int(universe.panel.days[0]), int(universe.panel.days[-1]) + DAY_MS)
    planned = [
        Planned(
            record_id=book.cell_id(cell),
            kind="trial",
            universe=_universe_label(cell.U),
            span=span,
            input="price-ohlcv",
            horizon="1d",
            target="relative-rank",
            configurations=1,
        )
        for cell in lines()
    ]
    planned.extend(
        Planned(
            record_id=control_id,
            kind="control",
            universe=_line_universe(control_id),
            span=span,
            input="price-ohlcv",
            horizon="1d",
            target="control",
            configurations=1,
        )
        for control_id in controls()
    )
    return planned


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """The eight look-ahead cases of `x1_cells.causal_cases`, on synthetic frames."""
    return x1_cells.causal_cases()


# 4. Results


def cost_text() -> str:
    """The cost model of every line, as the runner records it."""
    tiers = ", ".join(f"{bps:g} bps up to rank {upper}" for upper, bps in costs.SLIPPAGE_TIERS)
    return (
        f"taker fee {FEE * 1e4:g} bps a side plus slippage by volume rank ({tiers}, {TAIL_BPS:g} bps beyond rank "
        f"{costs.SLIPPAGE_TIERS[-1][0]} or unranked; the ten signal coins pay the larger of that tier and their own "
        "figure), funding from every settlement of the pull; views at tails of "
        f"{VIEW_TAIL_BPS[1]:g} and {VIEW_TAIL_BPS[0]:g} bps"
    )


def _finite_or_none(value: float | None) -> float | None:
    return None if value is None or not math.isfinite(value) else float(value)


def _years(figures: Sequence[Any]) -> tuple[Year, ...]:
    return tuple(Year(year=y.year, n=y.n, gross=y.gross, net=y.net) for y in figures)


def to_result(record_id: str, scored: x1_cells.CellResult | ControlResult) -> Result:
    """The runner's `Result` of one scored line: one segment `book`.

    A trial has the observed tested t, its bootstrap draws (finite, so that the runner's p equals the engine's) and the
    extras `pSign`, `tail25Net` and `tail10Net`. A control has its raw sums and years and no null. A line with no
    figure has a segment with no years and every figure None.
    """
    cost = cost_text()
    if scored.status != x1_cells.STATUS_OK:
        note = (
            f"no figure: the series has {scored.n_days} days, fewer than {book.MIN_STAT_DAYS}, "
            "or a constant tested series"
        )
        return Result(record_id=record_id, cost=cost, segments=(Segment(label=SEGMENT_LABEL),), notes=note)
    if isinstance(scored, ControlResult):
        segment = Segment(
            label=SEGMENT_LABEL, years=_years(scored.years or ()), gross=scored.gross_sum, net=scored.net_sum
        )
        return Result(record_id=record_id, cost=cost, segments=(segment,))
    extra = {
        "pSign": _finite_or_none(scored.p_sign),
        "tail25Net": _finite_or_none(scored.net_tail25),
        "tail10Net": _finite_or_none(scored.net_tail10),
    }
    segment = Segment(
        label=SEGMENT_LABEL,
        years=_years(scored.years or ()),
        gross=scored.gross_sum,
        net=scored.net_sum,
        observed=scored.observed,
        null_draws=scored.null_draws,
        null_name=NULL_NAME,
        extra=extra,
    )
    return Result(record_id=record_id, cost=cost, segments=(segment,))


# 5. Artifacts


def _cell_book(prep: x1_cells.Prepared, cell: book.Cell) -> book.Book:
    """The cell's own book, as `book.twin_books` builds it (the twins are not needed here)."""
    fresh = book.restrict(prep.score(cell.signal, cell.L, cell.S), book.stale_lags(cell))
    built = book.run_book(
        prep.panel,
        prep.R,
        prep.last_bar,
        fresh,
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        H=cell.H,
        U=cell.U,
        weights=cell.weights,
        delay=cell.delay,
    )
    return book.mirror(built) if cell.direction == "rev" else built


def _growth(prep: x1_cells.Prepared) -> np.ndarray:
    return 1.0 + np.where(np.isfinite(prep.R), prep.R, 0.0)


def _funding_dense(prep: x1_cells.Prepared, W: np.ndarray) -> np.ndarray:
    """The funding charged per day and coin from the weights alone.

    A settlement at 00:00 UTC of day d is charged on the notional held at the close of day d - 1 (the weight of that day
    times its growth), any other settlement of day d on the weight of day d (study brief, "The book", point 6).
    """
    arriving = np.zeros_like(W)
    arriving[1:] = W[:-1] * _growth(prep)[:-1]
    return prep.rate_open * arriving + prep.rate_intraday * W


def cell_rows(
    prep: x1_cells.Prepared, cell: book.Cell, result: x1_cells.CellResult
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """The rows of `weights.parquet` and `funding.parquet` of one cell, as columns of arrays.

    Weights: a row per day and coin with a weight held after the day's open or a notional traded at it, from the day
    before the series starts (the funding of the first day needs the weight held before it). `cost` is the traded
    notional times the cost of a side of the decision day, which for a delay of 0 is the day before the fill. Funding: a
    row per day of the series and coin with a charge.
    """
    start = int(result.start or 0)
    cell_book = _cell_book(prep, cell)
    W, traded = cell_book.W, cell_book.traded
    first = max(start - 1, 0)
    day_idx, coin_idx = np.nonzero((W[first:] != 0.0) | (traded[first:] != 0.0))
    day_idx = day_idx + first
    cost_day = np.zeros_like(W)
    cost_day[1:] = traded[1:] * prep.cost50[:-1]
    days = prep.panel.days
    symbols = np.asarray(prep.panel.symbols)
    weights = {
        "day": days[day_idx],
        "symbol": symbols[coin_idx],
        "weight": W[day_idx, coin_idx],
        "traded": traded[day_idx, coin_idx],
        "cost": cost_day[day_idx, coin_idx],
    }
    fund = _funding_dense(prep, W)
    f_day, f_coin = np.nonzero(fund[start:] != 0.0)
    f_day = f_day + start
    funding = {"day": days[f_day], "symbol": symbols[f_coin], "funding": fund[f_day, f_coin]}
    return weights, funding


def _table(schema: pa.Schema, cell_id: str, columns: Mapping[str, np.ndarray]) -> pa.Table:
    n = len(next(iter(columns.values())))
    data: dict[str, Any] = {}
    for field in schema:
        if field.name == "cell":
            data["cell"] = pa.array([cell_id] * n, pa.string())
        elif field.name == "book":
            data["book"] = pa.array([SEGMENT_BOOK] * n, pa.string())
        else:
            values = columns[field.name]
            data[field.name] = pa.array(values, field.type)
    return pa.table(data, schema=schema)


def _daily_table(line_id: str, scored: x1_cells.CellResult | ControlResult) -> pa.Table:
    n = len(scored.gross)  # type: ignore[arg-type]
    nan = np.full(n, np.nan)
    tested_gross = getattr(scored, "tested_gross", None)
    tested_net = getattr(scored, "tested_net", None)
    columns = {
        "day": scored.days,
        "gross": scored.gross,
        "cost": scored.cost,
        "funding": scored.funding,
        "netExFunding": scored.net_ex_funding,
        "net": scored.net,
        "testedGross": nan if tested_gross is None else tested_gross,
        "testedNet": nan if tested_net is None else tested_net,
        "held": scored.held_per_day,
    }
    table = _table(DAILY_SCHEMA, line_id, columns)
    if tested_gross is None:
        # A control has no tested series: the two columns hold nulls and not NaN.
        nulls = pa.nulls(n, pa.float64())
        for name in ("testedGross", "testedNet"):
            table = table.set_column(DAILY_SCHEMA.get_field_index(name), name, nulls)
    return table


def _line_ids(cells: Sequence[book.Cell], control_list: Sequence[str]) -> list[str]:
    return [*(book.cell_id(c) for c in cells), *control_list]


def _is_written_cell(cell: book.Cell, result: x1_cells.CellResult | ControlResult) -> bool:
    return isinstance(result, x1_cells.CellResult) and cell.delay == 0 and result.status == x1_cells.STATUS_OK


def _group_sizes(path: Path) -> dict[str, int]:
    """The compressed bytes of every row group of a file written here (one row group per cell), by the cell's id."""
    meta = pq.ParquetFile(path).metadata
    name_col = pq.ParquetFile(path).schema_arrow.get_field_index("cell")
    out: dict[str, int] = {}
    for g in range(meta.num_row_groups):
        rg = meta.row_group(g)
        key = rg.column(name_col).statistics.min
        out[key] = sum(rg.column(c).total_compressed_size for c in range(rg.num_columns))
    return out


@dataclass(frozen=True)
class ArtifactReport:
    """What `write_artifacts` wrote: the names, the rows of each file and the compressed bytes of each cell group."""

    names: tuple[str, ...]
    rows: Mapping[str, int]
    weights_bytes: Mapping[str, int]
    funding_bytes: Mapping[str, int]
    daily_bytes: int
    file_bytes: Mapping[str, int]


def write_artifacts(
    prep: x1_cells.Prepared,
    cells: Sequence[book.Cell],
    control_list: Sequence[str],
    scored: Sequence[x1_cells.CellResult | ControlResult],
    run_dir: Path,
    *,
    keep: bool = True,
) -> ArtifactReport:
    """Write `daily.parquet` (every line with a figure), `weights.parquet` and `funding.parquet` (every delay-0 cell
    with a figure), once, and check that they reproduce the figures of the run.

    The files are written under a `.partial` name, read back and checked with `check_artifacts`, and only then renamed.
    On any failure every partial file is removed and the error is raised again, so a failed run leaves no artifact.
    The weights and the funding are written for the delay-0 cells only: the scan reads those, and the delay-1 lines
    are a latency check of the same books. One row group per line (per cell for the two other files).

    # CHOICE: `daily.parquet` holds the controls too (their `testedGross` and `testedNet` are null), and the flat
    # baseline a row for every day of the panel. `weights.parquet` carries the `book` column of the study brief with the
    # value `cell`, the only value written.
    With `keep` false the three files are deleted after the check (the timing command measures their size and leaves
    nothing behind).
    """
    ids = _line_ids(cells, control_list)
    if len(ids) != len(scored):
        raise ValueError("one result is needed for every line")
    run_dir.mkdir(parents=True, exist_ok=True)
    partial = {name: run_dir / f"{name}{PARTIAL_SUFFIX}" for name in ARTIFACT_FILES}
    final = {name: run_dir / name for name in ARTIFACT_FILES}
    for path in (*partial.values(), *final.values()):
        if path.exists():
            raise ArtifactError(f"{path.name} exists already: the artifacts are written once")
    schemas = {
        name: schema.with_metadata({b"mark": MARK.encode("utf-8")})
        for name, schema in ((DAILY_FILE, DAILY_SCHEMA), (WEIGHTS_FILE, WEIGHTS_SCHEMA), (FUNDING_FILE, FUNDING_SCHEMA))
    }
    rows = dict.fromkeys(ARTIFACT_FILES, 0)
    try:
        with (
            pq.ParquetWriter(partial[DAILY_FILE], schemas[DAILY_FILE], compression=PARQUET_COMPRESSION) as daily,
            pq.ParquetWriter(partial[WEIGHTS_FILE], schemas[WEIGHTS_FILE], compression=PARQUET_COMPRESSION) as weights,
            pq.ParquetWriter(partial[FUNDING_FILE], schemas[FUNDING_FILE], compression=PARQUET_COMPRESSION) as funding,
        ):
            for k, result in enumerate(scored):
                if result.status != x1_cells.STATUS_OK:
                    continue
                table = _daily_table(ids[k], result)
                daily.write_table(table)
                rows[DAILY_FILE] += table.num_rows
                if k < len(cells) and _is_written_cell(cells[k], result):
                    w_cols, f_cols = cell_rows(prep, cells[k], result)  # type: ignore[arg-type]
                    if len(w_cols["day"]):
                        wt = _table(WEIGHTS_SCHEMA, ids[k], w_cols)
                        weights.write_table(wt)
                        rows[WEIGHTS_FILE] += wt.num_rows
                    if len(f_cols["day"]):
                        ft = _table(FUNDING_SCHEMA, ids[k], f_cols)
                        funding.write_table(ft)
                        rows[FUNDING_FILE] += ft.num_rows
        check_artifacts(
            prep, cells, control_list, scored, partial[DAILY_FILE], partial[WEIGHTS_FILE], partial[FUNDING_FILE]
        )
        report = ArtifactReport(
            names=ARTIFACT_FILES,
            rows=rows,
            weights_bytes=_group_sizes(partial[WEIGHTS_FILE]) if rows[WEIGHTS_FILE] else {},
            funding_bytes=_group_sizes(partial[FUNDING_FILE]) if rows[FUNDING_FILE] else {},
            daily_bytes=partial[DAILY_FILE].stat().st_size,
            file_bytes={name: partial[name].stat().st_size for name in ARTIFACT_FILES},
        )
        if keep:
            for name in ARTIFACT_FILES:
                partial[name].rename(final[name])
        else:
            for name in ARTIFACT_FILES:
                partial[name].unlink()
        return report
    except BaseException:
        for path in partial.values():
            path.unlink(missing_ok=True)
        raise


def _same(a: np.ndarray, b: np.ndarray) -> bool:
    return bool(np.array_equal(a, b, equal_nan=True))


def _close(a: np.ndarray, b: np.ndarray) -> bool:
    return a.shape == b.shape and bool(np.all(np.abs(a - b) <= CONSISTENCY_TOL))


def check_artifacts(
    prep: x1_cells.Prepared,
    cells: Sequence[book.Cell],
    control_list: Sequence[str],
    scored: Sequence[x1_cells.CellResult | ControlResult],
    daily_path: Path,
    weights_path: Path,
    funding_path: Path,
) -> None:
    """Read the three files back and refuse (ArtifactError) any line they do not reproduce.

    Every line's rows of `daily.parquet` must equal the arrays of its result exactly. For every delay-0 cell the net of
    each day from the series' start is rebuilt from the weights (gross is the sum of weight times the day's return,
    cost the sum of the cost column, which must itself equal the traded notional times the cost of a side of the day
    before), the funding column (which must equal the funding rebuilt from the weights and the settlements) and must
    equal the `daily.parquet` gross, cost, funding and net within 1e-12 on every day. The number of weights held on a
    day must equal `held`.
    """
    ids = _line_ids(cells, control_list)
    panel = prep.panel
    t_len, n_coins = panel.open.shape
    day0 = int(panel.days[0])
    coin_of = {symbol: j for j, symbol in enumerate(panel.symbols)}
    r_fill = np.where(np.isfinite(prep.R), prep.R, 0.0)
    daily_file = pq.ParquetFile(daily_path)
    w_file = pq.ParquetFile(weights_path)
    f_file = pq.ParquetFile(funding_path)
    w_groups = {rg: g for g, rg in _group_cells(w_file).items()}
    f_groups = {rg: g for g, rg in _group_cells(f_file).items()}
    d_groups = {rg: g for g, rg in _group_cells(daily_file).items()}

    def index_of(days: np.ndarray) -> np.ndarray:
        return ((days - day0) // DAY_MS).astype(np.int64)

    for k, result in enumerate(scored):
        line_id = ids[k]
        if result.status != x1_cells.STATUS_OK:
            if line_id in d_groups:
                raise ArtifactError(f"{line_id} has no figure but has rows in {daily_path.name}")
            continue
        if line_id not in d_groups:
            raise ArtifactError(f"{line_id} has no rows in {daily_path.name}")
        table = daily_file.read_row_group(d_groups[line_id])
        for name, expected in (
            ("day", result.days),
            ("gross", result.gross),
            ("cost", result.cost),
            ("funding", result.funding),
            ("netExFunding", result.net_ex_funding),
            ("net", result.net),
            ("held", result.held_per_day),
        ):
            if not _same(table.column(name).to_numpy(), np.asarray(expected)):
                raise ArtifactError(f"{daily_path.name}: column {name} of {line_id} differs from the result")
        for name, attr in (("testedGross", "tested_gross"), ("testedNet", "tested_net")):
            expected = getattr(result, attr, None)
            have = table.column(name).to_numpy()
            if expected is None:
                if table.column(name).null_count != len(have):
                    raise ArtifactError(f"{daily_path.name}: column {name} of control {line_id} must be null")
            elif not _same(have, np.asarray(expected)):
                raise ArtifactError(f"{daily_path.name}: column {name} of {line_id} differs from the result")
        if not (k < len(cells) and _is_written_cell(cells[k], result)):
            continue

        # The cell's books, rebuilt from its weights.
        start = int(result.start)  # type: ignore[arg-type]
        W = np.zeros((t_len, n_coins))
        traded = np.zeros((t_len, n_coins))
        cost_col = np.zeros((t_len, n_coins))
        if line_id in w_groups:
            wt = w_file.read_row_group(w_groups[line_id])
            di = index_of(wt.column("day").to_numpy())
            cj = np.array([coin_of[s] for s in wt.column("symbol").to_pylist()], dtype=np.int64)
            W[di, cj] = wt.column("weight").to_numpy()
            traded[di, cj] = wt.column("traded").to_numpy()
            cost_col[di, cj] = wt.column("cost").to_numpy()
        expected_cost = np.zeros((t_len, n_coins))
        expected_cost[1:] = traded[1:] * prep.cost50[:-1]
        if not _close(cost_col, expected_cost):
            raise ArtifactError(
                f"{weights_path.name}: the cost column of {line_id} is not traded times the cost of a side"
            )
        s = slice(start, t_len)
        gross = (W[s] * r_fill[s]).sum(axis=1)
        cost = cost_col[s].sum(axis=1)
        fund_dense = _funding_dense(prep, W)
        fund = np.zeros((t_len, n_coins))
        if line_id in f_groups:
            ft = f_file.read_row_group(f_groups[line_id])
            fi = index_of(ft.column("day").to_numpy())
            fj = np.array([coin_of[s_] for s_ in ft.column("symbol").to_pylist()], dtype=np.int64)
            fund[fi, fj] = ft.column("funding").to_numpy()
        if not _close(fund[s], fund_dense[s]):
            raise ArtifactError(
                f"{funding_path.name}: the funding of {line_id} is not what its weights and the settlements give"
            )
        funding = fund[s].sum(axis=1)
        net = gross - cost - funding
        for name, rebuilt, expected in (
            ("gross", gross, result.gross),
            ("cost", cost, result.cost),
            ("funding", funding, result.funding),
            ("net", net, result.net),
        ):
            if not _close(rebuilt, np.asarray(expected)):
                raise ArtifactError(f"{line_id}: the {name} rebuilt from the weights differs from {daily_path.name}")
        held = (W[s] != 0.0).sum(axis=1)
        if not np.array_equal(held, result.held_per_day):
            raise ArtifactError(f"{line_id}: the coins held rebuilt from the weights differ from {daily_path.name}")


def _group_cells(file: pq.ParquetFile) -> dict[int, str]:
    """Row group index to the cell id of the group (the minimum of its `cell` column, which is its only value)."""
    col = file.schema_arrow.get_field_index("cell")
    meta = file.metadata
    out: dict[int, str] = {}
    for g in range(meta.num_row_groups):
        stats = meta.row_group(g).column(col).statistics
        if stats is None or stats.min != stats.max:
            raise ArtifactError("a row group must hold exactly one cell")
        out[g] = stats.min
    return out


def funding_of(table: pd.DataFrame, cell: str, symbol: str, day: int) -> float:
    """The funding charged to a cell on a coin and a UTC day (ms), from the rows of `funding.parquet`; 0.0 if no row.

    `table` is `funding.parquet` read into a frame (columns `cell`, `day`, `symbol`, `funding`). A row exists only for a
    coin-day with a charge, so an absent row is a zero charge.
    """
    pick = (table["cell"] == cell) & (table["symbol"] == symbol) & (table["day"] == day)
    return float(table.loc[pick, "funding"].sum())


# 6. Size projection


@dataclass(frozen=True)
class SizeSample:
    """The compressed bytes written for a few cells of one group (weights, H, U) and the series days they cover."""

    group: tuple[str, int, int]
    cells: int
    bytes: int
    days: int


def grid_group_counts() -> dict[tuple[str, int, int], int]:
    """The delay-0 cells of the grid per group `(weights, H, U)`."""
    counts: dict[tuple[str, int, int], int] = {}
    for cell in expand_cells():
        key = (cell.weights, cell.H, cell.U)
        counts[key] = counts.get(key, 0) + 1
    return counts


def project_artifact_bytes(
    samples: Sequence[SizeSample],
    group_counts: Mapping[tuple[str, int, int], int],
    *,
    daily_bytes_per_line_day: float,
    n_lines: int,
    days: int = PROJECTED_DAYS,
) -> tuple[int, list[str]]:
    """The projected size in bytes of the three files of the whole run, and the lines that show the arithmetic.

    For every group of the grid, bytes per cell-day of the sample times the cells of the group in the grid times `days`;
    a group with no sample is refused. Plus `daily_bytes_per_line_day` times `n_lines` times `days` for `daily.parquet`.
    """
    by_group: dict[tuple[str, int, int], list[SizeSample]] = {}
    for sample in samples:
        by_group.setdefault(sample.group, []).append(sample)
    missing = sorted(set(group_counts) - set(by_group))
    if missing:
        raise ValueError(f"no sample for the groups {missing}")
    total = 0.0
    out: list[str] = []
    for group in sorted(group_counts):
        got = by_group[group]
        measured = sum(s.bytes for s in got)
        covered = sum(s.days for s in got)
        per_cell_day = measured / covered
        projected = per_cell_day * group_counts[group] * days
        total += projected
        out.append(
            f"weights {group[0]} H={group[1]} U={group[2]}: {per_cell_day:.1f} bytes per cell-day x "
            f"{group_counts[group]} cells x {days} days = {projected / 1e9:.3f} GB"
        )
    daily = daily_bytes_per_line_day * n_lines * days
    out.append(
        f"daily: {daily_bytes_per_line_day:.1f} bytes per line-day x {n_lines} lines x {days} days "
        f"= {daily / 1e9:.3f} GB"
    )
    total += daily
    out.append(f"total: {total / 1e9:.3f} GB (limit {SIZE_LIMIT_BYTES / 1e9:.0f} GB)")
    return int(round(total)), out


# 7. Report


def rolling_sums(net: np.ndarray, window: int = ROLLING_DAYS) -> np.ndarray:
    """The sums of `net` over every window of `window` consecutive days (empty if the series is shorter)."""
    x = np.asarray(net, dtype=np.float64)
    if len(x) < window:
        return np.empty(0)
    c = np.concatenate([[0.0], np.cumsum(x)])
    return c[window:] - c[:-window]


def _fmt(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    return f"{float(value):.6g}"


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(r if isinstance(r, str) else _fmt(r) for r in row) + " |")  # type: ignore[arg-type]
    return "\n".join(out)


def _declaration_section(declaration: Declaration, digest: str) -> str:
    rows = [
        ("declaration hash", digest),
        ("cells (delay 0)", declaration.counts["cells"]),
        ("trial lines (charged)", declaration.counts["trialLines"]),
        ("controls", declaration.counts["controls"]),
        ("combinations before the drop", declaration.counts["combinations"]),
        ("dropped (U = 100, H = 1, L at most 3)", declaration.counts["dropped"]),
        ("module seed", declaration.module_seed),
        ("sign seed", declaration.sign_seed),
        ("classes file sha256", declaration.classes_sha256),
        ("exchangeInfo sha256", declaration.exchange_info_sha256),
        ("constants source sha256", declaration.constants_source_sha256),
        *((f"fingerprint {name}", sha) for name, sha in sorted(declaration.fingerprints.items())),
        ("code digest", declaration.code_digest),
    ]
    return "## Declaration\n\n" + _md_table(("field", "value"), rows)


def _preflight_section(universe: UniverseData) -> str:
    result = x1_preflight.preflight(universe)
    summary = result["summary"]
    reader = result["reader"]
    gaps = result["fundingGaps"]
    rows = [
        *((key, value) for key, value in summary.items()),
        ("months", len(result["months"])),
        ("universeDiffMonth U50", result["universeDiffMonth"]["U50"] or "n/a"),
        ("universeDiffMonth U100", result["universeDiffMonth"]["U100"] or "n/a"),
        ("missing bars, all coins", result["missingBars"]["total"]),
        *((f"funding gaps kind {kind}", n) for kind, n in sorted(gaps["totals"].items())),
        ("coins with a funding gap", gaps["coinsWithGaps"]),
        ("coins with no funding file", len(gaps["noFundingFile"])),
        *((f"bars reader {key}", value) for key, value in reader["bars"].items()),
        *((f"funding reader {key}", value) for key, value in reader["funding"].items()),
    ]
    first = [
        (name, avail["firstDayWith10"]["30"] or "n/a", avail["firstDayWith10"]["100"] or "n/a")
        for name, avail in result["signalAvailability"].items()
    ]
    return "\n\n".join(
        [
            "## Universe preflight (return free)",
            *result["notes"],
            _md_table(("field", "value"), rows),
            "First day on which a universe holds 10 coins with a signal:",
            _md_table(("signal", "U = 30", "U = 100"), first),
        ]
    )


def _twin_text(values: Sequence[float | None] | None) -> str:
    return "n/a" if not values else " / ".join(_fmt(v) for v in values)


def _cell_table(cells: Sequence[book.Cell], scored: Sequence[x1_cells.CellResult | ControlResult]) -> str:
    rows: list[list[object]] = []
    for r in scored[: len(cells)]:
        assert isinstance(r, x1_cells.CellResult)
        if r.status != x1_cells.STATUS_OK:
            rows.append([r.cell_id, "no figure", *([None] * 15)])
            continue
        rows.append(
            [
                r.cell_id,
                r.n_days,
                r.observed,
                r.p,
                r.p_sign,
                r.gross_sum,
                r.net_sum,
                r.turnover,
                r.mean_held,
                r.share_beyond_50,
                r.long_gross,
                r.short_gross,
                r.net_ex_funding_sum,
                r.raw_t,
                _twin_text(r.twin_raw_t),
                r.net_tail25,
                r.net_tail10,
            ]
        )
    headers = (
        "cell",
        "days",
        "observed t",
        "p",
        "pSign",
        "gross sum",
        "net sum",
        "turnover a day",
        "mean held",
        "share beyond rank 50",
        "long gross",
        "short gross",
        "net without funding",
        "raw t",
        "twin raw t",
        "net tail 25",
        "net tail 10",
    )
    return (
        "## Cells\n\nOne row per charged line in declaration order (not ranked). Sums are simple sums of daily "
        "returns on capital 1, nothing compounded. The exits of the missing-bar rule and the other views are in the "
        "result of each line.\n\n" + _md_table(headers, rows)
    )


def _control_table(scored: Sequence[x1_cells.CellResult | ControlResult], n_cells: int) -> str:
    rows = []
    for r in scored[n_cells:]:
        assert isinstance(r, ControlResult)
        rows.append([r.control_id, r.status, r.n_days, r.gross_sum, r.net_sum, r.raw_t])
    return "## Controls\n\nRaw figures only: no twin, no p.\n\n" + _md_table(
        ("control", "status", "days", "gross sum", "net sum", "raw t"), rows
    )


def _year_table(scored: Sequence[x1_cells.CellResult | ControlResult], cells: Sequence[book.Cell]) -> str:
    totals: dict[int, list[float]] = {}
    for cell, r in zip(cells, scored[: len(cells)], strict=True):
        if cell.delay != 0 or not isinstance(r, x1_cells.CellResult) or r.years is None:
            continue
        for y in r.years:
            t = totals.setdefault(y.year, [0.0, 0.0, 0.0, 0.0, 0.0])
            t[0] += 1
            t[1] += y.gross
            t[2] += y.net
            t[3] += 1.0 if y.net > 0.0 else 0.0
            t[4] += y.n
    rows = [
        [str(year), int(t[0]), t[4] / t[0], t[1] / t[0], t[2] / t[0], int(t[3])] for year, t in sorted(totals.items())
    ]
    return (
        "## Calendar years\n\nOver the delay-0 cells with a figure, per UTC calendar year: the mean of the cells' "
        "gross and net sums in that year and how many cells had a positive net sum. No cell is ranked. The year rows "
        "of every line are in the record tables.\n\n"
        + _md_table(("year", "cells", "mean days", "mean gross sum", "mean net sum", "cells with net > 0"), rows)
    )


def _rolling_table(cells: Sequence[book.Cell], scored: Sequence[x1_cells.CellResult | ControlResult]) -> str:
    rows: list[list[object]] = []
    for cell, r in zip(cells, scored[: len(cells)], strict=True):
        if cell.delay != 0 or not isinstance(r, x1_cells.CellResult) or r.net is None:
            continue
        sums = rolling_sums(r.net)
        rows.append(
            [
                r.cell_id,
                len(sums),
                *([float(sums.min()), float(sums.max()), float(sums[-1])] if len(sums) else [None] * 3),
            ]
        )
    for r in scored[len(cells) :]:
        assert isinstance(r, ControlResult)
        sums = rolling_sums(r.net) if r.net is not None else np.empty(0)
        rows.append(
            [
                r.control_id,
                len(sums),
                *([float(sums.min()), float(sums.max()), float(sums[-1])] if len(sums) else [None] * 3),
            ]
        )
    return (
        f"## Rolling {ROLLING_DAYS}-day windows\n\nWindow sums of the daily net, derived from the daily series and no "
        "new statistic: the number of windows, the lowest, the highest and the last window sum of each delay-0 cell "
        "and control.\n\n" + _md_table(("line", "windows", "lowest", "highest", "last"), rows)
    )


def _artifact_section(report: ArtifactReport) -> str:
    rows = [(name, report.rows[name], report.file_bytes[name]) for name in report.names]
    return (
        "## Artifacts\n\n"
        f"{DAILY_FILE}: one row per charged line and day of its series (cell, day, gross, cost, funding, netExFunding, "
        "net, testedGross, testedNet, held), the controls included. "
        f"{WEIGHTS_FILE} and {FUNDING_FILE}: the delay-0 cells' books only, one row group per cell (the weight held "
        "after the day's open, the notional traded and its cost; the funding charged per coin and day). They were "
        "read back and every cell's gross, cost, funding and net were rebuilt from them within 1e-12 of "
        f"{DAILY_FILE}.\n\n" + _md_table(("file", "rows", "bytes"), rows)
    )


def _not_built_section() -> str:
    return (
        "## Not built here\n\nThe family-wise share of sign draws and the monthly label permutation are views of the "
        "study brief that need every cell at once. They are not built in this module (brief 28c)."
    )


def _header(declaration: Declaration, digest: str) -> list[str]:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return [
        *HEADER_LINES,
        f"Cost model: {cost_text()}.",
        f"Data fingerprints: {fingerprints}, classes file {declaration.classes_sha256}. Declaration {digest}.",
    ]


# 8. Run


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Score every line, map the results, then write the artifacts, check them and return the report.

    All of the real-data work (reading, scoring, mapping, validation of the results against the plan) happens before
    the first file is written, and the files are written under a partial name and renamed only after the check, so a
    failure leaves no partial artifact.
    """
    settings = parse_config(context.config)
    declaration, digest = rebuild_declaration(context.paths, context.datasets)
    if digest != settings.declaration_hash:
        raise ConfigError("the declaration hash of the config differs from the rebuilt one")
    cell_list, control_list = lines(), controls()
    if [p.record_id for p in planned] != _line_ids(cell_list, control_list):
        raise ValueError("the planned records are not the lines of the declaration")
    universe = _MARKET.pop(_market_key(context), None) or load_market(context.paths)
    prep = x1_cells.prepare(universe)
    workers = settings.workers if settings.workers is not None else x1_cells.worker_count()
    scored = x1_cells.score_all(
        prep,
        cell_list,
        control_list,
        module_seed=settings.module_seed,
        sign_seed=settings.sign_seed,
        workers=workers,
        draws=NULL_RESAMPLES,
        sign_draws=SIGN_DRAWS,
    )
    ids = _line_ids(cell_list, control_list)
    results = [to_result(line_id, r) for line_id, r in zip(ids, scored, strict=True)]
    runner.validate_results(planned, results)

    report = write_artifacts(prep, cell_list, control_list, scored, context.run_dir)
    sections = [
        _declaration_section(declaration, digest),
        _preflight_section(universe),
        _cell_table(cell_list, scored),
        _control_table(scored, len(cell_list)),
        _year_table(scored, cell_list),
        _rolling_table(cell_list, scored),
        _artifact_section(report),
        _not_built_section(),
    ]
    return StudyOutput(
        results=results,
        sections=sections,
        artifacts=list(report.names),
        header=_header(declaration, digest),
    )


# 9. Preflight and timing


def _peak_memory_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux reports kilobytes, macOS bytes.
    return peak / 1024.0 if sys.platform != "darwin" else peak / (1024.0 * 1024.0)


def timing_panel(n_coins: int, n_days: int, seed: int = TIMING_SEED) -> tuple[book.Panel, dict[str, pd.DataFrame]]:
    """A synthetic panel of the real panel's shape: ragged listing dates and lives, a size and noise in the volume.

    Daily log returns are independent with a standard deviation of 0.03. BTC lives the whole panel. Another coin lists
    on a day drawn uniformly over the first four fifths of the panel and a third of them end after a life of 150 days or
    more. Funding is three settlements a day, with small rates. Timing only: nothing here is a market.
    """
    rng = np.random.default_rng(seed)
    z = rng.standard_normal((n_days, n_coins)) * 0.03
    close = np.exp(np.cumsum(z, axis=0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    top = np.maximum(opens, close) * (1.0 + np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    bottom = np.minimum(opens, close) * (1.0 - np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    size = np.exp(1.5 * rng.standard_normal(n_coins))
    quote = close * size[None, :] * np.exp(0.5 * rng.standard_normal((n_days, n_coins)))
    first = np.concatenate([[0], rng.integers(0, int(0.8 * n_days), n_coins - 1)])
    last = np.full(n_coins, n_days)
    ends = rng.random(n_coins) < 0.33
    ends[0] = False
    life = rng.integers(min(150, n_days // 2), n_days, n_coins)
    last[ends] = np.minimum(first[ends] + life[ends], n_days)
    day = np.arange(n_days)[:, None]
    present = (day >= first[None, :]) & (day < last[None, :])

    def keep(a: np.ndarray) -> np.ndarray:
        return np.where(present, a, np.nan)

    panel = book.Panel(
        days=(synth.PANEL_START_DAY + np.arange(n_days, dtype=np.int64)) * DAY_MS,
        symbols=synth.symbol_names(n_coins),
        open=keep(opens),
        high=keep(top),
        low=keep(bottom),
        close=keep(close),
        volume=keep(quote / close),
        quote_volume=keep(quote),
    )
    funding: dict[str, pd.DataFrame] = {}
    times = (panel.days[:, None] + np.array([0, 8, 16], dtype=np.int64)[None, :] * 3_600_000).ravel()
    for symbol in panel.symbols:
        funding[symbol] = pd.DataFrame({"time": times, "rate": rng.normal(0.00005, 0.0002, len(times))})
    return panel, funding


def timing_sample(n_lines: int) -> tuple[book.Cell, ...]:
    """`n_lines` lines of the grid: one delay-0 cell for every group (weights, H, U), then lines at an even stride.

    # CHOICE: the representative of a group is its first cell in declaration order with the signal `ret`, a lookback
    # of 30 and no skip, so that every group is measured by the same kind of cell.
    """
    all_lines = trial_lines()
    groups = grid_group_counts()
    if n_lines < len(groups):
        raise ValueError(f"--lines must be at least {len(groups)}, one cell for every group of the grid")
    chosen: list[book.Cell] = []
    for key in sorted(groups):
        chosen.append(
            next(
                c
                for c in all_lines
                if (c.weights, c.H, c.U) == key and c.delay == 0 and (c.signal, c.L, c.S) == ("ret", 30, 0)
            )
        )
    rest = [c for c in all_lines if c not in set(chosen)]
    extra = n_lines - len(chosen)
    if extra > 0:
        stride = max(1, len(rest) // extra)
        chosen.extend(rest[::stride][:extra])
    return tuple(chosen)


def run_timing(out: Path, n_lines: int, n_days: int, n_coins: int, workers: int, write: Callable[[str], None]) -> int:
    """Time a sample of lines on a synthetic panel and project the size of the artifacts. Prints no figure of a cell."""
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("--out must be an empty folder or one that does not exist")
    sample = timing_sample(n_lines)
    panel, funding = timing_panel(n_coins, n_days)
    started = time.perf_counter()
    prep = x1_cells.prepare_panel(panel, funding)
    prepared_s = time.perf_counter() - started
    started = time.perf_counter()
    scored = x1_cells.score_all(
        prep,
        sample,
        (),
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        workers=workers,
        draws=NULL_RESAMPLES,
        sign_draws=SIGN_DRAWS,
    )
    scoring_s = time.perf_counter() - started
    started = time.perf_counter()
    report = write_artifacts(prep, sample, (), scored, out, keep=False)
    writing_s = time.perf_counter() - started

    figures = sum(1 for r in scored if r.status == x1_cells.STATUS_OK)
    per_line = scoring_s / len(sample)
    shard = math.ceil(N_TRIAL_LINES / SHARDS)
    write(
        f"timing panel: {n_coins} coins, {n_days} days, {len(sample)} lines ({figures} with a figure), "
        f"{workers} worker(s)"
    )
    write(f"prepare: {prepared_s:.1f} s")
    write(f"scoring: {scoring_s:.1f} s, {per_line:.2f} s a line")
    write(
        f"one shard of {shard} lines at this rate: {per_line * shard / 3600:.2f} hours on one worker "
        f"(the whole run of {N_TRIAL_LINES + N_CONTROLS} lines: {per_line * (N_TRIAL_LINES + N_CONTROLS) / 3600:.2f} "
        "hours on one worker)"
    )
    write(f"artifact writing and read-back check: {writing_s:.1f} s for {len(sample)} lines")
    write(f"peak memory: {_peak_memory_mb():.0f} MB")

    samples: list[SizeSample] = []
    for cell, r in zip(sample, scored, strict=True):
        if _is_written_cell(cell, r) and isinstance(r, x1_cells.CellResult):
            size = report.weights_bytes.get(r.cell_id, 0) + report.funding_bytes.get(r.cell_id, 0)
            samples.append(SizeSample((cell.weights, cell.H, cell.U), 1, size, r.n_days))
    line_days = sum(r.n_days for r in scored if r.status == x1_cells.STATUS_OK)
    daily_rate = report.daily_bytes / line_days
    total, arithmetic = project_artifact_bytes(
        samples, grid_group_counts(), daily_bytes_per_line_day=daily_rate, n_lines=N_TRIAL_LINES + N_CONTROLS
    )
    write(f"artifact size projection ({N_CELLS} delay-0 cells, {PROJECTED_DAYS} days):")
    for line in arithmetic:
        write(f"  {line}")
    if total > SIZE_LIMIT_BYTES:
        write(f"STOP: the projection exceeds {SIZE_LIMIT_BYTES / 1e9:.0f} GB")
        return 1
    return 0


def run_preflight(config_path: str, write: Callable[[str], None]) -> int:
    """Counts of the declaration and the universe, and the declaration hash for the config. No position, no return."""
    with open(config_path, encoding="utf-8") as handle:
        config = json.load(handle)
    runner.validate_config(config)
    settings = parse_config(config)
    datasets = runner.fingerprint(config["datasets"])
    paths = {entry["id"]: Path(entry["path"]) for entry in config["datasets"]}
    _, digest = rebuild_declaration(paths, datasets)
    universe = load_market(paths)
    summary = universe.summary()
    result = x1_preflight.preflight(universe)
    write(f"declaration hash {digest}")
    write(f"config declarationHash {'matches' if digest == settings.declaration_hash else 'DIFFERS'}")
    write(f"cells {N_CELLS}")
    write(f"trial_lines {N_TRIAL_LINES}")
    write(f"controls {N_CONTROLS}")
    for key, value in summary.items():
        write(f"{key} {value}")
    write(f"months {len(result['months'])}")
    write(f"universeDiffMonth {json.dumps(result['universeDiffMonth'], sort_keys=True)}")
    write(f"missingBars {result['missingBars']['total']}")
    write(f"fundingGaps {json.dumps(result['fundingGaps']['totals'], sort_keys=True)}")
    write(f"firstDay {iso_day(int(universe.panel.days[0]))}")
    write(f"explore end {EXPLORE_END}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.x1_cross_section")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--timing", action="store_true")
    parser.add_argument("--config")
    parser.add_argument("--out")
    parser.add_argument("--lines", type=int, default=math.ceil(N_TRIAL_LINES / SHARDS))
    parser.add_argument("--days", type=int, default=TIMING_DAYS)
    parser.add_argument("--coins", type=int, default=TIMING_COINS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE` and `--timing --out DIR`. Neither runs the registered study or writes a log.

    Exit 2 for a bad argument or config, 1 when the size projection exceeds 40 GB or the config's declaration hash
    differs (preflight prints that line first).
    """
    args = build_parser().parse_args(argv)
    try:
        if args.preflight:
            if not args.config:
                raise ValueError("--preflight needs --config")
            return run_preflight(args.config, print)
        if not args.out:
            raise ValueError("--timing needs --out")
        if args.days < 400 or args.coins < 20:
            raise ValueError("--days must be at least 400 and --coins at least 20")
        return run_timing(Path(args.out), args.lines, args.days, args.coins, x1_cells.worker_count(), print)
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import x1_cross_section

    raise SystemExit(x1_cross_section.main())
