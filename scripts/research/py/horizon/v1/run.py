"""Commands of the horizon-v1 lock: data-check, count, coverage, register-check and run (CHECKS B, rule 8).

    python -m horizon.v1.run <command>

Every command prints the banner (`horizon-v1, <command>`, the lock digest, the git commit, the numpy and pandas
versions) together with its output and writes the same banner into its output. Exit 0 on success, 2 on a refusal with
the reason on stderr. A refusal prints nothing on stdout. The text to sign is the docstring of horizon/v1/lock.py.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from horizon.v1 import data, judge, lock, null, state, stream

__all__ = [
    "Context",
    "RefitGap",
    "Refusal",
    "StudyState",
    "build_parser",
    "build_study_state",
    "cmd_count",
    "cmd_coverage",
    "cmd_data_check",
    "cmd_register_check",
    "cmd_run",
    "compute_trials",
    "count_record",
    "counts_of",
    "data_check",
    "dataset_hash",
    "git_state",
    "main",
    "overlap_counts",
    "position_changes",
    "refit_gaps",
    "register_check",
    "rule_11_letters",
    "trial_summary",
]

_EPOCH_DATE = dt.date(1970, 1, 1)
_RULE_11_LETTERS = {
    "rule_11a_k_under_15": "a",
    "rule_11b_void_over_2pct": "b",
    "rule_11c_no_reading_over_2pct": "c",
    "rule_11d_high_share_under_10pct": "d",
    "rule_11d_high_share_over_60pct": "d",
    "rule_11e_n_under_1400": "e",
}


class Refusal(Exception):
    """A command refuses: exit 2 with this one-line reason on stderr.

    `event` and `extra` are for `cmd_run` after its "started" line: the attempts file then gets `event` (or, when it
    is None, "stopped: <the one-line reason>") with `extra` as fields.
    """

    def __init__(self, message: str, *, event: str | None = None, extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.event = event
        self.extra = dict(extra) if extra else {}


class RefitGap(Exception):
    """A coin's monthly refits are not consecutive UTC month starts (brief 04d). The message names the coin."""


@dataclass(frozen=True)
class Context:
    """Where a command reads and writes. Only tests pass anything but the defaults."""

    root: Path
    env: Mapping[str, str]
    git_runner: Callable[..., Any] | None = None
    git_here: Path | None = None
    # Test-only overrides of the draw counts. They are keywords of the Python functions and never a command-line option.
    draws: int | None = None
    circular_draws: int | None = None


def default_root() -> Path:
    """scripts/research/py, the folder the records paths of lock.py are relative to."""
    return Path(__file__).resolve().parents[2]


def iso_day(day: int) -> str:
    """A UTC day number as YYYY-MM-DD."""
    return (_EPOCH_DATE + dt.timedelta(days=day)).isoformat()


# ---------------------------------------------------------------------------
# Git state, banner, files
# ---------------------------------------------------------------------------


def _find_repo_root(start: Path) -> Path | None:
    current = Path(start).resolve()
    for folder in [current, *current.parents]:
        if (folder / ".git").exists():
            return folder
    return None


def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def git_state(
    runner_fn: Callable[..., Any] | None = None,
    env: Mapping[str, str] | None = None,
    here: Path | None = None,
) -> dict[str, Any]:
    """The git commit and whether the tree is clean, by f1's rule and variable names.

    With a .git above `here` (default: this file's folder): `git rev-parse HEAD` and `git status --porcelain -- .`
    in the package folder, `clean` is true when the status is empty. Without a .git (the research image):
    HORIZON_GIT_HEAD must be non-empty, and the tree is clean only when HORIZON_TREE_CLEAN is "1", recorded as
    "attested by environment". A tree that is not clean is returned, not raised: `require_clean` refuses it.
    """
    environment: Mapping[str, str] = os.environ if env is None else env
    runner = _default_runner if runner_fn is None else runner_fn
    folder = Path(__file__).resolve().parent if here is None else Path(here)
    if _find_repo_root(folder) is not None:
        try:
            head_res = runner(["git", "-C", str(folder), "rev-parse", "HEAD"])
            status_res = runner(["git", "-C", str(folder), "status", "--porcelain", "--", "."])
        except OSError as exc:
            raise Refusal(f"git could not be run: {type(exc).__name__}") from exc
        head = str(getattr(head_res, "stdout", "")).strip()
        if getattr(head_res, "returncode", -1) != 0 or not head:
            raise Refusal("git rev-parse HEAD failed")
        if getattr(status_res, "returncode", -1) != 0:
            raise Refusal("git status failed")
        return {"head": head, "clean": str(getattr(status_res, "stdout", "")).strip() == "", "how": "git"}
    head_env = environment.get("HORIZON_GIT_HEAD")
    if not head_env or not head_env.strip():
        raise Refusal("the git commit is unknown: there is no .git and HORIZON_GIT_HEAD is not set")
    return {
        "head": head_env.strip(),
        "clean": environment.get("HORIZON_TREE_CLEAN") == "1",
        "how": "attested by environment",
    }


def require_clean(git: Mapping[str, Any]) -> None:
    """The dirty-tree rule of f1: refuse unless the tree is clean (or attested clean by environment)."""
    if not git["clean"]:
        if git["how"] == "git":
            raise Refusal("the working tree under horizon/v1 is not clean")
        raise Refusal("HORIZON_TREE_CLEAN is not 1")


