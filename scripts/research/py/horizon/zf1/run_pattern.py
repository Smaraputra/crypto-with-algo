"""The command of the dry run of horizon-zf1 (rule 11, Part C): `run pattern`.

`command` validates the brackets and the real density record in the parent, makes the one return-free shared pass,
checks that its tally gives the real density record's counts, builds one picklable `dryrun.SeedTask` per seed, runs the
seeds in a pool of spawned worker processes, and returns what `run.py` writes: the record's path, its `arguments`, its
`result` and its `run` block. It writes no file itself and prints nothing.

IMPORTS: the standard library and, of the package, `checks`, `data`, `density`, `dryrun`, `fields`, `lock` and
`skeleton`. No numpy, no `run` (`run.py` passes `STUDY`, the package digest, the density stage and check and the unit of
`ru_maxrss` into `command`), no `accumulate`, no `estimate`, no `spread`.

REFUSALS, each a `DataError` with a fixed text that holds no value of the data, before any archive file is opened: a
bracket the dry run needs is None (the text names the bracket), no leg is registered, the legs of the lock disagree
(`lock.leg_problems()`, the text names legs and checks only), the taker plant would fall inside the reference
(`lock.hold_problems()` names `PLANT_T_LEAD_US`: the plant is not between the longest premium hold and `D_Z`, rule 11
item 5) or the hold map `D_P` disagrees with rule 6 (`lock.hold_problems()` names `D_P`), each with its own text, the
density record's sha256 differs
from the argument, its study, stage or check differs from the ones passed, its `parameters` differ from the dry run's
own `density.build_parameters(...)` in a key outside `density.IGNORED_PARAMETERS` (the key `markets_sha256` is one of
those compared), `--records` is not an existing folder, and the record's name exists already in `--out` or in
`--records` (a record is never overwritten, rule 12 and rule 11 item 8).

THE RECORD NAME (`record_name(amendment, repeat)`) is `horizon_zf1_dryrun.json` when `--amendment` and `--repeat` are
both 0, `horizon_zf1_dryrun_r<n>.json` for `--repeat n` with `--amendment 0` (the n-th repeat before the signature),
and `horizon_zf1_dryrun_a<n>.json` for `--amendment n` with `--repeat 0`, in the folder `--out`. Both above 0, or either
below 0, is refused. The same name must not exist in the folder `--records` either (the folder of the committed
`records/`, read, never written).

THE POOL runs one task per seed in `ProcessPoolExecutor(max_workers=workers, mp_context=spawn)`. All the walks of a
planted seed run in its one task. The parent assembles the parts in seed order: the null seeds of each setting in the
order of `lock.NULL_SEEDS`, then the M plant seeds, then the T plant seeds. A failed task stops the command with no
record: the pool is shut down with `cancel_futures=True`, so the tasks not yet started are dropped, and the tasks
already running finish first (a running process task cannot be cancelled).

THE RUN BLOCK holds the platform, the unit of `max_rss`, the wall seconds of the shared pass and of each seed,
`ru_maxrss` of the parent (`RUSAGE_SELF`) and of `RUSAGE_CHILDREN` read after the pool shut down (the largest single
reaped child, not the sum of the children), the content of `/sys/fs/cgroup/memory.peak` when that file exists (else
None) and the value of the environment variable `OMP_NUM_THREADS`.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import multiprocessing
import os
import resource
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from horizon.zf1 import checks, data, density, dryrun, fields, lock, skeleton

DataError = skeleton.DataError

# the brackets the dry run needs, in the order they are checked
NEEDED_BRACKETS = (
    "SPAN_FIRST",
    "EXCLUDED_MONTHS",
    "CLOCK_COLUMN",
    "CLOCK_UNIT",
    "MAKER_FEE_COLUMN",
    "TAKER_FEE_COLUMN",
    "FEE_SETS",
    "TAKER_EVENT_RULE",
    "D_Z",
    "D_P",
    "REGISTERED_LEGS",
)
MIN_WORKERS = 1
MAX_WORKERS = 6
PLANT_SETTING = "N"
CGROUP_PEAK = Path("/sys/fs/cgroup/memory.peak")
RECORD_NAME = "horizon_zf1_dryrun"


def record_name(amendment: int, repeat: int) -> str:
    """The one place that builds the record name (rule 11 item 8, rule 12): `horizon_zf1_dryrun.json` when both are 0,
    `horizon_zf1_dryrun_r<n>.json` for `repeat` n above 0 with `amendment` 0 (the n-th repeat before the signature) and
    `horizon_zf1_dryrun_a<n>.json` for `amendment` n above 0 with `repeat` 0 (the repeat of the n-th amendment). Both
    above 0, or either below 0, is a DataError with a fixed text."""
    if amendment < 0 or repeat < 0:
        raise DataError("--amendment and --repeat are not below 0")
    if amendment > 0 and repeat > 0:
        raise DataError("--amendment and --repeat are not both above 0")
    if amendment > 0:
        return f"{RECORD_NAME}_a{amendment}.json"
    if repeat > 0:
        return f"{RECORD_NAME}_r{repeat}.json"
    return f"{RECORD_NAME}.json"


def check_brackets() -> dict[str, Any]:
    """The values of the needed brackets as plain JSON. A bracket that is None is a DataError that names it. An empty
    `REGISTERED_LEGS` is a DataError (rule 8 item 6), and so is any other disagreement of the legs that
    `lock.leg_problems()` names (the text lists those problems, which hold legs and checks only). A hold map `D_P` that
    disagrees with rule 6 or with the taker `P` set (`lock.hold_problems()` names `D_P`) is a DataError, and so is a
    taker plant that is not between the longest premium hold and `D_Z` (it names `PLANT_T_LEAD_US`), each with its own
    text, so the dry run does not spend hours on a plant that the anchor check refuses anyway. Any other hold problem
    does not stop the dry run. `D_P` is written as the map of fee key to hold."""
    values: dict[str, Any] = {}
    for name in NEEDED_BRACKETS:
        value = getattr(lock, name)
        if value is None:
            raise DataError(f"the bracket {name} is not filled, the dry run cannot start")
        values[name] = value
    legs = lock.leg_problems()
    if "REGISTERED_LEGS is empty" in legs:
        raise DataError("no leg is registered, the dry run cannot start")
    if legs:
        raise DataError(f"the legs of the lock disagree ({'; '.join(legs)}), the dry run cannot start")
    problems = lock.hold_problems()
    if "D_P" in problems:
        raise DataError("the hold map D_P disagrees with rule 6 of the lock, the dry run cannot start")
    if "PLANT_T_LEAD_US" in problems:
        raise DataError(
            "the taker plant is not between the longest premium hold and the zero-fee hold, the dry run cannot start"
        )
    return {
        "SPAN_FIRST": values["SPAN_FIRST"].isoformat(),
        "EXCLUDED_MONTHS": list(values["EXCLUDED_MONTHS"]),
        "CLOCK_COLUMN": values["CLOCK_COLUMN"],
        "CLOCK_UNIT": values["CLOCK_UNIT"],
        "MAKER_FEE_COLUMN": values["MAKER_FEE_COLUMN"],
        "TAKER_FEE_COLUMN": values["TAKER_FEE_COLUMN"],
        "FEE_SETS": json.loads(json.dumps(values["FEE_SETS"])),
        "TAKER_EVENT_RULE": values["TAKER_EVENT_RULE"],
        "D_Z": int(values["D_Z"]),
        "D_P": {str(key): int(hold) for key, hold in sorted(values["D_P"].items())},
        "REGISTERED_LEGS": list(values["REGISTERED_LEGS"]),
    }


def build_config(brackets: Mapping[str, Any]) -> skeleton.SkeletonConfig:
    """The `SkeletonConfig` of the dry run, as `run._run_density` builds it: the perp scope, no extra offsets, no
    account index. `SPAN_FIRST` passes `fields.check_span_first` and `CLOCK_UNIT` `fields.check_clock_unit` first."""
    span_first = fields.check_span_first(dt.date.fromisoformat(brackets["SPAN_FIRST"]))
    unit = fields.check_clock_unit(brackets["CLOCK_UNIT"])
    canonical = json.dumps(brackets["FEE_SETS"], sort_keys=True, separators=(",", ":")).encode("utf-8")
    setup = checks.FieldSetup(
        sets=fields.parse_sets(brackets["FEE_SETS"]),
        sets_sha256=data.sha256_bytes(canonical),
        span_first=span_first,
        clock_unit=unit,
    )
    return skeleton.SkeletonConfig(
        columns=checks.Columns(
            maker_fee=brackets["MAKER_FEE_COLUMN"],
            taker_fee=brackets["TAKER_FEE_COLUMN"],
            clock=brackets["CLOCK_COLUMN"],
        ),
        setup=setup,
        excluded_months=tuple(brackets["EXCLUDED_MONTHS"]),
        event_rule=brackets["TAKER_EVENT_RULE"],
        d_z_us=brackets["D_Z"],
        d_p_by_fee=skeleton.d_p_pairs(brackets["D_P"]),
        extra_m_offsets_us=(),
        extra_t_offsets_us=(),
        account_index=None,
        market_scope="perp",
    )


def _compared(parameters: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in parameters.items() if key not in density.IGNORED_PARAMETERS}


def read_real_record(
    path: Path | str,
    sha256: str,
    *,
    study: str,
    stage: str,
    check: str,
    config: skeleton.SkeletonConfig,
    days: Sequence[dt.date],
    markets_sha256: str,
    package_digest: str,
) -> dict[str, Any]:
    """The `result` of the real density record (the inner record of its envelope), after the refusals. Its sha256 must
    be `sha256`, its `study`, `stage` and `check` the given ones, and its `parameters` the dry run's own
    `density.build_parameters(...)` in every key except `density.IGNORED_PARAMETERS`."""
    resolved = data.resolve_metadata_file(path, "density record")
    raw = resolved.read_bytes()
    if data.sha256_bytes(raw) != sha256.strip().lower():
        raise DataError("the density record's sha256 differs from --density-record-sha256")
    try:
        envelope = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DataError("the density record is not valid JSON") from None
    del raw
    if not (
        isinstance(envelope, dict)
        and envelope.get("study") == study
        and envelope.get("stage") == stage
        and envelope.get("check") == check
        and isinstance(envelope.get("result"), dict)
    ):
        raise DataError("the density record is not a stage B envelope of the check C5")
    record = envelope["result"]
    expected = density.build_parameters(
        span_first=config.setup.span_first,
        excluded_months=config.excluded_months,
        days=days,
        event_rule=config.event_rule,
        d_z_us=config.d_z_us,
        d_p_by_fee=dict(config.d_p_by_fee),
        clock_column=config.columns.clock,
        clock_unit=config.setup.clock_unit,
        maker_fee_column=config.columns.maker_fee,
        taker_fee_column=config.columns.taker_fee,
        sets=config.setup.sets,
        sets_sha256=config.setup.sets_sha256,
        markets_sha256=markets_sha256,
        spread_record_sha256="",
        package_digest=package_digest,
    )
    given = record.get("parameters")
    if not isinstance(given, dict):
        raise DataError("the density record holds no parameters")
    if _compared(given) != json.loads(json.dumps(_compared(expected))):
        raise DataError("the density record's parameters differ from the dry run's own parameters")
    return record


def build_tasks(
    *,
    archive_root: Path | str,
    types: Mapping[int, str],
    symbols: Mapping[int, str],
    days: Sequence[dt.date],
    config: skeleton.SkeletonConfig,
    brackets: Mapping[str, Any],
    package_digest: str,
    markets_sha256: str,
    registered_legs: Sequence[str],
    shared: dryrun.SharedPass,
    real_eligible: frozenset[tuple[int, int]],
    null_seeds: Mapping[str, Sequence[int]],
    plant_m_seeds: Sequence[int],
    plant_t_seeds: Sequence[int],
) -> list[dryrun.SeedTask]:
    """One task per seed, in seed order: the null seeds of each setting in the order of `null_seeds`, then the M plant
    seeds, then the T plant seeds (a plant seed runs at setting `N`)."""
    # CHOICE: `markets_sha256` is a keyword the brief's signature of `build_tasks` does not list, because the density
    # record's parameters that each task rebuilds (`density.build_parameters`) hold the markets file's sha256.
    base = {
        "archive_root": archive_root,
        "types": dict(types),
        "symbols": dict(symbols),
        "days": tuple(days),
        "config": config,
        "brackets": dict(brackets),
        "package_digest": package_digest,
        "markets_sha256": markets_sha256,
        "registered_legs": tuple(registered_legs),
        "shared": shared,
        "real_eligible": frozenset(real_eligible),
    }
    plan: list[tuple[int, str, str | None]] = []
    for setting, seeds in null_seeds.items():
        plan.extend((int(seed), setting, None) for seed in seeds)
    plan.extend((int(seed), PLANT_SETTING, "M") for seed in plant_m_seeds)
    plan.extend((int(seed), PLANT_SETTING, "T") for seed in plant_t_seeds)
    return [dryrun.SeedTask(seed=seed, setting=setting, plant=plant, **base) for seed, setting, plant in plan]


def _cgroup_peak() -> int | None:
    try:
        return int(CGROUP_PEAK.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def run_pool(tasks: Sequence[dryrun.SeedTask], workers: int) -> list[tuple[dict[str, Any], float]]:
    """The outcome of `dryrun.run_seed_timed` for each task, in task order. The first failure is raised, after
    `shutdown(cancel_futures=True)`."""
    context = multiprocessing.get_context("spawn")
    pool = concurrent.futures.ProcessPoolExecutor(max_workers=workers, mp_context=context)
    try:
        futures = [pool.submit(dryrun.run_seed_timed, task) for task in tasks]
        concurrent.futures.wait(futures, return_when=concurrent.futures.FIRST_EXCEPTION)
        for future in futures:
            error = future.exception() if future.done() else None
            if error is not None:
                raise error
        outcomes = [future.result() for future in futures]
    except BaseException:
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown(wait=True)
    return outcomes


def command(
    args: Any,
    *,
    study: str,
    package_digest: str,
    density_stage: str,
    density_check: str,
    rss_unit: str,
) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any]]:
    """The dry run. `args` holds `archive_root`, `markets`, `density_record`, `density_record_sha256`, `out` (a folder),
    `workers` (1 to 6), `amendment` (0 or more), `repeat` (0 or more, never above 0 together with `amendment`) and
    `records` (the folder of the committed `records/`, which must hold no file of the record's name). Returns
    `(record path, arguments, result, run block)`."""
    if not MIN_WORKERS <= args.workers <= MAX_WORKERS:
        raise DataError("--workers is not between 1 and 6")
    if args.amendment < 0:
        raise DataError("--amendment is below 0")
    if args.repeat < 0:
        raise DataError("--repeat is below 0")
    name = record_name(args.amendment, args.repeat)
    brackets = check_brackets()
    config = build_config(brackets)
    days = skeleton.study_days(config.setup.span_first)
    markets, markets_sha = data.read_markets(args.markets)
    types = data.market_types(markets)
    symbols = data.market_symbols(markets)
    real = read_real_record(
        args.density_record,
        args.density_record_sha256,
        study=study,
        stage=density_stage,
        check=density_check,
        config=config,
        days=days,
        markets_sha256=markets_sha,
        package_digest=package_digest,
    )
    folder = Path(args.out)
    if not folder.is_dir():
        raise DataError("--out is not an existing folder")
    records = Path(args.records)
    if not records.is_dir():
        raise DataError("--records is not an existing folder")
    out_path = folder / name
    if os.path.lexists(out_path):
        raise DataError("the dry run record exists already, a record is never overwritten")
    if os.path.lexists(records / name):
        raise DataError("the dry run record name exists already in --records, a record is never overwritten")
    null_seeds = {setting: tuple(seeds) for setting, seeds in lock.NULL_SEEDS.items()}
    plant_m_seeds, plant_t_seeds = tuple(lock.PLANT_M_SEEDS), tuple(lock.PLANT_T_SEEDS)
    started = time.perf_counter()
    shared = dryrun.shared_pass(args.archive_root, types, days, config)
    shared_seconds = time.perf_counter() - started
    dryrun.check_pattern(shared, real)
    tasks = build_tasks(
        archive_root=args.archive_root,
        types=types,
        symbols=symbols,
        days=days,
        config=config,
        brackets=brackets,
        package_digest=package_digest,
        markets_sha256=markets_sha,
        registered_legs=brackets["REGISTERED_LEGS"],
        shared=shared,
        real_eligible=density.eligible_market_weeks(real),
        null_seeds=null_seeds,
        plant_m_seeds=plant_m_seeds,
        plant_t_seeds=plant_t_seeds,
    )
    outcomes = run_pool(tasks, args.workers)
    parts = [part for part, _seconds in outcomes]
    result = dryrun.build_result(
        parts,
        null_seeds=null_seeds,
        plant_m_seeds=plant_m_seeds,
        plant_t_seeds=plant_t_seeds,
        brackets=brackets,
        package_digest=package_digest,
    )
    arguments = {
        "archive_root": Path(args.archive_root).name,
        "markets": Path(args.markets).name,
        "density_record": Path(args.density_record).name,
        "density_record_sha256": args.density_record_sha256.strip().lower(),
        "markets_sha256": markets_sha,
        "out": folder.name,
        "workers": int(args.workers),
        "amendment": int(args.amendment),
        "repeat": int(args.repeat),
        "records": records.name,
        "record": out_path.name,
    }
    run_block = {
        "platform": sys.platform,
        "max_rss_unit": rss_unit,
        "shared_pass_seconds": shared_seconds,
        "seed_seconds": {str(task.seed): seconds for task, (_part, seconds) in zip(tasks, outcomes, strict=True)},
        "max_rss_self": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
        "max_rss_children": int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss),
        "cgroup_memory_peak": _cgroup_peak(),
        "omp_num_threads": os.environ.get("OMP_NUM_THREADS"),
    }
    return out_path, arguments, result, run_block
