"""The command `run` of horizon-zf1 (Part D2b, lock draft 21, rules 2, 7, 8, 9 and 12), run as
`python -m horizon.zf1.run_study`. It is the one real run of the study: it checks the registration anchor, makes the
return-free pass and the priced passes, judges the registered legs, builds the reported views, renders the result record
in memory, writes the mark and then the result record, once.

ARGUMENTS. `--archive-root`, `--markets`, `--sets`, `--fold-manifest`, `--density-record`, `--spread-record`,
`--anchor`, `--records` (read only) and `--output` (writable), all required. No argument sets a bracket, a hold, a
span, a seed or a number of passes: every value of the lock comes from `lock`.

THE ATTEMPTS FILE `horizon_zf1_attempts.json` (JSON lines, `f1facts.read_attempts` parses it) in `--output`. The file
is opened with `O_APPEND`, takes an exclusive non-blocking `flock` held to exit, and its last byte is checked once.
Then the `start` line is written (before any other refusal and before any data file is opened). Every invocation that
wrote its `start` line and ends before the mark writes an `end` line. The `mark` line holds the sha256 of the rendered
result record and is written before the result record. The `written` line follows the checked write. A `start` with no
later `end` or `mark` before the next `start` is a killed attempt.

THE ORDER. Arguments, the attempts file (stages `output` and `first run`), the start line, the ten refusals (exit 2,
stages `output`, `legs`, `brackets`, `tree`, `first run`, `archive`, `anchor`, `sets`, `parameters`), then the account
index (`accounts`), pass 1 (`pass 1`), the recount against the frozen density record (`recount`), the priced passes
(`pass 2`), the judgement (`judge`), the views (`views`), the rendering (`render`), the mark (`mark`) and the write
(`result write`). A stop after the tenth refusal and before the mark exits 1. A failure after the mark exits 1 with the
stage word only.

WHAT IS PRINTED. Before the mark nothing computed from the data is written or printed. A stop or an error writes one
line to stderr, `horizon-zf1 run: stage=<word> error=<class>`, and for a `DataError` of the stages `archive` to
`pass 2` it adds the archive day name or the column name that a fixed pattern finds in the text, and nothing else of
the text. `__context__` and `__cause__` are never read. After the mark nothing is printed before the result record is
written. After the write the path, the sha256 and the lines of `report.CAVEATS` are printed.

ONE PROCESS. The passes run one after another in this process. `AnchorChecked` refuses pickling and copying, and the
n/a marker of `estimate` is tested by identity, so no result object leaves the process.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import fcntl
import json
import math
import os
import re
import sys
import tempfile
import warnings
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from horizon.zf1 import (
    accumulate,
    checks,
    data,
    density,
    estimate,
    f1facts,
    fields,
    lock,
    prices,
    report,
    run,
    skeleton,
    spread,
)
from horizon.zf1.data import DataError

STUDY = lock.STUDY_ID
ATTEMPTS_NAME = f1facts.ATTEMPTS_NAME
RESULT_NAME = "horizon_zf1_result.json"
MISMATCH_NAME = "horizon_zf1_result_mismatch.json"

# The number of priced passes the specs are dealt over. It is in the signed digest. The lead sets it from the MEMORY
# section of `accumulate.py`, check C1's largest file and `lock.MEMORY_CAP` before signing. Set at S16 to 2 on gate
# 285's advice: about 10 to 13 GiB in one pass against 19g, with the margin worth one more walk (lock draft 29).
SPEC_PASSES = 2

# The stage words (fixed). A test lists them and the exit code of each.
ARGUMENTS = "arguments"
OUTPUT = "output"
LEGS = "legs"
BRACKETS = "brackets"
TREE = "tree"
FIRST_RUN = "first run"
ARCHIVE = "archive"
ANCHOR = "anchor"
SETS = "sets"
PARAMETERS = "parameters"
ACCOUNTS = "accounts"
PASS_1 = "pass 1"
RECOUNT = "recount"
PASS_2 = "pass 2"
JUDGE = "judge"
VIEWS = "views"
RENDER = "render"
MARK = "mark"
RESULT_WRITE = "result write"
STAGES = (
    ARGUMENTS,
    OUTPUT,
    LEGS,
    BRACKETS,
    TREE,
    FIRST_RUN,
    ARCHIVE,
    ANCHOR,
    SETS,
    PARAMETERS,
    ACCOUNTS,
    PASS_1,
    RECOUNT,
    PASS_2,
    JUDGE,
    VIEWS,
    RENDER,
    MARK,
    RESULT_WRITE,
)
# The stages of the refusals (exit 2). Every other stage that an error can reach exits 1.
REFUSAL_STAGES = frozenset({ARGUMENTS, OUTPUT, LEGS, BRACKETS, TREE, FIRST_RUN, ARCHIVE, ANCHOR, SETS, PARAMETERS})
# The stages where rule 9 item 3 places its stops before any statistic: a DataError there may name a file or a column.
DETAIL_STAGES = frozenset({ARCHIVE, ANCHOR, SETS, PARAMETERS, ACCOUNTS, PASS_1, RECOUNT, PASS_2})

_DAY_NAME = re.compile(r"date=\d{4}-\d{2}-\d{2}\.trades\.parquet")
_COLUMN_NAME = re.compile(r"column(?:\(s\))?[ :]*\[?['\"]?([a-z_]+)")
_MONTH = re.compile(r"\d{4}-(?:0[1-9]|1[0-2])")
_HEX40 = re.compile(r"[0-9a-f]{40}")
# The column names of rule 3 that an error may name, built from the constants of the package (no literal here).
COLUMN_NAMES = frozenset(
    {
        *prices.COLUMNS,
        *skeleton.FIELD_COLUMNS,
        data.DEFAULT_MAKER_FEE,
        data.DEFAULT_TAKER_FEE,
        data.DEFAULT_CLOCK,
        data.BLOCK_TIME,
    }
)


class StudyStop(RuntimeError):
    """A refusal or a stop of this command. Its text is fixed and holds no value of the data. The class name is what the
    `end` line and the stderr line carry."""


# ---------------------------------------------------------------- exit codes and the failure line


def exit_code(stage: str) -> int:
    """2 for a refusal stage (and an argument error), 1 for every other stage."""
    return 2 if stage in REFUSAL_STAGES else 1


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _State:
    """What the failure path needs: the stage reached, the attempts descriptor, and whether the start line and the mark
    line were written."""

    def __init__(self) -> None:
        self.stage = ARGUMENTS
        self.fd: int | None = None
        self.started = False
        self.marked = False


def _detail(exc: BaseException, stage: str) -> str:
    """The extra words of the stderr line: the archive day name and the column name that a fixed pattern finds in the
    text of a `DataError` of the stages that precede every statistic, and nothing else of the text."""
    if not isinstance(exc, DataError) or stage not in DETAIL_STAGES:
        return ""
    text = str(exc)
    out = ""
    day = _DAY_NAME.search(text)
    if day is not None:
        out += f" file={day.group(0)}"
    column = _COLUMN_NAME.search(text)
    filled = {
        name for name in (lock.MAKER_FEE_COLUMN, lock.TAKER_FEE_COLUMN, lock.CLOCK_COLUMN) if isinstance(name, str)
    }
    if column is not None and column.group(1) in COLUMN_NAMES | filled:
        out += f" column={column.group(1)}"
    return out


def _fail(state: _State, exc: BaseException) -> int:
    code = exit_code(state.stage)
    name = type(exc).__name__
    if state.marked:
        line = f"horizon-zf1 run: stage={state.stage}"
    else:
        line = f"horizon-zf1 run: stage={state.stage} error={name}{_detail(exc, state.stage)}"
    try:
        sys.stderr.write(line + "\n")
    except Exception:
        pass
    if state.started and not state.marked and state.fd is not None:
        try:
            _append(state.fd, {"kind": "end", "utc": _utc_now(), "exit": code, "stage": state.stage, "error": name})
        except Exception:
            pass
    return code


# ---------------------------------------------------------------- the attempts file


def _append(fd: int, record: Mapping[str, Any]) -> None:
    """One JSON line, written in full to the descriptor opened with `O_APPEND`, then `fsync`."""
    raw = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
    view = memoryview(raw)
    while len(view):
        written = os.write(fd, view)
        view = view[written:]
    os.fsync(fd)


def _check_last_byte(fd: int, path: str) -> None:
    """Under the lock: the file's last byte, read through a second open, must be a newline when the file is not empty,
    and both descriptors must name the same file. Any `OSError` is the same refusal."""
    second: int | None = None
    try:
        second = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        mine, theirs = os.fstat(fd), os.fstat(second)
        if (mine.st_dev, mine.st_ino) != (theirs.st_dev, theirs.st_ino):
            raise StudyStop("the attempts file is not the file that was opened")
        if theirs.st_size > 0 and os.pread(second, 1, theirs.st_size - 1) != b"\n":
            raise StudyStop("the attempts file ends in a torn line")
    except OSError:
        raise StudyStop("the attempts file cannot be checked") from None
    finally:
        if second is not None:
            os.close(second)


def _open_attempts(state: _State, folder: Path) -> None:
    state.stage = OUTPUT
    path = os.path.join(folder, ATTEMPTS_NAME)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    except OSError:
        raise StudyStop("the output folder does not take the attempts file") from None
    state.fd = fd
    state.stage = FIRST_RUN
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise StudyStop("another run holds the attempts file") from None
    _check_last_byte(fd, path)


# ---------------------------------------------------------------- the arguments


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m horizon.zf1.run_study", description="the one run of horizon-zf1")
    for name in (
        "archive-root",
        "markets",
        "sets",
        "fold-manifest",
        "density-record",
        "spread-record",
        "anchor",
        "records",
        "output",
    ):
        parser.add_argument(f"--{name}", required=True, type=Path)
    return parser


# ---------------------------------------------------------------- the refusals


@dataclasses.dataclass(eq=False)
class _Frozen:
    """What the refusals found and the study uses. Held in memory only."""

    root: Path
    head: str
    anchor_sha: str
    checked: lock.AnchorChecked
    inner: dict[str, Any]
    starred: dict[tuple[int, int], float]
    s_kv: dict[tuple[int, int], float]
    spread_sha: str
    spread_minutes: dict[tuple[int, int], int]
    markets_sha: str
    types: dict[int, str]
    symbols: dict[int, str]
    perp_ids: list[int]
    days: list[dt.date]
    columns: checks.Columns
    setup: checks.FieldSetup
    parameters: dict[str, Any]


def _git_above(folder: Path) -> bool:
    """True when a `.git` (a folder, or a file in a worktree) exists in `folder` or in any folder above it. A module
    function that the tests replace: every test checkout has a `.git` above the package, and no argument reaches it."""
    return any(os.path.lexists(place / ".git") for place in (folder, *folder.parents))


def _refuse_output(args: argparse.Namespace) -> None:
    if lock.OUTPUT_PATH is None or Path(args.output).resolve() != Path(lock.OUTPUT_PATH).resolve():
        raise StudyStop("the output folder is not the one of the lock")


def _refuse_legs() -> None:
    if not lock.REGISTERED_LEGS:
        raise StudyStop("no leg is registered: the study is not registered")
    if lock.leg_problems():
        raise StudyStop("the legs of the lock disagree")


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _refuse_brackets() -> None:
    if lock.bracket_problems() or lock.placeholder_problems() or lock.hold_problems():
        raise StudyStop("a bracket of the lock is unfilled or a hold disagrees")
    months = lock.EXCLUDED_MONTHS
    if not isinstance(months, tuple | list) or not all(isinstance(m, str) and _MONTH.fullmatch(m) for m in months):
        raise StudyStop("EXCLUDED_MONTHS holds a value that is not a YYYY-MM month")
    span = lock.SPAN_FIRST
    if not isinstance(span, dt.date) or span.weekday() != 0:
        raise StudyStop("SPAN_FIRST is not a Monday")
    if not all(_is_number(v) for v in (lock.S_REF, lock.SHARE, lock.RECOVERY_M, lock.RECOVERY_T)):
        raise StudyStop("a figure of the lock is not a finite number")
    # Rule 6 of lock draft 25: `D_P` is a filled map of taker fee key to hold (`lock.hold_problems()` above names no
    # disagreement of it with rule 6 or with the taker `P` set), and `D_Z` a positive integer.
    if not (isinstance(lock.D_Z, int) and not isinstance(lock.D_Z, bool) and lock.D_Z > 0):
        raise StudyStop("a hold of the lock is not a positive integer")
    if not isinstance(lock.D_P, dict) or not lock.D_P:
        raise StudyStop("the hold map D_P of the lock is not a filled map")
    if not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in lock.D_P.values()):
        raise StudyStop("a hold of the lock is not a positive integer")


def _refuse_tree() -> str:
    # CHOICE: stricter than E2's `git_state`, which also accepts a git status. Rule 12: "a clean tree is accepted only
    # when the environment attests `HORIZON_GIT_HEAD` and `HORIZON_TREE_CLEAN=1` and no `.git` exists above the
    # package".
    if _git_above(Path(__file__).resolve().parent):
        raise StudyStop("a .git exists in or above the package folder")
    head = os.environ.get("HORIZON_GIT_HEAD", "")
    if not _HEX40.fullmatch(head):
        raise StudyStop("HORIZON_GIT_HEAD is not 40 lowercase hex")
    if os.environ.get("HORIZON_TREE_CLEAN") != "1":
        raise StudyStop("HORIZON_TREE_CLEAN is not 1")
    return head


def _refuse_first_run(args: argparse.Namespace) -> None:
    for base in (Path(args.output), Path(args.records)):
        if os.path.lexists(base / RESULT_NAME):
            raise StudyStop("a result record exists: a first real run exists")
        attempts = base / ATTEMPTS_NAME
        if os.path.lexists(attempts):
            # CHOICE: an attempts file that `read_attempts` refuses is a refusal: an unreadable record of attempts
            # cannot prove that there was no first run.
            try:
                found = f1facts.read_attempts(attempts)
            except f1facts.F1FactsError:
                raise StudyStop("an attempts file is unreadable") from None
            if any(record["kind"] == "mark" for record in found):
                raise StudyStop("a mark line exists: a first real run exists")
    if os.path.lexists(Path(args.records) / MISMATCH_NAME):
        raise StudyStop("a result mismatch record exists")


def _refuse_archive(args: argparse.Namespace) -> None:
    if lock.ARCHIVE_PATH is None or Path(args.archive_root).resolve() != Path(lock.ARCHIVE_PATH).resolve():
        raise StudyStop("the archive root is not the one of the lock")
    if Path(args.anchor).resolve() != Path(args.records).resolve() / lock.ANCHOR_NAME:
        raise StudyStop("the anchor is not the anchor file of the records folder")


def _load_bytes(raw: bytes, what: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise StudyStop(f"the {what} is not valid JSON") from None


def _read_density(args: argparse.Namespace, sha: str) -> dict[str, Any]:
    raw = data.resolve_metadata_file(args.density_record, "density record").read_bytes()
    if data.sha256_bytes(raw) != sha:
        raise StudyStop("the density record differs from the anchor")
    envelope = _load_bytes(raw, "density record")
    del raw
    if not (
        isinstance(envelope, dict)
        and envelope.get("study") == run.STUDY
        and envelope.get("stage") == run.STAGE_B
        and envelope.get("check") == run.DENSITY_CHECK
        and isinstance(envelope.get("result"), dict)
    ):
        raise StudyStop("the density record is not a stage B envelope of the check C5")
    inner: dict[str, Any] = envelope["result"]
    return inner


def _read_spread(
    args: argparse.Namespace, sha: str
) -> tuple[dict[tuple[int, int], float], dict[tuple[int, int], float]]:
    """`(S_star_kv, S_kv)` of the rows with a measured spread, from the bytes read once and hashed."""
    raw = data.resolve_metadata_file(args.spread_record, "spread record").read_bytes()
    if data.sha256_bytes(raw) != sha:
        # Rule 9 item 3 of lock draft 21: a spread record whose sha256 differs from the anchor is found by a refusal
        # of rule 12 (exit 2, stage `anchor`), so the command refuses instead of stopping.
        raise StudyStop("the spread record differs from the anchor")
    record = _load_bytes(raw, "spread record")
    del raw
    if not (isinstance(record, dict) and isinstance(record.get("market_weeks"), list)):
        raise StudyStop("the spread record holds no market_weeks list")
    starred: dict[tuple[int, int], float] = {}
    measured: dict[tuple[int, int], float] = {}
    for row in record["market_weeks"]:
        if not isinstance(row, dict) or row.get("S_kv") is None:
            continue
        try:
            key = (int(row["market_id"]), fields.day_number(dt.date.fromisoformat(row["week_start"])))
            value, star = row["S_kv"], row["S_star_kv"]
        except (KeyError, TypeError, ValueError):
            raise StudyStop("a spread record row cannot be read") from None
        if not (_is_number(value) and _is_number(star) and star > 0):
            raise StudyStop("a spread record row holds a spread that is not usable")
        measured[key] = float(value)
        starred[key] = float(star)
    return starred, measured


def _members(sets: fields.FeeSets) -> dict[str, dict[str, list[str]]]:
    return {role: {label: sorted(keys) for label, keys in sets.members[role].items()} for role in fields.ROLES}


def _same_json(left: Any, right: Any) -> bool:
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _refusals(args: argparse.Namespace, state: _State) -> _Frozen:
    state.stage = OUTPUT
    _refuse_output(args)
    state.stage = LEGS
    _refuse_legs()
    state.stage = BRACKETS
    _refuse_brackets()
    state.stage = TREE
    head = _refuse_tree()
    state.stage = FIRST_RUN
    _refuse_first_run(args)
    state.stage = ARCHIVE
    _refuse_archive(args)
    root = args.archive_root
    state.stage = ANCHOR
    # the anchor hash is the first step, so a missing anchor is a DataError of `sha256_file` here
    anchor_sha = data.sha256_file(args.anchor)
    # the ONE archive root of this call is the one given to `ArchivePrices` and to every pass below
    checked = lock.check_anchor(
        args.anchor,
        archive_root=root,
        markets_path=args.markets,
        density_path=args.density_record,
        spread_path=args.spread_record,
        fold_manifest_path=args.fold_manifest,
        records_dir=args.records,
    )
    named = lock.load_anchor(args.anchor)
    if data.sha256_file(args.anchor) != anchor_sha:
        raise StudyStop("the anchor changed while it was read")
    inner = _read_density(args, named["density_record_sha256"])
    spread_sha = named["spread_record_sha256"]
    starred, measured = _read_spread(args, spread_sha)
    markets, markets_sha = data.read_markets(args.markets)
    if markets_sha != named["markets_sha256"]:
        raise StudyStop("the markets file differs from the anchor")
    types = data.market_types(markets)
    symbols = data.market_symbols(markets)
    perp_ids = sorted(i for i, kind in types.items() if kind == data.PERP)
    days = skeleton.study_days(lock.SPAN_FIRST)
    spread_minutes = run.read_spread_minutes(
        args.spread_record,
        spread_sha,
        markets_sha256=markets_sha,
        perp_ids=perp_ids,
        span_first=lock.SPAN_FIRST,
        excluded_months=lock.EXCLUDED_MONTHS,
        last_judged_sunday=spread.last_judged_sunday(days[-1]),
    )
    state.stage = SETS
    setup = checks.field_setup(args.sets, lock.SPAN_FIRST, lock.CLOCK_UNIT)
    wanted = fields.parse_sets(lock.FEE_SETS)
    if _members(setup.sets) != _members(wanted):
        raise StudyStop("the sets file differs from the fee sets of the lock")
    columns = checks.Columns(maker_fee=lock.MAKER_FEE_COLUMN, taker_fee=lock.TAKER_FEE_COLUMN, clock=lock.CLOCK_COLUMN)
    state.stage = PARAMETERS
    parameters = density.build_parameters(
        span_first=lock.SPAN_FIRST,
        excluded_months=lock.EXCLUDED_MONTHS,
        days=days,
        event_rule=lock.TAKER_EVENT_RULE,
        d_z_us=lock.D_Z,
        d_p_by_fee=lock.D_P,
        clock_column=lock.CLOCK_COLUMN,
        clock_unit=lock.CLOCK_UNIT,
        maker_fee_column=lock.MAKER_FEE_COLUMN,
        taker_fee_column=lock.TAKER_FEE_COLUMN,
        sets=setup.sets,
        sets_sha256=setup.sets_sha256,
        markets_sha256=markets_sha,
        spread_record_sha256=spread_sha,
        package_digest=run.package_digest(),
    )
    frozen = inner.get("parameters")
    if not isinstance(frozen, dict):
        raise StudyStop("the density record holds no parameters")
    for name in sorted((set(frozen) | set(parameters)) - density.IGNORED_PARAMETERS):
        if name not in frozen or name not in parameters or not _same_json(frozen[name], parameters[name]):
            raise StudyStop("the parameters of the density record differ from the lock")
    return _Frozen(
        root=root,
        head=head,
        anchor_sha=anchor_sha,
        checked=checked,
        inner=inner,
        starred=starred,
        s_kv=measured,
        spread_sha=spread_sha,
        spread_minutes=spread_minutes,
        markets_sha=markets_sha,
        types=types,
        symbols=symbols,
        perp_ids=perp_ids,
        days=days,
        columns=columns,
        setup=setup,
        parameters=parameters,
    )


# ---------------------------------------------------------------- the passes


def _same_tally(left: accumulate.Tally, right: accumulate.Tally) -> bool:
    """Equality of two tallies: the scope, the keys of the legs and `numpy.array_equal` on every array."""
    if left.market_scope != right.market_scope or set(left.legs) != set(right.legs):
        return False
    for name in ("week", "market", "judged_prints", "covered"):
        if not np.array_equal(getattr(left, name), getattr(right, name)):
            return False
    for leg, mine in left.legs.items():
        theirs = right.legs[leg]
        for item in dataclasses.fields(mine):
            if not np.array_equal(getattr(mine, item.name), getattr(theirs, item.name)):
                return False
    return True


def _same_sums(left: estimate.Sums, right: estimate.Sums) -> bool:
    return all(np.array_equal(getattr(left, item.name), getattr(right, item.name)) for item in dataclasses.fields(left))


def _week_numbers(iso_dates: Sequence[str]) -> list[int]:
    return sorted(fields.day_number(dt.date.fromisoformat(text)) for text in iso_dates)


def _judged_matches(leg: str, sums: estimate.Sums, inner: Mapping[str, Any]) -> bool:
    """The usable cells and `W` of each market-week of the judged sums equal those of the frozen density record."""
    expected: dict[tuple[int, int], tuple[int, float]] = {}
    for entry in inner["entries"]:
        if not entry["eligible"]:
            continue
        row = entry["legs"][leg]
        if row["n_def_z"] + row["n_def_p"] + row["n_undef_z"] + row["n_undef_p"] > 0:
            key = (int(entry["market_id"]), fields.day_number(dt.date.fromisoformat(entry["week_start"])))
            expected[key] = (int(row["cells"]), float(row["W"]))
    got = {
        (int(m), int(w)): (int(c), float(x))
        for m, w, c, x in zip(
            sums.market.tolist(), sums.week.tolist(), sums.cells.tolist(), sums.sum_w.tolist(), strict=True
        )
    }
    return got == expected


@dataclasses.dataclass(eq=False)
class _Priced:
    first: accumulate.PassResult
    view_sums: dict[str, accumulate.SpecSums]


def _priced_passes(
    frozen: _Frozen,
    config: skeleton.SkeletonConfig,
    pass1: accumulate.PassResult,
    specs: Sequence[accumulate.ViewSpec],
    eligible: dict[tuple[int, int], float],
) -> _Priced:
    """The specs are dealt in list order to pass `i mod SPEC_PASSES`. Each priced pass must give pass 1's tally and
    counts, and the judged sums, the clipped counts, `outside_eligible` and the jumps of the first priced pass."""
    if SPEC_PASSES < 1:
        raise StudyStop("SPEC_PASSES is below one")
    source = prices.ArchivePrices(frozen.checked, frozen.root, frozen.types)
    counts = pass1.skeleton_counts.as_dict()
    first: accumulate.PassResult | None = None
    view_sums: dict[str, accumulate.SpecSums] = {}
    for index in range(SPEC_PASSES):
        chunk = tuple(specs[index::SPEC_PASSES])
        result = accumulate.run_pass(
            frozen.root, frozen.types, frozen.days, config, eligible=eligible, source=source, specs=chunk or None
        )
        if (
            not result.complete
            or not _same_tally(result.tally, pass1.tally)
            or result.skeleton_counts.as_dict() != counts
        ):
            raise StudyStop("the passes differ")
        if result.sums is None or result.clipped is None or result.outside_eligible is None or result.jumps is None:
            raise StudyStop("a priced pass gave no sums")
        if first is None:
            first = result
        else:
            assert first.sums is not None
            same = (
                all(_same_sums(first.sums[leg], result.sums[leg]) for leg in lock.REGISTERED_LEGS)
                and dict(first.clipped or {}) == dict(result.clipped)
                and dict(first.outside_eligible or {}) == dict(result.outside_eligible)
                and first.jumps == result.jumps
            )
            if not same:
                raise StudyStop("the passes differ")
        for name, sums in (result.views or {}).items():
            if name in view_sums:
                raise StudyStop("a view is computed in two passes")
            view_sums[name] = sums
    assert first is not None
    return _Priced(first=first, view_sums=view_sums)


# ---------------------------------------------------------------- the record


def _plain(value: Any) -> Any:
    """A JSON-ready copy: numpy scalars as Python numbers, a `Fraction` as the string `n/d` beside its float, the n/a
    marker as the word, tuples as lists. A key that is not a string or a type that is not listed is a TypeError (a
    failure of rendering, a stop before the mark)."""
    if value is None or isinstance(value, bool | str):
        return value
    if value is estimate.NA:
        return report.NA_WORD
    if isinstance(value, Fraction):
        return {"n/d": f"{value.numerator}/{value.denominator}", "float": float(value)}
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, int | np.integer):
        return int(value)
    if isinstance(value, float | np.floating):
        return float(value)
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("a key of the record is not a string")
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    raise TypeError("a value of the record has a type that is not listed")


def _clause(clause: estimate.Clause) -> dict[str, Any]:
    return {"figure": _plain(clause.figure), "held": clause.held, "applied": clause.applied}


def _leg_record(result: estimate.LegResult, recovery: float) -> dict[str, Any]:
    est, harm, cl, verdict = result.estimate, result.harm, result.clauses, result.verdict
    if est is None or harm is None or cl is None or verdict is None:
        raise StudyStop("a registered leg has no judged result")
    return {
        "estimate": {
            "n": est.n,
            "theta": est.theta,
            "sd": est.sd,
            "r": est.r,
            "r_plus": est.r_plus,
            "se": est.se,
            "t": est.t,
            "lo": est.lo,
            "hi": est.hi,
        },
        "harm": {
            "h": harm.h,
            "h_lo": harm.h_lo,
            "h_hi": harm.h_hi,
            "h_over_s_ref": harm.h / lock.S_REF,
            "h_lo_over_s_ref": harm.h_lo / lock.S_REF,
            "h_hi_over_s_ref": harm.h_hi / lock.S_REF,
        },
        "clauses": {"x": _clause(cl.x), "y": _clause(cl.y), "z": _clause(cl.z), "failed": list(cl.failed)},
        "recovery_applied": recovery,
        "verdict": {
            "kill_line_contains_zero": verdict.kill_line_contains_zero,
            "outcome": verdict.outcome,
            "form": verdict.form,
            "failed_clauses": list(verdict.failed_clauses),
        },
    }


def _record(
    frozen: _Frozen,
    pass1: accumulate.PassResult,
    priced: _Priced,
    judged: Mapping[str, estimate.LegResult],
    reported: Mapping[str, Any],
) -> dict[str, Any]:
    """The result record of item 2 of the text, from memory. A struck leg's sums are never written, and no account id or
    code is in it."""
    first = priced.first
    registered = list(lock.REGISTERED_LEGS)
    assert first.clipped is not None and first.outside_eligible is not None and first.jumps is not None
    record: dict[str, Any] = {
        "study": lock.STUDY_ID,
        "lock_digest": frozen.checked.named_digest,
        "git_head": frozen.head,
        "git_head_source": "attested by environment",
        "git_head_note": "HORIZON_GIT_HEAD is attested by the environment, not verified here: the lock digest is the "
        "check of the code",
        "anchor_sha256": frozen.anchor_sha,
        "registered_legs": registered,
        "struck_legs": dict(lock.STRUCK_LEGS or {}),
        "excluded_months": list(lock.EXCLUDED_MONTHS),
        "legs": {
            leg: _leg_record(judged[leg], lock.RECOVERY_M if leg == "M" else lock.RECOVERY_T) for leg in registered
        },
        "recovery": {
            "RECOVERY_M": lock.RECOVERY_M,
            "RECOVERY_T": lock.RECOVERY_T,
            "RECOVERY_M_BES": lock.RECOVERY_M_BES,
            "RECOVERY_T_BES": lock.RECOVERY_T_BES,
        },
        "S_ref": lock.S_REF,
        "SHARE": lock.SHARE,
        "LINE": lock.LINE,
        "clipped": {
            leg: {label: count for (name, label), count in first.clipped.items() if name == leg} for leg in registered
        },
        "outside_eligible": {leg: first.outside_eligible[leg] for leg in registered},
        "jumps": {
            "count": first.jumps.count,
            "list": [[market, day, count] for market, day, count in first.jumps.by_market_day],
        },
        "skeleton_counts": pass1.skeleton_counts.as_dict(),
        "reported": reported,
    }
    return _plain(record)  # type: ignore[no-any-return]


def _render(record: Mapping[str, Any]) -> bytes:
    """The record as bytes, in memory. A module function, so a test can force a failure of rendering."""
    return (json.dumps(record, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8")


# ---------------------------------------------------------------- the mark and the write


def _recheck(folder: Path) -> None:
    """Under the lock, immediately before the mark: no mark line in the attempts file and no result record."""
    try:
        found = f1facts.read_attempts(folder / ATTEMPTS_NAME)
    except f1facts.F1FactsError:
        raise StudyStop("the attempts file cannot be read before the mark") from None
    if sum(1 for record in found if record["kind"] == "mark") != 0:
        raise StudyStop("a mark line exists before the mark")
    if os.path.lexists(folder / RESULT_NAME):
        raise StudyStop("a result record exists before the mark")


def _write_once(target: Path, raw: bytes) -> None:
    """Never over an existing file: `lexists`, a temporary file in the same folder, flushed and fsynced, `os.link` to
    the target, the temporary file removed on every path (the pattern of `f1facts.write_json_atomic`, here on bytes)."""
    if os.path.lexists(target):
        raise StudyStop("the result record exists")
    handle, name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(name, target)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------- the study


def _study(args: argparse.Namespace, state: _State, frozen: _Frozen) -> int:
    inner = frozen.inner
    registered = tuple(lock.REGISTERED_LEGS)
    assert lock.D_P is not None
    d_p_pairs = skeleton.d_p_pairs(lock.D_P)
    state.stage = ACCOUNTS
    provisional = report.build_specs(
        registered_legs=registered,
        d_z_us=lock.D_Z,
        d_p_by_fee=d_p_pairs,
        span_first=lock.SPAN_FIRST,
        excluded_codes={leg: {fields.Z: frozenset(), fields.P: frozenset()} for leg in registered},
    )
    extra_m, extra_t = report.view_offsets(provisional, d_z_us=lock.D_Z, d_p_by_fee=d_p_pairs)
    base = skeleton.SkeletonConfig(
        columns=frozen.columns,
        setup=frozen.setup,
        excluded_months=tuple(lock.EXCLUDED_MONTHS),
        event_rule=lock.TAKER_EVENT_RULE,
        d_z_us=lock.D_Z,
        d_p_by_fee=d_p_pairs,
        extra_m_offsets_us=extra_m,
        extra_t_offsets_us=extra_t,
        account_index=None,
        market_scope="perp",
    )
    config = dataclasses.replace(
        base, account_index=skeleton.collect_accounts(frozen.root, frozen.types, frozen.days, base)
    )
    table = density.build_share_table(inner, non_crypto=lock.NON_CRYPTO)
    kept = {leg: _week_numbers(table["legs"][leg]["kept_weeks"]) for leg in registered}
    pairs = density.eligible_market_weeks(inner)
    account_sets: dict[str, set[tuple[int, int]]] = {leg: set() for leg in lock.LEGS}
    for leg in registered:
        weeks = set(kept[leg])
        account_sets[leg] = {pair for pair in pairs if pair[1] in weeks}
    state.stage = PASS_1
    pass1 = accumulate.run_pass(frozen.root, frozen.types, frozen.days, config, accounts=account_sets)
    if not pass1.complete or pass1.accounts is None:
        raise StudyStop("pass 1 did not cover the whole study")
    state.stage = RECOUNT
    recomputed = density.build_density(
        pass1.tally,
        frozen.spread_minutes,
        perp_symbols={i: frozen.symbols[i] for i in frozen.perp_ids},
        parameters=frozen.parameters,
        counts=pass1.skeleton_counts.as_dict(),
    )
    if density.density_problems(inner, recomputed):
        raise StudyStop("a recomputed count of the density rule differs from the frozen record")
    del recomputed
    state.stage = PASS_2
    eligible: dict[tuple[int, int], float] = {}
    for pair in sorted(pairs):
        if pair not in frozen.starred:
            raise StudyStop("an eligible market-week has no S*_kv")
        eligible[pair] = frozen.starred[pair]
    codes = {leg: report.largest_codes(pass1.accounts, leg) for leg in registered}
    specs = report.build_specs(
        registered_legs=registered,
        d_z_us=lock.D_Z,
        d_p_by_fee=d_p_pairs,
        span_first=lock.SPAN_FIRST,
        excluded_codes=codes,
    )
    if report.view_offsets(specs, d_z_us=lock.D_Z, d_p_by_fee=d_p_pairs) != (extra_m, extra_t):
        raise StudyStop("the offsets of the final specs differ from the provisional ones")
    priced = _priced_passes(frozen, config, pass1, specs, eligible)
    assert priced.first.sums is not None
    for leg in registered:
        if not _judged_matches(leg, priced.first.sums[leg], inner):
            raise StudyStop("the judged cells or weights differ from the density record")
    state.stage = JUDGE
    judged: dict[str, estimate.LegResult] = {}
    for leg in lock.LEGS:
        if leg not in registered:
            continue
        recovery = lock.RECOVERY_M if leg == "M" else lock.RECOVERY_T
        result = estimate.judge_leg(leg, priced.first.sums[leg], lock.S_REF, recovery, registered)
        if result.series is None or [int(w) for w in result.series.weeks] != kept[leg]:
            raise StudyStop("the kept weeks of a leg differ from the density record")
        judged[leg] = result
    state.stage = VIEWS
    if tuple(lock.EXCLUDED_MONTHS) != config.excluded_months:
        raise StudyStop("EXCLUDED_MONTHS differs from the months of the config")
    reported = report.build_views(
        registered_legs=registered,
        specs=specs,
        judged=judged,
        judged_sums={leg: priced.first.sums[leg] for leg in registered},
        view_sums=priced.view_sums,
        eligible=eligible,
        s_kv=frozen.s_kv,
        s_ref=lock.S_REF,
        share=lock.SHARE,
        symbols={i: frozen.symbols[i] for i in frozen.perp_ids},
        non_crypto=lock.NON_CRYPTO,
        account_counts=pass1.accounts,
        holds={report.HOLD_Z: lock.D_Z, report.HOLD_P: dict(lock.D_P), report.HOLD_OTHER: lock.OTHER_CLASS_HOLD_US},
        d_p_by_fee=d_p_pairs,
        excluded_months=config.excluded_months,
    )
    state.stage = RENDER
    raw = _render(_record(frozen, pass1, priced, judged, reported))
    sha = data.sha256_bytes(raw)
    folder = Path(args.output)
    state.stage = MARK
    _recheck(folder)
    assert state.fd is not None
    # CHOICE: the flag is set before the mark line is written, so a failure of that write is treated as a failure after
    # the mark (no `end` line, the stage word only): a partly written mark line must never be followed by an `end` line.
    state.marked = True
    _append(state.fd, {"kind": "mark", "utc": _utc_now(), "sha256": sha})
    state.stage = RESULT_WRITE
    target = folder / RESULT_NAME
    _write_once(target, raw)
    with open(target, "rb") as stream:
        back = stream.read()
    if data.sha256_bytes(back) != sha:
        raise StudyStop("the result record read back differs from the mark")
    _append(state.fd, {"kind": "written", "utc": _utc_now()})
    sys.stdout.write(f"{target}\t{sha}\n")
    for line in report.CAVEATS:
        sys.stdout.write(line + "\n")
    return 0


# ---------------------------------------------------------------- the readers of the attempts file


def result_problems(folder: str | os.PathLike[str]) -> tuple[str, ...]:
    """`("attempts file unreadable",)` when `read_attempts` refuses the attempts file (a missing one included) or
    `find_mark` refuses for a reason other than no mark, `("no mark",)` when it holds no mark line, `("no result",)`
    when the result record is missing or its sha256 differs from the mark's, else empty."""
    base = Path(folder)
    try:
        records = f1facts.read_attempts(base / ATTEMPTS_NAME)
    except f1facts.F1FactsError:
        return ("attempts file unreadable",)
    if not any(record["kind"] == "mark" for record in records):
        return ("no mark",)
    try:
        mark = f1facts.find_mark(records)
    except f1facts.F1FactsError:
        return ("attempts file unreadable",)
    try:
        raw = (base / RESULT_NAME).read_bytes()
    except OSError:
        return ("no result",)
    if data.sha256_bytes(raw) != mark["sha256"]:
        return ("no result",)
    return ()


