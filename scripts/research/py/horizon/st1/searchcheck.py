"""Step E search runner over ten coins on CHECK: freeze, one reading, twins, and print.

WHAT IT DOES
- `freeze`: reads the stored step B `table` print by sha256 (matching every line whole) and step B's `counts.json`
  by sha256, checks agreement between `B` lines and `counts.json`, and writes the step D freeze JSON atomically
  for all ideas whose `B-C` line ends with `GOES-ON` (or prints `D-NONE` and writes no file if none goes on).
- `check`: verifies `--open-check`, freeze bytes sha256, commit, running module sha256s, fresh output and `.partial`
  directories, and try-log state (including P10 `--second-opening broken|defect`) before touching data or funding.
  Logs one `check` line per idea after checking trade file names, `.json` descriptions, and funding with hashes, and
  before opening the first trade file. Runs three readings (signals/hourly/steps/thirds, dual-delay 1s and 3s
  accounts, per-coin-month twins and fill figures), writes Parquet ledgers and `counts.json` atomically via
  `<out>.partial`, and prints only `STEP E LEDGERS <sha256>` and `STEP_E_DONE 0`.
- `table`: verifies `counts.json`, the comparison file (every idea `equal`, matching freeze and counts hashes), and
  every Parquet ledger by sha256, schema, and row count before computing all figures and printing step E lines.
- `time`: measures widths and synthetic twin searches on `LOOK` alone for one coin and month (seed 68740), printing
  timing and peak memory only.
- `example`: runs freeze through `check` on made-up trades of ten coins with test seed 68741, prefixing `EXAMPLE `.
- `example-table`: prints step E lines on hand-laid ledgers for three ideas (HOLDS, OUT, STOPPED) using test seeds
  68742 and 68743, prefixing `EXAMPLE `.

GUARDS
- Refuses any part ending after `CHECK.end_ms` with `PartClosedError`.
- Calls `part_files` with the check flag in exactly one function, only after verifying a freeze.
- Never prints any figure or count during `check`, and never prints on stdout before a refusal in `table`.
- Exit codes: 0 done, 2 refused with one line on stderr, 1 anything else.
"""

import hashlib
import json
import math
import os
import re
import resource
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from horizon.st1 import searchlook, searchtwins
from horizon.st1.aggtrades import DESIGN_FIRST_MS, ReduceError
from horizon.st1.fillorders import ChunkArrays, CoverageError, StreamError, iter_rows
from horizon.st1.fillrun import RefusalError as LogRefusalError
from horizon.st1.fillrun import append_jsonl_event, read_jsonl_log
from horizon.st1.searchcount import (
    COINS,
    EXAMPLE_ACTIVE_DAYS,
    EXAMPLE_COMMIT,
    EXAMPLE_WARM_DAYS,
    HOLD_S_LONG,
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
    CHECK,
    DAY_MS,
    DAY_S,
    DECIMAL_PREC,
    HOUR_S,
    LOOK,
    PREFIX_S,
    STEP_UNIT,
    TOTAL_S,
    WARM_MS,
    Day,
    Part,
    PartClosedError,
    _concat_nonempty,
    _DayTradeReader,
    days,
    days_from_chunks,
    part_files,
    round_down,
    round_up,
)
from horizon.st1.searchfunding import FundingError, load_funding_hashes, read_funding
from horizon.st1.searchjudge import (
    ACCOUNT_FACTOR,
    BLOCK_DAYS,
    BP_DENOM,
    CHANCE_SEED,
    CHECK_SPEC,
    DEFAULT_PATHS,
    DEFAULT_ROWS,
    DRAWDOWN_FLOOR,
    LOWER_END_SEED,
    MIN_MEAN_MONTHLY_RETURN,
    MIN_MONTH_TRADES,
    MIN_MONTHLY_RETURN,
    START_ACCOUNT,
    Ledger,
    PartSpec,
    step_e,
)
from horizon.st1.searchlook import (
    COIN_INDEX,
    COUNTS_FILENAME,
    EXAMPLE_PREFIX,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    KIND_CODE_TOUCH,
    LOOK_BACK_MS,
    MAIN_IDEAS,
    SIDE_BUY_SIGN,
    SIDE_SELL_SIGN,
    WINDOW_AHEAD_DAYS,
    LookSignals,
    OrderOutcome,
    ReplayShortError,
    Setting,
    SettingCounts,
    _check_look_part,
    _check_out_dir_fresh,
    _fmt_mean,
    _format_choice_name,
    _fsync_dir,
    _last_frame_location,
    _LookSignalBuffer,
    _mu_for_fill,
    _StrictParser,
    _take_back_for_signal,
    _validate_commit,
    _validate_look_signals,
    _validate_sha256,
    _write_all_bytes,
    _write_stderr_line,
)
from horizon.st1.searchreplay import (
    DEFAULT_DELAY_MS,
    ONE_HOUR_MS,
    Exit,
    Order,
    Tape,
    TapeShortError,
    hold,
    month_mu,
    rest,
    result_bp,
)
from horizon.st1.searchsignals import (
    IDEA8_STAND_IN,
    IDEAS,
    KIND_LAID,
    KIND_TOUCH,
    POSTING_MAX_AGE_MS,
    FundingHistory,
    OnHoldError,
    cross_coin,
    features,
    posting_valid,
    signals,
)
from horizon.st1.searchtwins import (
    CROSS_FEE_SIX_BP,
    MAX_TWINS,
    SIX_HOURS_S,
    FillFigures,
    Parent,
    TwinSet,
    cell,
    draws,
    excess,
    fill_figures,
    find_twins,
    hour_widths,
    posting_on_tape,
    thirds,
)

TWIN_SEED = 68801
TIME_SEED = 68740
EXAMPLE_TWIN_SEED = 68741
EXAMPLE_TABLE_CHANCE_SEED = 68742
EXAMPLE_TABLE_LOWER_SEED = 68743
EXAMPLE_FREEZE_COMMIT = "e" * 40

DELAY_1S_MS = DEFAULT_DELAY_MS
DELAY_3S_MS = 3_000
DELAY_RUNS: tuple[tuple[int, int], ...] = ((1, DELAY_1S_MS), (3, DELAY_3S_MS))
THIRD_AHEAD_DAYS = 4
LAST_CHECK_MONTH = "2024-12"
EXAMPLE_MONTH_LABEL = "EXAMPLE"
TIME_TOUCH_REST_S = 60
TIME_LAID_REST_S = 900
TIME_BP = Decimal(30)
BP_SCALE = Decimal(10_000)

CHECK_PIECE_SPECS: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("2024-04 to 06", (0, 1, 2)),
    ("2024-07 to 09", (3, 4, 5)),
    ("2024-10 to 12", (6, 7, 8)),
)

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_EMPTY_I64 = np.empty(0, dtype=np.int64)
_EMPTY_F64 = np.empty(0, dtype=np.float64)
_EMPTY_BOOL = np.empty(0, dtype=np.bool_)

_STEP_B_HEADER_RE = re.compile(
    r"STEP B code ([0-9a-f]{7,40}) part LOOK 2023-02 to 2024-03 counts ([0-9a-f]{64})",
    re.ASCII,
)
_B_LINE_RE = re.compile(
    r"B ([1-8]) ([0-9]+) k ([0-9]+(?:\.[0-9]+)?) (.+?) trades ([0-9]+) fewest ([0-9]+) "
    r"mean (none|-?[0-9]+\.[0-9]{2}) without-rise (none|-?[0-9]+\.[0-9]{2}) chance ([0-9]+\.[0-9]{4})",
    re.ASCII,
)
_B_C_LINE_RE = re.compile(
    r"B-C ([1-8]) chosen ([0-9]+) months ([0-9]+) (PASS|FAIL) chance ([0-9]+\.[0-9]{4}) (PASS|FAIL) "
    r"pieces ([0-9]+) (PASS|FAIL) neighbours (none|-?[0-9]+\.[0-9]{2}) (PASS|FAIL) "
    r"without-rise (none|-?[0-9]+\.[0-9]{2}) (PASS|FAIL) (GOES-ON|OUT)",
    re.ASCII,
)
_B_DROPPED_RE = re.compile(r"B-DROPPED (?:([1-7])|8-([145]))", re.ASCII)
_CMP_FREEZE_RE = re.compile(r"STEP E COMPARE freeze ([0-9a-f]{64})", re.ASCII)
_CMP_COUNTS_RE = re.compile(r"STEP E COMPARE counts ([0-9a-f]{64})", re.ASCII)
_CMP_IDEA_RE = re.compile(r"COMPARE ([1-8]) (?:(equal)|differs ([0-9]+))", re.ASCII)
_CHECK_LEDGER_FILE_RE = re.compile(r"idea-[1-8]-delay-[13]\.parquet", re.ASCII)
_MONTH_RE = re.compile(r"(\d{4})-(0[1-9]|1[0-2])", re.ASCII)

_FREEZE_KEYS: frozenset[str] = frozenset(
    {
        "code_sha256",
        "commit",
        "counts_sha256",
        "ideas",
        "plan_sha256",
        "rules_sha256",
        "table_sha256",
    }
)
_FREEZE_IDEA_KEYS: frozenset[str] = frozenset({"choice", "idea", "k", "name", "number"})

_CHECK_LEDGER_SCHEMA = pa.schema(
    [
        # Required shared columns in exact hand-in order (brief 62 item 9).
        pa.field("idea", pa.int64(), nullable=False),
        pa.field("setting", pa.int64(), nullable=False),
        pa.field("coin", pa.string(), nullable=False),
        pa.field("side", pa.int8(), nullable=False),
        pa.field("s", pa.int64(), nullable=False),
        pa.field("F", pa.int64(), nullable=False),
        pa.field("end", pa.int64(), nullable=False),
        pa.field("E", pa.float64(), nullable=False),
        pa.field("X", pa.float64(), nullable=False),
        pa.field("result", pa.float64(), nullable=False),
        pa.field("end_no_rise", pa.int64(), nullable=False),
        pa.field("X_no_rise", pa.float64(), nullable=False),
        pa.field("result_no_rise", pa.float64(), nullable=False),
        pa.field("excess", pa.float64(), nullable=True),
        pa.field("twins", pa.list_(pa.int64()), nullable=True),
        # Remaining columns from searchlook._LEDGER_SCHEMA under their names there.
        pa.field("kind", pa.string(), nullable=False),
        pa.field("rest_s", pa.int64(), nullable=False),
        pa.field("target", pa.float64(), nullable=False),
        pa.field("stop", pa.float64(), nullable=False),
        pa.field("mu", pa.float64(), nullable=False),
        pa.field("end_kind", pa.string(), nullable=False),
        pa.field("resting", pa.bool_(), nullable=False),
        pa.field("ahead", pa.bool_(), nullable=True),
        pa.field("funding", pa.float64(), nullable=False),
        pa.field("no_rise_end_kind", pa.string(), nullable=False),
        pa.field("no_rise_resting", pa.bool_(), nullable=False),
        pa.field("no_rise_ahead", pa.bool_(), nullable=True),
        pa.field("no_rise_funding", pa.float64(), nullable=False),
        # FillFigures columns.
        pa.field("beyond_value", pa.float64(), nullable=False),
        pa.field("thin_beyond", pa.bool_(), nullable=False),
        pa.field("fill_value", pa.float64(), nullable=False),
        pa.field("thin_fill", pa.bool_(), nullable=False),
        pa.field("exit_fill_value", pa.float64(), nullable=True),
        pa.field("thin_exit_fill", pa.bool_(), nullable=False),
        pa.field("deep_later_ms", pa.bool_(), nullable=False),
        pa.field("deep_same_ms", pa.bool_(), nullable=False),
        # Twin search metadata and per-twin details.
        pa.field("tried", pa.int64(), nullable=False),
        pa.field("twin_price", pa.list_(pa.float64()), nullable=True),
        pa.field("twin_resting", pa.list_(pa.bool_()), nullable=True),
        pa.field("twin_funding", pa.list_(pa.float64()), nullable=True),
        pa.field("twin_result", pa.list_(pa.float64()), nullable=True),
        pa.field("twin_result_6", pa.list_(pa.float64()), nullable=True),
    ]
)

_TWIN_LIST_COLS: tuple[str, ...] = (
    "twins",
    "twin_price",
    "twin_resting",
    "twin_funding",
    "twin_result",
    "twin_result_6",
)


@dataclass(frozen=True, slots=True)
class FreezeData:
    """Validated step D freeze contents."""

    freeze_sha256: str
    commit: str
    code_sha256: dict[str, str]
    rules_sha256: str
    plan_sha256: str
    counts_sha256: str
    table_sha256: str
    ideas: tuple[Setting, ...]


@dataclass(frozen=True, slots=True)
class _VerifiedFreeze:
    """Capability token produced only after verifying a freeze file against commit and module hashes."""

    freeze_path: Path
    freeze_sha256: str
    code_commit: str
    module_hashes: dict[str, str]
    data: FreezeData


@dataclass(frozen=True, slots=True)
class CheckCollected:
    """Result of the first side-by-side reading over ten coins on CHECK."""

    signals: dict[tuple[int, int], LookSignals]
    hourly: np.ndarray
    steps: np.ndarray
    thirds: tuple[tuple[np.ndarray, ...], ...]


@dataclass(frozen=True, slots=True)
class _FilledRow:
    """One filled trade row retained between the second and third readings."""

    idea: int
    setting: int
    coin_idx: int
    is_buy: bool
    s: int
    kind_code: int
    rest_s: int
    E: float
    target: float
    stop: float
    take_back: float | None
    F: int
    mu: float
    plain_exit: Exit
    no_rise_exit: Exit


@dataclass(frozen=True, slots=True)
class _PieceSummary:
    """Result of one non-overlapping 3-month path under D15 3.4 and D15 7 (P7)."""

    label: str
    returns: tuple[float | None, float | None, float | None]
    fewest: int
    lowest: float
    holds: bool


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_ms(year: int, month: int, day: int = 1) -> int:
    delta = datetime(year, month, day, tzinfo=UTC) - _EPOCH_UTC
    return (delta.days * DAY_S + delta.seconds) * 1_000


def _next_month(year: int, month: int) -> tuple[int, int]:
    if month == 12:
        return year + 1, 1
    return year, month + 1