def make_banner(command: str, git: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "command": command,
        "lock_digest": lock.lock_digest(),
        "git_commit": git["head"],
        "git_how": git["how"],
        "tree_clean": git["clean"],
        "numpy": np.__version__,
        "pandas": pd.__version__,
    }


def banner_lines(banner: Mapping[str, Any]) -> list[str]:
    return [
        f"horizon-v1, {banner['command']}",
        f"lock digest {banner['lock_digest']}",
        f"git commit {banner['git_commit']} ({banner['git_how']})",
        f"numpy {banner['numpy']}, pandas {banner['pandas']}",
    ]


def jsonable(obj: Any) -> Any:
    """Plain JSON types: dataclasses and mappings become objects, arrays lists, a non-finite float null."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {field.name: jsonable(getattr(obj, field.name)) for field in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        return {str(key): jsonable(value) for key, value in obj.items()}
    if isinstance(obj, np.ndarray):
        return [jsonable(value) for value in obj.tolist()]
    if isinstance(obj, (list, tuple)):
        return [jsonable(value) for value in obj]
    if isinstance(obj, (bool, np.bool_)):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        number = float(obj)
        return number if math.isfinite(number) else None
    if obj is None or isinstance(obj, str):
        return obj
    raise TypeError(f"cannot write {type(obj).__name__} as JSON")


def dumps(obj: Any) -> str:
    return json.dumps(jsonable(obj), sort_keys=True, indent=1, allow_nan=False)


def _new_temporary(path: Path) -> tuple[int, Path]:
    """A new, empty temporary file beside `path`, created exclusively (O_CREAT|O_EXCL by mkstemp).

    The name holds random characters, not the process id: each `docker run` has its own PID namespace, so two runs
    can share a PID and a name built from it.
    """
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    # CHOICE: mkstemp creates the file with mode 0600. The records are read and copied by another account than the one
    # that writes them (the container user), so the mode is set to what `open()` would have given under the umask
    # (0o666 without the umask bits), as before the temporary name was made unique. The umask can only be read by
    # setting it, so it is set to 0 and put back at once.
    umask = os.umask(0)
    os.umask(umask)
    os.fchmod(descriptor, 0o666 & ~umask)
    return descriptor, Path(name)


def write_text_atomic(path: Path, text: str) -> None:
    """Write beside the final name, fsync, then rename (the result is never half written)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = _new_temporary(path)
    try:
        with open(descriptor, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def write_json_atomic(path: Path, obj: Any) -> None:
    write_text_atomic(path, dumps(obj) + "\n")


def write_text_exclusive(path: Path, text: str) -> None:
    """Write beside the final name, fsync, then os.link the file to `path` and unlink the temporary name.

    os.link fails when `path` exists, so a second run that raced the first one never overwrites a result: it raises
    FileExistsError (the temporary file is removed first). The folder is fsynced after the link.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = _new_temporary(path)
    try:
        with open(descriptor, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def write_json_exclusive(path: Path, obj: Any) -> None:
    write_text_exclusive(path, dumps(obj) + "\n")


def append_attempt(path: Path, git: Mapping[str, Any], event: str, **extra: Any) -> None:
    """One line of horizon_v1_attempts.jsonl: time, commit, digest and the event (never a number of a return)."""
    record = {
        "time": dt.datetime.now(dt.UTC).isoformat(),
        "commit": git["head"],
        "digest": lock.lock_digest(),
        "event": event,
        **extra,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def read_attempts(path: Path) -> list[dict[str, Any]]:
    """The lines of the attempts file. A line that is not JSON is a Refusal naming its number, never its content."""
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError as exc:
            raise Refusal(f"the attempts file has a line that is not JSON: line {number}") from exc
        if not isinstance(record, dict):
            raise Refusal(f"the attempts file has a line that is not JSON: line {number}")
        records.append(record)
    return records


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def emit(banner: Mapping[str, Any], record: Mapping[str, Any], out: Path | None) -> dict[str, Any]:
    """Write the record (banner included) to `out` when given, then print the banner lines and the record."""
    full = {"banner": dict(banner), **record}
    if out is not None:
        write_json_atomic(out, full)
    print("\n".join(banner_lines(banner)))
    print(dumps(full))
    return full


# ---------------------------------------------------------------------------
# CHECKS B.1 data-check
# ---------------------------------------------------------------------------


def dataset_hash(sha256_values: Sequence[str]) -> str:
    """The exporter's datasetHash.

    CHOICE: mirrored from scripts/research/dataset-format.ts lines 287 to 290
    (`const sorted = files.map((f) => f.sha256).sort();` then
    `createHash('sha256').update(sorted.join('\\n')).digest('hex')`): the file hashes sorted, joined by a single newline
    with no trailing newline, hashed as UTF-8. export-dataset.ts lines 799 to 808 write that value as `datasetHash`.
    """
    return hashlib.sha256("\n".join(sorted(sha256_values)).encode("utf-8")).hexdigest()


def trust_manifest_sha(trust_dir: Path) -> str:
    """The manifest sha256 of the export under test (lock.TRUST_EXPORT_NAME, E2Xr2) that the trust outputs recorded.

    They must name one and must agree.
    """
    found: dict[str, str] = {}
    for path in sorted(Path(trust_dir).glob("*.json")):
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Refusal(f"the trust output {path.name} cannot be read") from exc
        recorded = obj.get(lock.TRUST_MANIFEST_KEY) if isinstance(obj, dict) else None
        if isinstance(recorded, dict) and lock.TRUST_EXPORT_NAME in recorded:
            value = recorded[lock.TRUST_EXPORT_NAME]
            if not (isinstance(value, str) and len(value) == 64):
                raise Refusal(
                    f"the trust output {path.name} holds a malformed manifest sha256 for {lock.TRUST_EXPORT_NAME}"
                )
            found[path.name] = value
    if not found:
        raise Refusal(f"no trust output names a manifest sha256 for {lock.TRUST_EXPORT_NAME}")
    if len(set(found.values())) > 1:
        raise Refusal(f"the trust outputs disagree on the manifest sha256 of {lock.TRUST_EXPORT_NAME}")
    return next(iter(found.values()))


def _manifest_entries(manifest: object) -> dict[str, dict[str, Any]]:
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise Refusal("manifest.json has no files list")
    entries: dict[str, dict[str, Any]] = {}
    for entry in manifest["files"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise Refusal("manifest.json holds a file entry without a path")
        sha = entry.get("sha256")
        if not (isinstance(sha, str) and len(sha) == 64) or isinstance(entry.get("rowCount"), bool):
            raise Refusal(f"manifest.json holds a malformed entry for {entry['path']}")
        if not isinstance(entry.get("rowCount"), int):
            raise Refusal(f"manifest.json holds a malformed rowCount for {entry['path']}")
        if entry["path"] in entries:
            raise Refusal(f"manifest.json lists {entry['path']} twice")
        entries[entry["path"]] = entry
    wanted = set(lock.ALL_FILES)
    if set(entries) != wanted:
        missing = sorted(wanted - set(entries))
        extra = sorted(set(entries) - wanted)
        raise Refusal(
            f"manifest.json does not list the 40 files of rule 1 (missing {missing[:3]}, unexpected {extra[:3]})"
        )
    return entries


def data_check(data_dir: Path, *, anchor: Mapping[str, Any] | None, trust_dir: Path | None) -> dict[str, Any]:
    """CHECKS B.1. Hashes only: the 1h and 1d files are never opened (the manifest binds them to DATA_SHA256).

    The sha256 of manifest.json must equal the one the trust outputs recorded and the anchor's when the anchor
    exists. Until the anchor exists the trust folder is required.
    """
    if anchor is None and trust_dir is None:
        raise Refusal("data-check needs the folder of the trust outputs (--trust) until the anchor exists")
    manifest_path = data_dir / "manifest.json"
    if not manifest_path.is_file():
        raise Refusal(f"manifest.json is missing in {data_dir}")
    for coin in lock.SIGNAL_COINS:
        for relative in (lock.perp_path(coin, "5m"), lock.funding_path(coin)):
            if not (data_dir / relative).is_file():
                raise Refusal(f"{coin}: the study file {relative} is missing")
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    try:
        manifest = json.loads(manifest_bytes)
    except ValueError as exc:
        raise Refusal("manifest.json is not valid JSON") from exc
    entries = _manifest_entries(manifest)
    computed = dataset_hash([entry["sha256"] for entry in entries.values()])
    if manifest.get("datasetHash") != computed:
        raise Refusal("the manifest's datasetHash is not the hash of its 40 file sha256 values")
    if lock.DATA_SHA256 is not None and computed != lock.DATA_SHA256:
        raise Refusal("the datasetHash differs from DATA_SHA256")
    study: dict[str, dict[str, Any]] = {}
    for relative in lock.STUDY_FILES:
        coin = relative.split("/")[1]
        if sha256_file(data_dir / relative) != entries[relative]["sha256"]:
            raise Refusal(f"{coin}: {relative} does not have the sha256 the manifest gives it")
        study[relative] = {"rows": entries[relative]["rowCount"], "sha256": entries[relative]["sha256"]}
    compared: list[str] = []
    if anchor is not None:
        if anchor.get("manifest_sha256") != manifest_sha:
            raise Refusal("the sha256 of manifest.json differs from the anchor's")
        compared.append("anchor")
    if trust_dir is not None:
        if trust_manifest_sha(trust_dir) != manifest_sha:
            raise Refusal("the sha256 of manifest.json differs from the one the trust outputs recorded")
        compared.append("trust outputs")
    return {
        "manifest_sha256": manifest_sha,
        "dataset_hash": computed,
        "data_sha256_filled": lock.DATA_SHA256 is not None,
        "files_in_manifest": len(entries),
        "manifest_compared_with": compared,
        "study_files": study,
    }


# ---------------------------------------------------------------------------
# The state of rules 4 and 5, shared by count, coverage and run
# ---------------------------------------------------------------------------


@dataclass
class StudyState:
    """Everything the state of rules 4 and 5 and the flag of rule 5f give. No return of the stream is in it."""

    judge_first: int
    judge_last: int
    rv: dict[str, dict[int, float]]
    forecasts: dict[str, dict[int, float]]
    diagnostics: dict[str, state.CoinDiagnostics]
    readings_m: dict[int, float]
    states_m: dict[int, int]
    flag_ranks: dict[str, dict[int, float]]
    readings_f: dict[int, float]
    states_f: dict[int, int] | None


def refit_gaps(refit_days: Sequence[int]) -> int:
    """Missing refit instants between consecutive refits (brief 04d): each must be the first day of the next month.

    Raises RefitGap without a coin name when the days are not month starts in order. Returns the number of missing
    instants (0 when the refits are consecutive months).
    """
    missing = 0
    for before, after in zip(refit_days, refit_days[1:], strict=False):
        first = _EPOCH_DATE + dt.timedelta(days=before)
        second = _EPOCH_DATE + dt.timedelta(days=after)
        months = (second.year * 12 + second.month) - (first.year * 12 + first.month)
        if first.day != 1 or second.day != 1 or months < 1:
            raise RefitGap("the refit instants are not UTC month starts in order")
        missing += months - 1
    return missing


def read_coin_bars(data_dir: Path, coin: str) -> data.Bars:
    return data.load_bars(data_dir / lock.perp_path(coin, "5m"))


def read_coin_rv(data_dir: Path, coin: str, bars_sink: dict[str, data.Bars] | None = None) -> dict[int, float]:
    """The daily RV of one coin (rule 4a). The bars are kept only when `bars_sink` is given."""
    bars = read_coin_bars(data_dir, coin)
    if bars_sink is not None:
        bars_sink[coin] = bars
    return state.day_rv(bars)


def build_study_state(data_dir: Path, *, bars_sink: dict[str, data.Bars] | None = None) -> StudyState:
    """Per coin RV, components, fit, forecast and rank, then the median, JUDGE_FIRST, the state and the flag."""
    rv: dict[str, dict[int, float]] = {}
    forecasts: dict[str, dict[int, float]] = {}
    diagnostics: dict[str, state.CoinDiagnostics] = {}
    flags: dict[str, dict[int, float]] = {}
    for coin in lock.SIGNAL_COINS:
        rv_coin = read_coin_rv(data_dir, coin, bars_sink)
        forecasts_coin, diag = state.coin_forecasts_with_diagnostics(rv_coin)
        try:
            missing = refit_gaps([refit.refit_day for refit in diag.refits])
        except RefitGap as exc:
            raise RefitGap(f"{coin}: {exc}") from exc
        if missing:
            raise RefitGap(f"{coin}: {missing} refit instants are missing")
        rv[coin] = rv_coin
        forecasts[coin] = forecasts_coin
        diagnostics[coin] = diag
        flags[coin] = state.flag_ranks(rv_coin)
    ranks_m = {coin: state.coin_ranks(forecasts[coin]) for coin in lock.SIGNAL_COINS}
    try:
        judge_first = state.judge_first(ranks_m, exact_signal_coins=True)
    except ValueError as exc:
        raise Refusal(f"JUDGE_FIRST cannot be found: {exc}") from exc
    judge_last = lock.JUDGE_LAST
    if judge_first > judge_last:
        raise Refusal("JUDGE_FIRST is after JUDGE_LAST")
    readings_m = state.median_reading(ranks_m)
    states_m = state.state_series(readings_m, judge_first, judge_last)
    readings_f = state.median_reading(flags)
    states_f = state.flag_series(readings_f, judge_first, judge_last) if judge_first in readings_f else None
    return StudyState(
        judge_first=judge_first,
        judge_last=judge_last,
        rv=rv,
        forecasts=forecasts,
        diagnostics=diagnostics,
        readings_m=readings_m,
        states_m=states_m,
        flag_ranks=flags,
        readings_f=readings_f,
        states_f=states_f,
    )


def position_changes(states: Mapping[int, int]) -> int:
    """Number of days D after the first judged day on which g(D) differs from g(D - 1) (rule 6e)."""
    days = sorted(states)
    return sum(1 for before, after in zip(days, days[1:], strict=False) if states[before] != states[after])


def rule_11_letters(n_days: int, k_spells: int, void_days: int, no_reading_days: int, high_days: int) -> list[str]:
    """The conditions (a) to (e) of rule 11 that hold, by the frozen `judge.verdict` (its reasons, no logic copied)."""
    outcome = judge.verdict(
        p=1.0,
        n_days=n_days,
        k_spells=k_spells,
        void_days=void_days,
        no_reading_days=no_reading_days,
        high_days=high_days,
    )
    return sorted({_RULE_11_LETTERS[reason] for reason in outcome.reasons if reason in _RULE_11_LETTERS})


def trial_summary(states: Mapping[int, int], readings: Mapping[int, float]) -> dict[str, Any]:
    """The counts CHECKS B.2 lists for one trial. The run lengths are sorted, never in time order."""
    high, normal, _ = null.run_lengths(states)
    spell_list = state.spells(states)
    n_days = len(states)
    no_reading = sum(1 for day in states if day not in readings)
    letters = [letter for letter in rule_11_letters(n_days, len(spell_list), 0, no_reading, sum(high)) if letter != "b"]
    return {
        "days_without_reading": no_reading,
        "k_spells": len(spell_list),
        "high_days": sum(high),
        "high_run_lengths": sorted(high),
        "normal_run_lengths": sorted(normal),
        "episodes": judge.count_episodes(spell_list),
        "position_changes": position_changes(states),
        "rule_11_conditions_that_hold": letters,
    }


def overlap_counts(states_m: Mapping[int, int], states_f: Mapping[int, int]) -> dict[str, int]:
    """Judged days on which both are HIGH, only the model's state, only the flag, and neither."""
    counts = {"both_high": 0, "only_model": 0, "only_flag": 0, "neither": 0}
    for day, model in states_m.items():
        flag = states_f[day]
        if model == state.STATE_HIGH and flag == state.STATE_HIGH:
            counts["both_high"] += 1
        elif model == state.STATE_HIGH:
            counts["only_model"] += 1
        elif flag == state.STATE_HIGH:
            counts["only_flag"] += 1
        else:
            counts["neither"] += 1
    return counts


def series_span(states: Mapping[int, int]) -> tuple[int, int, int]:
    """The first day, the last day and N of a built state series (a dict keyed by UTC day number), not the constants."""
    if not states:
        raise Refusal("a state series has no judged day")
    return min(states), max(states), len(states)


def counts_of(study: StudyState) -> dict[str, Any]:
    """The values the anchor holds, as the count prints them: JUDGE_FIRST, JUDGE_LAST, N and four counts per trial.

    The first judged day, the last judged day and N are read from the BUILT state of trial M (its first day, its last
    day and its length), not from study.judge_first or lock.JUDGE_LAST. The flag's own series is read the same way and
    kept under "F_span", which `count_differences` compares with the anchor (a flag series that starts or ends
    elsewhere is a difference named "F.judge_first", "F.judge_last" or "F.n").
    """
    first_m, last_m, n_m = series_span(study.states_m)
    counts: dict[str, Any] = {
        "judge_first": iso_day(first_m),
        "judge_last": iso_day(last_m),
        "n": n_m,
    }
    summary_m = trial_summary(study.states_m, study.readings_m)
    counts["M"] = {field: summary_m[field] for field in lock.ANCHOR_COUNT_FIELDS}
    if study.states_f is None:
        counts["F"] = None
    else:
        first_f, last_f, n_f = series_span(study.states_f)
        counts["F_span"] = {"judge_first": iso_day(first_f), "judge_last": iso_day(last_f), "n": n_f}
        summary_f = trial_summary(study.states_f, study.readings_f)
        counts["F"] = {field: summary_f[field] for field in lock.ANCHOR_COUNT_FIELDS}
    return counts


def count_record(study: StudyState, data_check_record: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of CHECKS B.2 and nothing else. No date of a spell, no price, no table by year, no daily series.

    Trial F's counts are printed whatever lock.REGISTERED_TRIALS holds: the strike of trial F (rule 11) is decided
    from this very count, so the count must still show it when F is struck or about to be.
    """
    judged = range(study.judge_first, study.judge_last + 1)
    coins: dict[str, Any] = {}
    for coin in lock.SIGNAL_COINS:
        forecasts = study.forecasts[coin]
        diag = study.diagnostics[coin]
        coins[coin] = {
            "first_forecast_day": iso_day(min(forecasts)) if forecasts else None,
            # CHOICE: "the number of days without a forecast" counts the judged days (JUDGE_FIRST to JUDGE_LAST).
            "days_without_forecast": sum(1 for day in judged if day not in forecasts),
            "forecasts_absent": sum(refit.n_absent_forecasts for refit in diag.refits),
            "forecasts_above_100x_median": diag.n_forecasts_above_100x_median,
            # CHOICE: a refit is named by its number in time order per coin, from 0 at the first refit with a fit.
            "refits": [
                {
                    "refit": number,
                    "n_train_days": refit.n_train_days,
                    "condition_number": refit.condition_number,
                    "beta": list(refit.beta),
                    "s2": refit.s2,
                }
                for number, refit in enumerate(diag.refits)
            ],
        }
    record: dict[str, Any] = {
        "data_check": {
            "manifest_sha256": data_check_record["manifest_sha256"],
            "dataset_hash": data_check_record["dataset_hash"],
        },
        "judge_first": iso_day(study.judge_first),
        "n": len(study.states_m),
        "coins": coins,
        "trial_M": trial_summary(study.states_m, study.readings_m),
    }
    if study.states_f is None:
        record["trial_F"] = {"w_exists_on_judge_first": False}
        record["overlap"] = None
    else:
        record["trial_F"] = {
            "w_exists_on_judge_first": True,
            **trial_summary(study.states_f, study.readings_f),
        }
        record["overlap"] = overlap_counts(study.states_m, study.states_f)
    return record


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _anchor_if_present(ctx: Context) -> dict[str, object] | None:
    path = ctx.root / lock.ANCHOR_PATH
    if not path.is_file():
        return None
    try:
        return lock.load_anchor(path)
    except lock.AnchorError as exc:
        raise Refusal(str(exc)) from exc


def _git(ctx: Context) -> dict[str, Any]:
    return git_state(ctx.git_runner, ctx.env, ctx.git_here)


def _frozen_text_or_refuse() -> None:
    problems = lock.frozen_text_problems()
    if problems:
        raise Refusal("the frozen text is not ready: " + "; ".join(problems))


def cmd_data_check(ctx: Context, data_dir: Path, out: Path | None, trust_dir: Path | None) -> dict[str, Any]:
    git = _git(ctx)
    record = data_check(data_dir, anchor=_anchor_if_present(ctx), trust_dir=trust_dir)
    return emit(make_banner("data-check", git), record, out)


def cmd_count(ctx: Context, data_dir: Path, out: Path, trust_dir: Path | None) -> dict[str, Any]:
    """CHECKS B.2. Calls nothing of stream.py and opens no settlements file."""
    _frozen_text_or_refuse()
    git = _git(ctx)
    checked = data_check(data_dir, anchor=_anchor_if_present(ctx), trust_dir=trust_dir)
    study = build_study_state(data_dir)
    record = count_record(study, checked)
    return emit(make_banner("count", git), record, out)


def cmd_coverage(ctx: Context, data_dir: Path, out: Path, trust_dir: Path | None) -> dict[str, Any]:
    """CHECKS B.3. Whether the 5m bar at MARK(D) is valid, never its value."""
    _frozen_text_or_refuse()
    git = _git(ctx)
    checked = data_check(data_dir, anchor=_anchor_if_present(ctx), trust_dir=trust_dir)
    bars_sink: dict[str, data.Bars] = {}
    study = build_study_state(data_dir, bars_sink=bars_sink)
    first, last = study.judge_first, study.judge_last
    mark_valid: dict[str, dict[int, bool]] = {}
    for coin in lock.SIGNAL_COINS:
        # Rule 6a: stream.marks is used only for its validity (finite positive open, volume above zero).
        mark_valid[coin] = {day: stream.marks(bars_sink[coin], day) is not None for day in range(first, last + 2)}
    void_days = 0
    for day in range(first, last + 1):
        # CHOICE: a placeholder 0.0 stands for a valid coin day, so that the frozen `basket` (rule 6c) decides the
        # void day without any return being computed.
        placeholders = {
            coin: (0.0 if mark_valid[coin][day] and mark_valid[coin][day + 1] else None) for coin in lock.SIGNAL_COINS
        }
        _, is_void = stream.basket(placeholders, exact_signal_coins=True)
        void_days += int(is_void)
    n_days = last - first + 1
    record = {
        "data_check": {"manifest_sha256": checked["manifest_sha256"], "dataset_hash": checked["dataset_hash"]},
        "n_judged_days": n_days,
        "void_days": void_days,
        "invalid_marks_per_coin": {
            coin: sum(1 for valid in mark_valid[coin].values() if not valid) for coin in lock.SIGNAL_COINS
        },
        "rule_11_b_holds": "b" in rule_11_letters(n_days, lock.MIN_SPELLS, void_days, 0, n_days // 2),
    }
    return emit(make_banner("coverage", git), record, out)


@dataclass
class RegisterOutcome:
    problems: list[str]
    anchor: dict[str, object] | None
    data_check: dict[str, Any] | None
    git: dict[str, Any]


def register_check(ctx: Context, *, data_dir: Path | None, trust_dir: Path | None) -> RegisterOutcome:
    """Every problem that bars registration, in one list. Empty means REGISTERED."""
    problems: list[str] = []
    problems.extend(lock.registered_trials_problems())
    problems.extend(lock.placeholder_problems())
    if lock.DATA_SHA256 is None:
        problems.append("DATA_SHA256 is not filled")
    problems.extend(lock.p3c_problems())
    problems.extend(lock.frozen_file_problems())
    try:
        git = _git(ctx)
    except Refusal as exc:
        git = {"head": "unknown", "clean": False, "how": "unknown"}
        problems.append(str(exc))
    else:
        if not git["clean"]:
            problems.append(
                "the working tree under horizon/v1 is not clean"
                if git["how"] == "git"
                else "HORIZON_TREE_CLEAN is not 1"
            )
    anchor: dict[str, object] | None = None
    try:
        anchor = _anchor_if_present(ctx)
        if anchor is None:
            problems.append(f"the registration anchor is absent: {lock.ANCHOR_PATH}")
    except Refusal as exc:
        problems.append(str(exc))
    checked: dict[str, Any] | None = None
    if data_dir is not None:
        try:
            checked = data_check(data_dir, anchor=anchor, trust_dir=trust_dir)
        except Refusal as exc:
            problems.append(str(exc))
    if anchor is not None:
        problems.extend(
            lock.anchor_problems(
                anchor,
                digest=lock.lock_digest(),
                data_sha256=lock.DATA_SHA256,
                manifest_sha256=None if checked is None else checked["manifest_sha256"],
                counts=None,
            )
        )
        if trust_dir is not None and data_dir is None:
            try:
                if trust_manifest_sha(trust_dir) != anchor.get("manifest_sha256"):
                    problems.append("the anchor's manifest_sha256 differs from the one the trust outputs recorded")
            except Refusal as exc:
                problems.append(str(exc))
    return RegisterOutcome(problems=list(dict.fromkeys(problems)), anchor=anchor, data_check=checked, git=git)


def cmd_register_check(ctx: Context, data_dir: Path | None, trust_dir: Path | None) -> RegisterOutcome:
    outcome = register_check(ctx, data_dir=data_dir, trust_dir=trust_dir)
    if outcome.problems:
        raise Refusal("\n".join(f"refused: {problem}" for problem in outcome.problems))
    print("\n".join(banner_lines(make_banner("register-check", outcome.git))))
    print("REGISTERED: ok")
    return outcome


def _basket_by_day(
    bars_by_coin: Mapping[str, data.Bars],
    settlements_by_coin: Mapping[str, data.Settlements],
    first: int,
    last: int,
) -> dict[int, float]:
    """B(D) for every judged day (rules 6a to 6c), by the frozen functions."""
    basket_by_day: dict[int, float] = {}
    for day in range(first, last + 1):
        returns = stream.coin_day_returns(bars_by_coin, settlements_by_coin, day)
        basket_by_day[day], _ = stream.basket(returns, exact_signal_coins=True)
    return basket_by_day


def _trial_record(ledger_id: str, reported: judge.ReportedMetrics) -> dict[str, Any]:
    return {
        "ledger_id": ledger_id,
        "verdict": reported.verdict.status,
        "rule_11_conditions_that_hold": rule_11_letters(
            reported.n_days,
            reported.k_spells,
            reported.void_days,
            reported.days_without_reading,
            reported.high_days,
        ),
        "s": reported.s,
        "p": reported.p,
        "k": reported.k_spells,
        "n": reported.n_days,
        "reported": jsonable(reported),
    }


def compute_trials(
    study: StudyState,
    bars_by_coin: Mapping[str, data.Bars],
    settlements_by_coin: Mapping[str, data.Settlements],
    *,
    draws: int,
    circular_draws: int,
) -> dict[str, Any]:
    """Rules 6 to 12 for both trials and the side-by-side view, all held in memory (nothing is written here).

    Trial M comes first and alone: its generator default_rng(SEED) is created once, and nothing of trial F enters it.
    Trial F then runs on default_rng(SEED_F). The verdicts come from the frozen `judge.verdict` through
    `judge.reported`, with the plain rule (lock.CIRCULAR_REQUIRED, brief 04d).

    CHOICE (rule 8, last sentence): a trial whose numbers the first real run did not produce reads CANNOT BE DECIDED.
    The result is written once, after both trials are complete, so a written result never lacks a trial. An exception
    in either trial stops the run before any write (it is not the first real run, and is logged by `cmd_run`).
    A non-finite p reads CANNOT BE DECIDED inside the frozen `judge.verdict` ("non_finite_p").

    With trial F struck (lock.REGISTERED_TRIALS == ("M",)) only trial M is computed, the result holds no trial F field
    and the side-by-side view is left out as the text "trial F struck". Trial M's numbers do not change.
    """
    with_flag = "F" in lock.REGISTERED_TRIALS
    if with_flag and study.states_f is None:
        raise Refusal("trial F has no flag reading on JUDGE_FIRST")
    reported_m = judge.reported(
        bars_by_coin,
        settlements_by_coin,
        study.states_m,
        study.readings_m,
        np.random.default_rng(lock.SEED),
        rv_by_coin=study.rv,
        forecasts_by_coin=study.forecasts,
        draws=draws,
        circular_draws=circular_draws,
        trial=judge.TRIAL_M,
        circular_required=lock.CIRCULAR_REQUIRED["M"],
    )
    trial_m = _trial_record(lock.LEDGER_ID, reported_m)
    if not with_flag:
        # Rule 11: the lock is registered with trial M alone and one ledger line. No trial F field, no basket view.
        return {"M": trial_m, "side_by_side": "trial F struck"}
    assert study.states_f is not None
    basket_by_day = _basket_by_day(bars_by_coin, settlements_by_coin, study.judge_first, study.judge_last)
    reported_f = judge.reported(
        bars_by_coin,
        settlements_by_coin,
        study.states_f,
        study.readings_f,
        np.random.default_rng(lock.SEED_F),
        rv_by_coin=study.rv,
        forecasts_by_coin=study.flag_ranks,
        draws=draws,
        circular_draws=circular_draws,
        trial=judge.TRIAL_F,
        circular_required=lock.CIRCULAR_REQUIRED["F"],
    )
    trial_f = _trial_record(lock.LEDGER_ID_F, reported_f)
    side = judge.side_by_side(basket_by_day, study.states_m, study.states_f)
    return {"M": trial_m, "F": trial_f, "side_by_side": jsonable(side)}


def cmd_run(ctx: Context, data_dir: Path) -> dict[str, Any]:
    """The one real run. Each step is a refusal before any return is computed."""
    outcome = register_check(ctx, data_dir=data_dir, trust_dir=None)
    if outcome.problems or outcome.anchor is None or outcome.data_check is None:
        raise Refusal("; ".join(outcome.problems) or "register-check found nothing to run on")
    anchor = outcome.anchor
    git = outcome.git
    result_path = ctx.root / lock.RESULT_PATH
    if result_path.exists():
        raise Refusal("the result file exists: a second real run is refused")
    attempts_path = ctx.root / lock.ATTEMPTS_PATH
    # Rule 8: "the defect is corrected by an amendment the owner signs ... the run is repeated with the same SEED".
    # An error attempt under the digest in force therefore bars the run until the digest changes (an amendment).
    current_digest = lock.lock_digest()
    for attempt in read_attempts(attempts_path):
        if str(attempt.get("event", "")).startswith("error") and attempt.get("digest") == current_digest:
            raise Refusal("an error attempt under this digest needs a signed amendment first")
    draws = lock.DRAWS if ctx.draws is None else ctx.draws
    circular_draws = lock.SHIFTS if ctx.circular_draws is None else ctx.circular_draws
    append_attempt(attempts_path, git, "started")
    try:
        bars_sink: dict[str, data.Bars] = {}
        study = build_study_state(data_dir, bars_sink=bars_sink)
        counts = counts_of(study)
        differences = lock.count_differences(anchor, counts)
        if differences:
            raise Refusal(
                "the counts differ from the anchor in: " + ", ".join(differences) + " (no return was computed)",
                event="stopped: counts differ",
                extra={"fields": differences},
            )
        banner = make_banner("run", git)
        print("\n".join(banner_lines(banner)))
        settlements = {coin: data.load_settlements(data_dir / lock.funding_path(coin)) for coin in lock.SIGNAL_COINS}
        trials = compute_trials(study, bars_sink, settlements, draws=draws, circular_draws=circular_draws)
        result: dict[str, Any] = {
            "banner": banner,
            "ledger_ids": lock.registered_ledger_ids(),
            "lock_digest": banner["lock_digest"],
            "git": dict(git),
            "versions": {"numpy": banner["numpy"], "pandas": banner["pandas"]},
            "data_sha256": lock.DATA_SHA256,
            "manifest_sha256": outcome.data_check["manifest_sha256"],
            "anchor_sha256": lock.anchor_sha256(ctx.root / lock.ANCHOR_PATH),
            "judge_first": counts["judge_first"],
            "judge_last": counts["judge_last"],
            "n": counts["n"],
            "draws": draws,
            "circular_draws": circular_draws,
            "circular_required": {trial: lock.CIRCULAR_REQUIRED[trial] for trial in lock.REGISTERED_TRIALS},
            "attempts": read_attempts(attempts_path),
            "trials": {trial: trials[trial] for trial in lock.REGISTERED_TRIALS},
            "side_by_side": trials["side_by_side"],
        }
        try:
            write_json_exclusive(result_path, result)
        except FileExistsError as exc:
            # A second run created the result after the check above: never overwrite it.
            raise Refusal(
                "the result file exists: a second real run is refused", event="stopped: result exists"
            ) from exc
    except Refusal as refusal:
        # Every refusal after the "started" line is logged with its one-line reason, never with a number of a return
        # (nothing of a return is in a Refusal's text).
        event = refusal.event or "stopped: " + " ".join(str(refusal).split())
        append_attempt(attempts_path, git, event, **refusal.extra)
        raise
    except Exception as exc:
        append_attempt(attempts_path, git, f"error: {type(exc).__name__}")
        raise
    print(dumps(result))
    return result


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m horizon.v1.run", description="Commands of the horizon-v1 lock.")
    commands = parser.add_subparsers(dest="cmd")
    checks = commands.add_parser("data-check", help="CHECKS B.1: hashes of the manifest and the 20 study files")
    checks.add_argument("--data", type=Path, required=True)
    checks.add_argument("--out", type=Path)
    checks.add_argument("--trust", type=Path, help="folder of the trust outputs (required until the anchor exists)")
    for name, help_text in (
        ("count", "CHECKS B.2: the counts of both states"),
        ("coverage", "CHECKS B.3: basket coverage"),
    ):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--data", type=Path, required=True)
        sub.add_argument("--out", type=Path, required=True)
        sub.add_argument("--trust", type=Path, help="folder of the trust outputs (required until the anchor exists)")
    register = commands.add_parser("register-check", help="refuse unless the lock is ready to register")
    register.add_argument("--data", type=Path)
    register.add_argument("--trust", type=Path)
    run = commands.add_parser("run", help="the one real run")
    run.add_argument("--data", type=Path, required=True)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
    git_runner: Callable[..., Any] | None = None,
    git_here: Path | None = None,
    draws: int | None = None,
    circular_draws: int | None = None,
) -> int:
    """Run one command. The keywords are for tests: `draws` and `circular_draws` exist only here, never as options."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if args.cmd is None:
        sys.stderr.write("refused: no command given\n")
        return 2
    ctx = Context(
        root=default_root() if root is None else Path(root),
        env=os.environ if env is None else env,
        git_runner=git_runner,
        git_here=git_here,
        draws=draws,
        circular_draws=circular_draws,
    )
    try:
        if args.cmd == "data-check":
            cmd_data_check(ctx, args.data, args.out, args.trust)
        elif args.cmd == "count":
            cmd_count(ctx, args.data, args.out, args.trust)
        elif args.cmd == "coverage":
            cmd_coverage(ctx, args.data, args.out, args.trust)
        elif args.cmd == "register-check":
            cmd_register_check(ctx, args.data, args.trust)
        else:
            cmd_run(ctx, args.data)
    except Refusal as exc:
        sys.stderr.write(f"{exc}\n" if str(exc).startswith("refused: ") else f"refused: {exc}\n")
        return 2
    except RefitGap as exc:
        sys.stderr.write(f"refused: refit gap: {exc}\n")
        return 2
    except Exception as exc:
        # Only the class: a message of the run can carry a number.
        sys.stderr.write(f"error: {type(exc).__name__}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