def attempt_summary(folder: str | os.PathLike[str]) -> dict[str, int]:
    """The counts of attempts (`start` lines), killed attempts (a `start` with no later `end` or `mark` before the next
    `start` or the end of the file), ended attempts (`end` lines) and marks. No time and no value."""
    records = f1facts.read_attempts(Path(folder) / ATTEMPTS_NAME)
    attempts = killed = ended = marks = 0
    open_attempt = False
    for record in records:
        kind = record["kind"]
        if kind == "start":
            if open_attempt:
                killed += 1
            attempts += 1
            open_attempt = True
        elif kind == "end":
            ended += 1
            open_attempt = False
        elif kind == "mark":
            marks += 1
            open_attempt = False
    if open_attempt:
        killed += 1
    return {"attempts": attempts, "killed": killed, "ended": ended, "marks": marks}


# ---------------------------------------------------------------- main


def _execute(args: argparse.Namespace, state: _State) -> int:
    _open_attempts(state, Path(args.output))
    assert state.fd is not None
    # Rule 12 of lock draft 21: the four refusals of `_open_attempts` (the file cannot be opened, its last byte
    # cannot be checked, the lock is held, the last line is torn) come before the start line and write nothing.
    _append(state.fd, {"kind": "start", "utc": _utc_now(), "study": STUDY})
    state.started = True
    frozen = _refusals(args, state)
    return _study(args, state, frozen)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        # CHOICE: an argument error exits 2 and writes nothing: the output folder is not known before the arguments
        # parse.
        return exc.code if isinstance(exc.code, int) else 2
    state = _State()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            return _execute(args, state)
        except BaseException as exc:
            return _fail(state, exc)
        finally:
            if state.fd is not None:
                try:
                    os.close(state.fd)
                except OSError:
                    pass


if __name__ == "__main__":
    sys.exit(main())