def _pf(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


def _yn(passed: bool) -> str:
    return "YES" if passed else "NO"


def _fmt_ret(val: float | None) -> str:
    return "none" if val is None else f"{val * 100.0:.2f}"


def _write_lines(lines: Sequence[str], *, stdout: Any = None, prefix: str = "") -> None:
    """Write output lines and nothing else (sole `print` call in the module)."""
    stream = sys.stdout if stdout is None else stdout
    for line in lines:
        print(f"{prefix}{line}", file=stream, flush=True)


def _check_part_bounds(part: Part) -> None:
    if part.end_ms > CHECK.end_ms:
        raise PartClosedError(f"Part {part.name!r} ends after CHECK and is closed")
    if part.warm_ms < 0 or part.end_ms <= part.first_ms:
        raise RefusalError(f"Invalid Part bounds: {part!r}")
    if part.first_ms % DAY_MS != 0 or part.end_ms % DAY_MS != 0 or part.warm_ms % DAY_MS != 0:
        raise RefusalError(f"Part bounds must align to whole UTC days: {part!r}")


def _part_months_check(part: Part) -> tuple[tuple[str, int, int], ...]:
    """Return `(label, start_ms, end_ms)` for every UTC calendar month lying whole inside `part`."""
    _check_part_bounds(part)
    first_dt = datetime.fromtimestamp(part.first_ms // 1_000, tz=UTC)
    end_dt = datetime.fromtimestamp(part.end_ms // 1_000, tz=UTC)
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


def _effective_months(part: Part) -> tuple[tuple[str, int, int], ...]:
    whole = _part_months_check(part)
    if whole:
        return whole
    return ((part.name, part.first_ms, part.end_ms),)


def _part_spec_check(part: Part) -> PartSpec:
    months = _part_months_check(part)
    n_days = (part.end_ms - part.first_ms) // DAY_MS
    if part.first_ms == CHECK.first_ms and part.end_ms == CHECK.end_ms and len(months) == CHECK_SPEC.n_months:
        return CHECK_SPEC
    return PartSpec(name=part.name, n_days=n_days, n_months=max(1, len(months)))


def _header_part_label(part: Part) -> str:
    whole = _part_months_check(part)
    if whole:
        return f"{part.name} {whole[0][0]} to {whole[-1][0]}"
    return part.name


def _module_sha256s() -> dict[str, str]:
    """Compute sha256 digests for `searchlook._module_sha256s`, `searchtwins`, and `searchcheck`."""
    hashes = searchlook._module_sha256s()
    extra = {
        "searchtwins": searchtwins,
        "searchcheck": sys.modules[__name__],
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


def _read_regular_bytes(path: Path, label: str) -> bytes:
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise RefusalError(f"{p}: {label} is missing or not a regular file")
    try:
        return p.read_bytes()
    except OSError as exc:
        raise RefusalError(f"{p}: cannot read {label}: {exc}") from exc


def _read_hashed_ascii_lines(path: Path, expected_sha: str, label: str) -> list[str]:
    sha = _validate_sha256(expected_sha, f"{label} sha256")
    raw = _read_regular_bytes(path, label)
    if hashlib.sha256(raw).hexdigest() != sha:
        raise RefusalError(f"{path}: {label} sha256 mismatch")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise RefusalError(f"{path}: {label} must be ASCII") from exc
    if "\r" in text:
        raise RefusalError(f"{path}: {label} must use LF line endings")
    lines = text.splitlines()
    if not lines:
        raise RefusalError(f"{path}: {label} is empty")
    return lines


def _validate_k_and_choice(idea: int, k_raw: Any, choice_raw: Any, name_raw: Any, label: str) -> Setting:
    raise_msg = f"{label}: invalid setting specification"
    if isinstance(idea, bool) or not isinstance(idea, int) or not (1 <= idea <= 8):
        raise RefusalError(raise_msg)
    if isinstance(k_raw, bool) or not isinstance(k_raw, (int, float)):
        raise RefusalError(f"{label}: invalid k for idea {idea}")
    k_val = float(k_raw)
    if not math.isfinite(k_val):
        raise RefusalError(f"{label}: non-finite k for idea {idea}")
    if not isinstance(choice_raw, list):
        raise RefusalError(f"{label}: choice must be a list for idea {idea}")
    if not isinstance(name_raw, str) or not name_raw:
        raise RefusalError(f"{label}: invalid name for idea {idea}")

    idea_obj = IDEAS[idea]
    if len(choice_raw) != len(idea_obj.choices):
        raise RefusalError(f"{label}: wrong choice length for idea {idea}")

    norm_choice: list[Any] = []
    if idea == 8:
        src_raw, tgt_raw, stp_raw = choice_raw
        if isinstance(src_raw, bool) or not isinstance(src_raw, int) or src_raw not in (5, 1, IDEA8_STAND_IN):
            raise RefusalError(f"{label}: invalid source for idea 8")
        if k_val not in IDEAS[src_raw].thresholds:
            raise RefusalError(f"{label}: invalid k for idea 8 source {src_raw}")
        if isinstance(tgt_raw, bool) or not isinstance(tgt_raw, int) or tgt_raw not in idea_obj.choices[1][1]:
            raise RefusalError(f"{label}: invalid target for idea 8")
        if isinstance(stp_raw, bool) or not isinstance(stp_raw, int) or stp_raw not in idea_obj.choices[2][1]:
            raise RefusalError(f"{label}: invalid stop for idea 8")
        norm_choice = [src_raw, tgt_raw, stp_raw]
    else:
        if k_val not in idea_obj.thresholds:
            raise RefusalError(f"{label}: invalid k for idea {idea}")
        for (_cname, allowed_vals), val in zip(idea_obj.choices, choice_raw, strict=True):
            matched: Any = None
            for opt in allowed_vals:
                if isinstance(opt, float):
                    if not isinstance(val, bool) and isinstance(val, (int, float)) and float(val) == opt:
                        matched = opt
                        break
                elif isinstance(opt, int):
                    if not isinstance(val, bool) and isinstance(val, int) and val == opt:
                        matched = opt
                        break
                elif isinstance(val, str) and val == opt:
                    matched = opt
                    break
            if matched is None:
                raise RefusalError(f"{label}: invalid choice value for idea {idea}")
            norm_choice.append(matched)

    c_names = [cname for cname, _vals in idea_obj.choices]
    expected_name = _format_choice_name(c_names, norm_choice)
    if name_raw != expected_name:
        raise RefusalError(f"{label}: setting name mismatch for idea {idea}")
    return Setting(idea=idea, number=0, k=k_val, choice=tuple(norm_choice), name=expected_name)


def _validate_setting_entry(entry: Mapping[str, Any], label: str) -> Setting:
    idea = entry.get("idea")
    number = entry.get("number")
    if isinstance(idea, bool) or not isinstance(idea, int) or not (1 <= idea <= 8):
        raise RefusalError(f"{label}: invalid idea")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise RefusalError(f"{label}: invalid setting number for idea {idea}")
    st = _validate_k_and_choice(idea, entry.get("k"), entry.get("choice"), entry.get("name"), label)
    return Setting(idea=st.idea, number=number, k=st.k, choice=st.choice, name=st.name)


def _verify_freeze(
    freeze_path: Path,
    freeze_hash: str,
    code_commit: str,
    module_hashes: Mapping[str, str],
) -> _VerifiedFreeze:
    sha = _validate_sha256(freeze_hash, "freeze sha256")
    commit = _validate_commit(code_commit)
    raw = _read_regular_bytes(freeze_path, "freeze file")
    if hashlib.sha256(raw).hexdigest() != sha:
        raise RefusalError(f"{freeze_path}: freeze sha256 mismatch")
    try:
        obj = json.loads(raw.decode("ascii"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError(f"{freeze_path}: invalid JSON in freeze file") from exc
    if not isinstance(obj, dict) or set(obj.keys()) != _FREEZE_KEYS:
        raise RefusalError(f"{freeze_path}: freeze JSON keys mismatch")

    rules_sha = _validate_sha256(obj["rules_sha256"], "freeze rules_sha256")
    plan_sha = _validate_sha256(obj["plan_sha256"], "freeze plan_sha256")
    counts_sha = _validate_sha256(obj["counts_sha256"], "freeze counts_sha256")
    table_sha = _validate_sha256(obj["table_sha256"], "freeze table_sha256")
    f_commit = _validate_commit(obj["commit"])
    if f_commit != commit:
        raise RefusalError(f"{freeze_path}: freeze commit does not match --code-commit")

    f_code = obj["code_sha256"]
    if not isinstance(f_code, dict):
        raise RefusalError(f"{freeze_path}: freeze code_sha256 must be a JSON object")
    for m_name, m_sha in f_code.items():
        if not isinstance(m_name, str):
            raise RefusalError(f"{freeze_path}: invalid module name in code_sha256")
        _validate_sha256(m_sha, f"freeze code_sha256[{m_name}]")
    if f_code != dict(module_hashes):
        raise RefusalError(f"{freeze_path}: freeze code_sha256 does not match running modules")

    raw_ideas = obj["ideas"]
    if not isinstance(raw_ideas, list) or not raw_ideas:
        raise RefusalError(f"{freeze_path}: freeze ideas list is empty or invalid")
    ideas_list: list[Setting] = []
    prev_idea = 0
    for item in raw_ideas:
        if not isinstance(item, dict) or set(item.keys()) != _FREEZE_IDEA_KEYS:
            raise RefusalError(f"{freeze_path}: invalid idea entry in freeze file")
        st = _validate_setting_entry(item, str(freeze_path))
        if st.idea <= prev_idea:
            raise RefusalError(f"{freeze_path}: freeze ideas must be strictly rising")
        prev_idea = st.idea
        ideas_list.append(st)

    data = FreezeData(
        freeze_sha256=sha,
        commit=f_commit,
        code_sha256=dict(sorted(f_code.items())),
        rules_sha256=rules_sha,
        plan_sha256=plan_sha,
        counts_sha256=counts_sha,
        table_sha256=table_sha,
        ideas=tuple(ideas_list),
    )
    return _VerifiedFreeze(
        freeze_path=Path(freeze_path),
        freeze_sha256=sha,
        code_commit=commit,
        module_hashes=dict(module_hashes),
        data=data,
    )


def _open_part_files(
    folder: Path,
    symbol: str,
    part: Part,
    *,
    verified: _VerifiedFreeze | None,
) -> list[Path]:
    """Sole caller opening `CHECK` files; re-verifies the freeze before reading beyond `LOOK`."""
    _check_part_bounds(part)
    if part.name == "CHECK" or part.end_ms > LOOK.end_ms:
        if not isinstance(verified, _VerifiedFreeze):
            raise PartClosedError(f"Part {part.name!r} is closed; a verified freeze is required")
        _verify_freeze(
            verified.freeze_path,
            verified.freeze_sha256,
            verified.code_commit,
            verified.module_hashes,
        )
        return part_files(folder, symbol, part, allow_check=True)
    return part_files(folder, symbol, part)


def _parse_step_b_table(
    table_path: Path,
    table_hash: str,
    counts_hash: str,
) -> tuple[dict[tuple[int, int], tuple[str, str, int]], dict[int, tuple[int, bool]], set[str]]:
    lines = _read_hashed_ascii_lines(table_path, table_hash, "step B table file")
    header_m = _STEP_B_HEADER_RE.fullmatch(lines[0])
    if header_m is None:
        raise RefusalError(f"{table_path}:1: invalid step B table header")
    if header_m.group(2) != counts_hash:
        raise RefusalError(f"{table_path}:1: step B header counts hash does not match --counts-hash")
    if lines[-1] != "STEP_B_TABLE_DONE 0":
        raise RefusalError(f"{table_path}: invalid step B closing line")

    b_rows: dict[tuple[int, int], tuple[str, str, int]] = {}
    bc_rows: dict[int, tuple[int, bool]] = {}
    dropped: set[str] = set()

    for line_no, line in enumerate(lines[1:-1], start=2):
        m_b = _B_LINE_RE.fullmatch(line)
        if m_b is not None:
            idea_no = int(m_b.group(1))
            num = int(m_b.group(2))
            k_str = m_b.group(3)
            name = m_b.group(4)
            trades = int(m_b.group(5))
            key = (idea_no, num)
            if key in b_rows:
                raise RefusalError(f"{table_path}:{line_no}: duplicate B line for idea {idea_no} setting {num}")
            b_rows[key] = (k_str, name, trades)
            continue

        m_bc = _B_C_LINE_RE.fullmatch(line)
        if m_bc is not None:
            idea_no = int(m_bc.group(1))
            chosen = int(m_bc.group(2))
            goes_on = m_bc.group(13) == "GOES-ON"
            if idea_no in bc_rows:
                raise RefusalError(f"{table_path}:{line_no}: duplicate B-C line for idea {idea_no}")
            bc_rows[idea_no] = (chosen, goes_on)
            continue

        m_dr = _B_DROPPED_RE.fullmatch(line)
        if m_dr is not None:
            dr_label = m_dr.group(1) if m_dr.group(1) is not None else f"8-{m_dr.group(2)}"
            if dr_label in dropped:
                raise RefusalError(f"{table_path}:{line_no}: duplicate B-DROPPED line for {dr_label}")
            dropped.add(dr_label)
            continue

        raise RefusalError(f"{table_path}:{line_no}: malformed line in step B table")

    for idea_no in MAIN_IDEAS:
        has_bc = idea_no in bc_rows
        has_dr = str(idea_no) in dropped
        if has_bc == has_dr:
            raise RefusalError(f"{table_path}: idea {idea_no} must appear in exactly one of B-C or B-DROPPED")

    if "8-4" in dropped and "8-1" not in dropped:
        raise RefusalError(f"{table_path}: B-DROPPED 8-4 present without B-DROPPED 8-1")
    for idea_no, (chosen, _goes_on) in bc_rows.items():
        if (idea_no, chosen) not in b_rows:
            raise RefusalError(f"{table_path}: B-C {idea_no} chosen setting {chosen} missing from B lines")
    return b_rows, bc_rows, dropped


def _read_step_b_counts(ledgers_dir: Path, counts_hash: str) -> dict[tuple[int, int], tuple[Setting, int | None]]:
    sha = _validate_sha256(counts_hash, "counts sha256")
    root = Path(ledgers_dir)
    if root.is_symlink() or not root.is_dir():
        raise RefusalError(f"{root}: ledgers directory is missing or not a directory")
    counts_path = root / COUNTS_FILENAME
    raw = _read_regular_bytes(counts_path, "counts.json")
    if hashlib.sha256(raw).hexdigest() != sha:
        raise RefusalError(f"{counts_path}: counts.json sha256 mismatch")
    try:
        obj = json.loads(raw.decode("ascii"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError(f"{counts_path}: invalid JSON in counts.json") from exc
    if not isinstance(obj, dict):
        raise RefusalError(f"{counts_path}: counts.json must be a JSON object")
    settings_entries = obj.get("settings")
    if not isinstance(settings_entries, list) or not settings_entries:
        raise RefusalError(f"{counts_path}: settings list is empty or invalid")

    out: dict[tuple[int, int], tuple[Setting, int | None]] = {}
    for entry in settings_entries:
        if not isinstance(entry, dict):
            raise RefusalError(f"{counts_path}: invalid setting entry")
        st = _validate_setting_entry(entry, str(counts_path))
        key = (st.idea, st.number)
        if key in out:
            raise RefusalError(f"{counts_path}: duplicate entry for idea {st.idea} setting {st.number}")
        rows_raw = entry.get("rows")
        exp_rows: int | None = None
        if rows_raw is not None:
            if isinstance(rows_raw, bool) or not isinstance(rows_raw, int) or rows_raw < 0:
                raise RefusalError(f"{counts_path}: invalid rows for idea {st.idea} setting {st.number}")
            exp_rows = rows_raw
        out[key] = (st, exp_rows)
    return out


def _build_freeze_bytes(
    *,
    ideas: Sequence[Setting],
    commit: str,
    module_hashes: Mapping[str, str],
    rules_sha256: str,
    plan_sha256: str,
    counts_sha256: str,
    table_sha256: str,
) -> tuple[bytes, str]:
    obj: dict[str, Any] = {
        "code_sha256": dict(sorted(module_hashes.items())),
        "commit": commit,
        "counts_sha256": counts_sha256,
        "ideas": [
            {
                "choice": list(st.choice),
                "idea": st.idea,
                "k": st.k,
                "name": st.name,
                "number": st.number,
            }
            for st in ideas
        ],
        "plan_sha256": plan_sha256,
        "rules_sha256": rules_sha256,
        "table_sha256": table_sha256,
    }
    raw = (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    return raw, hashlib.sha256(raw).hexdigest()


def _write_file_atomic(out_path: Path, data: bytes) -> None:
    if out_path.is_symlink() or out_path.exists():
        raise RefusalError(f"{out_path}: output file already exists")
    partial_path = out_path.with_name(f"{out_path.name}.partial")
    if partial_path.is_symlink() or partial_path.exists():
        raise RefusalError(f"{partial_path}: partial file already exists")
    if not out_path.parent.is_dir():
        raise RefusalError(f"{out_path.parent}: output parent directory does not exist")
    _write_all_bytes(partial_path, data)
    os.rename(partial_path, out_path)
    _fsync_dir(out_path.parent)


def run_freeze(
    *,
    table_path: Path,
    table_hash: str,
    ledgers_dir: Path,
    counts_hash: str,
    rules_path: Path,
    plan_path: Path,
    code_commit: str,
    out_path: Path,
    stdout: Any = None,
) -> list[str]:
    """Execute step D `freeze` from step B's stored table print and `counts.json`."""
    commit = _validate_commit(code_commit)
    t_sha = _validate_sha256(table_hash, "table sha256")
    c_sha = _validate_sha256(counts_hash, "counts sha256")
    b_rows, bc_rows, dropped = _parse_step_b_table(table_path, t_sha, c_sha)
    counts_map = _read_step_b_counts(ledgers_dir, c_sha)

    if set(b_rows.keys()) != set(counts_map.keys()):
        raise RefusalError("Step B table settings do not match counts.json settings")

    for key, (k_str, name, trades) in b_rows.items():
        st, exp_rows = counts_map[key]
        if _fmt_k(st.k) != k_str:
            raise RefusalError(
                f"k mismatch between step B table and counts.json for idea {st.idea} setting {st.number}"
            )
        if st.name != name:
            raise RefusalError(
                f"name mismatch between step B table and counts.json for idea {st.idea} setting {st.number}"
            )
        if exp_rows is not None and trades != exp_rows:
            raise RefusalError(
                f"trade count mismatch between step B table and counts.json for idea {st.idea} setting {st.number}"
            )

    sources8 = sorted({int(st.choice[0]) for (idea, _num), (st, _r) in counts_map.items() if idea == 8})
    if sources8:
        if 8 not in bc_rows:
            raise RefusalError("Idea 8 present in counts.json but missing B-C 8 line")
        if 5 not in sources8 and "8-5" not in dropped:
            raise RefusalError("Missing B-DROPPED 8-5 for absent source 5")
        if 5 in sources8 and "8-5" in dropped:
            raise RefusalError("Contradictory B-DROPPED 8-5 for present source 5")
        if 1 not in sources8 and "8-1" not in dropped:
            raise RefusalError("Missing B-DROPPED 8-1 for absent source 1")
        if 1 in sources8 and "8-1" in dropped:
            raise RefusalError("Contradictory B-DROPPED 8-1 for present source 1")
        if 1 in sources8 and IDEA8_STAND_IN in sources8:
            raise RefusalError("Idea 8 cannot contain both source 1 and stand-in source 4")
        if 1 not in sources8 and IDEA8_STAND_IN not in sources8 and "8-4" not in dropped:
            raise RefusalError("Missing B-DROPPED 8-4 when both 1 and 4 are absent")
        if IDEA8_STAND_IN in sources8 and "8-4" in dropped:
            raise RefusalError("Contradictory B-DROPPED 8-4 for present source 4")
    else:
        if 8 in bc_rows:
            raise RefusalError("B-C 8 present without any idea 8 settings in counts.json")
        for dr8 in ("8-5", "8-1", "8-4"):
            if dr8 not in dropped:
                raise RefusalError(f"Missing B-DROPPED {dr8} when no idea 8 settings exist")

    rules_sha = hashlib.sha256(_read_regular_bytes(rules_path, "rules file")).hexdigest()
    plan_sha = hashlib.sha256(_read_regular_bytes(plan_path, "plan file")).hexdigest()
    module_hashes = _module_sha256s()

    chosen_ideas: list[Setting] = []
    for idea_no in sorted(bc_rows.keys()):
        chosen_num, goes_on = bc_rows[idea_no]
        if not goes_on:
            continue
        st, _exp_rows = counts_map[(idea_no, chosen_num)]
        chosen_ideas.append(st)

    if not chosen_ideas:
        lines = ["D-NONE", "STEP_D_DONE 0"]
        _write_lines(lines, stdout=stdout)
        return lines

    freeze_bytes, freeze_sha = _build_freeze_bytes(
        ideas=chosen_ideas,
        commit=commit,
        module_hashes=module_hashes,
        rules_sha256=rules_sha,
        plan_sha256=plan_sha,
        counts_sha256=c_sha,
        table_sha256=t_sha,
    )
    _write_file_atomic(out_path, freeze_bytes)

    lines = [f"STEP D {freeze_sha}"]
    for st in chosen_ideas:
        lines.append(f"D {st.idea} {st.number} k {_fmt_k(st.k)} {st.name}")
    lines.append("STEP_D_DONE 0")
    _write_lines(lines, stdout=stdout)
    return lines


def _check_log_for_open(
    log_path: Path,
    freeze: FreezeData,
    commit: str,
    module_hashes: Mapping[str, str],
    second_opening: str | None,
    *,
    forbidden_dirs: Sequence[Path] = (),
) -> int:
    if second_opening is not None and second_opening not in ("broken", "defect"):
        raise RefusalError(f"Invalid --second-opening value {second_opening!r}")

    next_seq = _prepare_log(log_path, forbidden_dirs=forbidden_dirs)
    state = read_jsonl_log(log_path, allow_truncated_tail=False)
    check_events = [ev for ev in state.events if ev.get("event") == "check"]

    if second_opening is None:
        if check_events:
            raise RefusalError("Log already holds a check entry; CHECK is opened once")
        return next_seq

    if any(ev.get("mark") == "E2" or "second_opening" in ev for ev in check_events):
        raise RefusalError("Log already holds a second opening (mark E2); CHECK cannot be opened a third time")
    if not check_events:
        raise RefusalError("--second-opening requires one prior set of check lines in the log")
    if len(check_events) > len(freeze.ideas):
        raise RefusalError("--second-opening found more check lines than ideas in the freeze")
    if second_opening == "defect" and len(check_events) != len(freeze.ideas):
        raise RefusalError("--second-opening defect requires one whole set of check lines matching the freeze")

    ref_commit = check_events[0].get("commit")
    ref_code = check_events[0].get("code_sha256")
    ref_freeze = check_events[0].get("freeze_sha256")
    if not isinstance(ref_commit, str) or not isinstance(ref_code, dict) or not isinstance(ref_freeze, str):
        raise RefusalError("Prior check lines in log are malformed")

    for ev, st in zip(check_events, freeze.ideas[: len(check_events)], strict=True):
        if ev.get("mark") != "E":
            raise RefusalError("Prior check lines do not form a single first opening (mark E)")
        if ev.get("part") != "CHECK":
            raise RefusalError("Prior check line part is not CHECK")
        if ev.get("commit") != ref_commit or ev.get("code_sha256") != ref_code or ev.get("freeze_sha256") != ref_freeze:
            raise RefusalError("Prior check lines do not share one commit, code hash set, and freeze hash")
        if ev.get("idea") != st.idea or ev.get("setting") != st.number:
            raise RefusalError("Prior check lines do not match freeze ideas and setting numbers")
        ev_k = ev.get("k")
        if isinstance(ev_k, bool) or not isinstance(ev_k, (int, float)) or float(ev_k) != st.k:
            raise RefusalError("Prior check lines do not match freeze k values")
        ev_choice = ev.get("choice")
        if not isinstance(ev_choice, list) or ev_choice != list(st.choice):
            raise RefusalError("Prior check lines do not match freeze choices")

    if second_opening == "broken":
        if ref_commit != commit:
            raise RefusalError("--second-opening broken requires equal commit")
        if ref_code != dict(module_hashes):
            raise RefusalError("--second-opening broken requires equal module hashes")
        if ref_freeze != freeze.freeze_sha256:
            raise RefusalError("--second-opening broken requires equal freeze hash")
    else:
        if ref_commit == commit:
            raise RefusalError("--second-opening defect requires a different commit")

    return next_seq


def _log_check_ideas(
    ideas: Sequence[Setting],
    log_path: Path,
    seq: int,
    commit: str,
    part_name: str,
    module_hashes: Mapping[str, str],
    freeze_sha256: str,
    second_opening: str | None,
) -> int:
    mark = "E2" if second_opening is not None else "E"
    for st in ideas:
        event: dict[str, Any] = {
            "event": "check",
            "number": seq,
            "time": _utc_now().isoformat(),
            "commit": commit,
            "code_sha256": dict(module_hashes),
            "idea": st.idea,
            "setting": st.number,
            "k": st.k,
            "choice": list(st.choice),
            "part": part_name,
            "freeze_sha256": freeze_sha256,
            "mark": mark,
        }
        if second_opening is not None:
            event["second_opening"] = second_opening
        append_jsonl_event(log_path, event)
        seq += 1
    return seq


def _collect_from_iterators(
    day_iters: Sequence[Iterator[Day]],
    fundings: Sequence[FundingHistory],
    settings_list: Sequence[Setting],
    part: Part,
) -> CheckCollected:
    """First reading over ten coin `Day` iterators: signals, hourly prices, steps, and monthly thirds."""
    _check_part_bounds(part)
    if len(fundings) != N_COINS:
        raise ValueError(f"Expected {N_COINS} funding histories, got {len(fundings)}")

    first_s = part.first_ms // 1_000
    end_s = part.end_ms // 1_000
    sig_end_s = end_s - HOLD_S_LONG
    n_days = (end_s - first_s) // DAY_S
    n_hours = (end_s - first_s) // HOUR_S

    eff_months = _effective_months(part)
    month_bounds_s = tuple((m_s // 1_000, m_e // 1_000) for _lbl, m_s, m_e in eff_months)
    n_months = len(eff_months)

    hourly = np.full((N_COINS, n_hours + 1), np.nan, dtype=np.float64)
    steps = np.zeros((N_COINS, n_days), dtype=np.int64)
    buffers: dict[tuple[int, int], _LookSignalBuffer] = {
        (st.idea, st.number): _LookSignalBuffer() for st in settings_list
    }
    thirds_out: list[list[np.ndarray]] = [[] for _ in range(N_COINS)]
    cur_m_idx = 0
    cur_m_widths: list[list[np.ndarray]] = [[] for _ in range(N_COINS)]

    for cur_days in _iter_parallel_days(day_iters):
        day_start_s = cur_days[0].start_s
        if day_start_s < first_s:
            continue
        if day_start_s >= end_s:
            break

        d_idx = (day_start_s - first_s) // DAY_S
        day_hr_base = (day_start_s - first_s) // HOUR_S
        is_last_day = day_start_s + DAY_S == end_s
        day_end_s = day_start_s + DAY_S

        for coin_idx, day in enumerate(cur_days):
            for hr in range(24):
                hourly[coin_idx, day_hr_base + hr] = float(day.last_price[PREFIX_S + hr * HOUR_S - 1])
            if is_last_day:
                hourly[coin_idx, n_hours] = float(day.last_price[TOTAL_S - 1])
            steps[coin_idx, d_idx] = int(day.step_e8)
            cur_m_widths[coin_idx].append(hour_widths(day))

        if cur_m_idx < n_months and day_end_s == month_bounds_s[cur_m_idx][1]:
            for coin_idx in range(N_COINS):
                w_all = (
                    np.concatenate(cur_m_widths[coin_idx])
                    if len(cur_m_widths[coin_idx]) > 1
                    else cur_m_widths[coin_idx][0]
                )
                thirds_out[coin_idx].append(thirds(w_all))
                cur_m_widths[coin_idx] = []
            cur_m_idx += 1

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

    return CheckCollected(
        signals={key: buf.freeze() for key, buf in buffers.items()},
        hourly=hourly,
        steps=steps,
        thirds=tuple(tuple(m_list) for m_list in thirds_out),
    )


def _month_mus(hourly: np.ndarray, part: Part) -> np.ndarray:
    """Compute average hourly move per ms (`[coin, month]`) for `part` up to `CHECK.end_ms`."""
    _check_part_bounds(part)
    arr = np.asarray(hourly, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"hourly must be 2D [coin, hour], got shape {arr.shape}")
    first_s = part.first_ms // 1_000
    end_s = part.end_ms // 1_000
    expected_len = (end_s - first_s) // HOUR_S + 1
    if arr.shape[1] != expected_len:
        raise ValueError(f"hourly has {arr.shape[1]} entries, expected {expected_len} for part {part.name!r}")

    n_coins = arr.shape[0]
    whole_months = _part_months_check(part)
    if whole_months:
        out = np.empty((n_coins, len(whole_months)), dtype=np.float64)
        for m_idx, (_label, m_start_ms, m_end_ms) in enumerate(whole_months):
            i0 = (m_start_ms - part.first_ms) // (HOUR_S * 1_000)
            i1 = (m_end_ms - part.first_ms) // (HOUR_S * 1_000)
            for coin_idx in range(n_coins):
                out[coin_idx, m_idx] = month_mu(arr[coin_idx, i0 : i1 + 1])
        return out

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


class _CheckWindow:
    """Rolling per-coin trade window up to `CHECK.end_ms`, optionally retaining `qty` for `fill_figures`."""

    def __init__(
        self,
        chunks: Iterable[ChunkArrays],
        *,
        symbol: str,
        first_ms: int,
        part_end_ms: int,
        keep_qty: bool = False,
    ) -> None:
        if part_end_ms > CHECK.end_ms:
            raise PartClosedError(f"Window end {part_end_ms} exceeds CHECK.end_ms")
        if part_end_ms <= first_ms:
            raise ValueError(f"Invalid Window bounds [{first_ms}, {part_end_ms}) for {symbol}")
        self._symbol = symbol
        self._first_ms = int(first_ms)
        self._part_end_ms = int(part_end_ms)
        self._keep_qty = bool(keep_qty)
        self._reader = _DayTradeReader(chunks)
        self._rt: np.ndarray = _EMPTY_I64
        self._price: np.ndarray = _EMPTY_F64
        self._qty: np.ndarray = _EMPTY_F64
        self._bc: np.ndarray = _EMPTY_BOOL
        self._gap: np.ndarray = _EMPTY_BOOL
        self._loaded_end_ms = -1
        self._tape: Tape | None = None

    @classmethod
    def from_files(
        cls,
        folder: Path,
        symbol: str,
        part: Part,
        *,
        verified: _VerifiedFreeze | None,
        keep_qty: bool = False,
    ) -> "_CheckWindow":
        _check_part_bounds(part)
        read_part = Part(name=part.name, first_ms=part.first_ms, end_ms=part.end_ms, warm_ms=DAY_MS)
        paths = _open_part_files(folder, symbol, read_part, verified=verified)
        return cls(
            iter_rows(paths, symbol=symbol),
            symbol=symbol,
            first_ms=part.first_ms,
            part_end_ms=part.end_ms,
            keep_qty=keep_qty,
        )

    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def tape(self) -> Tape:
        if self._tape is None:
            raise RuntimeError(f"Window for {self._symbol} has not been advanced")
        return self._tape

    @property
    def qty(self) -> np.ndarray:
        if not self._keep_qty:
            raise RuntimeError(f"Window for {self._symbol} was opened without keep_qty")
        return self._qty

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
        new_rt, new_price, new_qty, new_maker, new_gap = self._reader.read_before(target_end_ms)
        if len(new_rt) > 0:
            new_bc = ~new_maker
            self._rt = _concat_nonempty(self._rt, new_rt)
            self._price = _concat_nonempty(self._price, new_price)
            if self._keep_qty:
                self._qty = _concat_nonempty(self._qty, new_qty)
            self._bc = _concat_nonempty(self._bc, new_bc)
            self._gap = _concat_nonempty(self._gap, new_gap)
        self._loaded_end_ms = target_end_ms

    def advance_to_span(self, start_ms: int, end_ms: int) -> Tape:
        """Slide the window to cover `[start_ms - 60 s, min(end_ms, part_end_ms))`."""
        if start_ms < self._first_ms or start_ms >= self._part_end_ms:
            raise ValueError(f"start_ms {start_ms} outside [{self._first_ms}, {self._part_end_ms})")
        keep_from_ms = start_ms - LOOK_BACK_MS
        target_end_ms = min(end_ms, self._part_end_ms)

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
            self._qty = _EMPTY_F64
            self._bc = _EMPTY_BOOL
            self._gap = _EMPTY_BOOL
            self._loaded_end_ms = keep_from_ms
        elif len(self._rt) > 0:
            cut = int(np.searchsorted(self._rt, keep_from_ms, side="left"))
            if cut > 0:
                self._rt = self._rt[cut:].copy()
                self._price = self._price[cut:].copy()
                if self._keep_qty:
                    self._qty = self._qty[cut:].copy()
                self._bc = self._bc[cut:].copy()
                self._gap = self._gap[cut:].copy()

        self._load_through(target_end_ms)
        return self._rebuild_tape()

    def advance_to(self, day_start_ms: int) -> Tape:
        """Slide the window to cover `[day_start_ms - 60 s, min(day_start_ms + 5 d, part_end_ms))`."""
        return self.advance_to_span(day_start_ms, day_start_ms + WINDOW_AHEAD_DAYS * DAY_MS)

    def grow(self) -> bool:
        """Extend the window by one day, clamped to `part_end_ms`. Returns False if already at part end."""
        if self._loaded_end_ms >= self._part_end_ms:
            return False
        target_end_ms = min(self._loaded_end_ms + DAY_MS, self._part_end_ms)
        self._load_through(target_end_ms)
        self._rebuild_tape()
        return True


def _replay_one_order(
    win: _CheckWindow,
    funding: FundingHistory,
    mus: np.ndarray,
    whole_months: tuple[tuple[str, int, int], ...],
    month_starts_ms: np.ndarray,
    coin_idx: int,
    order: Order,
    delay_ms: int,
) -> OrderOutcome:
    while True:
        try:
            res = rest(win.tape, order, delay_ms=delay_ms)
            if res.kind == "filled":
                plain_ex = hold(win.tape, order, res, funding, delay_ms=delay_ms)
                mu_val = _mu_for_fill(mus, whole_months, month_starts_ms, coin_idx, res.end_ms)
                nr_ex = hold(win.tape, order, res, funding, mu=mu_val, delay_ms=delay_ms)
                return OrderOutcome(rest=res, plain_exit=plain_ex, no_rise_exit=nr_ex, mu=mu_val)
            return OrderOutcome(rest=res, plain_exit=None, no_rise_exit=None, mu=None)
        except TapeShortError as exc:
            if not win.grow():
                raise ReplayShortError(f"coin {win.symbol} s {order.s}: {exc}") from exc


def _run_accounts(
    settings_list: Sequence[Setting],
    signal_map: Mapping[tuple[int, int], LookSignals],
    part: Part,
    *,
    windows: Sequence[_CheckWindow] | None = None,
    fundings: Sequence[FundingHistory] | None = None,
    mus: np.ndarray | None = None,
    run_order: Callable[[int, Order, int], OrderOutcome] | None = None,
) -> tuple[dict[tuple[int, int, int], SettingCounts], dict[tuple[int, int, int], list[_FilledRow]]]:
    """Run each idea's account independently at 1 s and 3 s delays over all days of `part`."""
    _check_part_bounds(part)
    first_s = part.first_ms // 1_000
    end_s = part.end_ms // 1_000
    n_days = (part.end_ms - part.first_ms) // DAY_MS
    whole_months = _part_months_check(part)
    month_starts_ms = np.array([m[1] for m in whole_months], dtype=np.int64)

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

    run_keys = [(st.idea, st.number, d_s) for d_s, _d_ms in DELAY_RUNS for st in settings_list]
    busy_until_ms: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, -1)
    last_accepted_s: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, -1)
    no_order: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, 0)
    skipped: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, 0)
    refused: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, 0)
    taken_back: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, 0)
    gap_cnt: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, 0)
    ran_out: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, 0)
    filled: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, 0)
    rows: dict[tuple[int, int, int], list[_FilledRow]] = {rk: [] for rk in run_keys}
    cursor: dict[tuple[int, int, int], int] = dict.fromkeys(run_keys, 0)

    for d_idx in range(n_days):
        day_start_s = first_s + d_idx * DAY_S
        day_end_s = day_start_s + DAY_S
        day_start_ms = day_start_s * 1_000
        day_cache: dict[tuple[int, bool, int, float, int, float, float, float | None, int], OrderOutcome] = {}
        advanced_coins: set[int] = set()

        for d_s, d_ms in DELAY_RUNS:
            for st in settings_list:
                s_key = (st.idea, st.number)
                rk = (st.idea, st.number, d_s)
                s_sorted, sig, n = sorted_data[s_key]
                pos = cursor[rk]
                if pos >= n or int(s_sorted[pos]) >= day_end_s:
                    continue

                cur_busy = busy_until_ms[rk]
                cur_last_s = last_accepted_s[rk]
                cur_no_order = no_order[rk]
                cur_skipped = skipped[rk]
                cur_refused = refused[rk]
                cur_taken_back = taken_back[rk]
                cur_gap = gap_cnt[rk]
                cur_ran_out = ran_out[rk]
                cur_filled = filled[rk]
                st_rows = rows[rk]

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
                        d_ms,
                    )
                    outcome = day_cache.get(cache_key)
                    if outcome is None:
                        if run_order is not None:
                            outcome = run_order(coin_idx, order, d_ms)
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
                                d_ms,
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
                        if outcome.plain_exit.kind == "part_end":
                            cur_busy = part.end_ms
                        else:
                            cur_busy = outcome.plain_exit.end_ms
                        st_rows.append(
                            _FilledRow(
                                idea=st.idea,
                                setting=st.number,
                                coin_idx=coin_idx,
                                is_buy=is_buy,
                                s=cur_s,
                                kind_code=int(sig.kind[pos]),
                                rest_s=order.rest_s,
                                E=order.price,
                                target=order.target,
                                stop=order.stop,
                                take_back=tb_val,
                                F=outcome.rest.end_ms,
                                mu=outcome.mu,
                                plain_exit=outcome.plain_exit,
                                no_rise_exit=outcome.no_rise_exit,
                            )
                        )
                    else:
                        raise ValueError(f"Unknown rest outcome kind: {r_kind!r}")
                    pos += 1

                cursor[rk] = pos
                busy_until_ms[rk] = cur_busy
                last_accepted_s[rk] = cur_last_s
                no_order[rk] = cur_no_order
                skipped[rk] = cur_skipped
                refused[rk] = cur_refused
                taken_back[rk] = cur_taken_back
                gap_cnt[rk] = cur_gap
                ran_out[rk] = cur_ran_out
                filled[rk] = cur_filled

    counts_out: dict[tuple[int, int, int], SettingCounts] = {}
    for d_s, _d_ms in DELAY_RUNS:
        for st in settings_list:
            rk = (st.idea, st.number, d_s)
            n_sig = sorted_data[(st.idea, st.number)][2]
            counts_out[rk] = SettingCounts(
                idea=st.idea,
                number=st.number,
                k=st.k,
                choice=st.choice,
                name=st.name,
                signals=n_sig,
                no_order=no_order[rk],
                skipped=skipped[rk],
                refused=refused[rk],
                taken_back=taken_back[rk],
                gap=gap_cnt[rk],
                ran_out=ran_out[rk],
                filled=filled[rk],
            )
    return counts_out, rows


def _run_third_reading(
    settings_list: Sequence[Setting],
    rows_by_key: Mapping[tuple[int, int, int], Sequence[_FilledRow]],
    fundings: Sequence[FundingHistory],
    steps: np.ndarray,
    thirds_by_month: Sequence[Sequence[np.ndarray]],
    part: Part,
    *,
    twin_seed: int,
    window_factory: Callable[[int], _CheckWindow],
) -> dict[tuple[int, int, int], dict[int, tuple[TwinSet, FillFigures, float]]]:
    """Third reading: coin by coin and month by month, compute twins, excess, and fill figures."""
    eff_months = _effective_months(part)
    month_starts_s = np.array([m_s // 1_000 for _lbl, m_s, _m_e in eff_months], dtype=np.int64)
    part_first_s = part.first_ms // 1_000

    # Group row indices by (coin_idx, month_of_s).
    by_coin_month: dict[int, dict[int, list[tuple[tuple[int, int, int], int, _FilledRow]]]] = {}
    for d_s, _d_ms in DELAY_RUNS:
        for st in settings_list:
            rk = (st.idea, st.number, d_s)
            for r_idx, row in enumerate(rows_by_key[rk]):
                m_idx = int(np.searchsorted(month_starts_s, row.s, side="right")) - 1
                if m_idx < 0 or m_idx >= len(eff_months):
                    raise ValueError(f"Signal second {row.s} outside months of part {part.name!r}")
                by_coin_month.setdefault(row.coin_idx, {}).setdefault(m_idx, []).append((rk, r_idx, row))

    results: dict[tuple[int, int, int], dict[int, tuple[TwinSet, FillFigures, float]]] = {
        (st.idea, st.number, d_s): {} for d_s, _d_ms in DELAY_RUNS for st in settings_list
    }

    for coin_idx in range(N_COINS):
        month_map = by_coin_month.get(coin_idx)
        if not month_map:
            continue
        win = window_factory(coin_idx)
        funding = fundings[coin_idx]
        step_row = steps[coin_idx]

        def step_of(u_sec: int, _sr: np.ndarray = step_row, _fs: int = part_first_s) -> int:
            return int(_sr[(u_sec - _fs) // DAY_S])

        for m_idx in sorted(month_map.keys()):
            _m_lbl, m_start_ms, m_end_ms = eff_months[m_idx]
            m_first_s = m_start_ms // 1_000
            third_of = thirds_by_month[coin_idx][m_idx]
            win.advance_to_span(m_start_ms, m_end_ms + THIRD_AHEAD_DAYS * DAY_MS)
            cell_cache: dict[tuple[int, int], np.ndarray] = {}
            trade_cache: dict[
                tuple[bool, int, int, int, float, float, float, float | None, int],
                tuple[TwinSet, FillFigures, float],
            ] = {}

            for rk, r_idx, row in month_map[m_idx]:
                d_s = rk[2]
                d_ms = DELAY_1S_MS if d_s == 1 else DELAY_3S_MS
                c_key = (
                    row.is_buy,
                    row.s,
                    row.kind_code,
                    row.rest_s,
                    row.E,
                    row.target,
                    row.stop,
                    row.take_back,
                    d_ms,
                )
                cached = trade_cache.get(c_key)
                if cached is None:
                    order = Order(
                        is_buy=row.is_buy,
                        s=row.s,
                        price=row.E,
                        rest_s=row.rest_s,
                        target=row.target,
                        stop=row.stop,
                        take_back=row.take_back,
                    )
                    kind_str = KIND_TOUCH if row.kind_code == KIND_CODE_TOUCH else KIND_LAID
                    block = (row.s % DAY_S) // SIX_HOURS_S
                    t_val = int(third_of[row.s - m_first_s])
                    cell_key = (block, t_val)
                    cell_s = cell_cache.get(cell_key)
                    if cell_s is None:
                        cell_s = cell(m_first_s, third_of, row.s)
                        cell_cache[cell_key] = cell_s
                    picks = draws(twin_seed, coin_idx, row.s, len(cell_s))

                    while True:
                        try:
                            res_r = rest(win.tape, order, delay_ms=d_ms)
                            if res_r.kind != "filled" or res_r.end_ms != row.F:
                                raise RuntimeError(
                                    f"Third reading fill mismatch for {COINS[coin_idx]} s={row.s} delay={d_s}s"
                                )
                            plain_ex = hold(win.tape, order, res_r, funding, delay_ms=d_ms)
                            if plain_ex.end_ms != row.plain_exit.end_ms or plain_ex.price != row.plain_exit.price:
                                raise RuntimeError(
                                    f"Third reading exit mismatch for {COINS[coin_idx]} s={row.s} delay={d_s}s"
                                )
                            ff = fill_figures(win.tape, win.qty, order, res_r, plain_ex, delay_ms=d_ms)
                            p_s = float(win.tape.price[win.tape.last_before(row.s * 1_000)])
                            parent = Parent(
                                coin_idx=coin_idx,
                                is_buy=row.is_buy,
                                s=row.s,
                                kind=kind_str,
                                rest_s=row.rest_s,
                                price=row.E,
                                target=row.target,
                                stop=row.stop,
                                take_back=row.take_back,
                                p_s=p_s,
                            )
                            ts = find_twins(
                                parent,
                                win.tape,
                                funding,
                                cell_s,
                                picks,
                                step_of,
                                part.end_ms,
                                delay_ms=d_ms,
                            )
                            ex_val = excess(plain_ex.result_bp, ts.twins)
                            cached = (ts, ff, ex_val)
                            trade_cache[c_key] = cached
                            break
                        except TapeShortError as exc:
                            if not win.grow():
                                raise ReplayShortError(f"coin {win.symbol} s {row.s}: {exc}") from exc

                results[rk][r_idx] = cached
    return results


def _rows_to_table(
    rows: Sequence[_FilledRow],
    twins_map: Mapping[int, tuple[TwinSet, FillFigures, float]],
    mu_source: str,
) -> pa.Table:
    schema = _CHECK_LEDGER_SCHEMA.with_metadata({b"mu_source": mu_source.encode("ascii")})
    n = len(rows)
    if n == 0:
        cols = [pa.array([], type=field.type) for field in _CHECK_LEDGER_SCHEMA]
        return pa.Table.from_arrays(cols, schema=schema)

    order = sorted(range(n), key=lambda i: (rows[i].F, rows[i].s, COINS[rows[i].coin_idx], -1 if rows[i].is_buy else 1))
    data: dict[str, list[Any]] = {field.name: [] for field in _CHECK_LEDGER_SCHEMA}
    for i in order:
        r = rows[i]
        ts, ff, ex_val = twins_map[i]
        pe = r.plain_exit
        ne = r.no_rise_exit
        has_20 = len(ts.twins) == MAX_TWINS

        data["idea"].append(r.idea)
        data["setting"].append(r.setting)
        data["coin"].append(COINS[r.coin_idx])
        data["side"].append(SIDE_BUY_SIGN if r.is_buy else SIDE_SELL_SIGN)
        data["s"].append(r.s)
        data["F"].append(r.F)
        data["end"].append(pe.end_ms)
        data["E"].append(r.E)
        data["X"].append(pe.price)
        data["result"].append(pe.result_bp)
        data["end_no_rise"].append(ne.end_ms)
        data["X_no_rise"].append(ne.price)
        data["result_no_rise"].append(ne.result_bp)
        data["excess"].append(ex_val if has_20 else None)
        data["twins"].append([t.u for t in ts.twins] if has_20 else None)

        data["kind"].append(KIND_TOUCH if r.kind_code == KIND_CODE_TOUCH else KIND_LAID)
        data["rest_s"].append(r.rest_s)
        data["target"].append(r.target)
        data["stop"].append(r.stop)
        data["mu"].append(r.mu)
        data["end_kind"].append(pe.kind)
        data["resting"].append(pe.resting)
        data["ahead"].append(pe.ahead)
        data["funding"].append(pe.funding_bp)
        data["no_rise_end_kind"].append(ne.kind)
        data["no_rise_resting"].append(ne.resting)
        data["no_rise_ahead"].append(ne.ahead)
        data["no_rise_funding"].append(ne.funding_bp)

        data["beyond_value"].append(ff.beyond_value)
        data["thin_beyond"].append(ff.thin_beyond)
        data["fill_value"].append(ff.fill_value)
        data["thin_fill"].append(ff.thin_fill)
        data["exit_fill_value"].append(None if math.isnan(ff.exit_fill_value) else ff.exit_fill_value)
        data["thin_exit_fill"].append(ff.thin_exit_fill)
        data["deep_later_ms"].append(ff.deep_later_ms)
        data["deep_same_ms"].append(ff.deep_same_ms)

        data["tried"].append(ts.tried)
        data["twin_price"].append([t.price for t in ts.twins] if has_20 else None)
        data["twin_resting"].append([t.resting for t in ts.twins] if has_20 else None)
        data["twin_funding"].append([t.funding_bp for t in ts.twins] if has_20 else None)
        data["twin_result"].append([t.result_bp for t in ts.twins] if has_20 else None)
        data["twin_result_6"].append([t.result_6_bp for t in ts.twins] if has_20 else None)
    return pa.table(data, schema=schema)


def _check_ledger_filename(idea: int, delay_s: int) -> str:
    return f"idea-{idea}-delay-{delay_s}.parquet"


def write_ledgers(
    out_dir: Path,
    part: Part,
    code_commit: str,
    module_hashes: Mapping[str, str],
    freeze_sha256: str,
    settings_list: Sequence[Setting],
    counts_map: Mapping[tuple[int, int, int], SettingCounts],
    tables_map: Mapping[tuple[int, int, int], pa.Table],
    *,
    forbidden_dirs: Sequence[Path] = (),
) -> str:
    """Write all step E Parquet ledgers and `counts.json` via `<out>.partial` and rename atomically."""
    _check_part_bounds(part)
    partial_dir = _check_out_dir_fresh(out_dir, forbidden_dirs=forbidden_dirs)
    partial_dir.mkdir(mode=0o755, exist_ok=False)

    file_entries: list[dict[str, Any]] = []
    for st in settings_list:
        for d_s, _d_ms in DELAY_RUNS:
            rk = (st.idea, st.number, d_s)
            cnt = counts_map[rk]
            tbl = tables_map[rk]
            fname = _check_ledger_filename(st.idea, d_s)
            sink = pa.BufferOutputStream()
            pq.write_table(tbl, sink)
            buf = sink.getvalue().to_pybytes()
            f_sha = hashlib.sha256(buf).hexdigest()
            _write_all_bytes(partial_dir / fname, buf)
            file_entries.append(
                {
                    "choice": list(cnt.choice),
                    "delay_s": d_s,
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

    mu_source = "whole_months" if _part_months_check(part) else part.name
    counts_obj: dict[str, Any] = {
        "code_sha256": dict(sorted(module_hashes.items())),
        "commit": code_commit,
        "end_ms": part.end_ms,
        "files": file_entries,
        "first_ms": part.first_ms,
        "freeze_sha256": freeze_sha256,
        "mu_source": mu_source,
        "part": part.name,
    }
    counts_bytes = (json.dumps(counts_obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    counts_sha = hashlib.sha256(counts_bytes).hexdigest()
    _write_all_bytes(partial_dir / COUNTS_FILENAME, counts_bytes)
    _fsync_dir(partial_dir)
    os.rename(partial_dir, out_dir)
    _fsync_dir(out_dir.parent)
    return counts_sha


def read_ledgers(folder: Path, counts_sha256: str) -> tuple[dict[str, Any], dict[tuple[int, int], pa.Table]]:
    """Read and verify step E `counts.json` and every Parquet ledger by sha256, schema, and row count."""
    expected_sha = _validate_sha256(counts_sha256, "counts sha256")
    root = Path(folder)
    if root.is_symlink() or not root.is_dir():
        raise RefusalError(f"{root}: ledgers directory is missing or not a directory")
    counts_path = root / COUNTS_FILENAME
    raw_counts = _read_regular_bytes(counts_path, "counts.json")
    if hashlib.sha256(raw_counts).hexdigest() != expected_sha:
        raise RefusalError(f"{counts_path}: counts.json sha256 mismatch")
    try:
        obj = json.loads(raw_counts.decode("ascii"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefusalError(f"{counts_path}: invalid JSON in counts.json") from exc
    if not isinstance(obj, dict):
        raise RefusalError(f"{counts_path}: counts.json must be a JSON object")

    for req_key in ("part", "commit", "code_sha256", "freeze_sha256", "first_ms", "end_ms", "files"):
        if req_key not in obj:
            raise RefusalError(f"{counts_path}: missing key {req_key}")
    _validate_sha256(obj["freeze_sha256"], "counts freeze_sha256")
    _validate_commit(obj["commit"])

    first_ms = obj["first_ms"]
    end_ms = obj["end_ms"]
    if (
        isinstance(first_ms, bool)
        or not isinstance(first_ms, int)
        or isinstance(end_ms, bool)
        or not isinstance(end_ms, int)
    ):
        raise RefusalError(f"{counts_path}: first_ms and end_ms must be integers")

    entries = obj["files"]
    if not isinstance(entries, list) or not entries:
        raise RefusalError(f"{counts_path}: files list is empty or invalid")

    tables: dict[tuple[int, int], pa.Table] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise RefusalError(f"{counts_path}: invalid file entry")
        idea = entry.get("idea")
        delay_s = entry.get("delay_s")
        fname = entry.get("file")
        exp_rows = entry.get("rows")
        exp_filled = entry.get("filled")
        exp_sha = entry.get("sha256")
        if (
            isinstance(idea, bool)
            or not isinstance(idea, int)
            or not (1 <= idea <= 8)
            or isinstance(delay_s, bool)
            or not isinstance(delay_s, int)
            or delay_s not in (1, 3)
        ):
            raise RefusalError(f"{counts_path}: invalid idea or delay_s")
        if not isinstance(fname, str) or _CHECK_LEDGER_FILE_RE.fullmatch(fname) is None:
            raise RefusalError(f"{counts_path}: invalid ledger file name")
        if fname != _check_ledger_filename(idea, delay_s):
            raise RefusalError(f"{counts_path}: mismatched ledger file name")
        if isinstance(exp_rows, bool) or not isinstance(exp_rows, int) or exp_rows < 0 or exp_rows != exp_filled:
            raise RefusalError(f"{counts_path}: invalid row count for {fname}")
        st = _validate_setting_entry(entry, str(counts_path))
        _validate_sha256(str(exp_sha), f"sha256 for {fname}")
        key = (idea, delay_s)
        if key in tables:
            raise RefusalError(f"{counts_path}: duplicate entry for idea {idea} delay {delay_s}")

        fpath = root / fname
        raw = _read_regular_bytes(fpath, "ledger file")
        if hashlib.sha256(raw).hexdigest() != exp_sha:
            raise RefusalError(f"{fpath}: ledger sha256 mismatch")
        try:
            tbl = pq.read_table(pa.BufferReader(raw))
        except (pa.ArrowException, OSError) as exc:
            raise RefusalError(f"{fpath}: cannot read Parquet ledger") from exc
        if tbl.schema.remove_metadata() != _CHECK_LEDGER_SCHEMA:
            raise RefusalError(f"{fpath}: unexpected ledger schema")
        if tbl.num_rows != exp_rows:
            raise RefusalError(f"{fpath}: ledger row count mismatch")
        for col_idx, field in enumerate(_CHECK_LEDGER_SCHEMA):
            if not field.nullable and tbl.column(col_idx).null_count > 0:
                raise RefusalError(f"{fpath}: unexpected null values in column {field.name}")
        if tbl.num_rows > 0:
            idea_col = tbl.column("idea").to_numpy(zero_copy_only=False)
            set_col = tbl.column("setting").to_numpy(zero_copy_only=False)
            if bool(np.any(idea_col != st.idea)) or bool(np.any(set_col != st.number)):
                raise RefusalError(f"{fpath}: row idea or setting mismatch")
            ex_null = tbl.column("excess").is_null().to_numpy(zero_copy_only=False)
            for tcol in _TWIN_LIST_COLS:
                col_obj = tbl.column(tcol)
                tc_null = col_obj.is_null().to_numpy(zero_copy_only=False)
                if not bool(np.array_equal(ex_null, tc_null)):
                    raise RefusalError(f"{fpath}: twin null mask mismatch in {tcol}")
                valid_lists = col_obj.filter(pa.array(~tc_null)).to_pylist()
                if any(len(lst) != MAX_TWINS for lst in valid_lists):
                    raise RefusalError(f"{fpath}: non-null twin list must have length {MAX_TWINS} in {tcol}")
        tables[key] = tbl

    ideas_seen = sorted({idea for idea, _d in tables})
    for idea in ideas_seen:
        if (idea, 1) not in tables or (idea, 3) not in tables:
            raise RefusalError(f"{counts_path}: idea {idea} requires both delay 1 and delay 3 ledgers")
    return obj, tables


def _verify_compare_file(
    compare_path: Path,
    compare_hash: str,
    freeze_sha256: str,
    counts_sha256: str,
    ideas: Sequence[int],
) -> None:
    lines = _read_hashed_ascii_lines(compare_path, compare_hash, "comparison file")
    if len(lines) != 3 + len(ideas):
        raise RefusalError(f"{compare_path}: unexpected number of lines in comparison file")
    m_fr = _CMP_FREEZE_RE.fullmatch(lines[0])
    if m_fr is None or m_fr.group(1) != freeze_sha256:
        raise RefusalError(f"{compare_path}:1: comparison freeze hash mismatch")
    m_cn = _CMP_COUNTS_RE.fullmatch(lines[1])
    if m_cn is None or m_cn.group(1) != counts_sha256:
        raise RefusalError(f"{compare_path}:2: comparison counts hash mismatch")
    if lines[-1] != "STEP_E_COMPARE_DONE 0":
        raise RefusalError(f"{compare_path}: invalid comparison closing line")
    for idx, (idea, line) in enumerate(zip(ideas, lines[2:-1], strict=True), start=3):
        m_id = _CMP_IDEA_RE.fullmatch(line)
        if m_id is None:
            raise RefusalError(f"{compare_path}:{idx}: malformed COMPARE line")
        if int(m_id.group(1)) != idea:
            raise RefusalError(f"{compare_path}:{idx}: comparison idea order mismatch")
        if m_id.group(2) != "equal":
            raise RefusalError(f"{compare_path}:{idx}: idea {idea} differs between programs")


def _to_ledger(table: pa.Table, part: Part) -> Ledger:
    """Convert one step E Parquet table to a `searchjudge.Ledger` using plain end time."""
    _check_part_bounds(part)
    if table.schema.remove_metadata() != _CHECK_LEDGER_SCHEMA:
        raise RefusalError("Ledger table schema mismatch")

    n = table.num_rows
    if n == 0:
        return Ledger(
            day=_EMPTY_I64.copy(),
            month=_EMPTY_I64.copy(),
            coin=_EMPTY_I64.copy(),
            side=np.empty(0, dtype=np.int8),
            end_ms=_EMPTY_I64.copy(),
            fill_ms=_EMPTY_I64.copy(),
            plain=_EMPTY_F64.copy(),
            no_rise=_EMPTY_F64.copy(),
            excess=_EMPTY_F64.copy(),
        )

    coin_strs = table.column("coin").to_pylist()
    try:
        coin_arr = np.array([COIN_INDEX[sym] for sym in coin_strs], dtype=np.int64)
    except KeyError as exc:
        raise RefusalError(f"Unknown coin symbol in ledger: {exc}") from exc

    side_arr = table.column("side").to_numpy(zero_copy_only=False).astype(np.int8, copy=False)
    end_ms = table.column("end").to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    fill_ms = table.column("F").to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    plain = table.column("result").to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    no_rise = table.column("result_no_rise").to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    excess_col = table.column("excess")
    excess_arr = excess_col.to_numpy(zero_copy_only=False).astype(np.float64, copy=True)
    if excess_col.null_count > 0:
        null_mask = excess_col.is_null().to_numpy(zero_copy_only=False)
        excess_arr[null_mask] = np.nan

    n_days = (part.end_ms - part.first_ms) // DAY_MS
    day_arr = (end_ms - part.first_ms) // DAY_MS
    if int(day_arr.min()) < 0 or int(day_arr.max()) >= n_days:
        raise RefusalError("Ledger trade end time falls outside part days")

    whole_months = _part_months_check(part)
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
        excess=excess_arr,
    )


def _ledger_6bp(table: pa.Table, base: Ledger) -> Ledger:
    """Build a `Ledger` with crossing exit fee set to 6 bp for both trade and twins (D15 7, P2)."""
    n = table.num_rows
    if n == 0:
        return base
    sides = table.column("side").to_numpy(zero_copy_only=False)
    e_arr = table.column("E").to_numpy(zero_copy_only=False)
    x_arr = table.column("X").to_numpy(zero_copy_only=False)
    r_flag = table.column("resting").to_numpy(zero_copy_only=False)
    f_arr = table.column("funding").to_numpy(zero_copy_only=False)
    xn_arr = table.column("X_no_rise").to_numpy(zero_copy_only=False)
    rn_flag = table.column("no_rise_resting").to_numpy(zero_copy_only=False)
    fn_arr = table.column("no_rise_funding").to_numpy(zero_copy_only=False)
    tw6_list = table.column("twin_result_6").to_pylist()

    plain6 = np.empty(n, dtype=np.float64)
    nr6 = np.empty(n, dtype=np.float64)
    ex6 = np.full(n, np.nan, dtype=np.float64)
    for i in range(n):
        is_buy = int(sides[i]) == SIDE_BUY_SIGN
        e_val = float(e_arr[i])
        p_val = (
            float(base.plain[i])
            if bool(r_flag[i])
            else result_bp(is_buy, e_val, float(x_arr[i]), False, float(f_arr[i]), cross_fee_bp=CROSS_FEE_SIX_BP)
        )
        n_val = (
            float(base.no_rise[i])
            if bool(rn_flag[i])
            else result_bp(is_buy, e_val, float(xn_arr[i]), False, float(fn_arr[i]), cross_fee_bp=CROSS_FEE_SIX_BP)
        )
        plain6[i] = p_val
        nr6[i] = n_val
        tw6 = tw6_list[i]
        if tw6 is not None:
            ex6[i] = p_val - math.fsum(float(v) for v in tw6) / float(MAX_TWINS)

    return Ledger(
        day=base.day,
        month=base.month,
        coin=base.coin,
        side=base.side,
        end_ms=base.end_ms,
        fill_ms=base.fill_ms,
        plain=plain6,
        no_rise=nr6,
        excess=ex6,
    )


def _safe_mean_arr(vals: np.ndarray) -> float | None:
    if len(vals) == 0:
        return None
    return math.fsum(float(x) for x in vals) / len(vals)


def _best_group(groups: np.ndarray, vals: np.ndarray, n_groups: int) -> int | None:
    if len(vals) == 0:
        return None
    counts = np.bincount(groups, minlength=n_groups)
    present = np.flatnonzero(counts > 0)
    if len(present) == 0:
        return None
    best_g = int(present[0])
    best_sum = math.fsum(float(x) for x in vals[groups == best_g])
    for g in present[1:]:
        g_int = int(g)
        g_sum = math.fsum(float(x) for x in vals[groups == g_int])
        if g_sum > best_sum:
            best_sum = g_sum
            best_g = g_int
    return best_g


def _no_best_coin_and_month(led: Ledger, n_months: int) -> float | None:
    """Mean of plain results after dropping all trades of the best coin and best month at once (P6)."""
    if len(led.plain) == 0:
        return None
    best_c = _best_group(led.coin, led.plain, N_COINS)
    best_m = _best_group(led.month, led.plain, n_months)
    if best_c is None or best_m is None:
        return None
    keep = (led.coin != best_c) & (led.month != best_m)
    return _safe_mean_arr(led.plain[keep])


def _piece_summaries(led: Ledger) -> list[_PieceSummary]:
    """Compute the three non-overlapping 3-month pieces of CHECK (D15 3.4, D15 7, P7)."""
    factor = ACCOUNT_FACTOR / BP_DENOM
    out: list[_PieceSummary] = []
    for label, months in CHECK_PIECE_SPECS:
        account = START_ACCOUNT
        peak = START_ACCOUNT
        lowest_ratio = 1.0
        hit_half = False
        month_rets: list[float | None] = []
        month_cnts: list[int] = []
        for m in months:
            mask = led.month == m
            cnt = int(np.count_nonzero(mask))
            month_cnts.append(cnt)
            m_start = account
            if cnt > 0:
                ends = led.end_ms[mask]
                fills = led.fill_ms[mask]
                coins = led.coin[mask]
                res = led.plain[mask]
                order = np.lexsort((coins, fills, ends))
                for idx in order:
                    g = 1.0 + factor * float(res[int(idx)])
                    if g < 0.0:
                        g = 0.0
                    account *= g
                    if account > peak:
                        peak = account
                    ratio = account / peak
                    if ratio < lowest_ratio:
                        lowest_ratio = ratio
                    if not (account > DRAWDOWN_FLOOR * peak):
                        hit_half = True
            month_rets.append(None if m_start == 0.0 else (account / m_start - 1.0))

        fewest = min(month_cnts)
        all_ret_ok = all(r is not None for r in month_rets)
        holds = False
        if all_ret_ok and not hit_half and fewest >= MIN_MONTH_TRADES:
            r0, r1, r2 = (float(r) for r in month_rets if r is not None)
            if min(r0, r1, r2) >= MIN_MONTHLY_RETURN and (r0 + r1 + r2) / 3.0 >= MIN_MEAN_MONTHLY_RETURN:
                holds = True
        out.append(
            _PieceSummary(
                label=label,
                returns=(month_rets[0], month_rets[1], month_rets[2]),
                fewest=fewest,
                lowest=lowest_ratio,
                holds=holds,
            )
        )
    return out


def _side_stats(led: Ledger, funding_arr: np.ndarray, side_sign: int) -> tuple[int, str, str, str, str]:
    """Return `(trades, mean, without-rise, excess, funding)` for buys or sells (D15 3.1, P5)."""
    mask = led.side == side_sign
    n = int(np.count_nonzero(mask))
    if n == 0:
        return 0, "none", "none", "none", "none"
    m_plain = _safe_mean_arr(led.plain[mask])
    m_nr = _safe_mean_arr(led.no_rise[mask])
    ex_vals = led.excess[mask]
    m_ex = _safe_mean_arr(ex_vals[~np.isnan(ex_vals)])
    signed_fund = -funding_arr[mask] if side_sign == SIDE_BUY_SIGN else funding_arr[mask]
    m_fund = _safe_mean_arr(signed_fund)
    return n, _fmt_mean(m_plain), _fmt_mean(m_nr), _fmt_mean(m_ex), _fmt_mean(m_fund)


def _format_variant_lines(
    prefix: str,
    idea_no: int,
    verdict: Any,
    led: Ledger,
    funding_arr: np.ndarray,
    *,
    include_c1: bool,
) -> list[str]:
    lines: list[str] = []
    if include_c1:
        c1 = verdict.condition("1")
        lines.append(f"{prefix}-1 {idea_no} months {int(c1.value) if c1.value is not None else 0} {_yn(c1.passed)}")
    c2p = verdict.condition("2_plain")
    c2n = verdict.condition("2_no_rise")
    lines.append(
        f"{prefix}-2 {idea_no} chance {float(c2p.value):.4f} {_yn(c2p.passed)} "
        f"without-rise {float(c2n.value):.4f} {_yn(c2n.passed)}"
    )
    c3p = verdict.condition("3_plain")
    c3n = verdict.condition("3_no_rise")
    c3e = verdict.condition("3_excess")
    lines.append(
        f"{prefix}-3 {idea_no} lower {_fmt_mean(c3p.value)} {_yn(c3p.passed)} "
        f"without-rise {_fmt_mean(c3n.value)} {_yn(c3n.passed)} "
        f"excess {_fmt_mean(c3e.value)} {_yn(c3e.passed)}"
    )
    c4cp = verdict.condition("4_no_best_coin_plain")
    c4cn = verdict.condition("4_no_best_coin_no_rise")
    c4mp = verdict.condition("4_no_best_month_plain")
    c4mn = verdict.condition("4_no_best_month_no_rise")
    lines.append(
        f"{prefix}-4 {idea_no} no-best-coin {_fmt_mean(c4cp.value)} {_yn(c4cp.passed)} "
        f"without-rise {_fmt_mean(c4cn.value)} {_yn(c4cn.passed)} "
        f"no-best-month {_fmt_mean(c4mp.value)} {_yn(c4mp.passed)} "
        f"without-rise {_fmt_mean(c4mn.value)} {_yn(c4mn.passed)}"
    )
    pieces = _piece_summaries(led)
    n_hold = 0
    for ps in pieces:
        if ps.holds:
            n_hold += 1
        r0, r1, r2 = ps.returns
        lines.append(
            f"{prefix}-PIECE {idea_no} {ps.label} "
            f"returns {_fmt_ret(r0)} {_fmt_ret(r1)} {_fmt_ret(r2)} "
            f"fewest {ps.fewest} lowest {ps.lowest:.4f} {_yn(ps.holds)}"
        )
    lines.append(f"{prefix}-PIECES {idea_no} {n_hold} of 3")
    for label, sign in (("buys", SIDE_BUY_SIGN), ("sells", SIDE_SELL_SIGN)):
        nt, mp, mn, me, mf = _side_stats(led, funding_arr, sign)
        lines.append(
            f"{prefix}-SIDE {idea_no} {label} trades {nt} mean {mp} without-rise {mn} excess {me} funding {mf}"
        )
    return lines


def _idea_e_lines(
    entry1: Mapping[str, Any],
    tbl1: pa.Table,
    tbl3: pa.Table,
    part: Part,
    spec: PartSpec,
    *,
    chance_seed: int,
    lower_seed: int,
    paths: int,
    rows: int,
) -> list[str]:
    idea_no = int(entry1["idea"])
    num = int(entry1["number"])
    k_str = _fmt_k(float(entry1["k"]))
    name = str(entry1["name"])
    led1 = _to_ledger(tbl1, part)
    n_trades = len(led1.plain)

    v1 = step_e(led1, spec, chance_seed=chance_seed, lower_seed=lower_seed, paths=paths, rows=rows)
    stop_tw = v1.condition("stop_twins")
    missing1 = int(np.count_nonzero(np.isnan(led1.excess)))

    if not stop_tw.passed:
        return [
            f"E {idea_no} {num} k {k_str} {name} trades {n_trades}",
            f"E-TWINS {idea_no} fewer-than-20 {missing1} of {n_trades} STOP",
            f"E-VERDICT {idea_no} STOPPED",
        ]

    m_plain = _safe_mean_arr(led1.plain)
    m_nr = _safe_mean_arr(led1.no_rise)
    m_ex = _safe_mean_arr(led1.excess[~np.isnan(led1.excess)])
    missing_sum = math.fsum(float(x) for x in led1.plain[np.isnan(led1.excess)]) if missing1 > 0 else 0.0

    c1 = v1.condition("1")
    c2p = v1.condition("2_plain")
    c2n = v1.condition("2_no_rise")
    c3p = v1.condition("3_plain")
    c3n = v1.condition("3_no_rise")
    c3e = v1.condition("3_excess")
    c4cp = v1.condition("4_no_best_coin_plain")
    c4cn = v1.condition("4_no_best_coin_no_rise")
    c4mp = v1.condition("4_no_best_month_plain")
    c4mn = v1.condition("4_no_best_month_no_rise")

    lines: list[str] = [
        f"E {idea_no} {num} k {k_str} {name} trades {n_trades} "
        f"mean {_fmt_mean(m_plain)} without-rise {_fmt_mean(m_nr)} excess {_fmt_mean(m_ex)}",
        f"E-1 {idea_no} months {int(c1.value) if c1.value is not None else 0} {_pf(c1.passed)}",
        f"E-2 {idea_no} chance {float(c2p.value):.4f} {_pf(c2p.passed)} "
        f"without-rise {float(c2n.value):.4f} {_pf(c2n.passed)}",
        f"E-3 {idea_no} lower {_fmt_mean(c3p.value)} {_pf(c3p.passed)} "
        f"without-rise {_fmt_mean(c3n.value)} {_pf(c3n.passed)} "
        f"excess {_fmt_mean(c3e.value)} {_pf(c3e.passed)}",
        f"E-4 {idea_no} no-best-coin {_fmt_mean(c4cp.value)} {_pf(c4cp.passed)} "
        f"without-rise {_fmt_mean(c4cn.value)} {_pf(c4cn.passed)} "
        f"no-best-month {_fmt_mean(c4mp.value)} {_pf(c4mp.passed)} "
        f"without-rise {_fmt_mean(c4mn.value)} {_pf(c4mn.passed)}",
        f"E-TWINS {idea_no} fewer-than-20 {missing1} of {n_trades} sum {missing_sum:.2f} GO",
        f"E-VERDICT {idea_no} {'HOLDS' if v1.passed else 'OUT'}",
    ]

    fund1 = tbl1.column("funding").to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    pieces1 = _piece_summaries(led1)
    n_hold1 = 0
    for ps in pieces1:
        if ps.holds:
            n_hold1 += 1
        r0, r1, r2 = ps.returns
        lines.append(
            f"SHOWN {idea_no} piece {ps.label} "
            f"returns {_fmt_ret(r0)} {_fmt_ret(r1)} {_fmt_ret(r2)} "
            f"fewest {ps.fewest} lowest {ps.lowest:.4f} {_yn(ps.holds)}"
        )
    lines.append(f"SHOWN {idea_no} pieces-that-hold {n_hold1} of 3")
    for label, sign in (("buys", SIDE_BUY_SIGN), ("sells", SIDE_SELL_SIGN)):
        nt, mp, mn, me, mf = _side_stats(led1, fund1, sign)
        lines.append(f"SHOWN {idea_no} {label} trades {nt} mean {mp} without-rise {mn} excess {me} funding {mf}")

    nbcm = _no_best_coin_and_month(led1, spec.n_months)
    thin_beyond = int(np.count_nonzero(tbl1.column("thin_beyond").to_numpy(zero_copy_only=False)))
    thin_fill = int(np.count_nonzero(tbl1.column("thin_fill").to_numpy(zero_copy_only=False)))
    rest_arr = tbl1.column("resting").to_numpy(zero_copy_only=False)
    n_resting = int(np.count_nonzero(rest_arr))
    thin_exit = int(np.count_nonzero(tbl1.column("thin_exit_fill").to_numpy(zero_copy_only=False) & rest_arr))
    deep_later = int(np.count_nonzero(tbl1.column("deep_later_ms").to_numpy(zero_copy_only=False)))

    lines.append(f"SHOWN {idea_no} no-best-coin-and-month {_fmt_mean(nbcm)}")
    lines.append(f"SHOWN {idea_no} traded-beyond-less-than-order {thin_beyond} of {n_trades}")
    lines.append(
        f"SHOWN {idea_no} filling-trade-less-than-order entries {thin_fill} of {n_trades} "
        f"resting-exits {thin_exit} of {n_resting}"
    )
    lines.append(f"SHOWN {idea_no} trades-at-eight-percent-against {deep_later}")

    # 6BP variant (same trades, crossing exit pays 6 bp including twins).
    led6 = _ledger_6bp(tbl1, led1)
    v6 = step_e(led6, spec, chance_seed=chance_seed, lower_seed=lower_seed, paths=paths, rows=rows)
    m6p = _safe_mean_arr(led6.plain)
    m6n = _safe_mean_arr(led6.no_rise)
    m6e = _safe_mean_arr(led6.excess[~np.isnan(led6.excess)])
    lines.append(f"6BP {idea_no} mean {_fmt_mean(m6p)} without-rise {_fmt_mean(m6n)} excess {_fmt_mean(m6e)}")
    lines.extend(_format_variant_lines("6BP", idea_no, v6, led6, fund1, include_c1=False))

    # 3S variant (separate account run with 3s delay; 2% stop does not halt printing).
    led3 = _to_ledger(tbl3, part)
    v3 = step_e(led3, spec, chance_seed=chance_seed, lower_seed=lower_seed, paths=paths, rows=rows)
    fund3 = tbl3.column("funding").to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    n3 = len(led3.plain)
    missing3 = int(np.count_nonzero(np.isnan(led3.excess)))
    m3p = _safe_mean_arr(led3.plain)
    m3n = _safe_mean_arr(led3.no_rise)
    m3e = _safe_mean_arr(led3.excess[~np.isnan(led3.excess)])
    lines.append(
        f"3S {idea_no} trades {n3} mean {_fmt_mean(m3p)} without-rise {_fmt_mean(m3n)} "
        f"excess {_fmt_mean(m3e)} fewer-than-20 {missing3}"
    )
    lines.extend(_format_variant_lines("3S", idea_no, v3, led3, fund3, include_c1=True))
    return lines


def table_lines(
    counts: Mapping[str, Any],
    tables: Mapping[tuple[int, int], pa.Table],
    counts_sha256: str,
    part: Part,
    *,
    chance_seed: int,
    lower_seed: int,
    paths: int = DEFAULT_PATHS,
    rows: int = DEFAULT_ROWS,
) -> list[str]:
    """Compute every figure of step E and return all output lines before printing."""
    _check_part_bounds(part)
    spec = _part_spec_check(part)
    if spec.n_days < BLOCK_DAYS:
        raise RefusalError(f"Part {part.name!r} has {spec.n_days} days, fewer than {BLOCK_DAYS} required for table")
    if spec.n_months != CHECK_SPEC.n_months:
        raise RefusalError(f"Part {part.name!r} must span {CHECK_SPEC.n_months} calendar months for step E table")

    commit = str(counts["commit"])
    freeze_sha = str(counts["freeze_sha256"])
    entries_by_key = {(int(e["idea"]), int(e["delay_s"])): e for e in counts["files"]}
    ideas = sorted({idea for idea, _d in entries_by_key})

    lines: list[str] = [
        f"STEP E code {commit} part {_header_part_label(part)} freeze {freeze_sha} counts {counts_sha256}"
    ]
    for idea_no in ideas:
        lines.extend(
            _idea_e_lines(
                entries_by_key[(idea_no, 1)],
                tables[(idea_no, 1)],
                tables[(idea_no, 3)],
                part,
                spec,
                chance_seed=chance_seed,
                lower_seed=lower_seed,
                paths=paths,
                rows=rows,
            )
        )
    lines.append("STEP_E_TABLE_DONE 0")
    return lines


def run_check(
    *,
    freeze_path: Path,
    freeze_hash: str,
    data_dir: Path,
    funding_dir: Path,
    funding_list: Path,
    log_path: Path,
    out_dir: Path,
    code_commit: str,
    open_check: bool,
    second_opening: str | None = None,
    twin_seed: int = TWIN_SEED,
    stdout: Any = None,
) -> int:
    """Execute step E `check` on `CHECK` in brief 62 item 4 order.

    After the item 4 refusals and folder existence checks, verifies trade file names and `.json` descriptions for all
    ten coins and reads funding with hashes before writing the log lines and before opening any trade file.
    """
    if not open_check:
        raise RefusalError("--open-check is required to open CHECK")
    commit = _validate_commit(code_commit)
    f_sha = _validate_sha256(freeze_hash, "freeze sha256")
    module_hashes = _module_sha256s()
    verified = _verify_freeze(freeze_path, f_sha, commit, module_hashes)
    freeze = verified.data

    partial_dir = _check_out_dir_fresh(out_dir)
    next_seq = _check_log_for_open(
        log_path,
        freeze,
        commit,
        module_hashes,
        second_opening,
        forbidden_dirs=(out_dir, partial_dir),
    )

    # All item 4 refusals passed before anything of data or funding is touched.
    if not data_dir.is_dir():
        raise RefusalError(f"{data_dir}: data directory does not exist")
    if not funding_dir.is_dir():
        raise RefusalError(f"{funding_dir}: funding directory does not exist")
    _check_out_dir_fresh(out_dir, forbidden_dirs=(data_dir, funding_dir))
    _prepare_log(log_path, forbidden_dirs=(data_dir, funding_dir, out_dir, partial_dir))
    # Check trade file names and sidecar descriptions (names only, nothing opened), then funding with hashes,
    # before writing the log lines so a wrong mount or missing file does not spend the one opening.
    coin_paths: list[list[Path]] = []
    for symbol in COINS:
        paths = _open_part_files(data_dir / symbol, symbol, CHECK, verified=verified)
        for p in paths:
            desc_path = p.with_suffix(".json")
            if desc_path.is_symlink() or not desc_path.is_file():
                raise RefusalError(f"{desc_path}: description file is missing or not a regular file")
        coin_paths.append(paths)
    funding_hashes = load_funding_hashes(funding_list)
    fundings = [read_funding(funding_dir, symbol, LAST_CHECK_MONTH, funding_hashes) for symbol in COINS]

    _log_check_ideas(
        freeze.ideas,
        log_path,
        next_seq,
        commit,
        "CHECK",
        module_hashes,
        freeze.freeze_sha256,
        second_opening,
    )

    warm_start_ms = CHECK.first_ms - CHECK.warm_ms
    day_iters = [
        days_from_chunks(
            iter_rows(paths, symbol=symbol),
            symbol=symbol,
            warm_start_ms=warm_start_ms,
            end_ms=CHECK.end_ms,
        )
        for symbol, paths in zip(COINS, coin_paths, strict=True)
    ]
    collected = _collect_from_iterators(day_iters, fundings, freeze.ideas, CHECK)
    signals_map = collected.signals
    hourly_arr = collected.hourly
    steps_arr = collected.steps
    thirds_data = collected.thirds
    del collected

    mus = _month_mus(hourly_arr, CHECK)
    del hourly_arr
    windows = [
        _CheckWindow.from_files(data_dir / symbol, symbol, CHECK, verified=verified, keep_qty=False) for symbol in COINS
    ]
    counts_map, rows_by_key = _run_accounts(
        freeze.ideas,
        signals_map,
        CHECK,
        windows=windows,
        fundings=fundings,
        mus=mus,
    )
    del windows, signals_map, mus

    twins_by_key = _run_third_reading(
        freeze.ideas,
        rows_by_key,
        fundings,
        steps_arr,
        thirds_data,
        CHECK,
        twin_seed=twin_seed,
        window_factory=lambda c_idx: _CheckWindow.from_files(
            data_dir / COINS[c_idx],
            COINS[c_idx],
            CHECK,
            verified=verified,
            keep_qty=True,
        ),
    )

    mu_source = "whole_months"
    tables_map: dict[tuple[int, int, int], pa.Table] = {}
    for st in freeze.ideas:
        for d_s, _d_ms in DELAY_RUNS:
            rk = (st.idea, st.number, d_s)
            tables_map[rk] = _rows_to_table(rows_by_key[rk], twins_by_key[rk], mu_source)

    counts_sha = write_ledgers(
        out_dir,
        CHECK,
        commit,
        module_hashes,
        freeze.freeze_sha256,
        freeze.ideas,
        counts_map,
        tables_map,
        forbidden_dirs=(data_dir, funding_dir),
    )
    _write_lines([f"STEP E LEDGERS {counts_sha}", "STEP_E_DONE 0"], stdout=stdout)
    return EXIT_OK


def run_table(
    *,
    ledgers_dir: Path,
    counts_hash: str,
    compare_path: Path,
    compare_hash: str,
    stdout: Any = None,
) -> list[str]:
    """Execute step E `table` only after verifying the comparison file shows every idea `equal`."""
    c_sha = _validate_sha256(counts_hash, "counts sha256")
    cmp_sha = _validate_sha256(compare_hash, "compare sha256")
    counts, tables = read_ledgers(ledgers_dir, c_sha)
    ideas = sorted({idea for idea, _d in tables})
    _verify_compare_file(compare_path, cmp_sha, str(counts["freeze_sha256"]), c_sha, ideas)

    first_ms = int(counts["first_ms"])
    end_ms = int(counts["end_ms"])
    part = Part(name=str(counts["part"]), first_ms=first_ms, end_ms=end_ms, warm_ms=WARM_MS)
    _check_part_bounds(part)
    lines = table_lines(
        counts,
        tables,
        c_sha,
        part,
        chance_seed=CHANCE_SEED,
        lower_seed=LOWER_END_SEED,
    )
    _write_lines(lines, stdout=stdout)
    return lines


def _valid_posting_seconds(day: Day, sec_end: int) -> np.ndarray:
    """Vectorized equivalent of `posting_valid` for one day up to `sec_end` (exclusive)."""
    hi_s = min(day.start_s + DAY_S, sec_end)
    if hi_s <= day.start_s:
        return _EMPTY_I64
    n = hi_s - day.start_s
    j0 = PREFIX_S - 1
    j1 = j0 + n
    secs = np.arange(day.start_s, hi_s, dtype=np.int64)
    cutoff = secs * 1_000 - POSTING_MAX_AGE_MS
    ok = (
        (day.last_sell_rt[j0:j1] >= cutoff)
        & (day.last_buy_rt[j0:j1] >= cutoff)
        & (day.last_gap_rt[j0:j1] < cutoff)
        & (day.last_sell_price[j0:j1] < day.last_buy_price[j0:j1])
    )
    return secs[ok]


def _round_bp_level(base_price: float, bp_offset: Decimal, step_e8: int, *, up: bool) -> float:
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        step_d = Decimal(step_e8) * STEP_UNIT
        level = Decimal(repr(base_price)) * (Decimal(1) + bp_offset / BP_SCALE)
        rounded = round_up(level, step_d) if up else round_down(level, step_d)
        return float(rounded)


def run_time(
    *,
    data_dir: Path,
    funding_dir: Path,
    funding_list: Path,
    symbol: str,
    month: str,
    trades: int,
    stdout: Any = None,
) -> tuple[float, float, int]:
    """Measure widths and synthetic twin searches on `LOOK` alone using test seed 68740.

    The third reading loads up to four days more than the month, and these are not measured here because they could
    lie after LOOK.
    """
    if symbol not in COINS:
        raise RefusalError(f"Unknown coin symbol {symbol!r}")
    if month not in MONTHS:
        if _MONTH_RE.fullmatch(month) is None:
            raise RefusalError(f"Invalid --month value {month!r} (expected YYYY-MM in 2023-02..2024-03)")
        raise RefusalError(f"Month {month!r} is outside LOOK active months 2023-02..2024-03")
    if isinstance(trades, bool) or not isinstance(trades, int) or trades < 1:
        raise RefusalError(f"Invalid --trades value {trades!r} (expected positive integer)")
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

    coin_idx = COIN_INDEX[symbol]
    first_s = first_ms // 1_000
    end_s = end_ms // 1_000
    sig_end_s = end_s - HOLD_S_LONG
    funding_hashes = load_funding_hashes(funding_list)
    funding = read_funding(funding_dir, symbol, month, funding_hashes)

    t0 = time.perf_counter()
    widths_list: list[np.ndarray] = []
    valid_list: list[np.ndarray] = []
    day_steps: list[int] = []
    for day in days(data_dir / symbol, symbol, part):
        if day.start_s < first_s:
            continue
        if day.start_s >= end_s:
            break
        widths_list.append(hour_widths(day))
        day_steps.append(int(day.step_e8))
        valid_list.append(_valid_posting_seconds(day, sig_end_s))
    all_widths = np.concatenate(widths_list) if len(widths_list) > 1 else widths_list[0]
    third_of = thirds(all_widths)
    valid_s = np.concatenate(valid_list) if valid_list else _EMPTY_I64
    t_widths = time.perf_counter() - t0

    t1 = time.perf_counter()
    if len(valid_s) > 0:
        rng = np.random.default_rng(TIME_SEED)
        chosen = rng.choice(valid_s, size=trades, replace=(len(valid_s) < trades))
        win = _CheckWindow.from_files(data_dir / symbol, symbol, part, verified=None, keep_qty=True)
        win.advance_to_span(first_ms, end_ms)
        cell_cache: dict[tuple[int, int], np.ndarray] = {}

        def step_of(u_sec: int) -> int:
            return day_steps[(u_sec - first_s) // DAY_S]

        n_touch = trades // 2
        for i, s_raw in enumerate(chosen):
            s_val = int(s_raw)
            step_e8 = step_of(s_val)
            if step_e8 <= 0:
                continue
            ba = posting_on_tape(win.tape, s_val)
            if ba is None:
                continue
            is_buy = i % 2 == 0
            is_touch = i < n_touch
            p_s = float(win.tape.price[win.tape.last_before(s_val * 1_000)])
            if is_touch:
                kind = KIND_TOUCH
                rest_s = TIME_TOUCH_REST_S
                order_price = ba[0] if is_buy else ba[1]
            else:
                kind = KIND_LAID
                rest_s = TIME_LAID_REST_S
                offset = -TIME_BP if is_buy else TIME_BP
                order_price = _round_bp_level(p_s, offset, step_e8, up=not is_buy)
            tgt = _round_bp_level(order_price, TIME_BP if is_buy else -TIME_BP, step_e8, up=is_buy)
            stp = _round_bp_level(order_price, -TIME_BP if is_buy else TIME_BP, step_e8, up=not is_buy)
            if is_buy and not (tgt > order_price and stp < order_price):
                continue
            if (not is_buy) and not (tgt < order_price and stp > order_price):
                continue
            order = Order(is_buy=is_buy, s=s_val, price=order_price, rest_s=rest_s, target=tgt, stop=stp)
            rest(win.tape, order)
            parent = Parent(
                coin_idx=coin_idx,
                is_buy=is_buy,
                s=s_val,
                kind=kind,
                rest_s=rest_s,
                price=order_price,
                target=tgt,
                stop=stp,
                take_back=None,
                p_s=p_s,
            )
            block = (s_val % DAY_S) // SIX_HOURS_S
            t_val = int(third_of[s_val - first_s])
            cell_key = (block, t_val)
            cell_s = cell_cache.get(cell_key)
            if cell_s is None:
                cell_s = cell(first_s, third_of, s_val)
                cell_cache[cell_key] = cell_s
            picks = draws(TIME_SEED, coin_idx, s_val, len(cell_s))
            find_twins(parent, win.tape, funding, cell_s, picks, step_of, end_ms)
    t_twins = time.perf_counter() - t1

    rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    unit = "bytes" if sys.platform == "darwin" else "kib"
    _write_lines([f"seconds widths {t_widths:.3f} twins {t_twins:.3f} maxrss {rss} {unit}"], stdout=stdout)
    return t_widths, t_twins, rss


def _example_ideas() -> tuple[Setting, ...]:
    out: list[Setting] = []
    for idea_no in MAIN_IDEAS:
        idea_obj = IDEAS[idea_no]
        k_val = idea_obj.thresholds[0]
        choice = tuple(vals[0] for _name, vals in idea_obj.choices)
        name = _format_choice_name([cname for cname, _vals in idea_obj.choices], choice)
        out.append(Setting(idea=idea_no, number=1, k=k_val, choice=choice, name=name))
    k5 = IDEAS[5].thresholds[0]
    choice8 = (5, IDEAS[8].choices[1][1][0], IDEAS[8].choices[2][1][0])
    name8 = _format_choice_name(("source", "target", "stop"), choice8)
    out.append(Setting(idea=8, number=1, k=k5, choice=choice8, name=name8))
    return tuple(out)


def run_example(*, log_path: Path, out_dir: Path, stdout: Any = None) -> str:
    """Run made-up freeze through `check` on synthetic ten-coin trades using test seed 68741."""
    if log_path.is_symlink() or log_path.exists():
        raise RefusalError(f"{log_path}: example log file already exists")
    partial_dir = _check_out_dir_fresh(out_dir)
    next_seq = _prepare_log(log_path, forbidden_dirs=(out_dir, partial_dir))

    warm_start_ms = DESIGN_FIRST_MS
    first_ms = warm_start_ms + EXAMPLE_WARM_DAYS * DAY_MS
    total_days = EXAMPLE_WARM_DAYS + EXAMPLE_ACTIVE_DAYS
    end_ms = warm_start_ms + total_days * DAY_MS
    part = Part(name=EXAMPLE_MONTH_LABEL, first_ms=first_ms, end_ms=end_ms, warm_ms=EXAMPLE_WARM_DAYS * DAY_MS)

    example_ideas = _example_ideas()
    module_hashes = _module_sha256s()
    fake_sha = hashlib.sha256(b"example").hexdigest()
    freeze_bytes, freeze_sha = _build_freeze_bytes(
        ideas=example_ideas,
        commit=EXAMPLE_FREEZE_COMMIT,
        module_hashes=module_hashes,
        rules_sha256=fake_sha,
        plan_sha256=fake_sha,
        counts_sha256=fake_sha,
        table_sha256=fake_sha,
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        freeze_path = Path(tmp_dir) / "freeze.json"
        freeze_path.write_bytes(freeze_bytes)
        verified = _verify_freeze(freeze_path, freeze_sha, EXAMPLE_FREEZE_COMMIT, module_hashes)
        freeze = verified.data

        _log_check_ideas(
            freeze.ideas,
            log_path,
            next_seq,
            EXAMPLE_FREEZE_COMMIT,
            EXAMPLE_MONTH_LABEL,
            module_hashes,
            freeze.freeze_sha256,
            None,
        )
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
        collected = _collect_from_iterators(day_iters, fundings, freeze.ideas, part)
        mus = _month_mus(collected.hourly, part)
        windows = [
            _CheckWindow(
                _example_coin_chunks(coin_idx, warm_start_ms, total_days),
                symbol=symbol,
                first_ms=first_ms,
                part_end_ms=end_ms,
                keep_qty=False,
            )
            for coin_idx, symbol in enumerate(COINS)
        ]
        counts_map, rows_by_key = _run_accounts(
            freeze.ideas,
            collected.signals,
            part,
            windows=windows,
            fundings=fundings,
            mus=mus,
        )
        twins_by_key = _run_third_reading(
            freeze.ideas,
            rows_by_key,
            fundings,
            collected.steps,
            collected.thirds,
            part,
            twin_seed=EXAMPLE_TWIN_SEED,
            window_factory=lambda c_idx: _CheckWindow(
                _example_coin_chunks(c_idx, warm_start_ms, total_days),
                symbol=COINS[c_idx],
                first_ms=first_ms,
                part_end_ms=end_ms,
                keep_qty=True,
            ),
        )
        tables_map = {
            (st.idea, st.number, d_s): _rows_to_table(
                rows_by_key[(st.idea, st.number, d_s)],
                twins_by_key[(st.idea, st.number, d_s)],
                EXAMPLE_MONTH_LABEL,
            )
            for st in freeze.ideas
            for d_s, _d_ms in DELAY_RUNS
        }
        counts_sha = write_ledgers(
            out_dir,
            part,
            EXAMPLE_FREEZE_COMMIT,
            module_hashes,
            freeze.freeze_sha256,
            freeze.ideas,
            counts_map,
            tables_map,
        )
    _write_lines([f"STEP E LEDGERS {counts_sha}", "STEP_E_DONE 0"], stdout=stdout, prefix=EXAMPLE_PREFIX)
    return counts_sha


def _hand_laid_check_table(
    idea: int,
    setting: int,
    plain_bp: float,
    no_rise_bp: float,
    twin_bp: float,
    *,
    missing_count: int = 0,
    trades_per_day: int = 4,
) -> pa.Table:
    n_days = CHECK_SPEC.n_days
    n = n_days * trades_per_day
    days_arr = np.repeat(np.arange(n_days, dtype=np.int64), trades_per_day)
    offsets = np.tile(np.arange(trades_per_day, dtype=np.int64), n_days)
    end_ms = CHECK.first_ms + days_arr * DAY_MS + 43_200_000 + offsets * 1_000
    fill_ms = end_ms - 60_000
    s_arr = (fill_ms // 1_000) - 5
    tw_base = [int(CHECK.first_ms // 1_000) + j * 10 for j in range(MAX_TWINS)]
    tw_res = [twin_bp] * MAX_TWINS

    data: dict[str, list[Any]] = {field.name: [] for field in _CHECK_LEDGER_SCHEMA}
    for i in range(n):
        is_buy = i % 2 == 0
        has_20 = i >= missing_count
        coin_sym = COINS[i % N_COINS]
        data["idea"].append(idea)
        data["setting"].append(setting)
        data["coin"].append(coin_sym)
        data["side"].append(SIDE_BUY_SIGN if is_buy else SIDE_SELL_SIGN)
        data["s"].append(int(s_arr[i]))
        data["F"].append(int(fill_ms[i]))
        data["end"].append(int(end_ms[i]))
        data["E"].append(100.0)
        data["X"].append(100.3 if is_buy else 99.7)
        data["result"].append(plain_bp)
        data["end_no_rise"].append(int(end_ms[i]))
        data["X_no_rise"].append(100.25 if is_buy else 99.75)
        data["result_no_rise"].append(no_rise_bp)
        data["excess"].append(plain_bp - twin_bp if has_20 else None)
        data["twins"].append(tw_base if has_20 else None)
        data["kind"].append(KIND_TOUCH)
        data["rest_s"].append(60)
        data["target"].append(100.3 if is_buy else 99.7)
        data["stop"].append(99.7 if is_buy else 100.3)
        data["mu"].append(0.0)
        data["end_kind"].append("target")
        data["resting"].append(True)
        data["ahead"].append(None)
        data["funding"].append(0.0)
        data["no_rise_end_kind"].append("target")
        data["no_rise_resting"].append(True)
        data["no_rise_ahead"].append(None)
        data["no_rise_funding"].append(0.0)
        data["beyond_value"].append(2_000.0)
        data["thin_beyond"].append(False)
        data["fill_value"].append(2_000.0)
        data["thin_fill"].append(False)
        data["exit_fill_value"].append(2_000.0)
        data["thin_exit_fill"].append(False)
        data["deep_later_ms"].append(False)
        data["deep_same_ms"].append(False)
        data["tried"].append(20 if has_20 else 400)
        data["twin_price"].append([100.3 if is_buy else 99.7] * MAX_TWINS if has_20 else None)
        data["twin_resting"].append([True] * MAX_TWINS if has_20 else None)
        data["twin_funding"].append([0.0] * MAX_TWINS if has_20 else None)
        data["twin_result"].append(tw_res if has_20 else None)
        data["twin_result_6"].append(tw_res if has_20 else None)
    return pa.table(data, schema=_CHECK_LEDGER_SCHEMA)


def run_example_table(*, stdout: Any = None) -> list[str]:
    """Print step E lines on hand-laid ledgers for three ideas: HOLDS (1), OUT (2), STOPPED (3)."""
    fake_sha = hashlib.sha256(b"example-table").hexdigest()
    entries = [
        {"idea": 1, "number": 1, "k": 3.0, "name": "a=0.333333 c=0.1", "delay_s": 1},
        {"idea": 1, "number": 1, "k": 3.0, "name": "a=0.333333 c=0.1", "delay_s": 3},
        {"idea": 2, "number": 1, "k": 3.0, "name": "a=0.333333 c=0.1", "delay_s": 1},
        {"idea": 2, "number": 1, "k": 3.0, "name": "a=0.333333 c=0.1", "delay_s": 3},
        {"idea": 3, "number": 1, "k": 1.0, "name": "w=120 m=1", "delay_s": 1},
        {"idea": 3, "number": 1, "k": 1.0, "name": "w=120 m=1", "delay_s": 3},
    ]
    tables: dict[tuple[int, int], pa.Table] = {
        (1, 1): _hand_laid_check_table(1, 1, 25.0, 20.0, 5.0),
        (1, 3): _hand_laid_check_table(1, 1, 22.0, 18.0, 5.0),
        (2, 1): _hand_laid_check_table(2, 1, -5.0, -8.0, 2.0),
        (2, 3): _hand_laid_check_table(2, 1, -6.0, -9.0, 2.0),
        (3, 1): _hand_laid_check_table(3, 1, 25.0, 20.0, 5.0, missing_count=30),
        (3, 3): _hand_laid_check_table(3, 1, 22.0, 18.0, 5.0, missing_count=30),
    }
    counts_obj: dict[str, Any] = {
        "commit": EXAMPLE_COMMIT,
        "end_ms": CHECK.end_ms,
        "files": entries,
        "first_ms": CHECK.first_ms,
        "freeze_sha256": fake_sha,
        "part": CHECK.name,
    }
    counts_sha = hashlib.sha256(json.dumps(counts_obj, sort_keys=True).encode("ascii")).hexdigest()
    lines = table_lines(
        counts_obj,
        tables,
        counts_sha,
        CHECK,
        chance_seed=EXAMPLE_TABLE_CHANCE_SEED,
        lower_seed=EXAMPLE_TABLE_LOWER_SEED,
    )
    _write_lines(lines, stdout=stdout, prefix=EXAMPLE_PREFIX)
    return lines


def _build_parser() -> _StrictParser:
    parser = _StrictParser(prog="searchcheck", add_help=True)
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_StrictParser)

    p_freeze = sub.add_parser("freeze", add_help=True)
    p_freeze.add_argument("--table", type=Path, required=True)
    p_freeze.add_argument("--table-hash", type=str, required=True)
    p_freeze.add_argument("--ledgers", type=Path, required=True)
    p_freeze.add_argument("--counts-hash", type=str, required=True)
    p_freeze.add_argument("--rules", type=Path, required=True)
    p_freeze.add_argument("--plan", type=Path, required=True)
    p_freeze.add_argument("--code-commit", type=str, required=True)
    p_freeze.add_argument("--out", type=Path, required=True)

    p_check = sub.add_parser("check", add_help=True)
    p_check.add_argument("--freeze", type=Path, required=True)
    p_check.add_argument("--freeze-hash", type=str, required=True)
    p_check.add_argument("--data", type=Path, required=True)
    p_check.add_argument("--funding", type=Path, required=True)
    p_check.add_argument("--funding-list", type=Path, required=True)
    p_check.add_argument("--log", type=Path, required=True)
    p_check.add_argument("--out", type=Path, required=True)
    p_check.add_argument("--code-commit", type=str, required=True)
    p_check.add_argument("--open-check", action="store_true", default=False)
    p_check.add_argument("--second-opening", type=str, choices=("broken", "defect"), default=None)

    p_table = sub.add_parser("table", add_help=True)
    p_table.add_argument("--ledgers", type=Path, required=True)
    p_table.add_argument("--counts-hash", type=str, required=True)
    p_table.add_argument("--compare", type=Path, required=True)
    p_table.add_argument("--compare-hash", type=str, required=True)

    p_time = sub.add_parser("time", add_help=True)
    p_time.add_argument("--data", type=Path, required=True)
    p_time.add_argument("--funding", type=Path, required=True)
    p_time.add_argument("--funding-list", type=Path, required=True)
    p_time.add_argument("--coin", type=str, required=True)
    p_time.add_argument("--month", type=str, required=True)
    p_time.add_argument("--trades", type=int, required=True)

    p_example = sub.add_parser("example", add_help=True)
    p_example.add_argument("--log", type=Path, required=True)
    p_example.add_argument("--out", type=Path, required=True)

    sub.add_parser("example-table", add_help=True)
    return parser


def main(
    argv: Iterable[str] | None = None,
    *,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    """Command-line entry point for `freeze`, `check`, `table`, `time`, `example`, and `example-table`."""
    parser = _build_parser()
    cmd = "searchcheck"
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        cmd = str(args.command)
        if cmd == "freeze":
            run_freeze(
                table_path=args.table,
                table_hash=args.table_hash,
                ledgers_dir=args.ledgers,
                counts_hash=args.counts_hash,
                rules_path=args.rules,
                plan_path=args.plan,
                code_commit=args.code_commit,
                out_path=args.out,
                stdout=stdout,
            )
            return EXIT_OK
        if cmd == "check":
            return run_check(
                freeze_path=args.freeze,
                freeze_hash=args.freeze_hash,
                data_dir=args.data,
                funding_dir=args.funding,
                funding_list=args.funding_list,
                log_path=args.log,
                out_dir=args.out,
                code_commit=args.code_commit,
                open_check=args.open_check,
                second_opening=args.second_opening,
                stdout=stdout,
            )
        if cmd == "table":
            run_table(
                ledgers_dir=args.ledgers,
                counts_hash=args.counts_hash,
                compare_path=args.compare,
                compare_hash=args.compare_hash,
                stdout=stdout,
            )
            return EXIT_OK
        if cmd == "time":
            run_time(
                data_dir=args.data,
                funding_dir=args.funding,
                funding_list=args.funding_list,
                symbol=args.coin,
                month=args.month,
                trades=args.trades,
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
