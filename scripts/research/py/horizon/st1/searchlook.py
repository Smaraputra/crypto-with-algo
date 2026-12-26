"""Step B search runner over ten coins on LOOK: picks, accounts, ledgers, and step C table.

WHAT IT DOES
- `look`: reads and verifies the stored step A print (`read_picks`), logs one `"look"` line per setting before
  reading the first trade, performs the single side-by-side reading of all ten coins on `LOOK` to collect signals
  and hourly prices (`collect`), computes monthly average hourly moves (`month_mus`), replays each setting's own
  account over rolling per-coin trade windows (`Window`, `run_accounts`) with and without the rise, writes all
  Parquet ledgers and `counts.json` atomically via `<out>.partial` (`write_ledgers`), and prints exactly two lines
  (`STEP B LEDGERS <sha256>` and `STEP_B_DONE 0`).
- `table`: verifies every ledger file and `counts.json` by sha256 and row count (`read_ledgers`), converts them to
  `searchjudge.Ledger` objects (`to_ledger`), computes all figures before printing (`table_lines`), and writes the
  exact step B and step C lines.
- `time`: runs both readings and all accounts over one active month of `LOOK` with the first two values of `k` of
  each idea and idea 8 sources 5 and 1, printing timing and peak memory only.
- `example`: runs `look` on made-up trades of ten coins (`searchcount._example_coin_chunks`, 31 days look-back and
  4 active days) with made-up picks, prefixing every output line with `EXAMPLE `.
- `example-table`: runs `table_lines` on deterministic hand-laid ledgers (seed 68550) covering one idea that goes
  on, one that is out, ideas that dropped out, and idea 8 with source 4 in place of 1, prefixing every output line
  with `EXAMPLE `.

GUARDS
- `LOOK` only. No option, constant, or code path for `CHECK` or any later month exists.
- Any `Part` ending after `LOOK.end_ms` (or named `CHECK`) is refused with `PartClosedError`.
- No trade file or funding file of 2024-04 or later is ever opened.
- Refuses existing output folders and existing `.partial` folders, never deleting them.
- On `TapeShortError` at the end of the part, stops with exit 1 naming coin, second, and question.
- Never prints any trade figure during `look`, and never prints on stdout before a refusal in `table`.
- Exit codes: 0 done, 2 refused with one line on stderr, 75 stopped by `--stop-at`, 1 anything else.
"""

import argparse
import array
import hashlib
import json
import math
import os
import re
import resource
import shutil
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from horizon.st1 import searchcount, searchdata, searchjudge, searchreplay
from horizon.st1.aggtrades import DESIGN_FIRST_MS, ReduceError
from horizon.st1.fillorders import ChunkArrays, CoverageError, StreamError, iter_rows
from horizon.st1.fillrun import RefusalError as LogRefusalError
from horizon.st1.fillrun import append_jsonl_event
from horizon.st1.searchcount import (
    COINS,
    EXAMPLE_ACTIVE_DAYS,
    EXAMPLE_COMMIT,
    EXAMPLE_WARM_DAYS,
    HOLD_S_LONG,
    LAST_LOOK_MONTH,
    MONTHS,
    N_COINS,
    RefusalError,
    _example_coin_chunks,
    _example_funding,
    _fmt_k,
    _iter_parallel_days,
    _prepare_log,
)
from horizon.st1.searchdata import (
    DAY_MS,
    DAY_S,
    HOUR_S,
    LOOK,
    PREFIX_S,
    TOTAL_S,
    WARM_MS,
    Day,
    Part,
    PartClosedError,
    _concat_nonempty,
    days,
    days_from_chunks,
    part_files,
)
from horizon.st1.searchfunding import FundingError, load_funding_hashes, read_funding
from horizon.st1.searchjudge import (
    BLOCK_DAYS,
    CHANCE_SEED,
    DEFAULT_PATHS,
    LOOK_SPEC,
    Grid,
    Ledger,
    PartSpec,
    chance,
    mean,
    step_c,
)
from horizon.st1.searchreplay import ONE_HOUR_MS, Exit, Order, Rest, Tape, TapeShortError, hold, month_mu, rest
from horizon.st1.searchsignals import (
    COOLDOWN_S,
    IDEA8_STAND_IN,
    IDEAS,
    KIND_LAID,
    KIND_TOUCH,
    SIDE_BUY,
    Features,
    FundingHistory,
    OnHoldError,
    Signal,
    cross_coin,
    features,
    posting_valid,
    signals,
)

COIN_INDEX: dict[str, int] = {sym: idx for idx, sym in enumerate(COINS)}
MAIN_IDEAS: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7)
MAIN_IDEA_LABELS: tuple[str, ...] = tuple(str(i) for i in MAIN_IDEAS)
IDEA8_ALL_SOURCES: tuple[int, ...] = (5, 1, IDEA8_STAND_IN)

SIDE_BUY_SIGN = 1
SIDE_SELL_SIGN = -1
KIND_CODE_TOUCH = 0
KIND_CODE_LAID = 1

LOOK_BACK_MS = 60_000
WINDOW_AHEAD_DAYS = 5
MIN_FREE_BYTES = 1024 * 1024 * 1024
COUNTS_FILENAME = "counts.json"
EXAMPLE_PREFIX = "EXAMPLE "
EXAMPLE_TABLE_SEED = 68550

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_REFUSED = 2
EXIT_STOPPED = 75

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_COMMIT_RE = re.compile(r"[0-9a-f]{7,40}", re.ASCII)
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
_MONTH_RE = re.compile(r"(\d{4})-(0[1-9]|1[0-2])", re.ASCII)
_STOP_AT_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z", re.ASCII)
_STEP_A_HEADER_RE = re.compile(r"STEP A code ([a-z0-9]+) part LOOK 2023-02 to 2024-03", re.ASCII)
_A_PICK_MAIN_RE = re.compile(
    r"A-PICK ([1-7]) (?:(DROPPED)|k ([0-9]+(?:\.[0-9]+)?) next ([0-9]+(?:\.[0-9]+)?))",
    re.ASCII,
)
_A_PICK_8_RE = re.compile(
    r"A-PICK 8-([145]) (?:(DROPPED)|k ([0-9]+(?:\.[0-9]+)?))",
    re.ASCII,
)
_LEDGER_FILE_RE = re.compile(r"idea-[1-8]-set-[0-9]{2}\.parquet", re.ASCII)

_LEDGER_SCHEMA = pa.schema(
    [
        pa.field("coin", pa.string(), nullable=False),
        pa.field("side", pa.int8(), nullable=False),
        pa.field("s", pa.int64(), nullable=False),
        pa.field("kind", pa.string(), nullable=False),
        pa.field("rest_s", pa.int64(), nullable=False),
        pa.field("E", pa.float64(), nullable=False),
        pa.field("target", pa.float64(), nullable=False),
        pa.field("stop", pa.float64(), nullable=False),
        pa.field("F", pa.int64(), nullable=False),
        pa.field("mu", pa.float64(), nullable=False),
        pa.field("end_kind", pa.string(), nullable=False),
        pa.field("X", pa.float64(), nullable=False),
        pa.field("resting", pa.bool_(), nullable=False),
        pa.field("end_ms", pa.int64(), nullable=False),
        pa.field("ahead", pa.bool_(), nullable=True),
        pa.field("funding", pa.float64(), nullable=False),
        pa.field("result", pa.float64(), nullable=False),
        pa.field("no_rise_end_kind", pa.string(), nullable=False),
        pa.field("no_rise_X", pa.float64(), nullable=False),
        pa.field("no_rise_resting", pa.bool_(), nullable=False),
        pa.field("no_rise_end_ms", pa.int64(), nullable=False),
        pa.field("no_rise_ahead", pa.bool_(), nullable=True),
        pa.field("no_rise_funding", pa.float64(), nullable=False),
        pa.field("no_rise_result", pa.float64(), nullable=False),
    ]
)

_EMPTY_I64 = np.empty(0, dtype=np.int64)
_EMPTY_F64 = np.empty(0, dtype=np.float64)
_EMPTY_BOOL = np.empty(0, dtype=np.bool_)


class ReplayShortError(Exception):
    """Raised when `TapeShortError` persists after growing the window to the end of the part (exit 1)."""


@dataclass(frozen=True, slots=True)
class Picked:
    """Validated step A pick for one idea or idea 8 source."""

    idea: str
    k: float | None
    next_k: float | None
    dropped: bool


@dataclass(frozen=True, slots=True)
class Setting:
    """One setting to log, replay, store, and print in step B."""

    idea: int
    number: int
    k: float
    choice: tuple[Any, ...]
    name: str


@dataclass(frozen=True, slots=True)
class LookSignals:
    """Compact flat arrays holding everything step B needs for one setting."""

    s: np.ndarray
    coin: np.ndarray
    side: np.ndarray
    price: np.ndarray
    rest_s: np.ndarray
    target: np.ndarray
    stop: np.ndarray
    strength: np.ndarray
    kind: np.ndarray
    valid: np.ndarray
    take_back: np.ndarray


@dataclass(frozen=True, slots=True)
class Collected:
    """Result of the first side-by-side reading over ten coins."""

    signals: dict[tuple[int, int], LookSignals]
    hourly: np.ndarray
    stopped: bool = False


@dataclass(frozen=True, slots=True)
class OrderOutcome:
    """Outcome of resting one order and (if filled) holding it with and without the rise."""

    rest: Rest
    plain_exit: Exit | None
    no_rise_exit: Exit | None
    mu: float | None


@dataclass(frozen=True, slots=True)
class SettingCounts:
    """Per-setting signal and order counts stored in `counts.json`."""

    idea: int
    number: int
    k: float
    choice: tuple[Any, ...]
    name: str
    signals: int
    no_order: int
    skipped: int
    refused: int
    taken_back: int
    gap: int
    ran_out: int
    filled: int


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_ms(year: int, month: int, day: int = 1) -> int:
    delta = datetime(year, month, day, tzinfo=UTC) - _EPOCH_UTC
    return (delta.days * DAY_S + delta.seconds) * 1000


def _next_month(year: int, month: int) -> tuple[int, int]:
    if month == 12:
        return year + 1, 1
    return year, month + 1


def _fmt_choice_value(val: Any) -> str:
    if isinstance(val, float):
        return f"{val:g}"
    return str(val)


def _format_choice_name(names: Sequence[str], vals: Sequence[Any]) -> str:
    return " ".join(f"{cname}={_fmt_choice_value(val)}" for cname, val in zip(names, vals, strict=True))


def _check_look_part(part: Part) -> None:
    if part.name == "CHECK" or part.end_ms > LOOK.end_ms:
        raise PartClosedError(f"Part {part.name!r} ends after LOOK and is closed")
    if part.warm_ms < 0 or part.end_ms <= part.first_ms:
        raise RefusalError(f"Invalid Part bounds: {part!r}")
    if part.first_ms % DAY_MS != 0 or part.end_ms % DAY_MS != 0 or part.warm_ms % DAY_MS != 0:
        raise RefusalError(f"Part bounds must align to whole UTC days: {part!r}")


def _part_months(part: Part) -> tuple[tuple[str, int, int], ...]:
    """Return `(label, start_ms, end_ms)` for every UTC calendar month lying whole inside `part`."""
    _check_look_part(part)
    first_dt = datetime.fromtimestamp(part.first_ms // 1000, tz=UTC)
    end_dt = datetime.fromtimestamp(part.end_ms // 1000, tz=UTC)
    year, month = first_dt.year, first_dt.month
    if _utc_ms(year, month, 1) < part.first_ms:
        year, month = _next_month(year, month)
    out: list[tuple[str, int, int]] = []
    while (year, month) <= (end_dt.year, end_dt.month):
        ny, nm = _next_month(year, month)
        m_start = _utc_ms(year, month, 1)
        m_end = _utc_ms(ny, nm, 1)
        if m_start >= part.first_ms and m_end <= part.end_ms:
            out.append((f"{year:04d}-{month:02d}", m_start, m_end))
        year, month = ny, nm
    return tuple(out)


def _part_spec(part: Part) -> PartSpec:
    months = _part_months(part)
    n_days = (part.end_ms - part.first_ms) // DAY_MS
    if part.first_ms == LOOK.first_ms and part.end_ms == LOOK.end_ms and len(months) == LOOK_SPEC.n_months:
        return LOOK_SPEC
    return PartSpec(name=part.name, n_days=n_days, n_months=max(1, len(months)))


def _module_sha256s() -> dict[str, str]:
    """Compute sha256 digests for the step A modules plus `searchreplay`, `searchjudge`, and `searchlook`."""
    hashes = searchcount._module_sha256s()
    extra = {
        "searchreplay": searchreplay,
        "searchjudge": searchjudge,
        "searchlook": sys.modules[__name__],
    }
    for name, mod in extra.items():
        mod_file = getattr(mod, "__file__", None)
        if mod_file is None:
            raise RefusalError(f"Cannot locate source file for module {name}")
        path = Path(mod_file)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise RefusalError(f"{path}: cannot read module source for sha256: {exc}") from exc
        hashes[name] = hashlib.sha256(data).hexdigest()
    return hashes


def _validate_sha256(value: str, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise RefusalError(f"Invalid {label} (expected 64 lowercase hex chars)")
    return value


def _validate_commit(code_commit: str) -> str:
    if not isinstance(code_commit, str) or _COMMIT_RE.fullmatch(code_commit) is None:
        raise RefusalError("Invalid --code-commit value (expected 7..40 lowercase hex chars)")
    return code_commit


def _parse_stop_at(value: str | None) -> datetime | None:
    if value is None:
        return None
    match = _STOP_AT_RE.fullmatch(value)
    if match is None:
        raise RefusalError("Invalid --stop-at value (expected YYYY-MM-DDTHH:MM:SSZ)")
    year, month, day, hour, minute, second = (int(g) for g in match.groups())
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    except ValueError as exc:
        raise RefusalError(f"Invalid --stop-at timestamp: {exc}") from exc


def _partial_dir_for(out_dir: Path) -> Path:
    if not out_dir.name or out_dir.name in (".", ".."):
        raise RefusalError(f"{out_dir}: invalid output directory name")
    return out_dir.with_name(f"{out_dir.name}.partial")


def _check_out_dir_fresh(out_dir: Path, *, forbidden_dirs: Sequence[Path] = ()) -> Path:
    if out_dir.is_symlink() or out_dir.exists():
        raise RefusalError(f"{out_dir}: output directory already exists")
    partial_dir = _partial_dir_for(out_dir)
    if partial_dir.is_symlink() or partial_dir.exists():
        raise RefusalError(f"{partial_dir}: partial directory already exists")
    if not out_dir.parent.is_dir():
        raise RefusalError(f"{out_dir.parent}: output parent directory does not exist")
    resolved_out = out_dir.resolve()
    resolved_partial = partial_dir.resolve()
    for folder in forbidden_dirs:
        resolved_dir = folder.resolve()
        if resolved_out.is_relative_to(resolved_dir):
            raise RefusalError(f"{out_dir}: output directory must not lie inside {folder}")
        if resolved_partial.is_relative_to(resolved_dir):
            raise RefusalError(f"{partial_dir}: partial directory must not lie inside {folder}")
    return partial_dir


def _expected_next_k(ks: tuple[float, ...], k_val: float) -> float:
    idx = ks.index(k_val)
    return ks[idx - 1] if idx > 0 else ks[1]


def _match_threshold(raw: str, ks: tuple[float, ...]) -> float | None:
    val = float(raw)
    if not math.isfinite(val):
        return None
    for opt in ks:
        if val == opt:
            return opt
    return None


def read_picks(path: Path, sha256: str, *, example: bool = False) -> dict[str, Picked]:
    """Read and validate the stored step A output file by exact sha256 and pick grammar."""
    expected_sha = _validate_sha256(sha256, "picks sha256")
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise RefusalError(f"{p}: picks file is missing or not a regular file")
    try:
        raw_bytes = p.read_bytes()
    except OSError as exc:
        raise RefusalError(f"{p}: cannot read picks file: {exc}") from exc

    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha:
        raise RefusalError(f"{p}: picks sha256 mismatch")

    try:
        text = raw_bytes.decode("ascii")
    except UnicodeDecodeError as exc:
        raise RefusalError(f"{p}: picks file must be ASCII") from exc
    if "\r" in text:
        raise RefusalError(f"{p}: picks file must use LF line endings")

    raw_lines = text.splitlines()
    if not raw_lines:
        raise RefusalError(f"{p}: picks file is empty")

    lines: list[str] = []
    if example:
        for line_no, raw_line in enumerate(raw_lines, start=1):
            if not raw_line.startswith(EXAMPLE_PREFIX):
                raise RefusalError(f"{p}:{line_no}: missing EXAMPLE prefix")
            lines.append(raw_line[len(EXAMPLE_PREFIX) :])
    else:
        lines = raw_lines

    header_match = _STEP_A_HEADER_RE.fullmatch(lines[0])
    if header_match is None:
        raise RefusalError(f"{p}:1: invalid step A header line")
    commit = header_match.group(1)
    if example:
        if commit != EXAMPLE_COMMIT and _COMMIT_RE.fullmatch(commit) is None:
            raise RefusalError(f"{p}:1: invalid example commit in header")
    else:
        if _COMMIT_RE.fullmatch(commit) is None:
            raise RefusalError(f"{p}:1: invalid commit in header")

    if lines[-1] != "STEP_A_DONE 0":
        raise RefusalError(f"{p}: invalid step A closing line")

    picks: dict[str, Picked] = {}
    for line_no, line in enumerate(lines[1:-1], start=2):
        if not line.startswith("A-PICK "):
            continue
        m_main = _A_PICK_MAIN_RE.fullmatch(line)
        if m_main is not None:
            idea_label = m_main.group(1)
            if idea_label in picks:
                raise RefusalError(f"{p}:{line_no}: duplicate pick for idea {idea_label}")
            if m_main.group(2) == "DROPPED":
                picks[idea_label] = Picked(idea=idea_label, k=None, next_k=None, dropped=True)
                continue
            ks = IDEAS[int(idea_label)].thresholds
            k_val = _match_threshold(m_main.group(3), ks)
            if k_val is None:
                raise RefusalError(f"{p}:{line_no}: invalid k for idea {idea_label}")
            next_val = _match_threshold(m_main.group(4), ks)
            expected_next = _expected_next_k(ks, k_val)
            if next_val is None or next_val != expected_next:
                raise RefusalError(f"{p}:{line_no}: invalid next k for idea {idea_label}")
            picks[idea_label] = Picked(idea=idea_label, k=k_val, next_k=next_val, dropped=False)
            continue

        m_eight = _A_PICK_8_RE.fullmatch(line)
        if m_eight is not None:
            src_label = m_eight.group(1)
            idea_label = f"8-{src_label}"
            if idea_label in picks:
                raise RefusalError(f"{p}:{line_no}: duplicate pick for idea {idea_label}")
            if m_eight.group(2) == "DROPPED":
                picks[idea_label] = Picked(idea=idea_label, k=None, next_k=None, dropped=True)
                continue
            ks = IDEAS[int(src_label)].thresholds
            k_val = _match_threshold(m_eight.group(3), ks)
            if k_val is None:
                raise RefusalError(f"{p}:{line_no}: invalid k for idea {idea_label}")
            picks[idea_label] = Picked(idea=idea_label, k=k_val, next_k=None, dropped=False)
            continue

        raise RefusalError(f"{p}:{line_no}: malformed A-PICK line")

    for idea_label in MAIN_IDEA_LABELS:
        if idea_label not in picks:
            raise RefusalError(f"{p}: missing pick for idea {idea_label}")
    for src_label in ("5", "1"):
        key = f"8-{src_label}"
        if key not in picks:
            raise RefusalError(f"{p}: missing pick for idea {key}")

    stand_in_key = f"8-{IDEA8_STAND_IN}"
    if picks["8-1"].dropped:
        if stand_in_key not in picks:
            raise RefusalError(f"{p}: missing pick for idea {stand_in_key} after 8-1 dropped")
    elif stand_in_key in picks:
        raise RefusalError(f"{p}: {stand_in_key} present while 8-1 has not dropped")

    for src_label in ("5", "1", str(IDEA8_STAND_IN)):
        key = f"8-{src_label}"
        if key not in picks:
            continue
        src_pick = picks[src_label]
        eight_pick = picks[key]
        if not eight_pick.dropped:
            if src_pick.dropped:
                raise RefusalError(f"{p}: {key} picked while source idea {src_label} dropped")
            if eight_pick.k != src_pick.k:
                raise RefusalError(f"{p}: {key} k does not match source idea {src_label}")

    return picks


def settings(picks: Mapping[str, Picked]) -> tuple[Setting, ...]:
    """Expand validated step A picks into ordered `Setting` objects using `Grid.from_idea`."""
    out: list[Setting] = []
    for idea_no in MAIN_IDEAS:
        p = picks.get(str(idea_no))
        if p is None or p.dropped:
            continue
        if p.k is None or p.next_k is None:
            raise RefusalError(f"Idea {idea_no} pick is missing k or next_k")
        idea_obj = IDEAS[idea_no]
        grid = Grid.from_idea(idea_no)
        k_vals = (p.k, p.next_k)
        c_names = [cname for cname, _vals in idea_obj.choices]
        c_axes = [vals for _cname, vals in idea_obj.choices]
        for coords in grid.all_settings():
            num = grid.number(coords)
            k_val = k_vals[coords[0]]
            choice = tuple(c_axes[i][coords[i + 1]] for i in range(len(c_axes)))
            name = _format_choice_name(c_names, choice)
            out.append(Setting(idea=idea_no, number=num, k=k_val, choice=choice, name=name))

    src_order: list[tuple[int, float]] = []
    p85 = picks.get("8-5")
    if p85 is not None and not p85.dropped:
        if p85.k is None:
            raise RefusalError("Idea 8-5 pick is missing k")
        src_order.append((5, p85.k))
    p81 = picks.get("8-1")
    stand_in_key = f"8-{IDEA8_STAND_IN}"
    p8s = picks.get(stand_in_key)
    if p81 is not None and not p81.dropped:
        if p81.k is None:
            raise RefusalError("Idea 8-1 pick is missing k")
        src_order.append((1, p81.k))
    elif p8s is not None and not p8s.dropped:
        if p8s.k is None:
            raise RefusalError(f"Idea {stand_in_key} pick is missing k")
        src_order.append((IDEA8_STAND_IN, p8s.k))

    if src_order:
        grid8 = Grid.from_idea(8, sources=len(src_order))
        targets = IDEAS[8].choices[1][1]
        stops = IDEAS[8].choices[2][1]
        c_names8 = ("source", "target", "stop")
        for coords in grid8.all_settings():
            num = grid8.number(coords)
            src_no, src_k = src_order[coords[0]]
            target_bp = targets[coords[1]]
            stop_bp = stops[coords[2]]
            choice8 = (src_no, target_bp, stop_bp)
            name8 = _format_choice_name(c_names8, choice8)
            out.append(Setting(idea=8, number=num, k=src_k, choice=choice8, name=name8))

    if not out:
        raise RefusalError("No ideas left after step A picks")
    return tuple(out)


def _log_settings(
    settings_list: Sequence[Setting],
    log_path: Path,
    seq: int,
    code_commit: str,
    part_name: str,
    module_hashes: Mapping[str, str],
    picks_sha256: str,
) -> int:
    for st in settings_list:
        event: dict[str, Any] = {
            "event": "look",
            "number": seq,
            "time": _utc_now().isoformat(),
            "commit": code_commit,
            "code_sha256": dict(module_hashes),
            "idea": st.idea,
            "setting": st.number,
            "k": st.k,
            "choice": list(st.choice),
            "part": part_name,
            "picks_sha256": picks_sha256,
            "mark": "B",
        }
        append_jsonl_event(log_path, event)
        seq += 1
    return seq


def _log_stopped(
    log_path: Path,
    seq: int,
    code_commit: str,
    part_name: str,
    module_hashes: Mapping[str, str],
    picks_sha256: str,
) -> int:
    event: dict[str, Any] = {
        "event": "stopped",
        "number": seq,
        "time": _utc_now().isoformat(),
        "commit": code_commit,
        "code_sha256": dict(module_hashes),
        "part": part_name,
        "picks_sha256": picks_sha256,
    }
    append_jsonl_event(log_path, event)
    return seq + 1


def empty_look_signals() -> LookSignals:
    """Return an empty `LookSignals` with canonical dtypes."""
    return LookSignals(
        s=_EMPTY_I64.copy(),
        coin=np.empty(0, dtype=np.int8),
        side=np.empty(0, dtype=np.int8),
        price=_EMPTY_F64.copy(),
        rest_s=_EMPTY_I64.copy(),
        target=_EMPTY_F64.copy(),
        stop=_EMPTY_F64.copy(),
        strength=_EMPTY_F64.copy(),
        kind=np.empty(0, dtype=np.int8),
        valid=_EMPTY_BOOL.copy(),
        take_back=_EMPTY_F64.copy(),
    )


class _LookSignalBuffer:
    """Growable typed buffers for one setting during the first reading."""

    __slots__ = (
        "s",
        "coin",
        "side",
        "price",
        "rest_s",
        "target",
        "stop",
        "strength",
        "kind",
        "valid",
        "take_back",
    )

    def __init__(self) -> None:
        self.s = array.array("q")
        self.coin = array.array("b")
        self.side = array.array("b")
        self.price = array.array("d")
        self.rest_s = array.array("q")
        self.target = array.array("d")
        self.stop = array.array("d")
        self.strength = array.array("d")
        self.kind = array.array("b")
        self.valid = array.array("B")
        self.take_back = array.array("d")

    def append(
        self,
        sig: Signal,
        coin_idx: int,
        is_valid: bool,
        take_back: float,
    ) -> None:
        self.s.append(sig.s)
        self.coin.append(coin_idx)
        self.side.append(SIDE_BUY_SIGN if sig.side == SIDE_BUY else SIDE_SELL_SIGN)
        self.price.append(sig.price)
        self.rest_s.append(sig.rest_s)
        self.target.append(sig.target)
        self.stop.append(sig.stop)
        self.strength.append(sig.strength)
        if sig.kind == KIND_TOUCH:
            self.kind.append(KIND_CODE_TOUCH)
        elif sig.kind == KIND_LAID:
            self.kind.append(KIND_CODE_LAID)
        else:
            raise ValueError(f"Unknown signal kind: {sig.kind!r}")
        self.valid.append(1 if is_valid else 0)
        self.take_back.append(take_back)

    def freeze(self) -> LookSignals:
        if not self.s:
            return empty_look_signals()
        return LookSignals(
            s=np.frombuffer(self.s, dtype=np.int64).copy(),
            coin=np.frombuffer(self.coin, dtype=np.int8).copy(),
            side=np.frombuffer(self.side, dtype=np.int8).copy(),
            price=np.frombuffer(self.price, dtype=np.float64).copy(),
            rest_s=np.frombuffer(self.rest_s, dtype=np.int64).copy(),
            target=np.frombuffer(self.target, dtype=np.float64).copy(),
            stop=np.frombuffer(self.stop, dtype=np.float64).copy(),
            strength=np.frombuffer(self.strength, dtype=np.float64).copy(),
            kind=np.frombuffer(self.kind, dtype=np.int8).copy(),
            valid=np.frombuffer(self.valid, dtype=np.bool_).copy(),
            take_back=np.frombuffer(self.take_back, dtype=np.float64).copy(),
        )


def _take_back_for_signal(setting: Setting, sig: Signal, feats: Features) -> float:
    uses_take_back = setting.idea == 5 or (setting.idea == 8 and setting.choice[0] == 5)
    if not uses_take_back:
        return math.nan
    offset = sig.s - feats.start_s + COOLDOWN_S
    if offset < COOLDOWN_S or offset >= len(feats.win3600_hi):
        raise ValueError(f"Signal offset {offset} out of range for s={sig.s}")
    val = float(feats.win3600_hi[offset] if sig.side == SIDE_BUY else feats.win3600_lo[offset])
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"Missing take-back level at s={sig.s} for idea {setting.idea}")
    return val


def collect_from_iterators(
    day_iters: Sequence[Iterator[Day]],
    fundings: Sequence[FundingHistory],
    settings_list: Sequence[Setting],
    part: Part,
    *,
    stop_at: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Collected:
    """First reading over ten coin `Day` iterators: collect signals and hourly prices."""
    _check_look_part(part)
    if len(fundings) != N_COINS:
        raise ValueError(f"Expected {N_COINS} funding histories, got {len(fundings)}")

    first_s = part.first_ms // 1000
    end_s = part.end_ms // 1000
    sig_end_s = end_s - HOLD_S_LONG
    n_hours = (end_s - first_s) // HOUR_S
    hourly = np.full((N_COINS, n_hours + 1), np.nan, dtype=np.float64)
    buffers: dict[tuple[int, int], _LookSignalBuffer] = {
        (st.idea, st.number): _LookSignalBuffer() for st in settings_list
    }
    now_fn = _utc_now if clock is None else clock

    for cur_days in _iter_parallel_days(day_iters):
        day_start_s = cur_days[0].start_s
        if day_start_s < first_s:
            if stop_at is not None and now_fn() >= stop_at:
                return Collected(signals={}, hourly=hourly, stopped=True)
            continue
        if day_start_s >= end_s:
            break

        day_hr_base = (day_start_s - first_s) // HOUR_S
        is_last_day = day_start_s + DAY_S == end_s
        for coin_idx, day in enumerate(cur_days):
            for hr in range(24):
                hourly[coin_idx, day_hr_base + hr] = float(day.last_price[PREFIX_S + hr * HOUR_S - 1])
            if is_last_day:
                hourly[coin_idx, n_hours] = float(day.last_price[TOTAL_S - 1])

        if day_start_s < sig_end_s:
            day_feats = [features(d) for d in cur_days]
            xc = cross_coin(list(zip(cur_days, day_feats, strict=True)))
            for coin_idx, (day, feats) in enumerate(zip(cur_days, day_feats, strict=True)):
                funding = fundings[coin_idx]
                valid_cache: dict[int, bool] = {}
                for st in settings_list:
                    if st.idea == 7:
                        others: Any = funding
                    elif st.idea in (1, 2) or (st.idea == 8 and st.choice[0] == 1):
                        others = xc
                    else:
                        others = None
                    sigs = signals(day, st.idea, st.k, st.choice, others=others, feats=feats)
                    if not sigs:
                        continue
                    buf = buffers[(st.idea, st.number)]
                    for sig in sigs:
                        sec = sig.s
                        if sec < first_s or sec >= sig_end_s:
                            continue
                        is_valid = valid_cache.get(sec)
                        if is_valid is None:
                            is_valid = posting_valid(day, sec)
                            valid_cache[sec] = is_valid
                        tb = _take_back_for_signal(st, sig, feats)
                        buf.append(sig, coin_idx, is_valid, tb)

        if stop_at is not None and now_fn() >= stop_at:
            return Collected(signals={}, hourly=hourly, stopped=True)

    return Collected(
        signals={key: buf.freeze() for key, buf in buffers.items()},
        hourly=hourly,
        stopped=False,
    )


def collect(
    data_dir: Path,
    fundings: Sequence[FundingHistory],
    settings_list: Sequence[Setting],
    part: Part,
    *,
    stop_at: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Collected:
    """First reading over ten coins from reduced Parquet files for `part`."""
    _check_look_part(part)
    day_iters = [days(data_dir / symbol, symbol, part) for symbol in COINS]
    return collect_from_iterators(
        day_iters,
        fundings,
        settings_list,
        part,
        stop_at=stop_at,
        clock=clock,
    )


def month_mus(hourly: np.ndarray, part: Part) -> np.ndarray:
    """Compute average hourly move per ms (`[coin, month]`) for each whole month in `part`.

    If `part` holds no whole calendar month (such as `example`), computes the same mean move over
    the part's own hours and returns shape `[coin, 1]`.
    """
    _check_look_part(part)
    arr = np.asarray(hourly, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"hourly must be 2D [coin, hour], got shape {arr.shape}")
    first_s = part.first_ms // 1000
    end_s = part.end_ms // 1000
    expected_len = (end_s - first_s) // HOUR_S + 1
    if arr.shape[1] != expected_len:
        raise ValueError(f"hourly has {arr.shape[1]} entries, expected {expected_len} for part {part.name!r}")

    n_coins = arr.shape[0]
    whole_months = _part_months(part)
    if whole_months:
        out = np.empty((n_coins, len(whole_months)), dtype=np.float64)
        for m_idx, (_label, m_start_ms, m_end_ms) in enumerate(whole_months):
            i0 = (m_start_ms - part.first_ms) // (HOUR_S * 1000)
            i1 = (m_end_ms - part.first_ms) // (HOUR_S * 1000)
            for coin_idx in range(n_coins):
                out[coin_idx, m_idx] = month_mu(arr[coin_idx, i0 : i1 + 1])
        return out

    # Fallback solely for parts containing no whole calendar month (e.g. example).
    if arr.shape[1] < 2:
        raise ValueError(f"hourly must contain at least 2 hours for part {part.name!r}")
    out = np.empty((n_coins, 1), dtype=np.float64)
    for coin_idx in range(n_coins):
        vals = arr[coin_idx]
        if not bool(np.all(np.isfinite(vals))) or not bool(np.all(vals > 0.0)):
            raise ValueError(f"hourly prices must all be finite and strictly positive for coin index {coin_idx}")
        moves = vals[1:] / vals[:-1] - 1.0
        out[coin_idx, 0] = float(np.mean(moves) / float(ONE_HOUR_MS))
    return out


class Window:
    """Rolling per-coin trade window for the second reading.

    For day `d`, holds trades from 60 seconds before `d` through the end of the fourth day after `d`
    (never past `part_end_ms`). Rebuilds the `Tape` view once per day advance and on each `grow()`.
    """

    def __init__(
        self,
        chunks: Iterable[ChunkArrays],
        *,
        symbol: str,
        first_ms: int,
        part_end_ms: int,
    ) -> None:
        if part_end_ms > LOOK.end_ms:
            raise PartClosedError(f"Window end {part_end_ms} exceeds LOOK.end_ms")
        if part_end_ms <= first_ms:
            raise ValueError(f"Invalid Window bounds [{first_ms}, {part_end_ms}) for {symbol}")
        self._symbol = symbol
        self._first_ms = int(first_ms)
        self._part_end_ms = int(part_end_ms)
        self._reader = searchdata._DayTradeReader(chunks)
        self._rt: np.ndarray = _EMPTY_I64
        self._price: np.ndarray = _EMPTY_F64
        self._bc: np.ndarray = _EMPTY_BOOL
        self._gap: np.ndarray = _EMPTY_BOOL
        self._loaded_end_ms = -1
        self._tape: Tape | None = None

    @classmethod
    def from_files(cls, folder: Path, symbol: str, part: Part) -> "Window":
        """Open a `Window` over `part_files` with one day of look-back."""
        _check_look_part(part)
        read_part = Part(name=part.name, first_ms=part.first_ms, end_ms=part.end_ms, warm_ms=DAY_MS)
        paths = part_files(folder, symbol, read_part)
        return cls(
            iter_rows(paths, symbol=symbol),
            symbol=symbol,
            first_ms=part.first_ms,
            part_end_ms=part.end_ms,
        )

    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def loaded_end_ms(self) -> int:
        return self._loaded_end_ms

    @property
    def part_end_ms(self) -> int:
        return self._part_end_ms

    @property
    def tape(self) -> Tape:
        if self._tape is None:
            raise RuntimeError(f"Window for {self._symbol} has not been advanced to a day")
        return self._tape

    def _rebuild_tape(self) -> Tape:
        self._tape = Tape(
            rt=self._rt,
            price=self._price,
            buyer_crossed=self._bc,
            gap=self._gap,
            loaded_end_ms=self._loaded_end_ms,
            part_end_ms=self._part_end_ms,
        )
        return self._tape

    def _load_through(self, target_end_ms: int) -> None:
        if target_end_ms <= self._loaded_end_ms:
            return
        new_rt, new_price, _new_qty, new_maker, new_gap = self._reader.read_before(target_end_ms)
        if len(new_rt) > 0:
            new_bc = ~new_maker
            self._rt = _concat_nonempty(self._rt, new_rt)
            self._price = _concat_nonempty(self._price, new_price)
            self._bc = _concat_nonempty(self._bc, new_bc)
            self._gap = _concat_nonempty(self._gap, new_gap)
        self._loaded_end_ms = target_end_ms

    def advance_to(self, day_start_ms: int) -> Tape:
        """Slide the window to cover `[day_start_ms - 60 s, min(day_start_ms + 5 d, part_end_ms))`."""
        if day_start_ms < self._first_ms or day_start_ms >= self._part_end_ms:
            raise ValueError(f"day_start_ms {day_start_ms} outside [{self._first_ms}, {self._part_end_ms})")
        keep_from_ms = day_start_ms - LOOK_BACK_MS
        target_end_ms = min(day_start_ms + WINDOW_AHEAD_DAYS * DAY_MS, self._part_end_ms)

        if self._loaded_end_ms < keep_from_ms:
            cur_ms = (
                self._loaded_end_ms if self._loaded_end_ms >= 0 else max(0, min(self._first_ms - WARM_MS, keep_from_ms))
            )
            while cur_ms < keep_from_ms:
                step_end = min(cur_ms + DAY_MS, keep_from_ms)
                self._reader.read_before(step_end)
                cur_ms = step_end
            self._rt = _EMPTY_I64
            self._price = _EMPTY_F64
            self._bc = _EMPTY_BOOL
            self._gap = _EMPTY_BOOL
            self._loaded_end_ms = keep_from_ms
        elif len(self._rt) > 0:
            cut = int(np.searchsorted(self._rt, keep_from_ms, side="left"))
            if cut > 0:
                self._rt = self._rt[cut:].copy()
                self._price = self._price[cut:].copy()
                self._bc = self._bc[cut:].copy()
                self._gap = self._gap[cut:].copy()

        self._load_through(target_end_ms)
        return self._rebuild_tape()

    def grow(self) -> bool:
        """Extend the window by one day, clamped to `part_end_ms`. Returns False if already at part end."""
        if self._loaded_end_ms >= self._part_end_ms:
            return False
        target_end_ms = min(self._loaded_end_ms + DAY_MS, self._part_end_ms)
        self._load_through(target_end_ms)
        self._rebuild_tape()
        return True


def _mu_for_fill(
    mus: np.ndarray,
    whole_months: tuple[tuple[str, int, int], ...],
    month_starts_ms: np.ndarray,
    coin_idx: int,
    fill_ms: int,
) -> float:
    if not whole_months:
        return float(mus[coin_idx, 0])
    m_idx = int(np.searchsorted(month_starts_ms, fill_ms, side="right")) - 1
    if m_idx < 0 or m_idx >= len(whole_months) or fill_ms >= whole_months[m_idx][2]:
        raise ValueError(f"Fill time {fill_ms} falls outside whole months of part")
    return float(mus[coin_idx, m_idx])


def _replay_one_order(
    win: Window,
    funding: FundingHistory,
    mus: np.ndarray,
    whole_months: tuple[tuple[str, int, int], ...],
    month_starts_ms: np.ndarray,
    coin_idx: int,
    order: Order,
) -> OrderOutcome:
    while True:
        try:
            res = rest(win.tape, order)
            if res.kind == "filled":
                plain_ex = hold(win.tape, order, res, funding)
                mu_val = _mu_for_fill(mus, whole_months, month_starts_ms, coin_idx, res.end_ms)
                nr_ex = hold(win.tape, order, res, funding, mu=mu_val)
                return OrderOutcome(rest=res, plain_exit=plain_ex, no_rise_exit=nr_ex, mu=mu_val)
            return OrderOutcome(rest=res, plain_exit=None, no_rise_exit=None, mu=None)
        except TapeShortError as exc:
            if not win.grow():
                raise ReplayShortError(f"coin {win.symbol} s {order.s}: {exc}") from exc


def _validate_look_signals(sig: LookSignals) -> int:
    n = len(sig.s)
    for name, arr in (
        ("coin", sig.coin),
        ("side", sig.side),
        ("price", sig.price),
        ("rest_s", sig.rest_s),
        ("target", sig.target),
        ("stop", sig.stop),
        ("strength", sig.strength),
        ("kind", sig.kind),
        ("valid", sig.valid),
        ("take_back", sig.take_back),
    ):
        if len(arr) != n:
            raise ValueError(f"LookSignals field {name} length mismatch: {len(arr)} != {n}")
    if n == 0:
        return 0
    if sig.valid.dtype != np.bool_:
        raise ValueError(f"LookSignals valid dtype must be bool, got {sig.valid.dtype}")
    if np.any((sig.coin < 0) | (sig.coin >= N_COINS)):
        raise ValueError(f"LookSignals coin index outside [0, {N_COINS})")
    if np.any((sig.side != SIDE_BUY_SIGN) & (sig.side != SIDE_SELL_SIGN)):
        raise ValueError("LookSignals side must be 1 or -1")
    if np.any((sig.kind != KIND_CODE_TOUCH) & (sig.kind != KIND_CODE_LAID)):
        raise ValueError("LookSignals kind code must be 0 or 1")
    if not np.all(np.isfinite(sig.strength)):
        raise ValueError("LookSignals strength must be finite")
    return n


class _LedgerRows:
    """Mutable column lists for one setting's filled trades."""

    __slots__ = (
        "coin",
        "side",
        "s",
        "kind",
        "rest_s",
        "E",
        "target",
        "stop",
        "F",
        "mu",
        "end_kind",
        "X",
        "resting",
        "end_ms",
        "ahead",
        "funding",
        "result",
        "no_rise_end_kind",
        "no_rise_X",
        "no_rise_resting",
        "no_rise_end_ms",
        "no_rise_ahead",
        "no_rise_funding",
        "no_rise_result",
    )

    def __init__(self) -> None:
        self.coin: list[str] = []
        self.side: list[int] = []
        self.s: list[int] = []
        self.kind: list[str] = []
        self.rest_s: list[int] = []
        self.E: list[float] = []
        self.target: list[float] = []
        self.stop: list[float] = []
        self.F: list[int] = []
        self.mu: list[float] = []
        self.end_kind: list[str] = []
        self.X: list[float] = []
        self.resting: list[bool] = []
        self.end_ms: list[int] = []
        self.ahead: list[bool | None] = []
        self.funding: list[float] = []
        self.result: list[float] = []
        self.no_rise_end_kind: list[str] = []
        self.no_rise_X: list[float] = []
        self.no_rise_resting: list[bool] = []
        self.no_rise_end_ms: list[int] = []
        self.no_rise_ahead: list[bool | None] = []
        self.no_rise_funding: list[float] = []
        self.no_rise_result: list[float] = []

    def append(
        self,
        coin_idx: int,
        kind_code: int,
        order: Order,
        outcome: OrderOutcome,
    ) -> None:
        assert outcome.plain_exit is not None
        assert outcome.no_rise_exit is not None
        assert outcome.mu is not None
        pe = outcome.plain_exit
        ne = outcome.no_rise_exit
        self.coin.append(COINS[coin_idx])
        self.side.append(SIDE_BUY_SIGN if order.is_buy else SIDE_SELL_SIGN)
        self.s.append(order.s)
        self.kind.append(KIND_TOUCH if kind_code == KIND_CODE_TOUCH else KIND_LAID)
        self.rest_s.append(order.rest_s)
        self.E.append(order.price)
        self.target.append(order.target)
        self.stop.append(order.stop)
        self.F.append(outcome.rest.end_ms)
        self.mu.append(outcome.mu)
        self.end_kind.append(pe.kind)
        self.X.append(pe.price)
        self.resting.append(pe.resting)
        self.end_ms.append(pe.end_ms)
        self.ahead.append(pe.ahead)
        self.funding.append(pe.funding_bp)
        self.result.append(pe.result_bp)
        self.no_rise_end_kind.append(ne.kind)
        self.no_rise_X.append(ne.price)
        self.no_rise_resting.append(ne.resting)
        self.no_rise_end_ms.append(ne.end_ms)
        self.no_rise_ahead.append(ne.ahead)
        self.no_rise_funding.append(ne.funding_bp)
        self.no_rise_result.append(ne.result_bp)

    def to_table(self, mu_source: str) -> pa.Table:
        schema = _LEDGER_SCHEMA.with_metadata({b"mu_source": mu_source.encode("ascii")})
        n = len(self.F)
        if n == 0:
            cols = [pa.array([], type=field.type) for field in _LEDGER_SCHEMA]
            return pa.Table.from_arrays(cols, schema=schema)

        order = sorted(range(n), key=lambda i: (self.F[i], self.s[i], self.coin[i], -self.side[i]))
        data: dict[str, Any] = {
            "coin": [self.coin[i] for i in order],
            "side": [self.side[i] for i in order],
            "s": [self.s[i] for i in order],
            "kind": [self.kind[i] for i in order],
            "rest_s": [self.rest_s[i] for i in order],
            "E": [self.E[i] for i in order],
            "target": [self.target[i] for i in order],
            "stop": [self.stop[i] for i in order],
            "F": [self.F[i] for i in order],
            "mu": [self.mu[i] for i in order],
            "end_kind": [self.end_kind[i] for i in order],
            "X": [self.X[i] for i in order],
            "resting": [self.resting[i] for i in order],
            "end_ms": [self.end_ms[i] for i in order],
            "ahead": [self.ahead[i] for i in order],
            "funding": [self.funding[i] for i in order],
            "result": [self.result[i] for i in order],
            "no_rise_end_kind": [self.no_rise_end_kind[i] for i in order],
            "no_rise_X": [self.no_rise_X[i] for i in order],
            "no_rise_resting": [self.no_rise_resting[i] for i in order],
            "no_rise_end_ms": [self.no_rise_end_ms[i] for i in order],
            "no_rise_ahead": [self.no_rise_ahead[i] for i in order],
            "no_rise_funding": [self.no_rise_funding[i] for i in order],
            "no_rise_result": [self.no_rise_result[i] for i in order],
        }
        return pa.table(data, schema=schema)


def _mu_source_label(part: Part) -> str:
    return "whole_months" if _part_months(part) else part.name


def run_accounts(
    settings_list: Sequence[Setting],
    signal_map: Mapping[tuple[int, int], LookSignals],
    part: Part,
    *,
    windows: Sequence[Window] | None = None,
    fundings: Sequence[FundingHistory] | None = None,
    mus: np.ndarray | None = None,
    run_order: Callable[[int, Order], OrderOutcome] | None = None,
    stop_at: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
) -> tuple[dict[tuple[int, int], SettingCounts], dict[tuple[int, int], pa.Table], bool]:
    """Run each setting's own account over all days of `part`, caching identical orders within one day."""
    _check_look_part(part)
    first_s = part.first_ms // 1000
    end_s = part.end_ms // 1000
    n_days = (part.end_ms - part.first_ms) // DAY_MS
    whole_months = _part_months(part)
    month_starts_ms = np.array([m[1] for m in whole_months], dtype=np.int64)
    mu_source = "whole_months" if whole_months else part.name
    now_fn = _utc_now if clock is None else clock

    if run_order is None:
        if windows is None or fundings is None or mus is None:
            raise ValueError("windows, fundings, and mus are required when run_order is None")
        if len(windows) != N_COINS or len(fundings) != N_COINS:
            raise ValueError(f"Expected {N_COINS} windows and fundings")
        expected_cols = len(whole_months) if whole_months else 1
        if mus.shape != (N_COINS, expected_cols):
            raise ValueError(f"mus shape {mus.shape} does not match expected ({N_COINS}, {expected_cols})")

    sorted_data: dict[tuple[int, int], tuple[np.ndarray, LookSignals, int]] = {}
    for st in settings_list:
        key = (st.idea, st.number)
        if key not in signal_map:
            raise ValueError(f"Missing signals for setting {key}")
        sig = signal_map[key]
        n = _validate_look_signals(sig)
        if n == 0:
            sorted_data[key] = (_EMPTY_I64, sig, 0)
            continue
        perm = np.lexsort((sig.side < 0, sig.coin, -sig.strength, sig.s))
        s_sorted = sig.s[perm]
        if int(s_sorted[0]) < first_s or int(s_sorted[-1]) >= end_s:
            raise ValueError(f"Signal second outside part {part.name!r} for setting {key}")
        ordered = LookSignals(
            s=s_sorted,
            coin=sig.coin[perm],
            side=sig.side[perm],
            price=sig.price[perm],
            rest_s=sig.rest_s[perm],
            target=sig.target[perm],
            stop=sig.stop[perm],
            strength=sig.strength[perm],
            kind=sig.kind[perm],
            valid=sig.valid[perm],
            take_back=sig.take_back[perm],
        )
        sorted_data[key] = (s_sorted, ordered, n)

    # Per-setting mutable account state.
    busy_until_ms: dict[tuple[int, int], int] = {(st.idea, st.number): -1 for st in settings_list}
    last_accepted_s: dict[tuple[int, int], int] = {(st.idea, st.number): -1 for st in settings_list}
    no_order: dict[tuple[int, int], int] = {(st.idea, st.number): 0 for st in settings_list}
    skipped: dict[tuple[int, int], int] = {(st.idea, st.number): 0 for st in settings_list}
    refused: dict[tuple[int, int], int] = {(st.idea, st.number): 0 for st in settings_list}
    taken_back: dict[tuple[int, int], int] = {(st.idea, st.number): 0 for st in settings_list}
    gap_cnt: dict[tuple[int, int], int] = {(st.idea, st.number): 0 for st in settings_list}
    ran_out: dict[tuple[int, int], int] = {(st.idea, st.number): 0 for st in settings_list}
    filled: dict[tuple[int, int], int] = {(st.idea, st.number): 0 for st in settings_list}
    rows: dict[tuple[int, int], _LedgerRows] = {(st.idea, st.number): _LedgerRows() for st in settings_list}
    cursor: dict[tuple[int, int], int] = {(st.idea, st.number): 0 for st in settings_list}

    for d_idx in range(n_days):
        day_start_s = first_s + d_idx * DAY_S
        day_end_s = day_start_s + DAY_S
        day_start_ms = day_start_s * 1_000
        day_cache: dict[tuple[int, bool, int, float, int, float, float, float | None], OrderOutcome] = {}
        advanced_coins: set[int] = set()

        for st in settings_list:
            key = (st.idea, st.number)
            s_sorted, sig, n = sorted_data[key]
            pos = cursor[key]
            if pos >= n or int(s_sorted[pos]) >= day_end_s:
                continue

            cur_busy = busy_until_ms[key]
            cur_last_s = last_accepted_s[key]
            cur_no_order = no_order[key]
            cur_skipped = skipped[key]
            cur_refused = refused[key]
            cur_taken_back = taken_back[key]
            cur_gap = gap_cnt[key]
            cur_ran_out = ran_out[key]
            cur_filled = filled[key]
            st_rows = rows[key]

            while pos < n and int(s_sorted[pos]) < day_end_s:
                if not bool(sig.valid[pos]):
                    cur_no_order += 1
                    pos += 1
                    continue
                cur_s = int(s_sorted[pos])
                if cur_s == cur_last_s or cur_s * 1_000 <= cur_busy:
                    cur_skipped += 1
                    pos += 1
                    continue

                coin_idx = int(sig.coin[pos])
                is_buy = int(sig.side[pos]) == SIDE_BUY_SIGN
                tb_raw = float(sig.take_back[pos])
                tb_val = None if math.isnan(tb_raw) else tb_raw
                order = Order(
                    is_buy=is_buy,
                    s=cur_s,
                    price=float(sig.price[pos]),
                    rest_s=int(sig.rest_s[pos]),
                    target=float(sig.target[pos]),
                    stop=float(sig.stop[pos]),
                    take_back=tb_val,
                )
                cache_key = (
                    coin_idx,
                    order.is_buy,
                    order.s,
                    order.price,
                    order.rest_s,
                    order.target,
                    order.stop,
                    order.take_back,
                )
                outcome = day_cache.get(cache_key)
                if outcome is None:
                    if run_order is not None:
                        outcome = run_order(coin_idx, order)
                    else:
                        assert windows is not None and fundings is not None and mus is not None
                        if coin_idx not in advanced_coins:
                            windows[coin_idx].advance_to(day_start_ms)
                            advanced_coins.add(coin_idx)
                        outcome = _replay_one_order(
                            windows[coin_idx],
                            fundings[coin_idx],
                            mus,
                            whole_months,
                            month_starts_ms,
                            coin_idx,
                            order,
                        )
                    day_cache[cache_key] = outcome

                cur_last_s = cur_s
                r_kind = outcome.rest.kind
                if r_kind == "refused":
                    cur_refused += 1
                    cur_busy = outcome.rest.end_ms
                elif r_kind == "taken_back":
                    cur_taken_back += 1
                    cur_busy = outcome.rest.end_ms
                elif r_kind == "gap":
                    cur_gap += 1
                    cur_busy = outcome.rest.end_ms
                elif r_kind == "ran_out":
                    cur_ran_out += 1
                    cur_busy = outcome.rest.end_ms
                elif r_kind == "filled":
                    if outcome.plain_exit is None or outcome.no_rise_exit is None or outcome.mu is None:
                        raise ValueError("Filled OrderOutcome requires plain_exit, no_rise_exit, and mu")
                    cur_filled += 1
                    # Rule 20: a position closed by the end of the part keeps the account taken until that end.
                    if outcome.plain_exit.kind == "part_end":
                        cur_busy = part.end_ms
                    else:
                        cur_busy = outcome.plain_exit.end_ms
                    st_rows.append(coin_idx, int(sig.kind[pos]), order, outcome)
                else:
                    raise ValueError(f"Unknown rest outcome kind: {r_kind!r}")
                pos += 1

            cursor[key] = pos
            busy_until_ms[key] = cur_busy
            last_accepted_s[key] = cur_last_s
            no_order[key] = cur_no_order
            skipped[key] = cur_skipped
            refused[key] = cur_refused
            taken_back[key] = cur_taken_back
            gap_cnt[key] = cur_gap
            ran_out[key] = cur_ran_out
            filled[key] = cur_filled

        if stop_at is not None and d_idx + 1 < n_days and now_fn() >= stop_at:
            return {}, {}, True

    counts_out: dict[tuple[int, int], SettingCounts] = {}
    tables_out: dict[tuple[int, int], pa.Table] = {}
    for st in settings_list:
        key = (st.idea, st.number)
        n_sig = sorted_data[key][2]
        counts_out[key] = SettingCounts(
            idea=st.idea,
            number=st.number,
            k=st.k,
            choice=st.choice,
            name=st.name,
            signals=n_sig,
            no_order=no_order[key],
            skipped=skipped[key],
            refused=refused[key],
            taken_back=taken_back[key],
            gap=gap_cnt[key],
            ran_out=ran_out[key],
            filled=filled[key],
        )
        tables_out[key] = rows[key].to_table(mu_source)
    return counts_out, tables_out, False


def _ledger_filename(idea: int, number: int) -> str:
    return f"idea-{idea}-set-{number:02d}.parquet"


def _write_all_bytes(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_ledgers(
    out_dir: Path,
    part: Part,
    code_commit: str,
    module_hashes: Mapping[str, str],
    picks_sha256: str,
    settings_list: Sequence[Setting],
    counts_map: Mapping[tuple[int, int], SettingCounts],
    tables_map: Mapping[tuple[int, int], pa.Table],
    *,
    forbidden_dirs: Sequence[Path] = (),
) -> str:
    """Write all setting Parquet ledgers and `counts.json` via `<out>.partial` and rename atomically."""
    _check_look_part(part)
    partial_dir = _check_out_dir_fresh(out_dir, forbidden_dirs=forbidden_dirs)
    partial_dir.mkdir(mode=0o755, exist_ok=False)

    setting_entries: list[dict[str, Any]] = []
    for st in settings_list:
        key = (st.idea, st.number)
        cnt = counts_map[key]
        tbl = tables_map[key]
        fname = _ledger_filename(st.idea, st.number)
        sink = pa.BufferOutputStream()
        pq.write_table(tbl, sink)
        buf = sink.getvalue().to_pybytes()
        f_sha = hashlib.sha256(buf).hexdigest()
        _write_all_bytes(partial_dir / fname, buf)
        setting_entries.append(
            {
                "choice": list(cnt.choice),
                "file": fname,
                "filled": cnt.filled,
                "gap": cnt.gap,
                "idea": cnt.idea,
                "k": cnt.k,
                "name": cnt.name,
                "no_order": cnt.no_order,
                "number": cnt.number,
                "ran_out": cnt.ran_out,
                "refused": cnt.refused,
                "rows": tbl.num_rows,
                "sha256": f_sha,
                "signals": cnt.signals,
                "skipped": cnt.skipped,
                "taken_back": cnt.taken_back,
            }
        )

    counts_obj: dict[str, Any] = {
        "code_sha256": dict(sorted(module_hashes.items())),
        "commit": code_commit,
        "end_ms": part.end_ms,
        "first_ms": part.first_ms,
        "mu_source": _mu_source_label(part),
        "part": part.name,
        "picks_sha256": picks_sha256,
        "settings": setting_entries,
    }
    counts_bytes = (json.dumps(counts_obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    counts_sha = hashlib.sha256(counts_bytes).hexdigest()
    _write_all_bytes(partial_dir / COUNTS_FILENAME, counts_bytes)
    _fsync_dir(partial_dir)
    os.rename(partial_dir, out_dir)
    _fsync_dir(out_dir.parent)
    return counts_sha


def read_ledgers(folder: Path, counts_sha256: str) -> tuple[dict[str, Any], dict[tuple[int, int], pa.Table]]:
    """Read and verify `counts.json` and every Parquet ledger by sha256, schema, and row count."""
    expected_counts_sha = _validate_sha256(counts_sha256, "counts sha256")
    root = Path(folder)
    if root.is_symlink() or not root.is_dir():
        raise RefusalError(f"{root}: ledgers directory is missing or not a directory")

    counts_path = root / COUNTS_FILENAME
    if counts_path.is_symlink() or not counts_path.is_file():
        raise RefusalError(f"{counts_path}: counts.json is missing or not a regular file")
    try:
        counts_bytes = counts_path.read_bytes()
    except OSError as exc:
        raise RefusalError(f"{counts_path}: cannot read counts.json: {exc}") from exc
    if hashlib.sha256(counts_bytes).hexdigest() != expected_counts_sha:
        raise RefusalError(f"{counts_path}: counts.json sha256 mismatch")

    try:
        counts_obj = json.loads(counts_bytes.decode("ascii"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError(f"{counts_path}: invalid JSON in counts.json") from exc
    if not isinstance(counts_obj, dict):
        raise RefusalError(f"{counts_path}: counts.json must be a JSON object")

    for req_key in ("part", "commit", "code_sha256", "picks_sha256", "first_ms", "end_ms", "settings"):
        if req_key not in counts_obj:
            raise RefusalError(f"{counts_path}: missing key {req_key}")

    first_ms = counts_obj["first_ms"]
    end_ms = counts_obj["end_ms"]
    if (
        isinstance(first_ms, bool)
        or not isinstance(first_ms, int)
        or isinstance(end_ms, bool)
        or not isinstance(end_ms, int)
    ):
        raise RefusalError(f"{counts_path}: first_ms and end_ms must be integers")

    settings_entries = counts_obj["settings"]
    if not isinstance(settings_entries, list) or not settings_entries:
        raise RefusalError(f"{counts_path}: settings list is empty or invalid")

    tables: dict[tuple[int, int], pa.Table] = {}
    for entry in settings_entries:
        if not isinstance(entry, dict):
            raise RefusalError(f"{counts_path}: invalid setting entry")
        idea = entry.get("idea")
        number = entry.get("number")
        fname = entry.get("file")
        exp_rows = entry.get("rows")
        exp_filled = entry.get("filled")
        exp_sha = entry.get("sha256")
        if (
            isinstance(idea, bool)
            or not isinstance(idea, int)
            or not (1 <= idea <= 8)
            or isinstance(number, bool)
            or not isinstance(number, int)
            or number < 1
        ):
            raise RefusalError(f"{counts_path}: invalid idea or setting number")
        if not isinstance(fname, str) or _LEDGER_FILE_RE.fullmatch(fname) is None:
            raise RefusalError(f"{counts_path}: invalid ledger file name for idea {idea} set {number}")
        if fname != _ledger_filename(idea, number):
            raise RefusalError(f"{counts_path}: mismatched ledger file name for idea {idea} set {number}")
        if isinstance(exp_rows, bool) or not isinstance(exp_rows, int) or exp_rows < 0 or exp_rows != exp_filled:
            raise RefusalError(f"{counts_path}: invalid row count for {fname}")
        for req_e in (
            "choice",
            "k",
            "name",
            "signals",
            "no_order",
            "skipped",
            "refused",
            "taken_back",
            "gap",
            "ran_out",
        ):
            if req_e not in entry:
                raise RefusalError(f"{counts_path}: missing key {req_e} for {fname}")
        _validate_sha256(str(exp_sha), f"sha256 for {fname}")

        key = (idea, number)
        if key in tables:
            raise RefusalError(f"{counts_path}: duplicate entry for idea {idea} set {number}")

        fpath = root / fname
        if fpath.is_symlink() or not fpath.is_file():
            raise RefusalError(f"{fpath}: ledger file is missing or not a regular file")
        try:
            raw = fpath.read_bytes()
        except OSError as exc:
            raise RefusalError(f"{fpath}: cannot read ledger file: {exc}") from exc
        if hashlib.sha256(raw).hexdigest() != exp_sha:
            raise RefusalError(f"{fpath}: ledger sha256 mismatch")

        try:
            tbl = pq.read_table(pa.BufferReader(raw))
        except (pa.ArrowException, OSError) as exc:
            raise RefusalError(f"{fpath}: cannot read Parquet ledger: {exc}") from exc
        if tbl.schema.remove_metadata() != _LEDGER_SCHEMA:
            raise RefusalError(f"{fpath}: unexpected ledger schema")
        if tbl.num_rows != exp_rows:
            raise RefusalError(f"{fpath}: ledger row count mismatch")
        for col_idx, field in enumerate(_LEDGER_SCHEMA):
            if not field.nullable and tbl.column(col_idx).null_count > 0:
                raise RefusalError(f"{fpath}: unexpected null values in column {field.name}")
        tables[key] = tbl

    return counts_obj, tables


def to_ledger(table: pa.Table, part: Part) -> Ledger:
    """Convert one Parquet ledger table to a `searchjudge.Ledger` using the end time of the plain trade."""
    _check_look_part(part)
    if table.schema.remove_metadata() != _LEDGER_SCHEMA:
        raise RefusalError("Ledger table schema mismatch")

    n = table.num_rows
    if n == 0:
        return Ledger(
            day=np.empty(0, dtype=np.int64),
            month=np.empty(0, dtype=np.int64),
            coin=np.empty(0, dtype=np.int64),
            side=np.empty(0, dtype=np.int8),
            end_ms=np.empty(0, dtype=np.int64),
            fill_ms=np.empty(0, dtype=np.int64),
            plain=np.empty(0, dtype=np.float64),
            no_rise=np.empty(0, dtype=np.float64),
            excess=np.empty(0, dtype=np.float64),
        )

    coin_strs = table.column("coin").to_pylist()
    try:
        coin_arr = np.array([COIN_INDEX[sym] for sym in coin_strs], dtype=np.int64)
    except KeyError as exc:
        raise RefusalError(f"Unknown coin symbol in ledger: {exc}") from exc

    side_arr = table.column("side").to_numpy(zero_copy_only=False).astype(np.int8, copy=False)
    end_ms = table.column("end_ms").to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    fill_ms = table.column("F").to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    plain = table.column("result").to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    no_rise = table.column("no_rise_result").to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    excess = np.full(n, np.nan, dtype=np.float64)

    n_days = (part.end_ms - part.first_ms) // DAY_MS
    day_arr = (end_ms - part.first_ms) // DAY_MS
    if int(day_arr.min()) < 0 or int(day_arr.max()) >= n_days:
        raise RefusalError("Ledger trade end time falls outside part days")

    whole_months = _part_months(part)
    if whole_months:
        month_starts = np.array([m[1] for m in whole_months], dtype=np.int64)
        month_arr = np.searchsorted(month_starts, end_ms, side="right") - 1
        if int(month_arr.min()) < 0 or int(month_arr.max()) >= len(whole_months):
            raise RefusalError("Ledger trade end time falls outside part months")
    else:
        month_arr = np.zeros(n, dtype=np.int64)

    return Ledger(
        day=day_arr,
        month=month_arr,
        coin=coin_arr,
        side=side_arr,
        end_ms=end_ms,
        fill_ms=fill_ms,
        plain=plain,
        no_rise=no_rise,
        excess=excess,
    )


def _fmt_mean(val: float | None) -> str:
    return "none" if val is None else f"{val:.2f}"


def _pf(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


def _header_part_label(part: Part) -> str:
    whole_months = _part_months(part)
    if whole_months:
        return f"{part.name} {whole_months[0][0]} to {whole_months[-1][0]}"
    return part.name


def _idea_table_lines(
    idea_no: int,
    entries: Sequence[Mapping[str, Any]],
    grid: Grid,
    ledgers: Mapping[tuple[int, int], Ledger],
    spec: PartSpec,
    *,
    chance_seed: int,
    paths: int,
) -> list[str]:
    entries_sorted = sorted(entries, key=lambda e: int(e["number"]))
    if len(entries_sorted) != grid.count:
        raise RefusalError(f"Idea {idea_no} expects {grid.count} settings, found {len(entries_sorted)}")
    lines: list[str] = []
    grid_map: dict[tuple[int, ...], Ledger] = {}
    for entry in entries_sorted:
        num = int(entry["number"])
        led = ledgers[(idea_no, num)]
        coords = grid.setting_from_number(num)
        grid_map[coords] = led
        n_trades = len(led.plain)
        fewest = int(np.bincount(led.month, minlength=spec.n_months).min())
        m_plain = mean(led, "plain")
        m_no_rise = mean(led, "no_rise")
        ch = chance(led, spec.n_days, chance_seed, paths=paths, result="plain")
        lines.append(
            f"B {idea_no} {num} k {_fmt_k(float(entry['k']))} {entry['name']} "
            f"trades {n_trades} fewest {fewest} mean {_fmt_mean(m_plain)} "
            f"without-rise {_fmt_mean(m_no_rise)} chance {ch:.4f}"
        )
    verdict = step_c(grid_map, grid, spec, chance_seed=chance_seed, paths=paths)
    c1 = verdict.condition("1")
    c2 = verdict.condition("2")
    c3 = verdict.condition("3")
    c4 = verdict.condition("4")
    c5 = verdict.condition("5")
    c2_val = float(c2.value) if c2.value is not None else 0.0
    c4_val = None if c4.value is None else float(c4.value)
    c5_val = None if c5.value is None else float(c5.value)
    status = "GOES-ON" if verdict.passed else "OUT"
    lines.append(
        f"B-C {idea_no} chosen {verdict.chosen_number} "
        f"months {int(c1.value) if c1.value is not None else 0} {_pf(c1.passed)} "
        f"chance {c2_val:.4f} {_pf(c2.passed)} "
        f"pieces {int(c3.value) if c3.value is not None else 0} {_pf(c3.passed)} "
        f"neighbours {_fmt_mean(c4_val)} {_pf(c4.passed)} "
        f"without-rise {_fmt_mean(c5_val)} {_pf(c5.passed)} {status}"
    )
    return lines


def table_lines(
    counts: Mapping[str, Any],
    ledgers: Mapping[tuple[int, int], Ledger],
    counts_sha256: str,
    part: Part,
    *,
    chance_seed: int,
    paths: int = DEFAULT_PATHS,
    part_spec: PartSpec | None = None,
) -> list[str]:
    """Compute every figure of step B and step C and return all output lines before printing."""
    _check_look_part(part)
    spec = _part_spec(part) if part_spec is None else part_spec
    if spec.n_days < BLOCK_DAYS:
        raise RefusalError(f"Part {part.name!r} has {spec.n_days} days, fewer than {BLOCK_DAYS} required for table")
    commit = str(counts["commit"])
    by_idea: dict[int, list[dict[str, Any]]] = {}
    for entry in counts["settings"]:
        by_idea.setdefault(int(entry["idea"]), []).append(entry)

    lines: list[str] = [f"STEP B code {commit} part {_header_part_label(part)} counts {counts_sha256}"]

    for idea_no in MAIN_IDEAS:
        entries = by_idea.get(idea_no)
        if not entries:
            lines.append(f"B-DROPPED {idea_no}")
            continue
        lines.extend(
            _idea_table_lines(
                idea_no,
                entries,
                Grid.from_idea(idea_no),
                ledgers,
                spec,
                chance_seed=chance_seed,
                paths=paths,
            )
        )

    entries8 = by_idea.get(8, [])
    present_sources: list[int] = []
    for entry in entries8:
        src_no = int(entry["choice"][0])
        if src_no not in present_sources:
            present_sources.append(src_no)
    dropped_sources: list[int] = []
    if 5 not in present_sources:
        dropped_sources.append(5)
    if 1 not in present_sources:
        dropped_sources.append(1)
        if IDEA8_STAND_IN not in present_sources:
            dropped_sources.append(IDEA8_STAND_IN)

    if entries8:
        lines.extend(
            _idea_table_lines(
                8,
                entries8,
                Grid.from_idea(8, sources=len(present_sources)),
                ledgers,
                spec,
                chance_seed=chance_seed,
                paths=paths,
            )
        )

    for src_no in dropped_sources:
        lines.append(f"B-DROPPED 8-{src_no}")

    lines.append("STEP_B_TABLE_DONE 0")
    return lines


def _write_lines(lines: Sequence[str], *, stdout: Any = None, prefix: str = "") -> None:
    """Write output lines and nothing else (sole `print` call in the module)."""
    stream = sys.stdout if stdout is None else stdout
    for line in lines:
        print(f"{prefix}{line}", file=stream, flush=True)


def _first_two_picks() -> dict[str, Picked]:
    picks: dict[str, Picked] = {}
    for idea_no in MAIN_IDEAS:
        ks = IDEAS[idea_no].thresholds
        picks[str(idea_no)] = Picked(idea=str(idea_no), k=ks[0], next_k=ks[1], dropped=False)
    picks["8-5"] = Picked(idea="8-5", k=IDEAS[5].thresholds[0], next_k=None, dropped=False)
    picks["8-1"] = Picked(idea="8-1", k=IDEAS[1].thresholds[0], next_k=None, dropped=False)
    return picks


def _example_picks_sha256(picks: Mapping[str, Picked]) -> str:
    lines = ["EXAMPLE STEP A code example part LOOK 2023-02 to 2024-03"]
    for idea_no in MAIN_IDEAS:
        p = picks[str(idea_no)]
        if p.dropped:
            lines.append(f"EXAMPLE A-PICK {idea_no} DROPPED")
        else:
            assert p.k is not None and p.next_k is not None
            lines.append(f"EXAMPLE A-PICK {idea_no} k {_fmt_k(p.k)} next {_fmt_k(p.next_k)}")
    for src in ("5", "1"):
        p = picks[f"8-{src}"]
        if p.dropped:
            lines.append(f"EXAMPLE A-PICK 8-{src} DROPPED")
        else:
            assert p.k is not None
            lines.append(f"EXAMPLE A-PICK 8-{src} k {_fmt_k(p.k)}")
    lines.append("EXAMPLE STEP_A_DONE 0")
    return hashlib.sha256(("\n".join(lines) + "\n").encode("ascii")).hexdigest()


def run_look(
    *,
    data_dir: Path,
    funding_dir: Path,
    funding_list: Path,
    picks_path: Path,
    picks_hash: str,
    log_path: Path,
    out_dir: Path,
    code_commit: str,
    stop_at: str | None = None,
    stdout: Any = None,
    clock: Callable[[], datetime] | None = None,
) -> int:
    """Execute step B `look` on `LOOK` for all ten coins."""
    commit = _validate_commit(code_commit)
    picks_sha = _validate_sha256(picks_hash, "picks sha256")
    stop_dt = _parse_stop_at(stop_at)
    if not data_dir.is_dir():
        raise RefusalError(f"{data_dir}: data directory does not exist")
    if not funding_dir.is_dir():
        raise RefusalError(f"{funding_dir}: funding directory does not exist")
    partial_dir = _check_out_dir_fresh(out_dir, forbidden_dirs=(data_dir, funding_dir))
    try:
        free_bytes = shutil.disk_usage(out_dir.parent).free
    except OSError as exc:
        raise RefusalError(f"{out_dir.parent}: cannot check free space: {exc}") from exc
    if free_bytes < MIN_FREE_BYTES:
        raise RefusalError(
            f"{out_dir.parent}: insufficient free space ({free_bytes} bytes, need at least {MIN_FREE_BYTES})"
        )
    next_seq = _prepare_log(log_path, forbidden_dirs=(data_dir, funding_dir, out_dir, partial_dir))

    picks = read_picks(picks_path, picks_sha, example=False)
    settings_list = settings(picks)
    funding_hashes = load_funding_hashes(funding_list)
    module_hashes = _module_sha256s()

    next_seq = _log_settings(settings_list, log_path, next_seq, commit, "LOOK", module_hashes, picks_sha)
    fundings = [read_funding(funding_dir, symbol, LAST_LOOK_MONTH, funding_hashes) for symbol in COINS]
    collected = collect(data_dir, fundings, settings_list, LOOK, stop_at=stop_dt, clock=clock)
    if collected.stopped:
        _log_stopped(log_path, next_seq, commit, "LOOK", module_hashes, picks_sha)
        return EXIT_STOPPED

    mus = month_mus(collected.hourly, LOOK)
    windows = [Window.from_files(data_dir / symbol, symbol, LOOK) for symbol in COINS]
    counts_map, tables_map, stopped = run_accounts(
        settings_list,
        collected.signals,
        LOOK,
        windows=windows,
        fundings=fundings,
        mus=mus,
        stop_at=stop_dt,
        clock=clock,
    )
    if stopped:
        _log_stopped(log_path, next_seq, commit, "LOOK", module_hashes, picks_sha)
        return EXIT_STOPPED

    counts_sha = write_ledgers(
        out_dir,
        LOOK,
        commit,
        module_hashes,
        picks_sha,
        settings_list,
        counts_map,
        tables_map,
        forbidden_dirs=(data_dir, funding_dir),
    )
    _write_lines([f"STEP B LEDGERS {counts_sha}", "STEP_B_DONE 0"], stdout=stdout)
    return EXIT_OK


def run_table(
    *,
    ledgers_dir: Path,
    counts_hash: str,
    stdout: Any = None,
) -> list[str]:
    """Execute step B `table` using the judge's default chance seed."""
    counts, tables = read_ledgers(ledgers_dir, counts_hash)
    first_ms = int(counts["first_ms"])
    end_ms = int(counts["end_ms"])
    part = Part(name=str(counts["part"]), first_ms=first_ms, end_ms=end_ms, warm_ms=WARM_MS)
    _check_look_part(part)
    n_days = (part.end_ms - part.first_ms) // DAY_MS
    if n_days < BLOCK_DAYS:
        raise RefusalError(f"Part {part.name!r} has {n_days} days, fewer than {BLOCK_DAYS} required for table")
    ledgers = {key: to_ledger(tbl, part) for key, tbl in tables.items()}
    lines = table_lines(counts, ledgers, counts_hash, part, chance_seed=CHANCE_SEED)
    _write_lines(lines, stdout=stdout)
    return lines


def run_time(
    *,
    data_dir: Path,
    funding_dir: Path,
    funding_list: Path,
    month: str,
    stdout: Any = None,
) -> tuple[float, float, int]:
    """Time both readings and all accounts over one active month of `LOOK` without writing ledgers or logs."""
    if month not in MONTHS:
        if _MONTH_RE.fullmatch(month) is None:
            raise RefusalError(f"Invalid --month value {month!r} (expected YYYY-MM in 2023-02..2024-03)")
        raise RefusalError(f"Month {month!r} is outside LOOK active months 2023-02..2024-03")
    if not data_dir.is_dir():
        raise RefusalError(f"{data_dir}: data directory does not exist")
    if not funding_dir.is_dir():
        raise RefusalError(f"{funding_dir}: funding directory does not exist")

    year, mon = (int(x) for x in month.split("-"))
    ny, nm = _next_month(year, mon)
    first_ms = _utc_ms(year, mon, 1)
    end_ms = _utc_ms(ny, nm, 1)
    part = Part(name=f"LOOK-{month}", first_ms=first_ms, end_ms=end_ms, warm_ms=WARM_MS)
    _check_look_part(part)

    settings_list = settings(_first_two_picks())
    funding_hashes = load_funding_hashes(funding_list)

    t0 = time.perf_counter()
    fundings = [read_funding(funding_dir, symbol, month, funding_hashes) for symbol in COINS]
    collected = collect(data_dir, fundings, settings_list, part)
    t_signals = time.perf_counter() - t0

    t1 = time.perf_counter()
    mus = month_mus(collected.hourly, part)
    windows = [Window.from_files(data_dir / symbol, symbol, part) for symbol in COINS]
    run_accounts(
        settings_list,
        collected.signals,
        part,
        windows=windows,
        fundings=fundings,
        mus=mus,
    )
    t_replay = time.perf_counter() - t1

    rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    unit = "bytes" if sys.platform == "darwin" else "kib"
    _write_lines([f"seconds signals {t_signals:.3f} replay {t_replay:.3f} maxrss {rss} {unit}"], stdout=stdout)
    return t_signals, t_replay, rss


def run_example(*, log_path: Path, out_dir: Path, stdout: Any = None) -> tuple[str, list[Setting]]:
    """Run `look` on deterministic made-up trades of ten coins (31 days look-back, 4 active)."""
    partial_dir = _check_out_dir_fresh(out_dir)
    next_seq = _prepare_log(log_path, forbidden_dirs=(out_dir, partial_dir))

    warm_start_ms = DESIGN_FIRST_MS
    first_ms = warm_start_ms + EXAMPLE_WARM_DAYS * DAY_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    end_ms = warm_start_ms + total_days * DAY_MS
    part = Part(name="EXAMPLE", first_ms=first_ms, end_ms=end_ms, warm_ms=EXAMPLE_WARM_DAYS * DAY_MS)

    picks = _first_two_picks()
    picks_sha = _example_picks_sha256(picks)
    settings_list = list(settings(picks))
    module_hashes = _module_sha256s()

    _log_settings(settings_list, log_path, next_seq, EXAMPLE_COMMIT, "EXAMPLE", module_hashes, picks_sha)
    fundings = [_example_funding(coin_idx, warm_start_ms, end_ms) for coin_idx in range(N_COINS)]
    day_iters = [
        days_from_chunks(
            _example_coin_chunks(coin_idx, warm_start_ms, total_days),
            symbol=symbol,
            warm_start_ms=warm_start_ms,
            end_ms=end_ms,
        )
        for coin_idx, symbol in enumerate(COINS)
    ]
    collected = collect_from_iterators(day_iters, fundings, settings_list, part)
    mus = month_mus(collected.hourly, part)
    windows = [
        Window(
            _example_coin_chunks(coin_idx, warm_start_ms, total_days),
            symbol=symbol,
            first_ms=first_ms,
            part_end_ms=end_ms,
        )
        for coin_idx, symbol in enumerate(COINS)
    ]
    counts_map, tables_map, _stopped = run_accounts(
        settings_list,
        collected.signals,
        part,
        windows=windows,
        fundings=fundings,
        mus=mus,
    )
    counts_sha = write_ledgers(
        out_dir,
        part,
        EXAMPLE_COMMIT,
        module_hashes,
        picks_sha,
        settings_list,
        counts_map,
        tables_map,
    )
    _write_lines([f"STEP B LEDGERS {counts_sha}", "STEP_B_DONE 0"], stdout=stdout, prefix=EXAMPLE_PREFIX)
    return counts_sha, settings_list


def _hand_laid_ledger(plain_bp: float, no_rise_bp: float, trades_per_day: int = 4) -> Ledger:
    """Build a deterministic `LOOK`-spanning ledger with `trades_per_day` trades on every day."""
    whole_months = _part_months(LOOK)
    month_starts = np.array([m[1] for m in whole_months], dtype=np.int64)
    n_days = LOOK_SPEC.n_days
    n = n_days * trades_per_day
    days_arr = np.repeat(np.arange(n_days, dtype=np.int64), trades_per_day)
    offsets = np.tile(np.arange(trades_per_day, dtype=np.int64), n_days)
    end_ms = LOOK.first_ms + days_arr * DAY_MS + 43_200_000 + offsets * 1_000
    fill_ms = end_ms - 60_000
    month_arr = np.searchsorted(month_starts, end_ms, side="right") - 1
    coin_arr = np.arange(n, dtype=np.int64) % N_COINS
    side_arr = np.where(np.arange(n) % 2 == 0, SIDE_BUY_SIGN, SIDE_SELL_SIGN).astype(np.int8)
    plain_arr = np.full(n, plain_bp, dtype=np.float64)
    nr_arr = np.full(n, no_rise_bp, dtype=np.float64)
    excess_arr = np.full(n, np.nan, dtype=np.float64)
    return Ledger(
        day=days_arr,
        month=month_arr,
        coin=coin_arr,
        side=side_arr,
        end_ms=end_ms,
        fill_ms=fill_ms,
        plain=plain_arr,
        no_rise=nr_arr,
        excess=excess_arr,
    )


def run_example_table(*, stdout: Any = None) -> list[str]:
    """Print step B and C lines on hand-laid ledgers (seed 68550) covering every verdict type."""
    picks: dict[str, Picked] = {
        "1": Picked(idea="1", k=IDEAS[1].thresholds[2], next_k=IDEAS[1].thresholds[1], dropped=False),
        "2": Picked(idea="2", k=IDEAS[2].thresholds[2], next_k=IDEAS[2].thresholds[1], dropped=False),
        "3": Picked(idea="3", k=None, next_k=None, dropped=True),
        "4": Picked(idea="4", k=IDEAS[4].thresholds[1], next_k=IDEAS[4].thresholds[0], dropped=False),
        "5": Picked(idea="5", k=IDEAS[5].thresholds[1], next_k=IDEAS[5].thresholds[0], dropped=False),
        "6": Picked(idea="6", k=None, next_k=None, dropped=True),
        "7": Picked(idea="7", k=None, next_k=None, dropped=True),
        "8-5": Picked(idea="8-5", k=IDEAS[5].thresholds[1], next_k=None, dropped=False),
        "8-1": Picked(idea="8-1", k=None, next_k=None, dropped=True),
        "8-4": Picked(idea="8-4", k=IDEAS[4].thresholds[1], next_k=None, dropped=False),
    }
    # Keep only ideas 1 (goes on), 2 (out), 8 (sources 5 and 4), and all others dropped in output.
    example_settings = [st for st in settings(picks) if st.idea in (1, 2, 8)]
    ledgers: dict[tuple[int, int], Ledger] = {}
    entries: list[dict[str, Any]] = []
    for st in example_settings:
        if st.idea == 1:
            led = _hand_laid_ledger(25.0, 20.0)
        elif st.idea == 2:
            led = _hand_laid_ledger(-5.0, -8.0)
        elif st.choice[0] == 5:
            led = _hand_laid_ledger(10.0, 8.0)
        else:
            led = _hand_laid_ledger(15.0, 12.0)
        ledgers[(st.idea, st.number)] = led
        entries.append(
            {
                "choice": list(st.choice),
                "idea": st.idea,
                "k": st.k,
                "name": st.name,
                "number": st.number,
            }
        )
    counts_obj: dict[str, Any] = {
        "commit": EXAMPLE_COMMIT,
        "end_ms": LOOK.end_ms,
        "first_ms": LOOK.first_ms,
        "part": LOOK.name,
        "settings": entries,
    }
    counts_sha = hashlib.sha256(json.dumps(counts_obj, sort_keys=True).encode("ascii")).hexdigest()
    lines = table_lines(counts_obj, ledgers, counts_sha, LOOK, chance_seed=EXAMPLE_TABLE_SEED)
    _write_lines(lines, stdout=stdout, prefix=EXAMPLE_PREFIX)
    return lines


class _StrictParser(argparse.ArgumentParser):
    """ArgumentParser that raises `RefusalError` so errors print one line and exit 2."""

    def error(self, message: str) -> NoReturn:
        raise RefusalError(message)


def _build_parser() -> _StrictParser:
    parser = _StrictParser(prog="searchlook", add_help=True)
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_StrictParser)

    p_look = sub.add_parser("look", add_help=True)
    p_look.add_argument("--data", type=Path, required=True)
    p_look.add_argument("--funding", type=Path, required=True)
    p_look.add_argument("--funding-list", type=Path, required=True)
    p_look.add_argument("--picks", type=Path, required=True)
    p_look.add_argument("--picks-hash", type=str, required=True)
    p_look.add_argument("--log", type=Path, required=True)
    p_look.add_argument("--out", type=Path, required=True)
    p_look.add_argument("--code-commit", type=str, required=True)
    p_look.add_argument("--stop-at", type=str, default=None)

    p_table = sub.add_parser("table", add_help=True)
    p_table.add_argument("--ledgers", type=Path, required=True)
    p_table.add_argument("--counts-hash", type=str, required=True)

    p_time = sub.add_parser("time", add_help=True)
    p_time.add_argument("--data", type=Path, required=True)
    p_time.add_argument("--funding", type=Path, required=True)
    p_time.add_argument("--funding-list", type=Path, required=True)
    p_time.add_argument("--month", type=str, required=True)

    p_example = sub.add_parser("example", add_help=True)
    p_example.add_argument("--log", type=Path, required=True)
    p_example.add_argument("--out", type=Path, required=True)

    sub.add_parser("example-table", add_help=True)
    return parser


def _one_line(text: str) -> str:
    joined = " ".join(text.splitlines())
    return "".join(ch if ch.isprintable() and ch.isascii() else "?" for ch in joined)


def _write_stderr_line(line: str, stderr: Any) -> None:
    stream = sys.stderr if stderr is None else stderr
    stream.write(f"{_one_line(line)}\n")
    stream.flush()


def _last_frame_location(exc: BaseException) -> str | None:
    tb = exc.__traceback__
    if tb is None:
        return None
    while tb.tb_next is not None:
        tb = tb.tb_next
    return f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}"


def main(
    argv: Iterable[str] | None = None,
    *,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    """Command-line entry point for `look`, `table`, `time`, `example`, and `example-table`."""
    parser = _build_parser()
    cmd = "searchlook"
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        cmd = str(args.command)
        if cmd == "look":
            return run_look(
                data_dir=args.data,
                funding_dir=args.funding,
                funding_list=args.funding_list,
                picks_path=args.picks,
                picks_hash=args.picks_hash,
                log_path=args.log,
                out_dir=args.out,
                code_commit=args.code_commit,
                stop_at=args.stop_at,
                stdout=stdout,
            )
        if cmd == "table":
            run_table(
                ledgers_dir=args.ledgers,
                counts_hash=args.counts_hash,
                stdout=stdout,
            )
            return EXIT_OK
        if cmd == "time":
            run_time(
                data_dir=args.data,
                funding_dir=args.funding,
                funding_list=args.funding_list,
                month=args.month,
                stdout=stdout,
            )
            return EXIT_OK
        if cmd == "example":
            run_example(log_path=args.log, out_dir=args.out, stdout=stdout)
            return EXIT_OK
        if cmd == "example-table":
            run_example_table(stdout=stdout)
            return EXIT_OK
        raise RefusalError(f"Unknown command {cmd!r}")
    except (
        RefusalError,
        LogRefusalError,
        FundingError,
        CoverageError,
        StreamError,
        ReduceError,
        PartClosedError,
        OnHoldError,
    ) as exc:
        _write_stderr_line(f"{cmd}: refused: {exc}", stderr)
        return EXIT_REFUSED
    except ReplayShortError as exc:
        _write_stderr_line(f"{cmd}: error: {exc}", stderr)
        return EXIT_ERROR
    except Exception as exc:
        loc = _last_frame_location(exc)
        if loc is None:
            _write_stderr_line(f"{cmd}: error: {type(exc).__name__}", stderr)
        else:
            _write_stderr_line(f"{cmd}: error: {type(exc).__name__} at {loc}", stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
