"""Tests for horizon.st1.searchcheck (step D freeze, step E check locks, dual-delay replay, twins, and print)."""

import builtins
import contextlib
import dataclasses
import hashlib
import inspect
import io
import json
import math
import os
import stat
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import horizon.st1.searchcheck as searchcheck_mod
import horizon.st1.searchjudge as searchjudge_mod
import horizon.st1.searchlook as searchlook_mod
from horizon.st1.aggtrades import DESIGN_FIRST_MS
from horizon.st1.fillorders import ChunkArrays
from horizon.st1.searchcheck import (
    _CHECK_LEDGER_SCHEMA,
    DELAY_1S_MS,
    DELAY_3S_MS,
    EXAMPLE_TABLE_CHANCE_SEED,
    EXAMPLE_TABLE_LOWER_SEED,
    EXAMPLE_TWIN_SEED,
    TIME_SEED,
    TWIN_SEED,
    _CheckWindow,
    _collect_from_iterators,
    _FilledRow,
    _month_mus,
    _rows_to_table,
    _run_accounts,
    _run_third_reading,
    _to_ledger,
    main,
    read_ledgers,
    run_check,
    run_example,
    run_example_table,
    run_freeze,
    run_table,
    run_time,
    table_lines,
    write_ledgers,
)
from horizon.st1.searchcount import (
    COINS,
    EXAMPLE_SEED,
    EXAMPLE_WARM_DAYS,
    N_COINS,
    RefusalError,
    _example_coin_chunks,
    _example_funding,
    _fmt_k,
)
from horizon.st1.searchdata import (
    CHECK,
    DAY_MS,
    DAY_S,
    HOUR_S,
    LOOK,
    Part,
    PartClosedError,
    days_from_chunks,
)
from horizon.st1.searchjudge import (
    ACCOUNT_FACTOR,
    BP_DENOM,
    CHECK_SPEC,
    Ledger,
)
from horizon.st1.searchlook import (
    _LEDGER_SCHEMA as LOOK_LEDGER_SCHEMA,
)
from horizon.st1.searchlook import (
    COUNTS_FILENAME,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    KIND_CODE_LAID,
    KIND_CODE_TOUCH,
    SIDE_BUY_SIGN,
    SIDE_SELL_SIGN,
    LookSignals,
    OrderOutcome,
    Picked,
    Setting,
    SettingCounts,
    Window,
    _first_two_picks,
    _format_choice_name,
    collect_from_iterators,
    empty_look_signals,
    month_mus,
    run_accounts,
)
from horizon.st1.searchlook import (
    settings as look_settings,
)
from horizon.st1.searchreplay import Exit, FundingHistory, Order, Rest, Tape
from horizon.st1.searchsignals import IDEA8_STAND_IN, IDEAS, KIND_LAID, KIND_TOUCH, SIDE_BUY, Signal
from horizon.st1.searchtwins import MAX_TWINS, FillFigures, Twin, TwinSet, find_twins
from tests.test_horizon_st1_searchcount import (
    _month_dummy_trade,
    _write_funding_csv,
    _write_reduced_month,
    _write_zip_and_sha,
)
from tests.test_horizon_st1_searchlook import _u2_stream, _with_fills

TEST_COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40
TEST_SEED_B = 68731
TEST_SEED_C = 68732
TEST_SEED_D = 68733


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_text_and_sha(path: Path, text: str) -> str:
    raw = text.encode("ascii")
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _setting_for(idea: int, number: int = 1, *, source8: int = 5, k_idx: int = 0, choice_idx: int = 0) -> Setting:
    idea_obj = IDEAS[idea]
    if idea == 8:
        k_val = idea_obj.thresholds[k_idx] if idea_obj.thresholds else IDEAS[source8].thresholds[k_idx]
        choice = (source8, idea_obj.choices[1][1][0], idea_obj.choices[2][1][0])
        name = _format_choice_name(("source", "target", "stop"), choice)
        return Setting(idea=8, number=number, k=k_val, choice=choice, name=name)
    k_val = idea_obj.thresholds[k_idx]
    choice = tuple(vals[choice_idx] for _cname, vals in idea_obj.choices)
    name = _format_choice_name([cname for cname, _vals in idea_obj.choices], choice)
    return Setting(idea=idea, number=number, k=k_val, choice=choice, name=name)


def _make_freeze_file(
    tmp_path: Path,
    ideas: Sequence[Setting],
    *,
    commit: str = TEST_COMMIT,
    code_sha256: dict[str, str] | None = None,
    name: str = "freeze.json",
) -> tuple[Path, str]:
    hashes = searchcheck_mod._module_sha256s() if code_sha256 is None else code_sha256
    fake_sha = _sha256_bytes(b"meta")
    raw, sha = searchcheck_mod._build_freeze_bytes(
        ideas=ideas,
        commit=commit,
        module_hashes=hashes,
        rules_sha256=fake_sha,
        plan_sha256=fake_sha,
        counts_sha256=fake_sha,
        table_sha256=fake_sha,
    )
    path = tmp_path / name
    path.write_bytes(raw)
    return path, sha


def _make_check_log_lines(
    ideas: Sequence[Setting],
    freeze_sha: str,
    *,
    commit: str = TEST_COMMIT,
    code_sha256: dict[str, str] | None = None,
    mark: str = "E",
    second_opening: str | None = None,
    start_seq: int = 1,
) -> list[dict[str, Any]]:
    hashes = searchcheck_mod._module_sha256s() if code_sha256 is None else code_sha256
    events: list[dict[str, Any]] = []
    seq = start_seq
    for st in ideas:
        ev: dict[str, Any] = {
            "event": "check",
            "number": seq,
            "time": "2024-04-01T00:00:00+00:00",
            "commit": commit,
            "code_sha256": dict(hashes),
            "idea": st.idea,
            "setting": st.number,
            "k": st.k,
            "choice": list(st.choice),
            "part": "CHECK",
            "freeze_sha256": freeze_sha,
            "mark": mark,
        }
        if second_opening is not None:
            ev["second_opening"] = second_opening
        events.append(ev)
        seq += 1
    return events


def _write_log(path: Path, events: Sequence[dict[str, Any]]) -> None:
    lines = [json.dumps(ev, sort_keys=True, ensure_ascii=True) + "\n" for ev in events]
    path.write_bytes("".join(lines).encode("ascii"))


def _read_log(path: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes().decode("ascii")
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def _make_compare_file(
    path: Path,
    freeze_sha: str,
    counts_sha: str,
    entries: Sequence[tuple[int, str]],
) -> str:
    lines = [
        f"STEP E COMPARE freeze {freeze_sha}",
        f"STEP E COMPARE counts {counts_sha}",
    ]
    for idea, status in entries:
        lines.append(f"COMPARE {idea} {status}")
    lines.append("STEP_E_COMPARE_DONE 0")
    return _write_text_and_sha(path, "\n".join(lines) + "\n")


def _make_step_b_artifacts(
    tmp_path: Path,
    *,
    goes_on: Sequence[int],
    include_ideas: Sequence[int] = (1, 2, 3, 4, 5, 6, 7, 8),
    idea8_sources: Sequence[int] = (5, 1),
    idea8_chosen: int = 1,
    extra_setting_idea: int | None = None,
    tamper_k_in_print: bool = False,
) -> tuple[Path, str, Path, str, Path, Path]:
    settings_list: list[Setting] = []
    b_entries: list[dict[str, Any]] = []
    table_lines_out: list[str] = []

    for idea in range(1, 8):
        if idea not in include_ideas:
            table_lines_out.append(f"B-DROPPED {idea}")
            continue
        idea_sts = [_setting_for(idea, 1)]
        if extra_setting_idea == idea:
            idea_sts.append(_setting_for(idea, 2, k_idx=1, choice_idx=1))
        chosen_num = 2 if extra_setting_idea == idea else 1
        for st in idea_sts:
            settings_list.append(st)
            b_entries.append(
                {
                    "choice": list(st.choice),
                    "filled": 120,
                    "idea": st.idea,
                    "k": st.k,
                    "name": st.name,
                    "number": st.number,
                    "rows": 120,
                }
            )
            is_tamper = tamper_k_in_print and idea == include_ideas[0] and st.number == 1
            k_print = _fmt_k(st.k + 1.0) if is_tamper else _fmt_k(st.k)
            table_lines_out.append(
                f"B {st.idea} {st.number} k {k_print} {st.name} trades 120 fewest 100 "
                "mean 1.00 without-rise 0.50 chance 0.3500"
            )
        status = "GOES-ON" if idea in goes_on else "OUT"
        table_lines_out.append(
            f"B-C {idea} chosen {chosen_num} months 100 PASS chance 0.3500 PASS "
            f"pieces 4 PASS neighbours 0.50 PASS without-rise 0.50 PASS {status}"
        )

    if 8 in include_ideas and idea8_sources:
        for idx, src in enumerate(idea8_sources, start=1):
            st8 = _setting_for(8, idx, source8=src)
            settings_list.append(st8)
            b_entries.append(
                {
                    "choice": list(st8.choice),
                    "filled": 110,
                    "idea": 8,
                    "k": st8.k,
                    "name": st8.name,
                    "number": st8.number,
                    "rows": 110,
                }
            )
            table_lines_out.append(
                f"B 8 {st8.number} k {_fmt_k(st8.k)} {st8.name} trades 110 fewest 100 "
                "mean 2.00 without-rise 1.00 chance 0.4000"
            )
        status8 = "GOES-ON" if 8 in goes_on else "OUT"
        table_lines_out.append(
            f"B-C 8 chosen {idea8_chosen} months 100 PASS chance 0.4000 PASS "
            f"pieces 5 PASS neighbours 1.00 PASS without-rise 1.00 PASS {status8}"
        )
    if 5 not in idea8_sources or 8 not in include_ideas:
        table_lines_out.append("B-DROPPED 8-5")
    if 1 not in idea8_sources or 8 not in include_ideas:
        table_lines_out.append("B-DROPPED 8-1")
        if IDEA8_STAND_IN not in idea8_sources or 8 not in include_ideas:
            table_lines_out.append(f"B-DROPPED 8-{IDEA8_STAND_IN}")

    ledgers_dir = tmp_path / "b_ledgers"
    ledgers_dir.mkdir(exist_ok=True)
    counts_obj = {"settings": b_entries}
    counts_bytes = (json.dumps(counts_obj, sort_keys=True, indent=2) + "\n").encode("ascii")
    (ledgers_dir / COUNTS_FILENAME).write_bytes(counts_bytes)
    counts_sha = _sha256_bytes(counts_bytes)

    header = f"STEP B code {TEST_COMMIT[:8]} part LOOK 2023-02 to 2024-03 counts {counts_sha}"
    table_text = "\n".join([header, *table_lines_out, "STEP_B_TABLE_DONE 0"]) + "\n"
    table_path = tmp_path / "b_table.txt"
    table_sha = _write_text_and_sha(table_path, table_text)

    rules_path = tmp_path / "rules.md"
    rules_path.write_bytes(b"rules\n")
    plan_path = tmp_path / "plan.md"
    plan_path.write_bytes(b"plan\n")
    return table_path, table_sha, ledgers_dir, counts_sha, rules_path, plan_path


def _picks_for(dropped: Sequence[int], sources: Sequence[int]) -> dict[str, Picked]:
    for src in sources:
        assert src not in dropped
    picks = _first_two_picks()
    for idea_no in dropped:
        picks[str(idea_no)] = Picked(idea=str(idea_no), k=None, next_k=None, dropped=True)
    for src in (5, 1):
        key = f"8-{src}"
        if src in sources:
            picks[key] = Picked(idea=key, k=IDEAS[src].thresholds[0], next_k=None, dropped=False)
        else:
            picks[key] = Picked(idea=key, k=None, next_k=None, dropped=True)
    if 1 not in sources:
        stand_key = f"8-{IDEA8_STAND_IN}"
        if IDEA8_STAND_IN in sources:
            picks[stand_key] = Picked(
                idea=stand_key,
                k=IDEAS[IDEA8_STAND_IN].thresholds[0],
                next_k=None,
                dropped=False,
            )
        else:
            picks[stand_key] = Picked(idea=stand_key, k=None, next_k=None, dropped=True)
    return picks


def _step_b_print(
    tmp_path: Path,
    picks: dict[str, Picked],
    laid: dict[tuple[int, int], tuple[float, float, int]],
) -> tuple[Path, str, Path, str, Path, Path, tuple[Setting, ...], list[str]]:
    sts = look_settings(picks)
    ledgers: dict[tuple[int, int], Ledger] = {}
    entries: list[dict[str, Any]] = []
    for st in sts:
        plain, no_rise, per_day = laid.get((st.idea, st.number), (-5.0, -8.0, 4))
        led = searchlook_mod._hand_laid_ledger(plain, no_rise, per_day)
        ledgers[(st.idea, st.number)] = led
        entries.append(
            {
                "choice": list(st.choice),
                "idea": st.idea,
                "k": st.k,
                "name": st.name,
                "number": st.number,
                "rows": len(led.plain),
            }
        )
    ledgers_dir = tmp_path / "b_ledgers"
    ledgers_dir.mkdir(exist_ok=True)
    counts_obj: dict[str, Any] = {
        "commit": TEST_COMMIT,
        "end_ms": LOOK.end_ms,
        "first_ms": LOOK.first_ms,
        "part": LOOK.name,
        "settings": entries,
    }
    counts_bytes = (json.dumps(counts_obj, sort_keys=True, indent=2) + "\n").encode("ascii")
    (ledgers_dir / COUNTS_FILENAME).write_bytes(counts_bytes)
    counts_sha = _sha256_bytes(counts_bytes)

    lines = searchlook_mod.table_lines(counts_obj, ledgers, counts_sha, LOOK, chance_seed=68737, paths=200)
    table_text = "\n".join(lines) + "\n"
    table_path = tmp_path / "b_table.txt"
    table_sha = _write_text_and_sha(table_path, table_text)

    rules_path = tmp_path / "rules.md"
    rules_path.write_bytes(b"rules\n")
    plan_path = tmp_path / "plan.md"
    plan_path.write_bytes(b"plan\n")
    return table_path, table_sha, ledgers_dir, counts_sha, rules_path, plan_path, sts, lines


def _look_ledger_to_table(led: Ledger) -> pa.Table:
    n = len(led.plain)
    sides = [int(sd) for sd in led.side]
    fills = [int(f) for f in led.fill_ms]
    ends = [int(e) for e in led.end_ms]
    data: dict[str, list[Any]] = {
        "coin": [COINS[int(c)] for c in led.coin],
        "side": sides,
        "s": [f // 1_000 - 1 for f in fills],
        "kind": [KIND_TOUCH] * n,
        "rest_s": [60] * n,
        "E": [100.0] * n,
        "target": [110.0 if sd == SIDE_BUY_SIGN else 90.0 for sd in sides],
        "stop": [90.0 if sd == SIDE_BUY_SIGN else 110.0 for sd in sides],
        "F": fills,
        "mu": [0.0] * n,
        "end_kind": ["target"] * n,
        "X": [100.0] * n,
        "resting": [True] * n,
        "end_ms": ends,
        "ahead": [None] * n,
        "funding": [0.0] * n,
        "result": [float(v) for v in led.plain],
        "no_rise_end_kind": ["target"] * n,
        "no_rise_X": [100.0] * n,
        "no_rise_resting": [True] * n,
        "no_rise_end_ms": ends,
        "no_rise_ahead": [None] * n,
        "no_rise_funding": [0.0] * n,
        "no_rise_result": [float(v) for v in led.no_rise],
    }
    return pa.table(data, schema=LOOK_LEDGER_SCHEMA)


@contextlib.contextmanager
def _closed_files(paths: Sequence[Path]) -> Iterator[None]:
    saved = [(p, stat.S_IMODE(p.stat().st_mode)) for p in paths]
    try:
        for p, _mode in saved:
            p.chmod(0o000)
        for p, _mode in saved:
            try:
                fd = os.open(p, os.O_RDONLY)
            except PermissionError:
                continue
            os.close(fd)
            pytest.fail("mode 000 does not stop this user, so the case shows nothing")
        yield
    finally:
        for p, mode in saved:
            p.chmod(mode)


def _hand_table(
    idea: int,
    setting: int,
    *,
    coin_idx: np.ndarray,
    month_idx: np.ndarray,
    day_in_month: np.ndarray | None = None,
    side: np.ndarray,
    plain: np.ndarray,
    no_rise: np.ndarray,
    excess: Sequence[float | None],
    funding: np.ndarray,
    resting: np.ndarray,
    E: np.ndarray | None = None,
    X: np.ndarray | None = None,
    X_no_rise: np.ndarray | None = None,
    no_rise_resting: np.ndarray | None = None,
    no_rise_funding: np.ndarray | None = None,
    twin_result: Sequence[Sequence[float] | None] | None = None,
    twin_result_6: Sequence[Sequence[float] | None] | None = None,
    thin_beyond: np.ndarray | None = None,
    thin_fill: np.ndarray | None = None,
    thin_exit_fill: np.ndarray | None = None,
    deep_later_ms: np.ndarray | None = None,
    deep_same_ms: np.ndarray | None = None,
) -> pa.Table:
    n = len(plain)
    if n == 0:
        cols = [pa.array([], type=field.type) for field in _CHECK_LEDGER_SCHEMA]
        return pa.Table.from_arrays(cols, schema=_CHECK_LEDGER_SCHEMA)
    whole_starts = []
    year, mon = 2024, 4
    while (year, mon) <= (2024, 12):
        dt = datetime(year, mon, 1, tzinfo=UTC)
        whole_starts.append(int(dt.timestamp() * 1_000))
        if mon == 12:
            break
        mon += 1
    end_ms = np.empty(n, dtype=np.int64)
    for i in range(n):
        d_off = 0 if day_in_month is None else int(day_in_month[i])
        end_ms[i] = whole_starts[int(month_idx[i])] + d_off * DAY_MS + 43_200_000 + i
    fill_ms = end_ms - 60_000
    s_arr = (fill_ms // 1_000) - 5
    e_arr = np.full(n, 100.0, dtype=np.float64) if E is None else E
    x_arr = np.full(n, 100.0, dtype=np.float64) if X is None else X
    xn_arr = x_arr if X_no_rise is None else X_no_rise
    rn_arr = resting if no_rise_resting is None else no_rise_resting
    fn_arr = funding if no_rise_funding is None else no_rise_funding
    tb_arr = np.zeros(n, dtype=np.bool_) if thin_beyond is None else thin_beyond
    tf_arr = np.zeros(n, dtype=np.bool_) if thin_fill is None else thin_fill
    te_arr = np.zeros(n, dtype=np.bool_) if thin_exit_fill is None else thin_exit_fill
    dl_arr = np.zeros(n, dtype=np.bool_) if deep_later_ms is None else deep_later_ms
    ds_arr = np.zeros(n, dtype=np.bool_) if deep_same_ms is None else deep_same_ms

    tw_base = [int(CHECK.first_ms // 1_000) + j * 10 for j in range(MAX_TWINS)]
    data: dict[str, list[Any]] = {field.name: [] for field in _CHECK_LEDGER_SCHEMA}
    for i in range(n):
        ex_v = excess[i]
        has_20 = ex_v is not None
        tw_r = [0.0] * MAX_TWINS if (twin_result is None or twin_result[i] is None) else list(twin_result[i])
        tw_r6 = tw_r if (twin_result_6 is None or twin_result_6[i] is None) else list(twin_result_6[i])
        is_buy = int(side[i]) == SIDE_BUY_SIGN
        data["idea"].append(idea)
        data["setting"].append(setting)
        data["coin"].append(COINS[int(coin_idx[i])])
        data["side"].append(int(side[i]))
        data["s"].append(int(s_arr[i]))
        data["F"].append(int(fill_ms[i]))
        data["end"].append(int(end_ms[i]))
        data["E"].append(float(e_arr[i]))
        data["X"].append(float(x_arr[i]))
        data["result"].append(float(plain[i]))
        data["end_no_rise"].append(int(end_ms[i]))
        data["X_no_rise"].append(float(xn_arr[i]))
        data["result_no_rise"].append(float(no_rise[i]))
        data["excess"].append(None if not has_20 else float(ex_v))
        data["twins"].append(tw_base if has_20 else None)
        data["kind"].append(KIND_TOUCH)
        data["rest_s"].append(60)
        data["target"].append(101.0 if is_buy else 99.0)
        data["stop"].append(99.0 if is_buy else 101.0)
        data["mu"].append(0.0)
        data["end_kind"].append("target" if bool(resting[i]) else "stop")
        data["resting"].append(bool(resting[i]))
        data["ahead"].append(None)
        data["funding"].append(float(funding[i]))
        data["no_rise_end_kind"].append("target" if bool(rn_arr[i]) else "stop")
        data["no_rise_resting"].append(bool(rn_arr[i]))
        data["no_rise_ahead"].append(None)
        data["no_rise_funding"].append(float(fn_arr[i]))
        data["beyond_value"].append(500.0 if bool(tb_arr[i]) else 2_000.0)
        data["thin_beyond"].append(bool(tb_arr[i]))
        data["fill_value"].append(500.0 if bool(tf_arr[i]) else 2_000.0)
        data["thin_fill"].append(bool(tf_arr[i]))
        data["exit_fill_value"].append((500.0 if bool(te_arr[i]) else 2_000.0) if bool(resting[i]) else None)
        data["thin_exit_fill"].append(bool(te_arr[i]))
        data["deep_later_ms"].append(bool(dl_arr[i]))
        data["deep_same_ms"].append(bool(ds_arr[i]))
        data["tried"].append(20 if has_20 else 400)
        data["twin_price"].append([100.0] * MAX_TWINS if has_20 else None)
        data["twin_resting"].append([True] * MAX_TWINS if has_20 else None)
        data["twin_funding"].append([0.0] * MAX_TWINS if has_20 else None)
        data["twin_result"].append(tw_r if has_20 else None)
        data["twin_result_6"].append(tw_r6 if has_20 else None)
    return pa.table(data, schema=_CHECK_LEDGER_SCHEMA)


def _as_f64_arr(val: float | np.ndarray, n: int) -> np.ndarray:
    if isinstance(val, np.ndarray):
        return val.astype(np.float64, copy=False)
    return np.full(n, val, dtype=np.float64)


def _uniform_check_table(
    idea: int = 1,
    setting: int = 1,
    *,
    per_month: int = 100,
    plain_bp: float | np.ndarray = 20.0,
    no_rise_bp: float | np.ndarray = 15.0,
    excess_bp: float | np.ndarray = 10.0,
    funding_bp: float | np.ndarray = 0.0,
    resting: bool = True,
    E_val: float | np.ndarray = 100.0,
    X_val: float | np.ndarray = 100.0,
    X_no_rise_val: float | np.ndarray | None = None,
    twin_r: float = 0.0,
    twin_r6: float = 0.0,
) -> pa.Table:
    n_months = 9
    n = n_months * per_month
    month_idx = np.repeat(np.arange(n_months, dtype=np.int64), per_month)
    day_in_month = np.tile(np.arange(per_month, dtype=np.int64) % 28, n_months)
    coin_idx = np.arange(n, dtype=np.int64) % N_COINS
    side = np.where(np.arange(n) % 2 == 0, SIDE_BUY_SIGN, SIDE_SELL_SIGN).astype(np.int8)
    ex_arr = _as_f64_arr(excess_bp, n)
    return _hand_table(
        idea,
        setting,
        coin_idx=coin_idx,
        month_idx=month_idx,
        day_in_month=day_in_month,
        side=side,
        plain=_as_f64_arr(plain_bp, n),
        no_rise=_as_f64_arr(no_rise_bp, n),
        excess=[float(v) for v in ex_arr],
        funding=_as_f64_arr(funding_bp, n),
        resting=np.full(n, resting, dtype=np.bool_),
        E=_as_f64_arr(E_val, n),
        X=_as_f64_arr(X_val, n),
        X_no_rise=None if X_no_rise_val is None else _as_f64_arr(X_no_rise_val, n),
        twin_result=[[twin_r] * MAX_TWINS] * n,
        twin_result_6=[[twin_r6] * MAX_TWINS] * n,
    )


def _item13_tables() -> tuple[pa.Table, pa.Table]:
    n1 = 9 * 160
    is_buy1 = np.arange(n1) % 2 == 0
    m1 = np.repeat(np.arange(9, dtype=np.int64), 160)
    d1 = np.tile(np.arange(160, dtype=np.int64) % 28, 9)
    c1 = np.arange(n1, dtype=np.int64) % N_COINS
    s1 = np.where(is_buy1, SIDE_BUY_SIGN, SIDE_SELL_SIGN).astype(np.int8)
    plain1 = np.where(is_buy1, 22.498493, 22.4984930005)
    nr1 = np.where(is_buy1, 17.498994, 17.4989934995)
    x1 = np.where(is_buy1, 100.31014, 99.71015999)
    xn1 = np.where(is_buy1, 100.26012, 99.76013)
    fu1 = np.where(is_buy1, 1.5, 0.5)
    ex1: list[float | None] = [None] * 28 + [float(v - 10.0) for v in plain1[28:]]
    tb1 = np.zeros(n1, dtype=np.bool_)
    tb1[:7] = True
    tf1 = np.zeros(n1, dtype=np.bool_)
    tf1[:5] = True
    dl1 = np.zeros(n1, dtype=np.bool_)
    dl1[:3] = True
    ds1 = np.zeros(n1, dtype=np.bool_)
    ds1[:4] = True
    tbl1 = _hand_table(
        1,
        1,
        coin_idx=c1,
        month_idx=m1,
        day_in_month=d1,
        side=s1,
        plain=plain1,
        no_rise=nr1,
        excess=ex1,
        funding=fu1,
        resting=np.zeros(n1, dtype=np.bool_),
        E=np.full(n1, 100.0, dtype=np.float64),
        X=x1,
        X_no_rise=xn1,
        twin_result=[[10.0] * MAX_TWINS] * n1,
        twin_result_6=[[10.5] * MAX_TWINS] * n1,
        thin_beyond=tb1,
        thin_fill=tf1,
        deep_later_ms=dl1,
        deep_same_ms=ds1,
    )

    n3 = 9 * 150
    is_buy3 = np.arange(n3) % 2 == 0
    m3 = np.repeat(np.arange(9, dtype=np.int64), 150)
    d3 = np.tile(np.arange(150, dtype=np.int64) % 28, 9)
    c3 = np.arange(n3, dtype=np.int64) % N_COINS
    s3 = np.where(is_buy3, SIDE_BUY_SIGN, SIDE_SELL_SIGN).astype(np.int8)
    ex3: list[float | None] = [None] * 40 + [2.0] * (n3 - 40)
    tbl3 = _hand_table(
        1,
        1,
        coin_idx=c3,
        month_idx=m3,
        day_in_month=d3,
        side=s3,
        plain=np.full(n3, 5.0, dtype=np.float64),
        no_rise=np.full(n3, 1.0, dtype=np.float64),
        excess=ex3,
        funding=np.full(n3, 0.25, dtype=np.float64),
        resting=np.ones(n3, dtype=np.bool_),
        E=np.full(n3, 100.0, dtype=np.float64),
        X=np.full(n3, 100.0, dtype=np.float64),
        twin_result=[[3.0] * MAX_TWINS] * n3,
        twin_result_6=[[3.0] * MAX_TWINS] * n3,
    )
    return tbl1, tbl3


def _counts_for_single(idea: int = 1, number: int = 1, *, n_rows: int = 900) -> dict[str, Any]:
    st = _setting_for(idea, number)
    return {
        "commit": TEST_COMMIT,
        "end_ms": CHECK.end_ms,
        "files": [
            {
                "delay_s": 1,
                "idea": st.idea,
                "k": st.k,
                "name": st.name,
                "number": st.number,
                "rows": n_rows,
            },
            {
                "delay_s": 3,
                "idea": st.idea,
                "k": st.k,
                "name": st.name,
                "number": st.number,
                "rows": n_rows,
            },
        ],
        "first_ms": CHECK.first_ms,
        "freeze_sha256": _sha256_bytes(b"fr"),
        "part": CHECK.name,
    }


def _install_data_call_counter(
    monkeypatch: pytest.MonkeyPatch,
    data_dir: Path,
    funding_dir: Path,
) -> list[str]:
    calls: list[str] = []
    d_str = str(data_dir)
    f_str = str(funding_dir)

    def _hit(p: Any) -> bool:
        s = str(p)
        return s.startswith(d_str) or s.startswith(f_str)

    orig_builtin_open = builtins.open
    orig_os_open = os.open
    orig_os_stat = os.stat
    orig_os_lstat = os.lstat
    orig_os_listdir = os.listdir
    orig_os_scandir = os.scandir

    def wrapped_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if _hit(file):
            calls.append(f"open:{file}")
        return orig_builtin_open(file, *args, **kwargs)

    def wrapped_os_open(path: Any, *args: Any, **kwargs: Any) -> Any:
        if _hit(path):
            calls.append(f"os.open:{path}")
        return orig_os_open(path, *args, **kwargs)

    def wrapped_stat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if _hit(path):
            calls.append(f"stat:{path}")
        return orig_os_stat(path, *args, **kwargs)

    def wrapped_lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if _hit(path):
            calls.append(f"lstat:{path}")
        return orig_os_lstat(path, *args, **kwargs)

    def wrapped_listdir(path: Any = ".", *args: Any, **kwargs: Any) -> Any:
        if _hit(path):
            calls.append(f"listdir:{path}")
        return orig_os_listdir(path, *args, **kwargs)

    def wrapped_scandir(path: Any = ".", *args: Any, **kwargs: Any) -> Any:
        if _hit(path):
            calls.append(f"scandir:{path}")
        return orig_os_scandir(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", wrapped_open)
    monkeypatch.setattr(io, "open", wrapped_open)
    monkeypatch.setattr(os, "open", wrapped_os_open)
    monkeypatch.setattr(os, "stat", wrapped_stat)
    monkeypatch.setattr(os, "lstat", wrapped_lstat)
    monkeypatch.setattr(os, "listdir", wrapped_listdir)
    monkeypatch.setattr(os, "scandir", wrapped_scandir)
    return calls


def _stub_check_pipeline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ideas: Sequence[Setting]) -> None:
    funding_list = tmp_path / "funding.list"
    if not funding_list.exists():
        funding_list.write_bytes(b"")
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    data_dir.mkdir(exist_ok=True)
    funding_dir.mkdir(exist_ok=True)

    empty_funding = FundingHistory(times_ms=np.empty(0, dtype=np.int64), rates=np.empty(0, dtype=np.float64))
    monkeypatch.setattr(searchcheck_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchcheck_mod, "read_funding", lambda *_a, **_kw: empty_funding)
    monkeypatch.setattr(searchcheck_mod, "_open_part_files", lambda *_a, **_kw: [])
    monkeypatch.setattr(searchcheck_mod, "days_from_chunks", lambda *_a, **_kw: iter(()))
    monkeypatch.setattr(
        searchcheck_mod,
        "_collect_from_iterators",
        lambda *_a, **_kw: searchcheck_mod.CheckCollected(
            signals={(st.idea, st.number): empty_look_signals() for st in ideas},
            hourly=np.full((N_COINS, (CHECK.end_ms - CHECK.first_ms) // (HOUR_S * 1_000) + 1), 100.0),
            steps=np.ones((N_COINS, CHECK_SPEC.n_days), dtype=np.int64),
            thirds=tuple(() for _ in range(N_COINS)),
        ),
    )
    monkeypatch.setattr(searchcheck_mod, "_month_mus", lambda *_a, **_kw: np.zeros((N_COINS, 9)))
    monkeypatch.setattr(searchcheck_mod._CheckWindow, "from_files", classmethod(lambda cls, *_a, **_kw: None))
    monkeypatch.setattr(
        searchcheck_mod,
        "_run_accounts",
        lambda sts, *_a, **_kw: (
            {
                (st.idea, st.number, d_s): SettingCounts(
                    idea=st.idea,
                    number=st.number,
                    k=st.k,
                    choice=st.choice,
                    name=st.name,
                    signals=0,
                    no_order=0,
                    skipped=0,
                    refused=0,
                    taken_back=0,
                    gap=0,
                    ran_out=0,
                    filled=0,
                )
                for st in sts
                for d_s in (1, 3)
            },
            {(st.idea, st.number, d_s): [] for st in sts for d_s in (1, 3)},
        ),
    )
    monkeypatch.setattr(
        searchcheck_mod,
        "_run_third_reading",
        lambda sts, *_a, **_kw: {(st.idea, st.number, d_s): {} for st in sts for d_s in (1, 3)},
    )


def test_lock_source_single_allow_check_and_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = Path(searchcheck_mod.__file__).read_text(encoding="ascii")
    assert src.count("allow_check=True") == 1
    assert src.count("print(") == 1

    ideas = (_setting_for(1, 1), _setting_for(3, 1))
    freeze_path, freeze_sha = _make_freeze_file(tmp_path, ideas)
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    funding_list = tmp_path / "funding.list"
    data_dir.mkdir()
    funding_dir.mkdir()
    funding_list.write_bytes(b"")
    log_path = tmp_path / "tries.jsonl"
    out_dir = tmp_path / "out"

    # Tampered freeze (last byte LF changed to space; remains valid JSON).
    bad_freeze = tmp_path / "bad_freeze.json"
    bad_raw = bytearray(freeze_path.read_bytes())
    assert bad_raw[-1] == ord("\n")
    bad_raw[-1] = ord(" ")
    bad_freeze.write_bytes(bytes(bad_raw))

    # Wrong module hash inside freeze.
    bad_hashes = dict(searchcheck_mod._module_sha256s())
    bad_hashes["searchcheck"] = "0" * 64
    wrong_mod_freeze, wrong_mod_sha = _make_freeze_file(tmp_path, ideas, code_sha256=bad_hashes, name="wm.json")

    # Existing output dir and .partial dir.
    existing_out = tmp_path / "exists_out"
    existing_out.mkdir()
    partial_only = tmp_path / "partial_target"
    tmp_path.joinpath("partial_target.partial").mkdir()

    # Log with existing check line and malformed log.
    used_log = tmp_path / "used.jsonl"
    _write_log(used_log, _make_check_log_lines(ideas, freeze_sha))
    bad_log = tmp_path / "bad.jsonl"
    bad_log.write_bytes(b'{"event": "check"\n')

    calls = _install_data_call_counter(monkeypatch, data_dir, funding_dir)
    monkeypatch.setattr(
        searchcheck_mod,
        "_run_third_reading",
        lambda sts, *_a, **_kw: {(st.idea, st.number, d_s): {} for st in sts for d_s in (1, 3)},
    )

    cases: list[tuple[list[str], str]] = [
        # Missing --open-check.
        (
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(log_path),
                "--out",
                str(out_dir),
                "--code-commit",
                TEST_COMMIT,
            ],
            "--open-check is required",
        ),
        # Freeze with one changed byte.
        (
            [
                "check",
                "--freeze",
                str(bad_freeze),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(log_path),
                "--out",
                str(out_dir),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
            ],
            "freeze sha256 mismatch",
        ),
        # Wrong commit.
        (
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(log_path),
                "--out",
                str(out_dir),
                "--code-commit",
                OTHER_COMMIT,
                "--open-check",
            ],
            "freeze commit does not match --code-commit",
        ),
        # Wrong module hash.
        (
            [
                "check",
                "--freeze",
                str(wrong_mod_freeze),
                "--freeze-hash",
                wrong_mod_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(log_path),
                "--out",
                str(out_dir),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
            ],
            "freeze code_sha256 does not match running modules",
        ),
        # Existing output dir.
        (
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(log_path),
                "--out",
                str(existing_out),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
            ],
            "output directory already exists",
        ),
        # Existing .partial dir.
        (
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(log_path),
                "--out",
                str(partial_only),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
            ],
            "partial directory already exists",
        ),
        # Malformed log.
        (
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(bad_log),
                "--out",
                str(out_dir),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
            ],
            "log ends in a cut line",
        ),
        # Log already holds check line.
        (
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(used_log),
                "--out",
                str(out_dir),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
            ],
            "CHECK is opened once",
        ),
    ]

    for argv, expected_msg in cases:
        stdout = io.StringIO()
        stderr = io.StringIO()
        rc = main(argv, stdout=stdout, stderr=stderr)
        assert rc == EXIT_REFUSED
        assert stdout.getvalue() == ""
        err_text = stderr.getvalue()
        assert len(err_text.splitlines()) == 1
        assert expected_msg in err_text
        assert calls == []


def test_check_files_need_a_verified_freeze(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    coin_dir = data_dir / "AAVEUSDT"
    coin_dir.mkdir(parents=True)
    probe = data_dir / "probe.txt"
    probe.write_bytes(b"ok")
    funding_dir = tmp_path / "funding"
    funding_dir.mkdir()
    calls = _install_data_call_counter(monkeypatch, data_dir, funding_dir)

    with pytest.raises(PartClosedError, match="a verified freeze is required"):
        searchcheck_mod._open_part_files(coin_dir, "AAVEUSDT", CHECK, verified=None)
    assert calls == []

    with pytest.raises(PartClosedError, match="a verified freeze is required"):
        _CheckWindow.from_files(coin_dir, "AAVEUSDT", CHECK, verified=None)
    assert calls == []

    other_part = Part(name="OTHER", first_ms=LOOK.first_ms, end_ms=LOOK.end_ms + DAY_MS, warm_ms=LOOK.warm_ms)
    with pytest.raises(PartClosedError, match="a verified freeze is required"):
        searchcheck_mod._open_part_files(coin_dir, "AAVEUSDT", other_part, verified=None)
    assert calls == []

    freeze_path, freeze_sha = _make_freeze_file(tmp_path, (_setting_for(1, 1),))
    verified = searchcheck_mod._verify_freeze(
        freeze_path,
        freeze_sha,
        TEST_COMMIT,
        searchcheck_mod._module_sha256s(),
    )
    for bad_part in (
        Part(name="CHECK", first_ms=CHECK.first_ms, end_ms=CHECK.end_ms + DAY_MS, warm_ms=CHECK.warm_ms),
        Part(name="OTHER", first_ms=LOOK.first_ms, end_ms=CHECK.end_ms + DAY_MS, warm_ms=LOOK.warm_ms),
    ):
        with pytest.raises(PartClosedError, match="ends after CHECK and is closed"):
            searchcheck_mod._open_part_files(coin_dir, "AAVEUSDT", bad_part, verified=verified)
        assert calls == []
        with pytest.raises(PartClosedError, match="ends after CHECK and is closed"):
            _CheckWindow.from_files(coin_dir, "AAVEUSDT", bad_part, verified=verified)
        assert calls == []

    tampered = bytearray(freeze_path.read_bytes())
    assert tampered[-1] == ord("\n")
    tampered[-1] = ord(" ")
    freeze_path.write_bytes(bytes(tampered))
    with pytest.raises(RefusalError, match="freeze sha256 mismatch"):
        searchcheck_mod._open_part_files(coin_dir, "AAVEUSDT", CHECK, verified=verified)
    assert calls == []

    with open(probe, "rb") as fh:
        assert fh.read() == b"ok"
    with probe.open("rb") as fh:
        assert fh.read() == b"ok"
    assert probe.read_bytes() == b"ok"
    assert probe.read_text(encoding="ascii") == "ok"
    open_calls = [c for c in calls if c.startswith("open:")]
    assert len(open_calls) == 4


def test_second_opening_p10(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ideas = (_setting_for(1, 1), _setting_for(4, 1))
    freeze_path, freeze_sha = _make_freeze_file(tmp_path, ideas)
    _stub_check_pipeline(monkeypatch, tmp_path, ideas)
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    funding_list = tmp_path / "funding.list"
    calls = _install_data_call_counter(monkeypatch, data_dir, funding_dir)

    # Empty log with --second-opening: refused.
    empty_log = tmp_path / "empty.jsonl"
    stdout, stderr = io.StringIO(), io.StringIO()
    rc = main(
        [
            "check",
            "--freeze",
            str(freeze_path),
            "--freeze-hash",
            freeze_sha,
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(funding_list),
            "--log",
            str(empty_log),
            "--out",
            str(tmp_path / "out_empty"),
            "--code-commit",
            TEST_COMMIT,
            "--open-check",
            "--second-opening",
            "broken",
        ],
        stdout=stdout,
        stderr=stderr,
    )
    assert rc == EXIT_REFUSED
    assert stdout.getvalue() == ""
    assert len(stderr.getvalue().splitlines()) == 1
    assert "requires one prior set" in stderr.getvalue()
    assert calls == []

    # Broken first run log with one whole set.
    broken_log = tmp_path / "broken.jsonl"
    _write_log(broken_log, _make_check_log_lines(ideas, freeze_sha))

    # Without --second-opening: refused.
    stdout_no_opt, stderr_no_opt = io.StringIO(), io.StringIO()
    assert (
        main(
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(broken_log),
                "--out",
                str(tmp_path / "out_no_opt"),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
            ],
            stdout=stdout_no_opt,
            stderr=stderr_no_opt,
        )
        == EXIT_REFUSED
    )
    assert stdout_no_opt.getvalue() == ""
    assert len(stderr_no_opt.getvalue().splitlines()) == 1
    assert "CHECK is opened once" in stderr_no_opt.getvalue()
    assert calls == []

    # broken with one changed module hash: refused.
    mod_log = tmp_path / "bad_mod.jsonl"
    bad_hashes = dict(searchcheck_mod._module_sha256s())
    bad_hashes["searchcheck"] = "f" * 64
    _write_log(mod_log, _make_check_log_lines(ideas, freeze_sha, code_sha256=bad_hashes))
    with pytest.raises(RefusalError, match="requires equal module hashes"):
        run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=mod_log,
            out_dir=tmp_path / "out_bm",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
        )
    assert calls == []

    # broken with another commit: refused.
    com_log = tmp_path / "bad_commit.jsonl"
    _write_log(com_log, _make_check_log_lines(ideas, freeze_sha, commit=OTHER_COMMIT))
    with pytest.raises(RefusalError, match="requires equal commit"):
        run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=com_log,
            out_dir=tmp_path / "out_bc",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
        )
    assert calls == []

    # broken with another freeze hash: refused.
    fr_log = tmp_path / "bad_fr.jsonl"
    _write_log(fr_log, _make_check_log_lines(ideas, "c" * 64))
    with pytest.raises(RefusalError, match="requires equal freeze hash"):
        run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=fr_log,
            out_dir=tmp_path / "out_bf",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
        )
    assert calls == []

    # Reversed idea order in log: refused.
    rev_log = tmp_path / "rev_order.jsonl"
    _write_log(rev_log, _make_check_log_lines((ideas[1], ideas[0]), freeze_sha))
    with pytest.raises(RefusalError, match="do not match freeze ideas and setting numbers"):
        run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=rev_log,
            out_dir=tmp_path / "out_rev",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
        )
    assert calls == []

    # Malformed prior check lines with broken, all else right.
    bad_share_ev = _make_check_log_lines(ideas, freeze_sha)
    bad_share_ev[1]["commit"] = OTHER_COMMIT
    bad_share_log = tmp_path / "bad_share.jsonl"
    _write_log(bad_share_log, bad_share_ev)
    with pytest.raises(RefusalError, match="do not share one commit"):
        run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=bad_share_log,
            out_dir=tmp_path / "out_bad_share",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
        )
    assert calls == []

    bad_part_ev = _make_check_log_lines(ideas, freeze_sha)
    bad_part_ev[0]["part"] = "EXAMPLE"
    bad_part_log = tmp_path / "bad_part.jsonl"
    _write_log(bad_part_log, bad_part_ev)
    with pytest.raises(RefusalError, match="part is not CHECK"):
        run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=bad_part_log,
            out_dir=tmp_path / "out_bad_part",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
        )
    assert calls == []

    bad_mark_ev = _make_check_log_lines(ideas, freeze_sha)
    bad_mark_ev[0]["mark"] = "X"
    bad_mark_log = tmp_path / "bad_mark.jsonl"
    _write_log(bad_mark_log, bad_mark_ev)
    with pytest.raises(RefusalError, match="do not form a single first opening"):
        run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=bad_mark_log,
            out_dir=tmp_path / "out_bad_mark",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
        )
    assert calls == []

    # broken with matching state through main: succeeds, logs E2, writes 2 lines on stdout and nothing on stderr.
    # Also verify what run_check hands on to _CheckWindow.from_files and _run_third_reading.
    seen_seeds: list[int] = []
    seen_windows: list[tuple[Path, str, Part, Any, bool]] = []

    def _rec_from_files(
        _cls: type[_CheckWindow],
        folder: Path,
        symbol: str,
        part: Part,
        *,
        verified: Any = None,
        keep_qty: bool = False,
    ) -> None:
        seen_windows.append((folder, symbol, part, verified, keep_qty))
        return None

    def _rec_third(
        sts: Sequence[Setting],
        *_a: Any,
        twin_seed: int,
        window_factory: Any,
        **_kw: Any,
    ) -> dict[tuple[int, int, int], dict[Any, Any]]:
        seen_seeds.append(twin_seed)
        window_factory(0)
        return {(st.idea, st.number, d_s): {} for st in sts for d_s in (1, 3)}

    with monkeypatch.context() as mp:
        mp.setattr(searchcheck_mod._CheckWindow, "from_files", classmethod(_rec_from_files))
        mp.setattr(searchcheck_mod, "_run_third_reading", _rec_third)
        stdout_ok, stderr_ok = io.StringIO(), io.StringIO()
        rc = main(
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--log",
                str(broken_log),
                "--out",
                str(tmp_path / "out_ok_broken"),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
                "--second-opening",
                "broken",
            ],
            stdout=stdout_ok,
            stderr=stderr_ok,
        )
    assert rc == EXIT_OK
    assert seen_seeds == [TWIN_SEED]
    assert len(seen_windows) == 11
    for i, sym in enumerate(COINS):
        folder_w, coin_w, part_w, ver_w, keep_q_w = seen_windows[i]
        assert folder_w == data_dir / sym
        assert coin_w == sym
        assert part_w == CHECK
        assert ver_w is not None
        assert keep_q_w is False
    folder_t, coin_t, part_t, ver_t, keep_q_t = seen_windows[10]
    assert folder_t == data_dir / COINS[0]
    assert coin_t == COINS[0]
    assert part_t == CHECK
    assert ver_t is not None
    assert keep_q_t is True
    assert len(calls) > 0
    assert stderr_ok.getvalue() == ""
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    out_lines = stdout_ok.getvalue().splitlines()
    assert len(out_lines) == 2
    assert out_lines[0].startswith("STEP E LEDGERS ")
    assert out_lines[1] == "STEP_E_DONE 0"
    logged = _read_log(broken_log)
    assert len(logged) == 4
    assert [ev["mark"] for ev in logged] == ["E", "E", "E2", "E2"]
    assert all(ev["second_opening"] == "broken" for ev in logged[2:])

    # Third start with either word using a third commit freeze: refused after reading the log with E2 message.
    third_commit = "c" * 40
    third_freeze, third_sha = _make_freeze_file(tmp_path, ideas, commit=third_commit, name="third_freeze.json")
    for word in ("broken", "defect"):
        calls.clear()
        with pytest.raises(RefusalError, match="E2"):
            run_check(
                freeze_path=third_freeze,
                freeze_hash=third_sha,
                data_dir=data_dir,
                funding_dir=funding_dir,
                funding_list=funding_list,
                log_path=broken_log,
                out_dir=tmp_path / f"out_third_{word}",
                code_commit=third_commit,
                open_check=True,
                second_opening=word,
            )
        assert calls == []

    # defect log holds a whole set with commit TEST_COMMIT and module hashes of a former program.
    def_log = tmp_path / "defect.jsonl"
    _write_log(def_log, _make_check_log_lines(ideas, freeze_sha, commit=TEST_COMMIT, code_sha256=bad_hashes))
    def_log_bytes = def_log.read_bytes()

    # defect with same commit: refused.
    calls.clear()
    with pytest.raises(RefusalError, match="requires a different commit"):
        run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=def_log,
            out_dir=tmp_path / "out_def_same",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="defect",
        )
    assert calls == []
    assert def_log.read_bytes() == def_log_bytes

    # defect refuses changed k, choice, setting number, ideas, or fewer ideas in the new freeze.
    defect_bad_freezes: list[tuple[str, tuple[Setting, ...], str]] = [
        ("k", (_setting_for(1, 1, k_idx=1), _setting_for(4, 1)), "do not match freeze k values"),
        ("choice", (_setting_for(1, 1, choice_idx=1), _setting_for(4, 1)), "do not match freeze choices"),
        ("num", (_setting_for(1, 2), _setting_for(4, 1)), "do not match freeze ideas and setting numbers"),
        ("ideas", (_setting_for(1, 1), _setting_for(5, 1)), "do not match freeze ideas and setting numbers"),
        ("fewer", (_setting_for(1, 1),), "more check lines than ideas"),
    ]
    for tag, bad_ideas, expected_msg in defect_bad_freezes:
        bf_path, bf_sha = _make_freeze_file(tmp_path, bad_ideas, commit=OTHER_COMMIT, name=f"def_bad_{tag}.json")
        calls.clear()
        with pytest.raises(RefusalError, match=expected_msg):
            run_check(
                freeze_path=bf_path,
                freeze_hash=bf_sha,
                data_dir=data_dir,
                funding_dir=funding_dir,
                funding_list=funding_list,
                log_path=def_log,
                out_dir=tmp_path / f"out_def_bad_{tag}",
                code_commit=OTHER_COMMIT,
                open_check=True,
                second_opening="defect",
            )
        assert calls == []
        assert def_log.read_bytes() == def_log_bytes

    # defect with another commit, running hashes, and the same ideas: succeeds and logs E2.
    def_freeze, def_sha = _make_freeze_file(tmp_path, ideas, commit=OTHER_COMMIT, name="def_freeze.json")
    calls.clear()
    rc2 = run_check(
        freeze_path=def_freeze,
        freeze_hash=def_sha,
        data_dir=data_dir,
        funding_dir=funding_dir,
        funding_list=funding_list,
        log_path=def_log,
        out_dir=tmp_path / "out_def_ok",
        code_commit=OTHER_COMMIT,
        open_check=True,
        second_opening="defect",
        stdout=io.StringIO(),
    )
    assert rc2 == EXIT_OK
    assert len(calls) > 0
    def_events = _read_log(def_log)
    assert len(def_events) == 4
    assert [ev["mark"] for ev in def_events] == ["E", "E", "E2", "E2"]
    assert all(ev["second_opening"] == "defect" for ev in def_events[2:])

    # Half a set (point 5b) with a freeze of three ideas.
    ideas3 = (_setting_for(1, 1), _setting_for(4, 1), _setting_for(5, 1))
    freeze3, freeze3_sha = _make_freeze_file(tmp_path, ideas3, name="freeze3.json")
    third_freeze3, third_freeze3_sha = _make_freeze_file(
        tmp_path, ideas3, commit=third_commit, name="third_freeze3.json"
    )
    def_freeze3, def_freeze3_sha = _make_freeze_file(tmp_path, ideas3, commit=OTHER_COMMIT, name="def_freeze3.json")
    _stub_check_pipeline(monkeypatch, tmp_path, ideas3)

    # First idea alone: broken goes (1 E + 3 E2), then further start with either word refused with E2.
    half1_log = tmp_path / "half1.jsonl"
    _write_log(half1_log, _make_check_log_lines(ideas3[:1], freeze3_sha))
    calls.clear()
    assert (
        run_check(
            freeze_path=freeze3,
            freeze_hash=freeze3_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=half1_log,
            out_dir=tmp_path / "out_half1",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
            stdout=io.StringIO(),
        )
        == EXIT_OK
    )
    assert len(calls) > 0
    half1_events = _read_log(half1_log)
    assert [ev["mark"] for ev in half1_events] == ["E", "E2", "E2", "E2"]
    for word in ("broken", "defect"):
        calls.clear()
        with pytest.raises(RefusalError, match="E2"):
            run_check(
                freeze_path=third_freeze3,
                freeze_hash=third_freeze3_sha,
                data_dir=data_dir,
                funding_dir=funding_dir,
                funding_list=funding_list,
                log_path=half1_log,
                out_dir=tmp_path / f"out_half1_third_{word}",
                code_commit=third_commit,
                open_check=True,
                second_opening=word,
            )
        assert calls == []

    # First two ideas: broken goes (2 E + 3 E2).
    half2_log = tmp_path / "half2.jsonl"
    _write_log(half2_log, _make_check_log_lines(ideas3[:2], freeze3_sha))
    calls.clear()
    assert (
        run_check(
            freeze_path=freeze3,
            freeze_hash=freeze3_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=half2_log,
            out_dir=tmp_path / "out_half2",
            code_commit=TEST_COMMIT,
            open_check=True,
            second_opening="broken",
            stdout=io.StringIO(),
        )
        == EXIT_OK
    )
    assert len(calls) > 0
    assert [ev["mark"] for ev in _read_log(half2_log)] == ["E", "E", "E2", "E2", "E2"]

    # Second and third (first missing), and first and third: both refused.
    for tag, subset in (("23", ideas3[1:]), ("13", (ideas3[0], ideas3[2]))):
        bad_sub_log = tmp_path / f"half_bad_{tag}.jsonl"
        _write_log(bad_sub_log, _make_check_log_lines(subset, freeze3_sha))
        calls.clear()
        with pytest.raises(RefusalError, match="do not match freeze ideas and setting numbers"):
            run_check(
                freeze_path=freeze3,
                freeze_hash=freeze3_sha,
                data_dir=data_dir,
                funding_dir=funding_dir,
                funding_list=funding_list,
                log_path=bad_sub_log,
                out_dir=tmp_path / f"out_half_bad_{tag}",
                code_commit=TEST_COMMIT,
                open_check=True,
                second_opening="broken",
            )
        assert calls == []

    # First alone and defect with another commit: refused.
    half1_def_log = tmp_path / "half1_def.jsonl"
    _write_log(half1_def_log, _make_check_log_lines(ideas3[:1], freeze3_sha))
    calls.clear()
    with pytest.raises(RefusalError, match="requires one whole set"):
        run_check(
            freeze_path=def_freeze3,
            freeze_hash=def_freeze3_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=half1_def_log,
            out_dir=tmp_path / "out_half1_def",
            code_commit=OTHER_COMMIT,
            open_check=True,
            second_opening="defect",
        )
    assert calls == []


def test_files_checked_before_log_and_log_before_first_trade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ideas = (_setting_for(1, 1), _setting_for(2, 1), _setting_for(5, 1))
    freeze_path, freeze_sha = _make_freeze_file(tmp_path, ideas)
    data_dir = tmp_path / "tree_data"
    funding_dir = tmp_path / "tree_funding"
    list_lines: list[str] = []

    for sym in COINS:
        c_dir = data_dir / sym
        c_dir.mkdir(parents=True)
        for year in (2023, 2024):
            for month in range(1, 13):
                ym = f"{year:04d}-{month:02d}"
                (c_dir / f"{sym}-aggTrades-{ym}.parquet").write_bytes(b"")
                (c_dir / f"{sym}-aggTrades-{ym}.json").write_bytes(b"")
                start_ms = int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1_000)
                zip_name = f"{sym}-fundingRate-{ym}.zip"
                zip_path = funding_dir / sym / zip_name
                sha = _write_zip_and_sha(
                    zip_path,
                    f"{sym}-fundingRate-{ym}.csv",
                    _write_funding_csv([(start_ms, 8, "0.0001")], with_header=True),
                )
                list_lines.append(f"{sha}  archive/{sym}/{zip_name}")

    funding_list = tmp_path / "funding-hashes.txt"
    funding_list.write_text("\n".join(list_lines) + "\n", encoding="ascii")

    bad_lines = list(list_lines)
    last_zip_suffix = bad_lines[-1].split("  ", 1)[1]
    bad_lines[-1] = f"{'0' * 64}  {last_zip_suffix}"
    bad_funding_list = tmp_path / "funding-hashes-bad.txt"
    bad_funding_list.write_text("\n".join(bad_lines) + "\n", encoding="ascii")

    iter_rows_calls: list[int] = []

    def _boom_iter_rows(*_a: Any, **_kw: Any) -> Any:
        iter_rows_calls.append(1)
        raise RuntimeError("iter_rows reached")

    monkeypatch.setattr(searchcheck_mod, "iter_rows", _boom_iter_rows)
    monkeypatch.setattr(
        searchcheck_mod,
        "_run_third_reading",
        lambda sts, *_a, **_kw: {(st.idea, st.number, d_s): {} for st in sts for d_s in (1, 3)},
    )

    last_sym = COINS[-1]
    last_trade = data_dir / last_sym / f"{last_sym}-aggTrades-2024-12.parquet"
    last_desc = data_dir / last_sym / f"{last_sym}-aggTrades-2024-12.json"
    last_fund = funding_dir / last_sym / f"{last_sym}-fundingRate-2024-12.zip"
    backup_path = tmp_path / "backup_file"
    step_b_bytes = b'{"event": "look", "mark": "B", "number": 1, "part": "LOOK"}\n'

    def _run_case(case_name: str, use_list: Path, log_mode: str, expected_parts: Sequence[str]) -> None:
        log_path = tmp_path / f"log_{case_name}_{log_mode}.jsonl"
        if log_mode == "existing":
            log_path.write_bytes(step_b_bytes)
        out_dir = tmp_path / f"out_{case_name}_{log_mode}"
        stdout, stderr = io.StringIO(), io.StringIO()
        rc = main(
            [
                "check",
                "--freeze",
                str(freeze_path),
                "--freeze-hash",
                freeze_sha,
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(use_list),
                "--log",
                str(log_path),
                "--out",
                str(out_dir),
                "--code-commit",
                TEST_COMMIT,
                "--open-check",
            ],
            stdout=stdout,
            stderr=stderr,
        )
        assert rc == EXIT_REFUSED
        assert stdout.getvalue() == ""
        err_text = stderr.getvalue()
        assert len(err_text.splitlines()) == 1
        for part in expected_parts:
            assert part in err_text
        assert iter_rows_calls == []
        assert not out_dir.exists()
        assert not tmp_path.joinpath(f"{out_dir.name}.partial").exists()
        if log_mode == "missing":
            assert not log_path.exists()
        else:
            assert log_path.read_bytes() == step_b_bytes

    for log_mode in ("missing", "existing"):
        for case_name, target, expected_parts in (
            ("missing_trade", last_trade, (f"Incomplete coverage for {last_sym} 2024-12",)),
            ("missing_desc", last_desc, (last_desc.name, "description file is missing")),
            ("missing_funding", last_fund, (last_fund.name, "missing funding zip")),
        ):
            target.rename(backup_path)
            try:
                _run_case(case_name, funding_list, log_mode, expected_parts)
            finally:
                backup_path.rename(target)
        _run_case("wrong_funding_hash", bad_funding_list, log_mode, (last_fund.name, "sha256 mismatch"))

    # All files present with no log: run reaches iter_rows (exit 1) and logs one check line per idea beforehand.
    ok_log = tmp_path / "all_present.jsonl"
    ok_out = tmp_path / "all_present_out"
    iter_rows_calls.clear()
    stdout_ok, stderr_ok = io.StringIO(), io.StringIO()
    rc_ok = main(
        [
            "check",
            "--freeze",
            str(freeze_path),
            "--freeze-hash",
            freeze_sha,
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(funding_list),
            "--log",
            str(ok_log),
            "--out",
            str(ok_out),
            "--code-commit",
            TEST_COMMIT,
            "--open-check",
        ],
        stdout=stdout_ok,
        stderr=stderr_ok,
    )
    assert rc_ok == EXIT_ERROR
    assert len(iter_rows_calls) == 1
    assert stdout_ok.getvalue() == ""
    assert len(stderr_ok.getvalue().splitlines()) == 1
    assert not ok_out.exists()
    events = _read_log(ok_log)
    assert len(events) == len(ideas)
    assert [ev["idea"] for ev in events] == [st.idea for st in ideas]
    assert all(ev["event"] == "check" and ev["mark"] == "E" for ev in events)

    # All files present with the line of step B: run reaches iter_rows (exit 1), keeps step_b_bytes, appends 2, 3, 4.
    ok_log_b = tmp_path / "all_present_step_b.jsonl"
    ok_log_b.write_bytes(step_b_bytes)
    ok_out_b = tmp_path / "all_present_step_b_out"
    iter_rows_calls.clear()
    stdout_b, stderr_b = io.StringIO(), io.StringIO()
    rc_b = main(
        [
            "check",
            "--freeze",
            str(freeze_path),
            "--freeze-hash",
            freeze_sha,
            "--data",
            str(data_dir),
            "--funding",
            str(funding_dir),
            "--funding-list",
            str(funding_list),
            "--log",
            str(ok_log_b),
            "--out",
            str(ok_out_b),
            "--code-commit",
            TEST_COMMIT,
            "--open-check",
        ],
        stdout=stdout_b,
        stderr=stderr_b,
    )
    assert rc_b == EXIT_ERROR
    assert len(iter_rows_calls) == 1
    assert stdout_b.getvalue() == ""
    assert len(stderr_b.getvalue().splitlines()) == 1
    assert not ok_out_b.exists()
    assert ok_log_b.read_bytes().startswith(step_b_bytes)
    events_b = _read_log(ok_log_b)
    assert len(events_b) == 1 + len(ideas)
    tail_b = events_b[1:]
    assert [ev["idea"] for ev in tail_b] == [st.idea for st in ideas]
    assert [ev["number"] for ev in tail_b] == [2, 3, 4]
    assert all(ev["event"] == "check" and ev["mark"] == "E" for ev in tail_b)


def test_matches_searchlook_and_window_six_day_halt(monkeypatch: pytest.MonkeyPatch) -> None:
    first_settings = tuple(_setting_for(i, 1) for i in range(1, 9))
    col_map = {
        "end_ms": "end",
        "no_rise_X": "X_no_rise",
        "no_rise_end_ms": "end_no_rise",
        "no_rise_result": "result_no_rise",
    }

    def _compare_stream(
        coin_chunks: list[list[ChunkArrays]],
        fundings: list[FundingHistory],
        part: Part,
        warm_start_ms: int,
    ) -> tuple[list[int], set[tuple[Any, int]]]:
        def _make_iters() -> list[Iterator[Any]]:
            return [
                days_from_chunks(
                    coin_chunks[c],
                    symbol=sym,
                    warm_start_ms=warm_start_ms,
                    end_ms=part.end_ms,
                )
                for c, sym in enumerate(COINS)
            ]

        sl_col = collect_from_iterators(_make_iters(), fundings, first_settings, part)
        sc_col = _collect_from_iterators(_make_iters(), fundings, first_settings, part)
        np.testing.assert_array_equal(sc_col.hourly, sl_col.hourly)
        for st in first_settings:
            key = (st.idea, st.number)
            a, b = sc_col.signals[key], sl_col.signals[key]
            np.testing.assert_array_equal(a.s, b.s)
            np.testing.assert_array_equal(a.coin, b.coin)
            np.testing.assert_array_equal(a.side, b.side)
            np.testing.assert_array_equal(a.price, b.price)
            np.testing.assert_array_equal(a.rest_s, b.rest_s)
            np.testing.assert_array_equal(a.target, b.target)
            np.testing.assert_array_equal(a.stop, b.stop)
            np.testing.assert_array_equal(a.strength, b.strength)
            np.testing.assert_array_equal(a.kind, b.kind)
            np.testing.assert_array_equal(a.valid, b.valid)
            np.testing.assert_array_equal(a.take_back, b.take_back)

        sl_mus = month_mus(sl_col.hourly, part)
        sc_mus = _month_mus(sc_col.hourly, part)
        np.testing.assert_array_equal(sc_mus, sl_mus)

        sl_wins = [
            Window(coin_chunks[c], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        sc_wins = [
            _CheckWindow(coin_chunks[c], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        sl_cnt, sl_tbl, _stopped = run_accounts(
            first_settings, sl_col.signals, part, windows=sl_wins, fundings=fundings, mus=sl_mus
        )
        sc_cnt, sc_rows = _run_accounts(
            first_settings, sc_col.signals, part, windows=sc_wins, fundings=fundings, mus=sc_mus
        )

        rec_parents: list[tuple[Any, int]] = []
        rec_part_ends: list[int] = []
        rec_draws: list[tuple[int, int, int]] = []
        orig_find_twins = searchcheck_mod.find_twins
        orig_draws = searchcheck_mod.draws

        def _rec_find_twins(
            parent: Any,
            tape: Any,
            funding: Any,
            cell_s: Any,
            picks: Any,
            step_of: Any,
            part_end_ms: int,
            *,
            delay_ms: int = DELAY_1S_MS,
        ) -> Any:
            rec_parents.append((parent, delay_ms))
            rec_part_ends.append(part_end_ms)
            return orig_find_twins(
                parent,
                tape,
                funding,
                cell_s,
                picks,
                step_of,
                part_end_ms,
                delay_ms=delay_ms,
            )

        def _rec_draws(seed: int, coin_idx: int, s: int, n: int) -> Any:
            rec_draws.append((seed, coin_idx, s))
            return orig_draws(seed, coin_idx, s, n)

        with monkeypatch.context() as mp:
            mp.setattr(searchcheck_mod, "find_twins", _rec_find_twins)
            mp.setattr(searchcheck_mod, "draws", _rec_draws)
            twins_by_key = _run_third_reading(
                first_settings,
                sc_rows,
                fundings,
                sc_col.steps,
                sc_col.thirds,
                part,
                twin_seed=TEST_SEED_B,
                window_factory=lambda c: _CheckWindow(
                    coin_chunks[c],
                    symbol=COINS[c],
                    first_ms=part.first_ms,
                    part_end_ms=part.end_ms,
                    keep_qty=True,
                ),
            )

        counts_1s: list[int] = []
        for st in first_settings:
            key = (st.idea, st.number)
            rk = (st.idea, st.number, 1)
            assert sc_cnt[rk] == sl_cnt[key]
            tbl = sl_tbl[key]
            sc_tbl = _rows_to_table(sc_rows[rk], twins_by_key[rk], "test")
            assert sc_tbl.num_rows == tbl.num_rows
            for sl_name in LOOK_LEDGER_SCHEMA.names:
                sc_name = col_map.get(sl_name, sl_name)
                assert sc_tbl.column(sc_name).equals(tbl.column(sl_name)), f"idea {st.idea} col {sl_name}"
            counts_1s.append(sc_tbl.num_rows)

        coin_t: list[np.ndarray] = []
        coin_p: list[np.ndarray] = []
        for c in range(N_COINS):
            if coin_chunks[c]:
                coin_t.append(np.concatenate([ch[1] for ch in coin_chunks[c]]))
                coin_p.append(np.concatenate([ch[2] for ch in coin_chunks[c]]))
            else:
                coin_t.append(np.empty(0, dtype=np.int64))
                coin_p.append(np.empty(0, dtype=np.float64))

        expected_parents: set[tuple[Any, int]] = set()
        expected_draws: set[tuple[int, int, int]] = set()
        for st in first_settings:
            sig_obj = sc_col.signals[(st.idea, st.number)]
            lookup: dict[tuple[int, int, int], tuple[str, int, float, float, float, float | None]] = {}
            if len(sig_obj.s) > 0:
                perm = np.lexsort((sig_obj.side < 0, sig_obj.coin, -sig_obj.strength, sig_obj.s))
                for j in perm:
                    if not bool(sig_obj.valid[j]):
                        continue
                    k_sig = (int(sig_obj.s[j]), int(sig_obj.coin[j]), int(sig_obj.side[j]))
                    if k_sig in lookup:
                        continue
                    kind_s = KIND_TOUCH if int(sig_obj.kind[j]) == KIND_CODE_TOUCH else KIND_LAID
                    tb_v = float(sig_obj.take_back[j])
                    tb_opt = None if math.isnan(tb_v) else tb_v
                    lookup[k_sig] = (
                        kind_s,
                        int(sig_obj.rest_s[j]),
                        float(sig_obj.price[j]),
                        float(sig_obj.target[j]),
                        float(sig_obj.stop[j]),
                        tb_opt,
                    )
            for d_s, d_ms in ((1, DELAY_1S_MS), (3, DELAY_3S_MS)):
                for row in sc_rows[(st.idea, st.number, d_s)]:
                    side_sign = SIDE_BUY_SIGN if row.is_buy else SIDE_SELL_SIGN
                    kind_s, rest_s, price, target, stop, tb_opt = lookup[(row.s, row.coin_idx, side_sign)]
                    idx_ps = int(np.searchsorted(coin_t[row.coin_idx], row.s * 1_000, side="left")) - 1
                    assert idx_ps >= 0
                    p_s = float(coin_p[row.coin_idx][idx_ps])
                    parent = searchcheck_mod.Parent(
                        coin_idx=row.coin_idx,
                        is_buy=row.is_buy,
                        s=row.s,
                        kind=kind_s,
                        rest_s=rest_s,
                        price=price,
                        target=target,
                        stop=stop,
                        take_back=tb_opt,
                        p_s=p_s,
                    )
                    expected_parents.add((parent, d_ms))
                    expected_draws.add((TEST_SEED_B, row.coin_idx, row.s))
        assert set(rec_parents) == expected_parents
        assert set(rec_draws) == expected_draws
        assert rec_part_ends
        assert all(pe == part.end_ms for pe in rec_part_ends)
        return counts_1s, expected_parents

    # Stream 1: ten made-up coins with idea 8 (source 5) added.
    warm_start_ms = DESIGN_FIRST_MS
    first_ms = warm_start_ms + EXAMPLE_WARM_DAYS * DAY_MS
    total_days = EXAMPLE_WARM_DAYS + 2
    end_ms = warm_start_ms + total_days * DAY_MS
    part_1 = Part(name="LOOK-TEST", first_ms=first_ms, end_ms=end_ms, warm_ms=EXAMPLE_WARM_DAYS * DAY_MS)
    chunks_1 = [list(_example_coin_chunks(c, warm_start_ms, total_days)) for c in range(N_COINS)]
    fundings_1 = [_example_funding(c, warm_start_ms, end_ms) for c in range(N_COINS)]
    counts_s1, _parents_s1 = _compare_stream(chunks_1, fundings_1, part_1, warm_start_ms)
    assert sum(counts_s1) >= 1

    # Stream 2: _u2_stream(68600, 68200, plain=True) with _with_fills and patched posting_valid / LOOK_BACK_MS.
    with monkeypatch.context() as mp:
        mp.setattr(searchlook_mod, "posting_valid", lambda _day, _s: True)
        mp.setattr(searchcheck_mod, "posting_valid", lambda _day, _s: True)
        mp.setattr(searchlook_mod, "LOOK_BACK_MS", 2 * DAY_MS)
        mp.setattr(searchcheck_mod, "LOOK_BACK_MS", 2 * DAY_MS)
        picks_5_1 = _first_two_picks()
        settings_5_1 = list(look_settings(picks_5_1))
        picks_5_4 = dict(picks_5_1)
        picks_5_4["8-1"] = Picked(idea="8-1", k=None, next_k=None, dropped=True)
        picks_5_4["8-4"] = Picked(idea="8-4", k=IDEAS[4].thresholds[0], next_k=None, dropped=False)
        settings_8_5_4 = [st for st in look_settings(picks_5_4) if st.idea == 8]
        fill_settings = settings_5_1 + settings_8_5_4
        raw_chunks, fundings_2, part_2, warm_2 = _u2_stream(68600, 68200, plain=True)
        filled_chunks = _with_fills(raw_chunks, fundings_2, fill_settings, part_2, warm_2)
        counts_s2, parents_s2 = _compare_stream(filled_chunks, fundings_2, part_2, warm_2)
    assert counts_s2 == [3, 3, 11, 2, 6, 1, 8, 5]
    assert any(p.take_back is not None for p, _d in parents_s2)
    assert any(p.kind == KIND_LAID for p, _d in parents_s2)
    assert any(p.kind == KIND_TOUCH for p, _d in parents_s2)
    assert len({p.coin_idx for p, _d in parents_s2}) >= 2

    # Window with a halt of six days: stop hit before the halt, price determined by trade on day 7.
    h_start = LOOK.first_ms
    h_end = h_start + 8 * DAY_MS
    t_arr = np.array(
        [h_start + 1_000, h_start + 2_000, h_start + 10_000, h_start + 7 * DAY_MS + 1_000],
        dtype=np.int64,
    )
    p_arr = np.array([100.0, 99.0, 95.5, 95.0], dtype=np.float64)
    q_arr = np.array([1.0, 1.0, 1.0, 1.0], dtype=np.float64)
    bm_arr = np.array([True, True, True, True], dtype=np.bool_)
    ids = np.array([1, 2, 3, 4], dtype=np.int64)
    chunk: ChunkArrays = (ids, t_arr, p_arr, q_arr, bm_arr)
    win = _CheckWindow([chunk], symbol="BTCUSDT", first_ms=h_start, part_end_ms=h_end)
    win.advance_to(h_start)
    sl_win = Window([chunk], symbol="BTCUSDT", first_ms=h_start, part_end_ms=h_end)
    sl_win.advance_to(h_start)
    order = Order(is_buy=True, s=h_start // 1_000 + 1, price=100.0, rest_s=60, target=105.0, stop=96.0)
    empty_fund = FundingHistory(times_ms=np.empty(0, dtype=np.int64), rates=np.empty(0, dtype=np.float64))
    outcome = searchcheck_mod._replay_one_order(
        win,
        empty_fund,
        np.zeros((N_COINS, 1)),
        (),
        np.empty(0, dtype=np.int64),
        0,
        order,
        DELAY_1S_MS,
    )
    sl_outcome = searchlook_mod._replay_one_order(
        sl_win,
        empty_fund,
        np.zeros((N_COINS, 1)),
        (),
        np.empty(0, dtype=np.int64),
        0,
        order,
    )
    assert outcome.rest.kind == "filled"
    assert outcome.plain_exit is not None
    assert outcome.plain_exit.kind == "stop"
    assert outcome.plain_exit.price == 95.0
    assert outcome.plain_exit.end_ms == h_start + 7 * DAY_MS + 1_000
    assert outcome.plain_exit.result_bp == -506.75
    assert outcome.rest == sl_outcome.rest
    assert outcome.plain_exit == sl_outcome.plain_exit
    assert outcome.no_rise_exit == sl_outcome.no_rise_exit
    assert outcome.mu == sl_outcome.mu


def test_three_seconds_independence() -> None:
    first_ms = LOOK.first_ms
    end_ms = first_ms + DAY_MS
    part = Part(name="DELAY", first_ms=first_ms, end_ms=end_ms, warm_ms=0)
    s0 = first_ms // 1_000 + 10
    s1 = s0 + 5
    s2 = s0 + 20
    st = _setting_for(1, 1)

    sig = LookSignals(
        s=np.array([s0, s1, s2], dtype=np.int64),
        coin=np.array([0, 0, 0], dtype=np.int8),
        side=np.array([1, 1, 1], dtype=np.int8),
        price=np.array([100.0, 100.0, 100.0], dtype=np.float64),
        rest_s=np.array([60, 60, 60], dtype=np.int64),
        target=np.array([101.0, 101.0, 101.0], dtype=np.float64),
        stop=np.array([99.0, 99.0, 99.0], dtype=np.float64),
        strength=np.array([1.0, 1.0, 1.0], dtype=np.float64),
        kind=np.array([KIND_CODE_TOUCH, KIND_CODE_TOUCH, KIND_CODE_TOUCH], dtype=np.int8),
        valid=np.array([True, True, True], dtype=np.bool_),
        take_back=np.array([math.nan, math.nan, math.nan], dtype=np.float64),
    )

    def _run_order(_coin: int, order: Order, d_ms: int) -> OrderOutcome:
        if order.s == s0:
            if d_ms == DELAY_1S_MS:
                # Fills at 1s, holds past s1 and s2 (so s1 and s2 skipped in 1s).
                ex0 = Exit(
                    kind="target",
                    price=101.0,
                    resting=True,
                    end_ms=s2 * 1_000 + 5_000,
                    funding_bp=0.0,
                    result_bp=10.0,
                    ahead=None,
                )
                return OrderOutcome(
                    rest=Rest(kind="filled", end_ms=s0 * 1_000 + 1_500, index=0),
                    plain_exit=ex0,
                    no_rise_exit=ex0,
                    mu=0.0,
                )
            # Refused at 3s, freeing account before s1.
            return OrderOutcome(
                rest=Rest(kind="refused", end_ms=s0 * 1_000 + 3_000, index=-1),
                plain_exit=None,
                no_rise_exit=None,
                mu=None,
            )
        if order.s == s1:
            # Fills in 3s only.
            ex1 = Exit(
                kind="target",
                price=101.0,
                resting=True,
                end_ms=s2 * 1_000 - 1_000,
                funding_bp=0.0,
                result_bp=8.0,
                ahead=None,
            )
            return OrderOutcome(
                rest=Rest(kind="filled", end_ms=s1 * 1_000 + 3_500, index=1),
                plain_exit=ex1,
                no_rise_exit=ex1,
                mu=0.0,
            )
        return OrderOutcome(
            rest=Rest(kind="ran_out", end_ms=s2 * 1_000 + 60_000, index=-1),
            plain_exit=None,
            no_rise_exit=None,
            mu=None,
        )

    cnts, rows = _run_accounts((st,), {(st.idea, st.number): sig}, part, run_order=_run_order)
    assert cnts[(1, 1, 1)].filled == 1
    assert cnts[(1, 1, 1)].skipped == 2
    assert cnts[(1, 1, 3)].refused == 1
    assert cnts[(1, 1, 3)].filled == 1
    assert cnts[(1, 1, 3)].ran_out == 1
    assert [r.s for r in rows[(1, 1, 1)]] == [s0]
    assert [r.s for r in rows[(1, 1, 3)]] == [s1]

    # Run 1 matches searchlook run_accounts identically.
    sl_cnts, sl_tbls, _ = run_accounts(
        (st,),
        {(st.idea, st.number): sig},
        part,
        run_order=lambda c, o: _run_order(c, o, DELAY_1S_MS),
    )
    assert cnts[(1, 1, 1)] == sl_cnts[(1, 1)]
    assert [r.s for r in rows[(1, 1, 1)]] == sl_tbls[(1, 1)].column("s").to_pylist()


def test_three_seconds_real_trades(monkeypatch: pytest.MonkeyPatch) -> None:
    first_ms = LOOK.first_ms
    end_ms = first_ms + DAY_MS
    part = Part(name="DELAY3-REAL", first_ms=first_ms, end_ms=end_ms, warm_ms=0)
    s0 = first_ms // 1_000 + 10
    s_ms = s0 * 1_000
    t_arr = np.array(
        [
            s_ms - 1_000,
            s_ms + 2_000,
            s_ms + 2_500,
            s_ms + 4_000,
            s_ms + 10_000,
            s_ms + 12_000,
            s_ms + 15_000,
            s_ms + 20_000,
        ],
        dtype=np.int64,
    )
    p_arr = np.array([100.0, 99.9, 100.1, 100.6, 99.9, 100.6, 100.2, 100.6], dtype=np.float64)
    q_arr = np.full(8, 2.0, dtype=np.float64)
    # Seller crossing -> buyer_maker=True; buyer crossing -> buyer_maker=False.
    bm_arr = np.array([True, True, False, False, True, False, True, False], dtype=np.bool_)
    ids = np.arange(1, 9, dtype=np.int64)
    chunk: ChunkArrays = (ids, t_arr, p_arr, q_arr, bm_arr)

    empty_fund = FundingHistory(times_ms=np.empty(0, dtype=np.int64), rates=np.empty(0, dtype=np.float64))
    fundings = [empty_fund] * N_COINS
    mus = np.zeros((N_COINS, 1), dtype=np.float64)
    st = _setting_for(1, 1)
    sig = LookSignals(
        s=np.array([s0], dtype=np.int64),
        coin=np.array([0], dtype=np.int8),
        side=np.array([1], dtype=np.int8),
        price=np.array([100.0], dtype=np.float64),
        rest_s=np.array([60], dtype=np.int64),
        target=np.array([100.5], dtype=np.float64),
        stop=np.array([99.0], dtype=np.float64),
        strength=np.array([1.0], dtype=np.float64),
        kind=np.array([KIND_CODE_TOUCH], dtype=np.int8),
        valid=np.array([True], dtype=np.bool_),
        take_back=np.array([math.nan], dtype=np.float64),
    )
    wins = [
        _CheckWindow([chunk] if c == 0 else [], symbol=sym, first_ms=first_ms, part_end_ms=end_ms)
        for c, sym in enumerate(COINS)
    ]
    _cnts, rows_by_key = _run_accounts((st,), {(1, 1): sig}, part, windows=wins, fundings=fundings, mus=mus)
    r1 = rows_by_key[(1, 1, 1)]
    r3 = rows_by_key[(1, 1, 3)]
    assert len(r1) == 1
    assert len(r3) == 1
    assert r1[0].F == s_ms + 2_000
    assert r1[0].plain_exit.end_ms == s_ms + 4_000
    assert r1[0].plain_exit.kind == "target"
    assert r1[0].plain_exit.result_bp == pytest.approx(45.99, abs=1e-12)
    assert r1[0].no_rise_exit.end_ms == s_ms + 4_000
    assert r1[0].no_rise_exit.kind == "target"
    assert r1[0].no_rise_exit.result_bp == pytest.approx(45.99, abs=1e-12)
    assert r3[0].F == s_ms + 10_000
    assert r3[0].plain_exit.end_ms == s_ms + 20_000
    assert r3[0].plain_exit.kind == "target"
    assert r3[0].plain_exit.result_bp == pytest.approx(45.99, abs=1e-12)
    assert r3[0].no_rise_exit.end_ms == s_ms + 20_000
    assert r3[0].no_rise_exit.kind == "target"
    assert r3[0].no_rise_exit.result_bp == pytest.approx(45.99, abs=1e-12)

    recorded: dict[str, list[int]] = {"rest": [], "hold": [], "fill_figures": [], "find_twins": []}
    for fn_name in ("rest", "hold", "fill_figures", "find_twins"):
        orig_fn = getattr(searchcheck_mod, fn_name)

        def _make_wrapper(name: str, orig: Any) -> Any:
            def _wrapped(*args: Any, delay_ms: int = DELAY_1S_MS, **kwargs: Any) -> Any:
                recorded[name].append(delay_ms)
                return orig(*args, delay_ms=delay_ms, **kwargs)

            return _wrapped

        monkeypatch.setattr(searchcheck_mod, fn_name, _make_wrapper(fn_name, orig_fn))

    steps = np.full((N_COINS, 1), 1_000_000, dtype=np.int64)
    thirds_by_m = tuple((np.zeros(DAY_S, dtype=np.int8),) for _ in range(N_COINS))
    _run_third_reading(
        (st,),
        rows_by_key,
        fundings,
        steps,
        thirds_by_m,
        part,
        twin_seed=TEST_SEED_B,
        window_factory=lambda c: _CheckWindow(
            [chunk] if c == 0 else [],
            symbol=COINS[c],
            first_ms=first_ms,
            part_end_ms=end_ms,
            keep_qty=True,
        ),
    )
    for fn_name in ("rest", "hold", "fill_figures", "find_twins"):
        assert recorded[fn_name] == [DELAY_1S_MS, DELAY_3S_MS]

    bad_rows: list[tuple[_FilledRow, str]] = [
        (dataclasses.replace(r1[0], F=r1[0].F + 1), "Third reading fill mismatch for AAVEUSDT"),
        (dataclasses.replace(r1[0], E=95.0, stop=90.0), "Third reading fill mismatch for AAVEUSDT"),
        (
            dataclasses.replace(
                r1[0],
                plain_exit=dataclasses.replace(r1[0].plain_exit, end_ms=r1[0].plain_exit.end_ms + 1),
            ),
            "Third reading exit mismatch for AAVEUSDT",
        ),
        (
            dataclasses.replace(r1[0], plain_exit=dataclasses.replace(r1[0].plain_exit, price=100.4)),
            "Third reading exit mismatch for AAVEUSDT",
        ),
    ]
    for bad_row, expected_msg in bad_rows:
        with pytest.raises(RuntimeError, match=expected_msg):
            _run_third_reading(
                (st,),
                {(1, 1, 1): [bad_row], (1, 1, 3): []},
                fundings,
                steps,
                thirds_by_m,
                part,
                twin_seed=TEST_SEED_B,
                window_factory=lambda c: _CheckWindow(
                    [chunk] if c == 0 else [],
                    symbol=COINS[c],
                    first_ms=first_ms,
                    part_end_ms=end_ms,
                    keep_qty=True,
                ),
            )


def test_twins_slow_loop_and_month_border(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two full months inside LOOK: 2023-02 (28 days) and 2023-03 (31 days).
    feb_start_ms = 1_675_209_600_000  # 2023-02-01T00:00:00Z
    mar_start_ms = 1_677_628_800_000  # 2023-03-01T00:00:00Z
    apr_start_ms = 1_680_307_200_000  # 2023-04-01T00:00:00Z
    part = Part(name="TWO-MONTH", first_ms=feb_start_ms, end_ms=apr_start_ms, warm_ms=0)

    # Build deterministic trades every 5s over 2023-02 and 2023-03 for coin 0.
    # Cycle mod 12: 2 buy 100.01, 3 sell 100.00, 4 buy 100.01, 5 sell 99.90 (fill), 8 buy 100.60 (target).
    times_step = np.arange(feb_start_ms, apr_start_ms, 5_000, dtype=np.int64)
    n = len(times_step)
    mod12 = np.arange(n) % 12
    bc = np.arange(n) % 2 == 0
    prices = np.where(bc, 100.01, 100.00)
    prices[mod12 == 5] = 99.90
    prices[mod12 == 8] = 100.60
    qty = np.full(n, 2.0, dtype=np.float64)
    gap = np.zeros(n, dtype=np.bool_)
    ids = np.arange(1, n + 1, dtype=np.int64)

    # Border trade: s at 2023-02-28 23:59:55 UTC, fill at 2023-03-01 00:00:00 UTC.
    s_border = mar_start_ms // 1_000 - 5
    border_idx = int(np.searchsorted(times_step, mar_start_ms, side="left"))
    bc[border_idx] = False
    prices[border_idx] = 99.90

    chunk: ChunkArrays = (ids, times_step, prices, qty, ~bc)
    empty_fund = FundingHistory(times_ms=np.empty(0, dtype=np.int64), rates=np.empty(0, dtype=np.float64))
    fundings = [empty_fund] * N_COINS
    day_steps = np.array([1_000_000 if d % 2 == 0 else 7_000_000 for d in range(59)], dtype=np.int64)
    steps = np.tile(day_steps, (N_COINS, 1))
    feb_first_s = feb_start_ms // 1_000
    feb_len_s = (mar_start_ms - feb_start_ms) // 1_000
    mar_len_s = (apr_start_ms - mar_start_ms) // 1_000
    thirds_feb = ((np.arange(feb_len_s, dtype=np.int64) // 600) % 3).astype(np.int8)
    thirds_mar = (((np.arange(mar_len_s, dtype=np.int64) // 600) + 1) % 3).astype(np.int8)
    thirds_by_m = tuple((thirds_feb, thirds_mar) for _ in range(N_COINS))

    mus = np.zeros((N_COINS, 2), dtype=np.float64)
    mus[0, 0] = 0.00001  # Feb
    mus[0, 1] = 0.00002  # Mar

    st = _setting_for(1, 1)
    # 19 interior trades (aligned to mod 12 == 4, spaced by 7200s) + 1 border trade = 20 trades.
    s_list = [feb_start_ms // 1_000 + 20 + k * 7_200 for k in range(19)] + [s_border]
    sig = LookSignals(
        s=np.array(s_list, dtype=np.int64),
        coin=np.zeros(20, dtype=np.int8),
        side=np.ones(20, dtype=np.int8),
        price=np.full(20, 100.0, dtype=np.float64),
        rest_s=np.full(20, 60, dtype=np.int64),
        target=np.full(20, 100.5, dtype=np.float64),
        stop=np.full(20, 99.5, dtype=np.float64),
        strength=np.ones(20, dtype=np.float64),
        kind=np.full(20, KIND_CODE_TOUCH, dtype=np.int8),
        valid=np.ones(20, dtype=np.bool_),
        take_back=np.full(20, math.nan, dtype=np.float64),
    )

    wins = [
        _CheckWindow([chunk] if c == 0 else [], symbol=sym, first_ms=feb_start_ms, part_end_ms=apr_start_ms)
        for c, sym in enumerate(COINS)
    ]
    _cnts, rows_by_key = _run_accounts((st,), {(1, 1): sig}, part, windows=wins, fundings=fundings, mus=mus)
    rows_1s = rows_by_key[(1, 1, 1)]
    border_rows = [r for r in rows_1s if r.s == s_border]
    assert len(border_rows) == 1
    assert border_rows[0].F >= mar_start_ms
    assert border_rows[0].mu == mus[0, 1]

    seen_part_ends: list[int] = []
    orig_find_twins = searchcheck_mod.find_twins

    def _rec_find_twins(
        parent: Any,
        tape: Any,
        funding: Any,
        cell_s: Any,
        picks: Any,
        step_of: Any,
        part_end_ms: int,
        *,
        delay_ms: int = DELAY_1S_MS,
    ) -> Any:
        seen_part_ends.append(part_end_ms)
        return orig_find_twins(
            parent,
            tape,
            funding,
            cell_s,
            picks,
            step_of,
            part_end_ms,
            delay_ms=delay_ms,
        )

    monkeypatch.setattr(searchcheck_mod, "find_twins", _rec_find_twins)
    twins_map = _run_third_reading(
        (st,),
        rows_by_key,
        fundings,
        steps,
        thirds_by_m,
        part,
        twin_seed=TEST_SEED_B,
        window_factory=lambda c: _CheckWindow(
            [chunk] if c == 0 else [],
            symbol=COINS[c],
            first_ms=feb_start_ms,
            part_end_ms=apr_start_ms,
            keep_qty=True,
        ),
    )
    assert len(seen_part_ends) == 40
    assert all(pe == apr_start_ms for pe in seen_part_ends)
    feb_tape = Tape(
        rt=times_step,
        price=prices,
        buyer_crossed=bc,
        gap=gap,
        loaded_end_ms=apr_start_ms,
        part_end_ms=apr_start_ms,
    )

    def _step_of(u: int) -> int:
        return int(day_steps[(u - feb_first_s) // DAY_S])

    for d_s, d_ms in ((1, DELAY_1S_MS), (3, DELAY_3S_MS)):
        rows_d = rows_by_key[(1, 1, d_s)]
        assert len(rows_d) == 20
        full_twins = 0
        for r_idx, row in enumerate(rows_d):
            ts, _ff, ex_val = twins_map[(1, 1, d_s)][r_idx]
            target_block = (row.s % DAY_S) // 21_600
            target_third = int(thirds_feb[row.s - feb_first_s])
            c_list: list[int] = []
            for d in range(28):
                b_start = d * DAY_S + target_block * 21_600
                for off in range(b_start, b_start + 21_600):
                    if int(thirds_feb[off]) == target_third:
                        c_list.append(feb_first_s + off)
            c_s = np.array(c_list, dtype=np.int64)
            picks = np.random.default_rng([TEST_SEED_B, 0, row.s]).integers(0, len(c_s), size=400)
            p_s = float(feb_tape.price[feb_tape.last_before(row.s * 1_000)])
            parent = searchcheck_mod.Parent(
                coin_idx=0,
                is_buy=True,
                s=row.s,
                kind=KIND_TOUCH,
                rest_s=60,
                price=row.E,
                target=row.target,
                stop=row.stop,
                take_back=None,
                p_s=p_s,
            )
            slow_ts = find_twins(parent, feb_tape, empty_fund, c_s, picks, _step_of, apr_start_ms, delay_ms=d_ms)
            assert ts.twins == slow_ts.twins
            assert ts.tried == slow_ts.tried
            if len(ts.twins) == MAX_TWINS:
                full_twins += 1
                expected_ex = row.plain_exit.result_bp - math.fsum(t.result_bp for t in slow_ts.twins) / float(
                    MAX_TWINS
                )
                assert ex_val == expected_ex
            else:
                assert math.isnan(ex_val)
            if row.s == s_border:
                assert all(feb_first_s <= t.u < mar_start_ms // 1_000 for t in ts.twins)
        assert full_twins >= 10
    exit_prices_1s = {t.price for ts, _ff, _ex_val in twins_map[(1, 1, 1)].values() for t in ts.twins}
    assert 100.5 in exit_prices_1s
    assert 100.52 in exit_prices_1s


def test_no_looking_ahead_before_cutoff() -> None:
    warm_start_ms = DESIGN_FIRST_MS
    total_days = EXAMPLE_WARM_DAYS + 4
    first_ms = warm_start_ms + EXAMPLE_WARM_DAYS * DAY_MS
    end_ms = warm_start_ms + total_days * DAY_MS
    part = Part(name="EXAMPLE", first_ms=first_ms, end_ms=end_ms, warm_ms=EXAMPLE_WARM_DAYS * DAY_MS)
    cut_ms = part.first_ms + 2 * DAY_MS
    settings_list = (_setting_for(3, 1), _setting_for(5, 1), _setting_for(7, 1), _setting_for(8, 1, source8=5))
    fundings = [_example_funding(c, warm_start_ms, part.end_ms) for c in range(N_COINS)]
    check_cols = [
        name
        for name in _CHECK_LEDGER_SCHEMA.names
        if name not in ("excess", "twins", "tried") and not name.startswith("twin_")
    ]

    def _run_stream(perturb: bool) -> dict[tuple[int, int, int], pa.Table]:
        def _chunks(coin_idx: int) -> list[ChunkArrays]:
            out: list[ChunkArrays] = []
            for ids, t_ms, price, qty, bm in _example_coin_chunks(coin_idx, warm_start_ms, total_days):
                if perturb:
                    mask = t_ms >= cut_ms
                    if np.any(mask):
                        price = price.copy()
                        qty = qty.copy()
                        price[mask] = np.round(price[mask] * 1.15, 2)
                        qty[mask] = qty[mask] * 3.0
                out.append((ids, t_ms, price, qty, bm))
            return out

        coin_chunks = [_chunks(c) for c in range(N_COINS)]
        day_iters = [
            days_from_chunks(coin_chunks[c], symbol=sym, warm_start_ms=warm_start_ms, end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        collected = _collect_from_iterators(day_iters, fundings, settings_list, part)
        zero_mus = np.zeros((N_COINS, 1), dtype=np.float64)
        wins = [
            _CheckWindow(coin_chunks[c], symbol=sym, first_ms=part.first_ms, part_end_ms=part.end_ms)
            for c, sym in enumerate(COINS)
        ]
        _c, rows_by_key = _run_accounts(
            settings_list, collected.signals, part, windows=wins, fundings=fundings, mus=zero_mus
        )
        twins_by_key = _run_third_reading(
            settings_list,
            rows_by_key,
            fundings,
            collected.steps,
            collected.thirds,
            part,
            twin_seed=TEST_SEED_B,
            window_factory=lambda c: _CheckWindow(
                coin_chunks[c],
                symbol=COINS[c],
                first_ms=part.first_ms,
                part_end_ms=part.end_ms,
                keep_qty=True,
            ),
        )
        return {
            (st.idea, st.number, d_s): _rows_to_table(
                rows_by_key[(st.idea, st.number, d_s)],
                twins_by_key[(st.idea, st.number, d_s)],
                "EXAMPLE",
            )
            for st in settings_list
            for d_s in (1, 3)
        }

    t_base = _run_stream(perturb=False)
    t_mod = _run_stream(perturb=True)
    for d_s in (1, 3):
        before_count = 0
        ideas_before: set[int] = set()
        after_differs = False
        for st in settings_list:
            rk = (st.idea, st.number, d_s)
            a_tbl = t_base[rk]
            b_tbl = t_mod[rk]
            a_ends = a_tbl.column("end").to_pylist()
            a_ss = a_tbl.column("s").to_pylist()
            a_rests = a_tbl.column("rest_s").to_pylist()
            b_ends = b_tbl.column("end").to_pylist()
            b_ss = b_tbl.column("s").to_pylist()
            b_rests = b_tbl.column("rest_s").to_pylist()
            a_idx = [
                i
                for i, (e_ms, s_v, r_s) in enumerate(zip(a_ends, a_ss, a_rests, strict=True))
                if e_ms < cut_ms and 1_000 * (s_v + 3 + r_s) < cut_ms
            ]
            b_idx = [
                i
                for i, (e_ms, s_v, r_s) in enumerate(zip(b_ends, b_ss, b_rests, strict=True))
                if e_ms < cut_ms and 1_000 * (s_v + 3 + r_s) < cut_ms
            ]
            assert (
                a_tbl.select(check_cols)
                .take(pa.array(a_idx, type=pa.int64()))
                .equals(b_tbl.select(check_cols).take(pa.array(b_idx, type=pa.int64())))
            )
            before_count += len(a_idx)
            if a_idx:
                ideas_before.add(st.idea)
            a_after = pa.array([i for i, e in enumerate(a_ends) if e >= cut_ms], type=pa.int64())
            b_after = pa.array([i for i, e in enumerate(b_ends) if e >= cut_ms], type=pa.int64())
            if not a_tbl.select(check_cols).take(a_after).equals(b_tbl.select(check_cols).take(b_after)):
                after_differs = True
        assert before_count >= 10
        assert len(ideas_before) >= 3
        assert after_differs


def test_print_pieces_sides_ties_twins_and_6bp() -> None:
    factor = ACCOUNT_FACTOR / BP_DENOM

    # Pieces: month 0 drops to 0 (next two begin at 0 -> none), month 3 drops to half, month 6 has 99 trades.
    m_idx = np.array([0] + [3] + [6] * 99 + [7] * 100 + [8] * 100, dtype=np.int64)
    n = len(m_idx)
    plain = np.zeros(n, dtype=np.float64)
    plain[0] = -2_000.0  # clamped to 0
    plain[1] = -0.5 / factor  # exact half
    plain[2:] = 30.0
    tbl_p = _hand_table(
        1,
        1,
        coin_idx=np.zeros(n, dtype=np.int64),
        month_idx=m_idx,
        day_in_month=np.arange(n, dtype=np.int64) % 28,
        side=np.ones(n, dtype=np.int8),
        plain=plain,
        no_rise=plain,
        excess=[0.0] * n,
        funding=np.zeros(n, dtype=np.float64),
        resting=np.ones(n, dtype=np.bool_),
    )
    lines = table_lines(
        _counts_for_single(1, 1, n_rows=n),
        {(1, 1): tbl_p, (1, 3): tbl_p},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=200,
        rows=200,
    )
    assert "SHOWN 1 piece 2024-04 to 06 returns -100.00 none none fewest 0 lowest 0.0000 NO" in lines
    assert "SHOWN 1 piece 2024-07 to 09 returns -50.00 0.00 0.00 fewest 0 lowest 0.5000 NO" in lines
    assert "SHOWN 1 piece 2024-10 to 12 returns 1728.86 1783.34 1783.34 fewest 99 lowest 1.0000 NO" in lines
    assert "SHOWN 1 pieces-that-hold 0 of 3" in lines

    # Exactly half alone (vs -0.499 / factor): 160/month at 30.0 plus one first trade in month 3.
    for drop_num, exp_p2, exp_hold in (
        (
            -0.5,
            "SHOWN 1 piece 2024-07 to 09 returns 5380.95 10861.90 10861.90 fewest 160 lowest 0.5000 NO",
            "2 of 3",
        ),
        (
            -0.499,
            "SHOWN 1 piece 2024-07 to 09 returns 5391.91 10861.90 10861.90 fewest 160 lowest 0.5010 YES",
            "3 of 3",
        ),
    ):
        m_h = np.concatenate([np.array([3], dtype=np.int64), np.repeat(np.arange(9, dtype=np.int64), 160)])
        d_h = np.concatenate([np.array([0], dtype=np.int64), np.tile(1 + (np.arange(160, dtype=np.int64) % 27), 9)])
        pl_h = np.full(len(m_h), 30.0, dtype=np.float64)
        pl_h[0] = drop_num / factor
        tbl_h = _hand_table(
            1,
            1,
            coin_idx=np.zeros(len(m_h), dtype=np.int64),
            month_idx=m_h,
            day_in_month=d_h,
            side=np.ones(len(m_h), dtype=np.int8),
            plain=pl_h,
            no_rise=pl_h,
            excess=[0.0] * len(m_h),
            funding=np.zeros(len(m_h), dtype=np.float64),
            resting=np.ones(len(m_h), dtype=np.bool_),
        )
        h_lines = table_lines(
            _counts_for_single(1, 1, n_rows=len(m_h)),
            {(1, 1): tbl_h, (1, 3): tbl_h},
            _sha256_bytes(b"cnt"),
            CHECK,
            chance_seed=TEST_SEED_C,
            lower_seed=TEST_SEED_D,
            paths=200,
            rows=200,
        )
        assert exp_p2 in h_lines
        assert f"SHOWN 1 pieces-that-hold {exp_hold}" in h_lines

    # Losing month 3 (-1.0 in all 160 trades) turns down 2024-07 to 09 despite mean far above 20%.
    m_loss = np.repeat(np.arange(9, dtype=np.int64), 160)
    d_loss = np.tile(1 + (np.arange(160, dtype=np.int64) % 27), 9)
    pl_loss = np.where(m_loss == 3, -1.0, 30.0)
    tbl_loss = _hand_table(
        1,
        1,
        coin_idx=np.zeros(len(m_loss), dtype=np.int64),
        month_idx=m_loss,
        day_in_month=d_loss,
        side=np.ones(len(m_loss), dtype=np.int8),
        plain=pl_loss,
        no_rise=pl_loss,
        excess=[0.0] * len(m_loss),
        funding=np.zeros(len(m_loss), dtype=np.float64),
        resting=np.ones(len(m_loss), dtype=np.bool_),
    )
    loss_lines = table_lines(
        _counts_for_single(1, 1, n_rows=len(m_loss)),
        {(1, 1): tbl_loss, (1, 3): tbl_loss},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=200,
        rows=200,
    )
    assert "SHOWN 1 piece 2024-07 to 09 returns -14.70 10861.90 10861.90 fewest 160 lowest 0.8530 NO" in loss_lines
    assert "SHOWN 1 pieces-that-hold 2 of 3" in loss_lines

    # Buys/sells with both funding signs and fill-depth / deep-move marks.
    c_arr = np.array([0, 1, 2, 3], dtype=np.int64)
    m_arr = np.array([0, 1, 2, 3], dtype=np.int64)
    s_arr = np.array([1, 1, -1, -1], dtype=np.int8)
    pl_arr = np.array([20.0, 20.0, 5.0, 1.0], dtype=np.float64)
    fu_arr = np.array([2.0, -5.0, 2.0, -6.0], dtype=np.float64)
    tbl_s = _hand_table(
        1,
        1,
        coin_idx=c_arr,
        month_idx=m_arr,
        side=s_arr,
        plain=pl_arr,
        no_rise=pl_arr,
        excess=[1.0, 3.0, -2.0, 4.0],
        funding=fu_arr,
        resting=np.array([True, True, False, True], dtype=np.bool_),
        thin_beyond=np.array([True, False, False, True], dtype=np.bool_),
        thin_fill=np.array([True, True, False, True], dtype=np.bool_),
        thin_exit_fill=np.array([True, False, False, False], dtype=np.bool_),
        deep_later_ms=np.array([False, True, False, False], dtype=np.bool_),
        deep_same_ms=np.array([True, True, True, False], dtype=np.bool_),
    )
    s_lines = table_lines(
        _counts_for_single(1, 1, n_rows=4),
        {(1, 1): tbl_s, (1, 3): tbl_s},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=100,
        rows=100,
    )
    # Buy funding: mean(-2.0, +5.0) = 1.50. Sell funding: mean(+2.0, -6.0) = -2.00.
    assert "SHOWN 1 buys trades 2 mean 20.00 without-rise 20.00 excess 2.00 funding 1.50" in s_lines
    assert "SHOWN 1 sells trades 2 mean 3.00 without-rise 3.00 excess 1.00 funding -2.00" in s_lines
    assert "SHOWN 1 traded-beyond-less-than-order 2 of 4" in s_lines
    assert "SHOWN 1 filling-trade-less-than-order entries 3 of 4 resting-exits 1 of 3" in s_lines
    assert "SHOWN 1 trades-at-eight-percent-against 1" in s_lines

    # Equal sums tie break: coins 0 and 1 sum to 20, months 0 and 1 sum to 20 -> drop coin 0 and month 0.
    eq_pl = np.array([20.0, 12.0, 8.0, 8.0, 1.0], dtype=np.float64)
    tbl_eq = _hand_table(
        1,
        1,
        coin_idx=np.array([0, 1, 1, 2, 3], dtype=np.int64),
        month_idx=np.array([0, 1, 2, 1, 3], dtype=np.int64),
        side=np.ones(5, dtype=np.int8),
        plain=eq_pl,
        no_rise=eq_pl,
        excess=[0.0] * 5,
        funding=np.zeros(5, dtype=np.float64),
        resting=np.ones(5, dtype=np.bool_),
    )
    eq_lines = table_lines(
        _counts_for_single(1, 1, n_rows=5),
        {(1, 1): tbl_eq, (1, 3): tbl_eq},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=100,
        rows=100,
    )
    assert "SHOWN 1 no-best-coin-and-month 7.25" in eq_lines

    # Best coin and best month both found on all trades (P6), not sequentially.
    p6_pl = np.array([30.0, 5.0, 20.0, 4.0, 3.0], dtype=np.float64)
    tbl_p6 = _hand_table(
        1,
        1,
        coin_idx=np.array([0, 1, 1, 2, 3], dtype=np.int64),
        month_idx=np.array([0, 0, 1, 1, 2], dtype=np.int64),
        side=np.ones(5, dtype=np.int8),
        plain=p6_pl,
        no_rise=p6_pl,
        excess=[0.0] * 5,
        funding=np.zeros(5, dtype=np.float64),
        resting=np.ones(5, dtype=np.bool_),
    )
    p6_lines = table_lines(
        _counts_for_single(1, 1, n_rows=5),
        {(1, 1): tbl_p6, (1, 3): tbl_p6},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=100,
        rows=100,
    )
    assert "SHOWN 1 no-best-coin-and-month 9.00" in p6_lines

    # 2% exactly goes on (2 of 100), 1 more stops (3 of 100 -> exactly 3 lines).
    tbl_go = _hand_table(
        1,
        1,
        coin_idx=np.arange(100, dtype=np.int64) % N_COINS,
        month_idx=np.arange(100, dtype=np.int64) % 9,
        side=np.ones(100, dtype=np.int8),
        plain=np.full(100, 10.0),
        no_rise=np.full(100, 10.0),
        excess=[None, None] + [5.0] * 98,
        funding=np.zeros(100),
        resting=np.ones(100, dtype=np.bool_),
    )
    go_lines = table_lines(
        _counts_for_single(1, 1, n_rows=100),
        {(1, 1): tbl_go, (1, 3): tbl_go},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=100,
        rows=100,
    )
    assert "E-TWINS 1 fewer-than-20 2 of 100 sum 20.00 GO" in go_lines

    tbl_stop = _hand_table(
        1,
        1,
        coin_idx=np.arange(100, dtype=np.int64) % N_COINS,
        month_idx=np.arange(100, dtype=np.int64) % 9,
        side=np.ones(100, dtype=np.int8),
        plain=np.full(100, 10.0),
        no_rise=np.full(100, 10.0),
        excess=[None, None, None] + [5.0] * 97,
        funding=np.zeros(100),
        resting=np.ones(100, dtype=np.bool_),
    )
    stop_lines = table_lines(
        _counts_for_single(1, 1, n_rows=100),
        {(1, 1): tbl_stop, (1, 3): tbl_stop},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=100,
        rows=100,
    )
    # Header + 3 lines of stopped idea + closing line = 5 lines total.
    assert len(stop_lines) == 5
    assert stop_lines[1] == "E 1 1 k 3 a=0.333333 c=0.1 trades 100"
    assert stop_lines[2] == "E-TWINS 1 fewer-than-20 3 of 100 STOP"
    assert stop_lines[3] == "E-VERDICT 1 STOPPED"

    # 6BP turns YES into NO via trade crossing fee (buy X=100.075, sell X=99.925).
    is_buy_6t = np.arange(900) % 2 == 0
    res_6t = np.where(is_buy_6t, 0.49625, 0.50375)
    x_6t = np.where(is_buy_6t, 100.075, 99.925)
    tbl_6_trade = _uniform_check_table(
        per_month=100,
        plain_bp=res_6t,
        no_rise_bp=res_6t,
        excess_bp=res_6t,
        resting=False,
        E_val=100.0,
        X_val=x_6t,
        twin_r=0.0,
        twin_r6=0.0,
    )
    l6t = table_lines(
        _counts_for_single(1, 1, n_rows=900),
        {(1, 1): tbl_6_trade, (1, 3): tbl_6_trade},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=100,
        rows=100,
    )
    assert any(ln.startswith("E-3 1 lower 0.50 PASS without-rise 0.50 PASS excess 0.50 PASS") for ln in l6t)
    assert any(ln.startswith("6BP-3 1 lower -0.50 NO without-rise -0.50 NO excess -0.50 NO") for ln in l6t)

    # 6BP turns excess YES into NO via twins' 6 bp fee.
    tbl_6_twin = _uniform_check_table(
        per_month=100,
        plain_bp=1.0,
        no_rise_bp=1.0,
        excess_bp=0.5,
        resting=True,
        twin_r=0.5,
        twin_r6=2.5,
    )
    l6tw = table_lines(
        _counts_for_single(1, 1, n_rows=900),
        {(1, 1): tbl_6_twin, (1, 3): tbl_6_twin},
        _sha256_bytes(b"cnt"),
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=100,
        rows=100,
    )
    assert any("excess 0.50 PASS" in ln for ln in l6tw if ln.startswith("E-3 "))
    assert any("excess -1.50 NO" in ln for ln in l6tw if ln.startswith("6BP-3 "))


def test_whole_print_item_13() -> None:
    tbl1, tbl3 = _item13_tables()
    counts_obj = _counts_for_single(1, 1, n_rows=tbl1.num_rows)
    counts_obj["files"][1]["rows"] = tbl3.num_rows
    counts_sha = _sha256_bytes(b"cnt")
    freeze_sha = counts_obj["freeze_sha256"]
    got = table_lines(
        counts_obj,
        {(1, 1): tbl1, (1, 3): tbl3},
        counts_sha,
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
        paths=200,
        rows=200,
    )
    expected = [
        f"STEP E code {TEST_COMMIT} part CHECK 2024-04 to 2024-12 freeze {freeze_sha} counts {counts_sha}",
        "E 1 1 k 3 a=0.333333 c=0.1 trades 1440 mean 22.50 without-rise 17.50 excess 12.50",
        "E-1 1 months 160 PASS",
        "E-2 1 chance 1.0000 PASS without-rise 1.0000 PASS",
        "E-3 1 lower 22.50 PASS without-rise 17.50 PASS excess 12.50 PASS",
        "E-4 1 no-best-coin 22.50 PASS without-rise 17.50 PASS no-best-month 22.50 PASS without-rise 17.50 PASS",
        "E-TWINS 1 fewer-than-20 28 of 1440 sum 629.96 GO",
        "E-VERDICT 1 HOLDS",
        "SHOWN 1 piece 2024-04 to 06 returns 3330.83 3330.83 3330.83 fewest 160 lowest 1.0000 YES",
        "SHOWN 1 piece 2024-07 to 09 returns 3330.83 3330.83 3330.83 fewest 160 lowest 1.0000 YES",
        "SHOWN 1 piece 2024-10 to 12 returns 3330.83 3330.83 3330.83 fewest 160 lowest 1.0000 YES",
        "SHOWN 1 pieces-that-hold 3 of 3",
        "SHOWN 1 buys trades 720 mean 22.50 without-rise 17.50 excess 12.50 funding -1.50",
        "SHOWN 1 sells trades 720 mean 22.50 without-rise 17.50 excess 12.50 funding 0.50",
        "SHOWN 1 no-best-coin-and-month 22.50",
        "SHOWN 1 traded-beyond-less-than-order 7 of 1440",
        "SHOWN 1 filling-trade-less-than-order entries 5 of 1440 resting-exits 0 of 0",
        "SHOWN 1 trades-at-eight-percent-against 3",
        "6BP 1 mean 21.50 without-rise 16.50 excess 11.00",
        "6BP-2 1 chance 1.0000 YES without-rise 1.0000 YES",
        "6BP-3 1 lower 21.50 YES without-rise 16.50 YES excess 11.00 YES",
        "6BP-4 1 no-best-coin 21.50 YES without-rise 16.50 YES no-best-month 21.50 YES without-rise 16.50 YES",
        "6BP-PIECE 1 2024-04 to 06 returns 2836.73 2836.73 2836.73 fewest 160 lowest 1.0000 YES",
        "6BP-PIECE 1 2024-07 to 09 returns 2836.73 2836.73 2836.73 fewest 160 lowest 1.0000 YES",
        "6BP-PIECE 1 2024-10 to 12 returns 2836.73 2836.73 2836.73 fewest 160 lowest 1.0000 YES",
        "6BP-PIECES 1 3 of 3",
        "6BP-SIDE 1 buys trades 720 mean 21.50 without-rise 16.50 excess 11.00 funding -1.50",
        "6BP-SIDE 1 sells trades 720 mean 21.50 without-rise 16.50 excess 11.00 funding 0.50",
        "3S 1 trades 1350 mean 5.00 without-rise 1.00 excess 2.00 fewer-than-20 40",
        "3S-1 1 months 150 YES",
        "3S-2 1 chance 1.0000 YES without-rise 0.0000 NO",
        "3S-3 1 lower 5.00 YES without-rise 1.00 YES excess 2.00 YES",
        "3S-4 1 no-best-coin 5.00 YES without-rise 1.00 YES no-best-month 5.00 YES without-rise 1.00 YES",
        "3S-PIECE 1 2024-04 to 06 returns 110.21 110.21 110.21 fewest 150 lowest 1.0000 YES",
        "3S-PIECE 1 2024-07 to 09 returns 110.21 110.21 110.21 fewest 150 lowest 1.0000 YES",
        "3S-PIECE 1 2024-10 to 12 returns 110.21 110.21 110.21 fewest 150 lowest 1.0000 YES",
        "3S-PIECES 1 3 of 3",
        "3S-SIDE 1 buys trades 675 mean 5.00 without-rise 1.00 excess 2.00 funding -0.25",
        "3S-SIDE 1 sells trades 675 mean 5.00 without-rise 1.00 excess 2.00 funding 0.25",
        "STEP_E_TABLE_DONE 0",
    ]
    assert got == expected


def test_verdict_failing_each_condition_once() -> None:
    def _eval(tbl: pa.Table) -> list[str]:
        return table_lines(
            _counts_for_single(1, 1, n_rows=tbl.num_rows),
            {(1, 1): tbl, (1, 3): tbl},
            _sha256_bytes(b"cnt"),
            CHECK,
            chance_seed=TEST_SEED_C,
            lower_seed=TEST_SEED_D,
            paths=200,
            rows=200,
        )

    # Base holding idea: 160 trades/month (1,440 total), +25 plain, +20 no_rise, +15 excess.
    lines_base = _eval(_uniform_check_table(per_month=160, plain_bp=25.0, no_rise_bp=20.0, excess_bp=15.0))
    assert "E-VERDICT 1 HOLDS" in lines_base

    # 1: month 0 has 99 trades, other eight 160.
    m_arr = np.concatenate([np.zeros(99, dtype=np.int64), np.repeat(np.arange(1, 9, dtype=np.int64), 160)])
    d_arr = np.concatenate([np.arange(99, dtype=np.int64) % 28, np.tile(np.arange(160, dtype=np.int64) % 28, 8)])
    n1 = len(m_arr)
    t_c1 = _hand_table(
        1,
        1,
        coin_idx=np.arange(n1, dtype=np.int64) % N_COINS,
        month_idx=m_arr,
        day_in_month=d_arr,
        side=np.ones(n1, dtype=np.int8),
        plain=np.full(n1, 25.0),
        no_rise=np.full(n1, 20.0),
        excess=[15.0] * n1,
        funding=np.zeros(n1),
        resting=np.ones(n1, dtype=np.bool_),
    )
    l_c1 = _eval(t_c1)
    assert "E-1 1 months 99 FAIL" in l_c1
    assert "E-VERDICT 1 OUT" in l_c1
    for pref in ("E-2 ", "E-3 ", "E-4 "):
        assert all("FAIL" not in ln for ln in l_c1 if ln.startswith(pref))

    # 2_plain: plain too small for 20%/month while no_rise passes.
    l_c2p = _eval(_uniform_check_table(per_month=160, plain_bp=1.0, no_rise_bp=20.0, excess_bp=15.0))
    assert "E-2 1 chance 0.0000 FAIL without-rise 1.0000 PASS" in l_c2p
    assert "SHOWN 1 piece 2024-04 to 06 returns 17.21 17.21 17.21 fewest 160 lowest 1.0000 NO" in l_c2p
    assert "E-VERDICT 1 OUT" in l_c2p

    # 2_no_rise: no_rise too small for 20%/month while plain passes.
    l_c2n = _eval(_uniform_check_table(per_month=160, plain_bp=25.0, no_rise_bp=1.0, excess_bp=15.0))
    assert "E-2 1 chance 1.0000 PASS without-rise 0.0000 FAIL" in l_c2n
    assert "E-VERDICT 1 OUT" in l_c2n

    # 3_plain: plain negative.
    l_c3p = _eval(_uniform_check_table(per_month=160, plain_bp=-1.0, no_rise_bp=20.0, excess_bp=15.0))
    assert "E-3 1 lower -1.00 FAIL without-rise 20.00 PASS excess 15.00 PASS" in l_c3p
    assert "E-VERDICT 1 OUT" in l_c3p

    # 3_no_rise: no_rise negative.
    l_c3n = _eval(_uniform_check_table(per_month=160, plain_bp=25.0, no_rise_bp=-1.0, excess_bp=15.0))
    assert "E-3 1 lower 25.00 PASS without-rise -1.00 FAIL excess 15.00 PASS" in l_c3n
    assert "E-VERDICT 1 OUT" in l_c3n

    # 3_excess: excess negative.
    l_c3e = _eval(_uniform_check_table(per_month=160, plain_bp=25.0, no_rise_bp=20.0, excess_bp=-1.0))
    assert "E-3 1 lower 25.00 PASS without-rise 20.00 PASS excess -1.00 FAIL" in l_c3e
    assert "E-VERDICT 1 OUT" in l_c3e

    # 4_no_best_coin_plain: coin 0 carries all plain gain.
    n = 1440
    m9 = np.repeat(np.arange(9, dtype=np.int64), 160)
    d9 = np.tile(np.arange(160, dtype=np.int64) % 28, 9)
    c9 = np.arange(n, dtype=np.int64) % N_COINS
    pl_bc = np.where(c9 == 0, 300.0, -5.0)
    t_c4cp = _hand_table(
        1,
        1,
        coin_idx=c9,
        month_idx=m9,
        day_in_month=d9,
        side=np.ones(n, dtype=np.int8),
        plain=pl_bc,
        no_rise=np.full(n, 20.0),
        excess=[15.0] * n,
        funding=np.zeros(n),
        resting=np.ones(n, dtype=np.bool_),
    )
    l_c4cp = _eval(t_c4cp)
    assert any("no-best-coin -5.00 FAIL" in ln for ln in l_c4cp if ln.startswith("E-4 "))
    assert "E-VERDICT 1 OUT" in l_c4cp

    # 4_no_best_coin_no_rise: coin 0 carries all no_rise gain.
    t_c4cn = _hand_table(
        1,
        1,
        coin_idx=c9,
        month_idx=m9,
        day_in_month=d9,
        side=np.ones(n, dtype=np.int8),
        plain=np.full(n, 25.0),
        no_rise=pl_bc,
        excess=[15.0] * n,
        funding=np.zeros(n),
        resting=np.ones(n, dtype=np.bool_),
    )
    l_c4cn = _eval(t_c4cn)
    assert any("no-best-coin 25.00 PASS without-rise -5.00 FAIL" in ln for ln in l_c4cn if ln.startswith("E-4 "))
    assert "E-VERDICT 1 OUT" in l_c4cn

    # 4_no_best_month_plain: month 0 carries all plain gain.
    pl_bm = np.where(m9 == 0, 300.0, -5.0)
    t_c4mp = _hand_table(
        1,
        1,
        coin_idx=c9,
        month_idx=m9,
        day_in_month=d9,
        side=np.ones(n, dtype=np.int8),
        plain=pl_bm,
        no_rise=np.full(n, 20.0),
        excess=[15.0] * n,
        funding=np.zeros(n),
        resting=np.ones(n, dtype=np.bool_),
    )
    l_c4mp = _eval(t_c4mp)
    assert any("no-best-month -5.00 FAIL" in ln for ln in l_c4mp if ln.startswith("E-4 "))
    assert "E-VERDICT 1 OUT" in l_c4mp

    # 4_no_best_month_no_rise: month 0 carries all no_rise gain.
    t_c4mn = _hand_table(
        1,
        1,
        coin_idx=c9,
        month_idx=m9,
        day_in_month=d9,
        side=np.ones(n, dtype=np.int8),
        plain=np.full(n, 25.0),
        no_rise=pl_bm,
        excess=[15.0] * n,
        funding=np.zeros(n),
        resting=np.ones(n, dtype=np.bool_),
    )
    l_c4mn = _eval(t_c4mn)
    assert any("no-best-month 25.00 PASS without-rise -5.00 FAIL" in ln for ln in l_c4mn if ln.startswith("E-4 "))
    assert "E-VERDICT 1 OUT" in l_c4mn


def test_table_refusals_and_nothing_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(searchcheck_mod, "CHANCE_SEED", TEST_SEED_C)
    monkeypatch.setattr(searchcheck_mod, "LOWER_END_SEED", TEST_SEED_D)
    st = _setting_for(1, 1)
    tbl = _uniform_check_table(per_month=100, plain_bp=10.0, no_rise_bp=10.0, excess_bp=5.0)
    cnt = SettingCounts(
        idea=st.idea,
        number=st.number,
        k=st.k,
        choice=st.choice,
        name=st.name,
        signals=900,
        no_order=0,
        skipped=0,
        refused=0,
        taken_back=0,
        gap=0,
        ran_out=0,
        filled=900,
    )
    freeze_sha = _sha256_bytes(b"freeze")
    out_dir = tmp_path / "ledgers"
    counts_sha = write_ledgers(
        out_dir,
        CHECK,
        TEST_COMMIT,
        searchcheck_mod._module_sha256s(),
        freeze_sha,
        (st,),
        {(1, 1, 1): cnt, (1, 1, 3): cnt},
        {(1, 1, 1): tbl, (1, 1, 3): tbl},
    )
    cmp_ok = tmp_path / "cmp_ok.txt"
    cmp_ok_sha = _make_compare_file(cmp_ok, freeze_sha, counts_sha, [(1, "equal")])

    def _assert_table_refused(
        ldir: Path,
        c_sha: str,
        cpath: Path,
        c_cmp_sha: str,
        expected_msg: str,
    ) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        rc = main(
            [
                "table",
                "--ledgers",
                str(ldir),
                "--counts-hash",
                c_sha,
                "--compare",
                str(cpath),
                "--compare-hash",
                c_cmp_sha,
            ],
            stdout=stdout,
            stderr=stderr,
        )
        assert rc == EXIT_REFUSED
        assert stdout.getvalue() == ""
        err_text = stderr.getvalue()
        assert len(err_text.splitlines()) == 1
        assert expected_msg in err_text
        assert "10.0" not in err_text

    # Compare file hash mismatch.
    _assert_table_refused(out_dir, counts_sha, cmp_ok, "0" * 64, "comparison file sha256 mismatch")

    # Wrong freeze hash in compare file.
    cmp_bf = tmp_path / "cmp_bf.txt"
    cmp_bf_sha = _make_compare_file(cmp_bf, "1" * 64, counts_sha, [(1, "equal")])
    _assert_table_refused(out_dir, counts_sha, cmp_bf, cmp_bf_sha, "comparison freeze hash mismatch")

    # Wrong counts hash in compare file.
    cmp_bc = tmp_path / "cmp_bc.txt"
    cmp_bc_sha = _make_compare_file(cmp_bc, freeze_sha, "2" * 64, [(1, "equal")])
    _assert_table_refused(out_dir, counts_sha, cmp_bc, cmp_bc_sha, "comparison counts hash mismatch")

    # Lacks idea.
    cmp_miss = tmp_path / "cmp_miss.txt"
    cmp_miss_sha = _make_compare_file(cmp_miss, freeze_sha, counts_sha, [])
    _assert_table_refused(out_dir, counts_sha, cmp_miss, cmp_miss_sha, "unexpected number of lines")

    # Extra line.
    cmp_extra = tmp_path / "cmp_extra.txt"
    cmp_extra_sha = _make_compare_file(cmp_extra, freeze_sha, counts_sha, [(1, "equal"), (2, "equal")])
    _assert_table_refused(out_dir, counts_sha, cmp_extra, cmp_extra_sha, "unexpected number of lines")

    # One line, but for idea 2.
    cmp_order = tmp_path / "cmp_order.txt"
    cmp_order_sha = _make_compare_file(cmp_order, freeze_sha, counts_sha, [(2, "equal")])
    _assert_table_refused(out_dir, counts_sha, cmp_order, cmp_order_sha, "comparison idea order mismatch")

    # Holds one differs.
    cmp_diff = tmp_path / "cmp_diff.txt"
    cmp_diff_sha = _make_compare_file(cmp_diff, freeze_sha, counts_sha, [(1, "differs 1")])
    _assert_table_refused(out_dir, counts_sha, cmp_diff, cmp_diff_sha, "differs between programs")

    # Valid Parquet ledger with different content (excess_bp=6.0, 900 rows); counts.json unchanged.
    bad_dir = tmp_path / "bad_ledgers"
    bad_dir.mkdir()
    for p in out_dir.iterdir():
        (bad_dir / p.name).write_bytes(p.read_bytes())
    tbl_changed = _uniform_check_table(per_month=100, plain_bp=10.0, no_rise_bp=10.0, excess_bp=6.0)
    chg_buf = pa.BufferOutputStream()
    pq.write_table(tbl_changed, chg_buf)
    (bad_dir / "idea-1-delay-1.parquet").write_bytes(chg_buf.getvalue().to_pybytes())
    _assert_table_refused(bad_dir, counts_sha, cmp_ok, cmp_ok_sha, "ledger sha256 mismatch")

    # Missing row mismatch with matching ledger hash and compare naming the new counts.json.
    short_dir = tmp_path / "short_ledgers"
    short_dir.mkdir()
    for p in out_dir.iterdir():
        (short_dir / p.name).write_bytes(p.read_bytes())
    short_buf = pa.BufferOutputStream()
    pq.write_table(tbl.slice(0, 899), short_buf)
    short_bytes = short_buf.getvalue().to_pybytes()
    (short_dir / "idea-1-delay-1.parquet").write_bytes(short_bytes)
    counts_obj = json.loads((short_dir / COUNTS_FILENAME).read_bytes().decode("ascii"))
    counts_obj["files"][0]["sha256"] = _sha256_bytes(short_bytes)
    new_counts = (json.dumps(counts_obj, sort_keys=True, indent=2) + "\n").encode("ascii")
    (short_dir / COUNTS_FILENAME).write_bytes(new_counts)
    new_c_sha = _sha256_bytes(new_counts)
    cmp_short = tmp_path / "cmp_short.txt"
    cmp_short_sha = _make_compare_file(cmp_short, freeze_sha, new_c_sha, [(1, "equal")])
    _assert_table_refused(short_dir, new_c_sha, cmp_short, cmp_short_sha, "ledger row count mismatch")

    # counts.json changed (last byte LF to space) under its old hash.
    bad_cnt_dir = tmp_path / "bad_cnt_ledgers"
    bad_cnt_dir.mkdir()
    for p in out_dir.iterdir():
        (bad_cnt_dir / p.name).write_bytes(p.read_bytes())
    cnt_raw = bytearray((bad_cnt_dir / COUNTS_FILENAME).read_bytes())
    assert cnt_raw[-1] == ord("\n")
    cnt_raw[-1] = ord(" ")
    (bad_cnt_dir / COUNTS_FILENAME).write_bytes(bytes(cnt_raw))
    _assert_table_refused(bad_cnt_dir, counts_sha, cmp_ok, cmp_ok_sha, "counts.json sha256 mismatch")


def test_table_from_files_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(searchcheck_mod, "CHANCE_SEED", TEST_SEED_C)
    monkeypatch.setattr(searchcheck_mod, "LOWER_END_SEED", TEST_SEED_D)
    st = _setting_for(1, 1)
    tbl1, tbl3 = _item13_tables()
    cnt1 = SettingCounts(
        idea=st.idea,
        number=st.number,
        k=st.k,
        choice=st.choice,
        name=st.name,
        signals=tbl1.num_rows,
        no_order=0,
        skipped=0,
        refused=0,
        taken_back=0,
        gap=0,
        ran_out=0,
        filled=tbl1.num_rows,
    )
    cnt3 = SettingCounts(
        idea=st.idea,
        number=st.number,
        k=st.k,
        choice=st.choice,
        name=st.name,
        signals=tbl3.num_rows,
        no_order=0,
        skipped=0,
        refused=0,
        taken_back=0,
        gap=0,
        ran_out=0,
        filled=tbl3.num_rows,
    )
    freeze_sha = _sha256_bytes(b"freeze-e2e")
    out_dir = tmp_path / "e2e_ledgers"
    counts_sha = write_ledgers(
        out_dir,
        CHECK,
        TEST_COMMIT,
        searchcheck_mod._module_sha256s(),
        freeze_sha,
        (st,),
        {(1, 1, 1): cnt1, (1, 1, 3): cnt3},
        {(1, 1, 1): tbl1, (1, 1, 3): tbl3},
    )
    cmp_path = tmp_path / "cmp_e2e.txt"
    cmp_sha = _make_compare_file(cmp_path, freeze_sha, counts_sha, [(1, "equal")])
    stdout, stderr = io.StringIO(), io.StringIO()
    rc = main(
        [
            "table",
            "--ledgers",
            str(out_dir),
            "--counts-hash",
            counts_sha,
            "--compare",
            str(cmp_path),
            "--compare-hash",
            cmp_sha,
        ],
        stdout=stdout,
        stderr=stderr,
    )
    assert rc == EXIT_OK
    assert stderr.getvalue() == ""
    counts_obj, tables_obj = read_ledgers(out_dir, counts_sha)
    expected = table_lines(
        counts_obj,
        tables_obj,
        counts_sha,
        CHECK,
        chance_seed=TEST_SEED_C,
        lower_seed=TEST_SEED_D,
    )
    assert stdout.getvalue().splitlines() == expected


def test_run_table_forwards_searchjudge_seeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    st = _setting_for(1, 1)
    tbl = _uniform_check_table(per_month=5, plain_bp=10.0, no_rise_bp=10.0, excess_bp=5.0)
    cnt = SettingCounts(
        idea=st.idea,
        number=st.number,
        k=st.k,
        choice=st.choice,
        name=st.name,
        signals=45,
        no_order=0,
        skipped=0,
        refused=0,
        taken_back=0,
        gap=0,
        ran_out=0,
        filled=45,
    )
    freeze_sha = _sha256_bytes(b"freeze-seed")
    out_dir = tmp_path / "seed_ledgers"
    counts_sha = write_ledgers(
        out_dir,
        CHECK,
        TEST_COMMIT,
        searchcheck_mod._module_sha256s(),
        freeze_sha,
        (st,),
        {(1, 1, 1): cnt, (1, 1, 3): cnt},
        {(1, 1, 1): tbl, (1, 1, 3): tbl},
    )
    cmp_path = tmp_path / "cmp_seed.txt"
    cmp_sha = _make_compare_file(cmp_path, freeze_sha, counts_sha, [(1, "equal")])

    seen_seeds: list[tuple[int, int]] = []

    def _rec_table_lines(*_a: Any, chance_seed: int, lower_seed: int, **_kw: Any) -> list[str]:
        seen_seeds.append((chance_seed, lower_seed))
        return ["x"]

    monkeypatch.setattr(searchcheck_mod, "table_lines", _rec_table_lines)
    buf = io.StringIO()
    res = run_table(
        ledgers_dir=out_dir,
        counts_hash=counts_sha,
        compare_path=cmp_path,
        compare_hash=cmp_sha,
        stdout=buf,
    )
    assert res == ["x"]
    assert buf.getvalue() == "x\n"
    assert seen_seeds == [(searchjudge_mod.CHANCE_SEED, searchjudge_mod.LOWER_END_SEED)]


def test_freeze_variants_and_refusals(tmp_path: Path) -> None:
    # No idea goes on -> D-NONE, no file, exit 0.
    d0 = tmp_path / "f0"
    d0.mkdir()
    t, ts, ld, cs, ru, pl = _make_step_b_artifacts(d0, goes_on=())
    out0 = d0 / "freeze.json"
    buf0 = io.StringIO()
    lines0 = run_freeze(
        table_path=t,
        table_hash=ts,
        ledgers_dir=ld,
        counts_hash=cs,
        rules_path=ru,
        plan_path=pl,
        code_commit=TEST_COMMIT,
        out_path=out0,
        stdout=buf0,
    )
    assert lines0 == ["D-NONE", "STEP_D_DONE 0"]
    assert not out0.exists()

    # One idea goes on.
    d1 = tmp_path / "f1"
    d1.mkdir()
    t, ts, ld, cs, ru, pl = _make_step_b_artifacts(d1, goes_on=(3,))
    out1 = d1 / "freeze.json"
    lines1 = run_freeze(
        table_path=t,
        table_hash=ts,
        ledgers_dir=ld,
        counts_hash=cs,
        rules_path=ru,
        plan_path=pl,
        code_commit=TEST_COMMIT,
        out_path=out1,
        stdout=io.StringIO(),
    )
    assert out1.exists()
    assert lines1[0].startswith("STEP D ")
    assert len(lines1) == 3

    # All eight ideas go on, with idea 8 using stand-in source 4.
    d8 = tmp_path / "f8"
    d8.mkdir()
    t, ts, ld, cs, ru, pl = _make_step_b_artifacts(d8, goes_on=tuple(range(1, 9)), idea8_sources=(5, 4))
    out8 = d8 / "freeze.json"
    lines8 = run_freeze(
        table_path=t,
        table_hash=ts,
        ledgers_dir=ld,
        counts_hash=cs,
        rules_path=ru,
        plan_path=pl,
        code_commit=TEST_COMMIT,
        out_path=out8,
        stdout=io.StringIO(),
    )
    assert len(lines8) == 10
    data8 = json.loads(out8.read_bytes().decode("ascii"))
    assert [item["idea"] for item in data8["ideas"]] == list(range(1, 9))
    assert data8["ideas"][-1]["choice"][0] == 5

    # k mismatch between print and counts.json -> refused.
    dk = tmp_path / "fk"
    dk.mkdir()
    tk, tks, ldk, csk, ruk, plk = _make_step_b_artifacts(dk, goes_on=(1,), tamper_k_in_print=True)
    with pytest.raises(RefusalError, match="k mismatch"):
        run_freeze(
            table_path=tk,
            table_hash=tks,
            ledgers_dir=ldk,
            counts_hash=csk,
            rules_path=ruk,
            plan_path=plk,
            code_commit=TEST_COMMIT,
            out_path=dk / "freeze.json",
            stdout=io.StringIO(),
        )

    # Clean print with wrong hash -> refused.
    with pytest.raises(RefusalError, match="step B table file sha256 mismatch"):
        run_freeze(
            table_path=t,
            table_hash="0" * 64,
            ledgers_dir=ld,
            counts_hash=cs,
            rules_path=ru,
            plan_path=pl,
            code_commit=TEST_COMMIT,
            out_path=d8 / "freeze_bad_hash.json",
            stdout=io.StringIO(),
        )

    # counts.json with last byte turned into space under its old hash -> refused.
    bad_cnt_b = d8 / "bad_b_ledgers"
    bad_cnt_b.mkdir()
    b_cnt_raw = bytearray((ld / COUNTS_FILENAME).read_bytes())
    assert b_cnt_raw[-1] == ord("\n")
    b_cnt_raw[-1] = ord(" ")
    (bad_cnt_b / COUNTS_FILENAME).write_bytes(bytes(b_cnt_raw))
    with pytest.raises(RefusalError, match="counts.json sha256 mismatch"):
        run_freeze(
            table_path=t,
            table_hash=ts,
            ledgers_dir=bad_cnt_b,
            counts_hash=cs,
            rules_path=ru,
            plan_path=pl,
            code_commit=TEST_COMMIT,
            out_path=d8 / "freeze_bad_cnt.json",
            stdout=io.StringIO(),
        )

    # Chosen number 2 for idea 3 and chosen source 4 (number 2) for idea 8.
    dc = tmp_path / "fc"
    dc.mkdir()
    tc, tcs, ldc, csc, ruc, plc = _make_step_b_artifacts(
        dc,
        goes_on=(3, 8),
        idea8_sources=(5, 4),
        idea8_chosen=2,
        extra_setting_idea=3,
    )
    out_c = dc / "freeze.json"
    run_freeze(
        table_path=tc,
        table_hash=tcs,
        ledgers_dir=ldc,
        counts_hash=csc,
        rules_path=ruc,
        plan_path=plc,
        code_commit=TEST_COMMIT,
        out_path=out_c,
        stdout=io.StringIO(),
    )
    data_c = json.loads(out_c.read_bytes().decode("ascii"))
    exp_3 = _setting_for(3, 2, k_idx=1, choice_idx=1)
    exp_8 = _setting_for(8, 2, source8=4)
    rules_raw = ruc.read_bytes()
    plan_raw = plc.read_bytes()
    counts_raw = (ldc / COUNTS_FILENAME).read_bytes()
    table_raw = tc.read_bytes()
    assert len({rules_raw, plan_raw, counts_raw, table_raw}) == 4
    assert data_c["rules_sha256"] == _sha256_bytes(rules_raw)
    assert data_c["plan_sha256"] == _sha256_bytes(plan_raw)
    assert data_c["counts_sha256"] == csc
    assert data_c["table_sha256"] == tcs
    assert data_c["commit"] == TEST_COMMIT
    assert data_c["code_sha256"] == searchcheck_mod._module_sha256s()
    assert data_c["ideas"] == [
        {
            "choice": list(exp_3.choice),
            "idea": exp_3.idea,
            "k": exp_3.k,
            "name": exp_3.name,
            "number": exp_3.number,
        },
        {
            "choice": list(exp_8.choice),
            "idea": exp_8.idea,
            "k": exp_8.k,
            "name": exp_8.name,
            "number": exp_8.number,
        },
    ]

    # Existing output file is refused and keeps its bytes.
    existing_freeze = dc / "existing_freeze.json"
    existing_freeze_bytes = b"keep-existing-freeze\n"
    existing_freeze.write_bytes(existing_freeze_bytes)
    with pytest.raises(RefusalError, match="output file already exists"):
        run_freeze(
            table_path=tc,
            table_hash=tcs,
            ledgers_dir=ldc,
            counts_hash=csc,
            rules_path=ruc,
            plan_path=plc,
            code_commit=TEST_COMMIT,
            out_path=existing_freeze,
            stdout=io.StringIO(),
        )
    assert existing_freeze.read_bytes() == existing_freeze_bytes

    # Tampered print lines each supplied with their own matching sha256 -> refused with own guard message.
    orig_lines = tc.read_text(encoding="ascii").splitlines()
    tampered_cases: list[tuple[str, list[str], str]] = [
        (
            "bad_name",
            [ln.replace(f" {exp_3.name} ", " wrong=1 ") if ln.startswith("B 3 2 ") else ln for ln in orig_lines],
            "name mismatch",
        ),
        (
            "bad_trades",
            [ln.replace(" trades 120 ", " trades 121 ") if ln.startswith("B 3 2 ") else ln for ln in orig_lines],
            "trade count mismatch",
        ),
        (
            "goes_off",
            [ln.replace("GOES-ON", "GOES-OFF") if ln.startswith("B-C 3 ") else ln for ln in orig_lines],
            "malformed line",
        ),
        (
            "missing_chosen",
            [ln.replace("chosen 2 ", "chosen 9 ") if ln.startswith("B-C 3 ") else ln for ln in orig_lines],
            "missing from B lines",
        ),
        (
            "line_omitted",
            [ln for ln in orig_lines if not ln.startswith("B-C 2 ")],
            "must appear in exactly one of",
        ),
        (
            "line_twice",
            orig_lines[:-1] + [orig_lines[1], orig_lines[-1]],
            "duplicate B line",
        ),
    ]
    for tag, bad_lines, expected_msg in tampered_cases:
        bad_path = dc / f"bad_{tag}.txt"
        bad_sha = _write_text_and_sha(bad_path, "\n".join(bad_lines) + "\n")
        with pytest.raises(RefusalError, match=expected_msg):
            run_freeze(
                table_path=bad_path,
                table_hash=bad_sha,
                ledgers_dir=ldc,
                counts_hash=csc,
                rules_path=ruc,
                plan_path=plc,
                code_commit=TEST_COMMIT,
                out_path=dc / f"out_{tag}.json",
                stdout=io.StringIO(),
            )


@pytest.mark.parametrize(
    ("tag", "sources", "dropped", "goes_on", "expected", "dropped_8", "exp_src8"),
    [
        (
            "both_sources",
            (5, 1),
            (6,),
            (1, 4, 7, 8),
            [(1, 1, 3.0), (4, 1, 0.10), (7, 1, 1.0), (8, 1, 1.0)],
            (),
            5,
        ),
        (
            "stand_in_beside_5",
            (5, 4),
            (1, 2, 6, 7),
            (3, 8),
            [(3, 1, 1.0), (8, 1, 1.0)],
            ("8-1",),
            5,
        ),
        (
            "five_alone",
            (5,),
            (1, 2, 3, 4, 6),
            (5, 8),
            [(5, 1, 1.0), (8, 1, 1.0)],
            ("8-1", "8-4"),
            5,
        ),
        (
            "one_alone",
            (1,),
            (3, 4, 5, 7),
            (2,),
            [(2, 1, 3.0)],
            ("8-5",),
            None,
        ),
        (
            "four_alone",
            (4,),
            (1, 2, 3, 5, 6),
            (7, 8),
            [(7, 1, 1.0), (8, 1, 0.10)],
            ("8-5", "8-1"),
            4,
        ),
        (
            "no_source",
            (),
            (1, 2, 3, 4, 5),
            (6,),
            [(6, 1, 1.0)],
            ("8-5", "8-1", "8-4"),
            None,
        ),
        (
            "nothing_goes_on",
            (5, 1),
            (2, 3, 4, 6, 7),
            (),
            [],
            (),
            None,
        ),
    ],
)
def test_freeze_takes_every_print_of_step_b(
    tmp_path: Path,
    tag: str,
    sources: tuple[int, ...],
    dropped: tuple[int, ...],
    goes_on: tuple[int, ...],
    expected: list[tuple[int, int, float]],
    dropped_8: tuple[str, ...],
    exp_src8: int | None,
) -> None:
    case_dir = tmp_path / tag
    case_dir.mkdir()
    picks = _picks_for(dropped, sources)
    all_sts = look_settings(picks)
    laid = {(st.idea, st.number): (25.0, 20.0, 4) for st in all_sts if st.idea in goes_on}
    t_path, t_sha, ld_dir, c_sha, ru_path, pl_path, sts, b_lines = _step_b_print(case_dir, picks, laid)

    got_dropped = [ln for ln in b_lines if ln.startswith("B-DROPPED ")]
    exp_dropped = [f"B-DROPPED {i}" for i in dropped] + [f"B-DROPPED {d}" for d in dropped_8]
    assert got_dropped == exp_dropped

    out_path = case_dir / "freeze.json"
    buf = io.StringIO()
    lines = run_freeze(
        table_path=t_path,
        table_hash=t_sha,
        ledgers_dir=ld_dir,
        counts_hash=c_sha,
        rules_path=ru_path,
        plan_path=pl_path,
        code_commit=TEST_COMMIT,
        out_path=out_path,
        stdout=buf,
    )
    assert buf.getvalue().splitlines() == lines

    goes_on_from_print = [int(ln.split()[1]) for ln in b_lines if ln.startswith("B-C ") and ln.endswith(" GOES-ON")]
    if not expected:
        assert goes_on_from_print == []
        assert lines == ["D-NONE", "STEP_D_DONE 0"]
        assert not out_path.exists()
        assert not out_path.with_name(f"{out_path.name}.partial").exists()
        return

    freeze_raw = out_path.read_bytes()
    freeze_data = json.loads(freeze_raw.decode("ascii"))
    freeze_ideas = freeze_data["ideas"]
    assert goes_on_from_print == [item["idea"] for item in freeze_ideas]
    assert [(item["idea"], item["number"], item["k"]) for item in freeze_ideas] == expected

    st_map = {(st.idea, st.number): st for st in sts}
    exp_lines = [f"STEP D {_sha256_bytes(freeze_raw)}"]
    for item in freeze_ideas:
        st = st_map[(item["idea"], item["number"])]
        assert item == {
            "choice": list(st.choice),
            "idea": st.idea,
            "k": st.k,
            "name": st.name,
            "number": st.number,
        }
        exp_lines.append(f"D {st.idea} {st.number} k {_fmt_k(st.k)} {st.name}")
    exp_lines.append("STEP_D_DONE 0")
    assert lines == exp_lines

    if exp_src8 is not None:
        item8 = next(item for item in freeze_ideas if item["idea"] == 8)
        assert item8["choice"][0] == exp_src8


def test_freeze_takes_prints_without_trades_and_other_numbers(tmp_path: Path) -> None:
    picks = _picks_for((6, 7), (5, 4))
    laid: dict[tuple[int, int], tuple[float, float, int]] = {}
    for num in range(1, 5):
        laid[(1, num)] = (0.0, 0.0, 0)
        laid[(4, num)] = (1.0, 0.5, 4)
    for num in range(5, 9):
        laid[(1, num)] = (25.0, 20.0, 4)
        laid[(4, num)] = (25.0, 20.0, 4)
    for num in range(1, 8):
        laid[(2, num)] = (25.0, 20.0, 4)
    laid[(2, 8)] = (0.0, 0.0, 0)
    for num in range(1, 9):
        laid[(3, num)] = (0.0, 0.0, 0)
    for num in range(9, 17):
        laid[(8, num)] = (25.0, 20.0, 4)

    t_path, t_sha, ld_dir, c_sha, ru_path, pl_path, _sts, b_lines = _step_b_print(tmp_path, picks, laid)
    exp_bc = [
        "B-C 1 chosen 5 months 112 PASS chance 1.0000 PASS pieces 5 PASS neighbours none FAIL "
        "without-rise 20.00 PASS OUT",
        "B-C 2 chosen 1 months 112 PASS chance 1.0000 PASS pieces 5 PASS neighbours 25.00 PASS "
        "without-rise 20.00 PASS GOES-ON",
        "B-C 3 chosen 1 months 0 FAIL chance 0.0000 FAIL pieces 0 FAIL neighbours none FAIL without-rise none FAIL OUT",
        "B-C 4 chosen 5 months 112 PASS chance 1.0000 PASS pieces 5 PASS neighbours 1.00 PASS "
        "without-rise 20.00 PASS GOES-ON",
        "B-C 8 chosen 9 months 112 PASS chance 1.0000 PASS pieces 5 PASS neighbours 25.00 PASS "
        "without-rise 20.00 PASS GOES-ON",
    ]
    for line in exp_bc:
        assert line in b_lines
    b_2_8 = next(ln for ln in b_lines if ln.startswith("B 2 8 "))
    assert b_2_8.endswith(" trades 0 fewest 0 mean none without-rise none chance 0.0000")

    out_path = tmp_path / "freeze.json"
    run_freeze(
        table_path=t_path,
        table_hash=t_sha,
        ledgers_dir=ld_dir,
        counts_hash=c_sha,
        rules_path=ru_path,
        plan_path=pl_path,
        code_commit=TEST_COMMIT,
        out_path=out_path,
        stdout=io.StringIO(),
    )
    data = json.loads(out_path.read_bytes().decode("ascii"))
    ideas = data["ideas"]
    assert [(item["idea"], item["number"], item["k"]) for item in ideas] == [
        (2, 1, 3.0),
        (4, 5, 0.15),
        (8, 9, 0.10),
    ]
    assert ideas[2]["choice"] == [4, 100, 30]


def test_freeze_takes_the_files_of_step_b(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    picks = _picks_for((1, 3, 4, 6, 7), ())
    sts = look_settings(picks)
    led5 = searchlook_mod._hand_laid_ledger(25.0, 20.0, 4)
    led2 = searchlook_mod._hand_laid_ledger(-5.0, -8.0, 4)
    tbl5 = _look_ledger_to_table(led5)
    tbl2 = _look_ledger_to_table(led2)
    counts: dict[tuple[int, int], SettingCounts] = {}
    tables: dict[tuple[int, int], pa.Table] = {}
    for st in sts:
        key = (st.idea, st.number)
        tables[key] = tbl5 if st.idea == 5 else tbl2
        counts[key] = SettingCounts(
            idea=st.idea,
            number=st.number,
            k=st.k,
            choice=st.choice,
            name=st.name,
            signals=1_700,
            no_order=0,
            skipped=0,
            refused=0,
            taken_back=0,
            gap=0,
            ran_out=0,
            filled=1_700,
        )

    out_dir = tmp_path / "b_real_ledgers"
    counts_sha = searchlook_mod.write_ledgers(
        out_dir,
        LOOK,
        TEST_COMMIT,
        searchlook_mod._module_sha256s(),
        "b" * 64,
        sts,
        counts,
        tables,
    )
    monkeypatch.setattr(searchlook_mod, "CHANCE_SEED", 68737)
    table_buf = io.StringIO()
    searchlook_mod.run_table(ledgers_dir=out_dir, counts_hash=counts_sha, stdout=table_buf)
    table_bytes = table_buf.getvalue().encode("ascii")
    table_path = tmp_path / "b_real_table.txt"
    table_path.write_bytes(table_bytes)
    table_sha = _sha256_bytes(table_bytes)

    rules_path = tmp_path / "rules.md"
    rules_path.write_bytes(b"rules\n")
    plan_path = tmp_path / "plan.md"
    plan_path.write_bytes(b"plan\n")
    freeze_out = tmp_path / "freeze.json"

    stdout, stderr = io.StringIO(), io.StringIO()
    rc = main(
        [
            "freeze",
            "--table",
            str(table_path),
            "--table-hash",
            table_sha,
            "--ledgers",
            str(out_dir),
            "--counts-hash",
            counts_sha,
            "--rules",
            str(rules_path),
            "--plan",
            str(plan_path),
            "--code-commit",
            TEST_COMMIT,
            "--out",
            str(freeze_out),
        ],
        stdout=stdout,
        stderr=stderr,
    )
    assert rc == EXIT_OK
    assert stderr.getvalue() == ""
    data = json.loads(freeze_out.read_bytes().decode("ascii"))
    assert len(data["ideas"]) == 1
    assert (data["ideas"][0]["idea"], data["ideas"][0]["number"], data["ideas"][0]["k"]) == (5, 1, 1.0)
    assert data["counts_sha256"] == counts_sha
    assert data["table_sha256"] == table_sha


def test_freeze_refuses_a_print_that_contradicts_itself(tmp_path: Path) -> None:
    def _build_base(
        name: str,
        sources: tuple[int, ...],
        dropped: tuple[int, ...],
        goes_on: tuple[int, ...],
    ) -> tuple[Path, str, Path, Path, list[str]]:
        base_dir = tmp_path / name
        base_dir.mkdir()
        picks = _picks_for(dropped, sources)
        all_sts = look_settings(picks)
        laid = {(st.idea, st.number): (25.0, 20.0, 4) for st in all_sts if st.idea in goes_on}
        _tp, _ts, ld_dir, c_sha, ru_path, pl_path, _sts, b_lines = _step_b_print(base_dir, picks, laid)
        return ld_dir, c_sha, ru_path, pl_path, b_lines

    bases = {
        "both_sources": _build_base("both_sources", (5, 1), (6,), (1, 4, 7, 8)),
        "one_alone": _build_base("one_alone", (1,), (3, 4, 5, 7), (2,)),
        "stand_in_beside_5": _build_base("stand_in_beside_5", (5, 4), (1, 2, 6, 7), (3, 8)),
        "five_alone": _build_base("five_alone", (5,), (1, 2, 3, 4, 6), (5, 8)),
        "no_source": _build_base("no_source", (), (1, 2, 3, 4, 5), (6,)),
    }

    def _drop_lines(lines: list[str], exact: tuple[str, ...] = (), prefixes: tuple[str, ...] = ()) -> list[str]:
        return [ln for ln in lines if ln not in exact and not any(ln.startswith(pf) for pf in prefixes)]

    def _add_line(lines: list[str], new_line: str) -> list[str]:
        return [*lines[:-1], new_line, lines[-1]]

    # B-C 8 present without any idea 8 settings has no case: B-C 8 needs B 8, which needs counts.json.
    cases: list[tuple[str, str, list[str], str]] = [
        (
            "no_bc8",
            "both_sources",
            _drop_lines(bases["both_sources"][4], prefixes=("B-C 8 ",)),
            "missing B-C 8 line",
        ),
        (
            "miss_d85",
            "one_alone",
            _drop_lines(bases["one_alone"][4], exact=("B-DROPPED 8-5",)),
            "Missing B-DROPPED 8-5 for absent source 5",
        ),
        (
            "extra_d85",
            "both_sources",
            _add_line(bases["both_sources"][4], "B-DROPPED 8-5"),
            "Contradictory B-DROPPED 8-5 for present source 5",
        ),
        (
            "miss_d81",
            "stand_in_beside_5",
            _drop_lines(bases["stand_in_beside_5"][4], exact=("B-DROPPED 8-1",)),
            "Missing B-DROPPED 8-1 for absent source 1",
        ),
        (
            "extra_d81",
            "both_sources",
            _add_line(bases["both_sources"][4], "B-DROPPED 8-1"),
            "Contradictory B-DROPPED 8-1 for present source 1",
        ),
        (
            "miss_d84_both_abs",
            "five_alone",
            _drop_lines(bases["five_alone"][4], exact=("B-DROPPED 8-4",)),
            "Missing B-DROPPED 8-4 when both 1 and 4 are absent",
        ),
        (
            "extra_d84",
            "stand_in_beside_5",
            _add_line(bases["stand_in_beside_5"][4], "B-DROPPED 8-4"),
            "Contradictory B-DROPPED 8-4 for present source 4",
        ),
        (
            "d84_without_d81",
            "no_source",
            _drop_lines(bases["no_source"][4], exact=("B-DROPPED 8-1",)),
            "B-DROPPED 8-4 present without B-DROPPED 8-1",
        ),
        (
            "no_src_miss_d85",
            "no_source",
            _drop_lines(bases["no_source"][4], exact=("B-DROPPED 8-5",)),
            "Missing B-DROPPED 8-5 when no idea 8 settings exist",
        ),
        (
            "no_src_miss_d81_d84",
            "no_source",
            _drop_lines(bases["no_source"][4], exact=("B-DROPPED 8-1", "B-DROPPED 8-4")),
            "Missing B-DROPPED 8-1 when no idea 8 settings exist",
        ),
        (
            "no_src_miss_d84",
            "no_source",
            _drop_lines(bases["no_source"][4], exact=("B-DROPPED 8-4",)),
            "Missing B-DROPPED 8-4 when no idea 8 settings exist",
        ),
        (
            "miss_b12",
            "both_sources",
            _drop_lines(bases["both_sources"][4], prefixes=("B 1 2 ",)),
            "Step B table settings do not match counts.json settings",
        ),
    ]
    for tag, base_name, bad_lines, expected_msg in cases:
        ld_dir, c_sha, ru_path, pl_path, _orig = bases[base_name]
        bad_path = tmp_path / f"{tag}.txt"
        bad_sha = _write_text_and_sha(bad_path, "\n".join(bad_lines) + "\n")
        out_path = tmp_path / f"{tag}.json"
        with pytest.raises(RefusalError, match=expected_msg):
            run_freeze(
                table_path=bad_path,
                table_hash=bad_sha,
                ledgers_dir=ld_dir,
                counts_hash=c_sha,
                rules_path=ru_path,
                plan_path=pl_path,
                code_commit=TEST_COMMIT,
                out_path=out_path,
                stdout=io.StringIO(),
            )
        assert not out_path.exists()
        assert not out_path.with_name(f"{out_path.name}.partial").exists()

    d_14 = tmp_path / "src_1_and_4"
    d_14.mkdir()
    t14, ts14, ld14, cs14, ru14, pl14 = _make_step_b_artifacts(d_14, goes_on=(1,), idea8_sources=(1, 4))
    out14 = d_14 / "freeze.json"
    with pytest.raises(RefusalError, match="cannot contain both source 1 and stand-in source 4"):
        run_freeze(
            table_path=t14,
            table_hash=ts14,
            ledgers_dir=ld14,
            counts_hash=cs14,
            rules_path=ru14,
            plan_path=pl14,
            code_commit=TEST_COMMIT,
            out_path=out14,
            stdout=io.StringIO(),
        )
    assert not out14.exists()
    assert not out14.with_name(f"{out14.name}.partial").exists()


def test_seeds_and_no_registered_seed_in_example_or_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert inspect.signature(run_check).parameters["twin_seed"].default == TWIN_SEED
    for s_const in (EXAMPLE_TWIN_SEED, EXAMPLE_TABLE_CHANCE_SEED, EXAMPLE_TABLE_LOWER_SEED, TIME_SEED):
        assert 68730 <= s_const <= 68749

    # run_example on an existing log file: RefusalError, bytes unchanged, no output folder.
    existing_log = tmp_path / "existing_ex.jsonl"
    existing_bytes = b'{"event": "look", "mark": "B", "number": 1, "part": "LOOK"}\n'
    existing_log.write_bytes(existing_bytes)
    refused_out = tmp_path / "ex_refused_out"
    with pytest.raises(RefusalError, match="example log file already exists"):
        run_example(log_path=existing_log, out_dir=refused_out, stdout=io.StringIO())
    assert existing_log.read_bytes() == existing_bytes
    assert not refused_out.exists()
    assert not tmp_path.joinpath("ex_refused_out.partial").exists()

    recorded: list[Any] = []
    orig_rng = np.random.default_rng

    def _rec_rng(seed: Any = None) -> Any:
        recorded.append(seed)
        return orig_rng(seed)

    monkeypatch.setattr(np.random, "default_rng", _rec_rng)

    run_example(log_path=tmp_path / "ex.jsonl", out_dir=tmp_path / "ex_out", stdout=io.StringIO())
    run_example_table(stdout=io.StringIO())

    # Exercise run_time on one month of LOOK with synthetic single-coin chunks under default_rng recorder.
    t_data = tmp_path / "t_data"
    t_fund = tmp_path / "t_fund"
    t_list = tmp_path / "t_fund.list"
    t_data.mkdir()
    t_fund.mkdir()
    t_list.write_bytes(b"")
    m_first_ms = 1_675_209_600_000  # 2023-02-01
    m_end_ms = 1_677_628_800_000  # 2023-03-01
    empty_fund = FundingHistory(times_ms=np.empty(0, dtype=np.int64), rates=np.empty(0, dtype=np.float64))
    monkeypatch.setattr(searchcheck_mod, "load_funding_hashes", lambda _p: {})
    monkeypatch.setattr(searchcheck_mod, "read_funding", lambda *_a, **_kw: empty_fund)
    monkeypatch.setattr(
        searchcheck_mod,
        "days",
        lambda *_a, **_kw: days_from_chunks(
            _example_coin_chunks(0, m_first_ms, 28),
            symbol="AAVEUSDT",
            warm_start_ms=m_first_ms,
            end_ms=m_end_ms,
        ),
    )
    seen_keep_qty: list[bool] = []

    def _fake_from_files(cls: type[_CheckWindow], *_a: Any, keep_qty: bool = False, **_kw: Any) -> _CheckWindow:
        seen_keep_qty.append(keep_qty)
        return cls(
            _example_coin_chunks(0, m_first_ms, 28),
            symbol="AAVEUSDT",
            first_ms=m_first_ms,
            part_end_ms=m_end_ms,
            keep_qty=keep_qty,
        )

    monkeypatch.setattr(searchcheck_mod._CheckWindow, "from_files", classmethod(_fake_from_files))
    run_time(
        data_dir=t_data,
        funding_dir=t_fund,
        funding_list=t_list,
        symbol="AAVEUSDT",
        month="2023-02",
        trades=2,
        stdout=io.StringIO(),
    )
    assert seen_keep_qty == [True]

    seen_first: set[int] = set()
    for seed in recorded:
        if isinstance(seed, int) and not isinstance(seed, bool):
            first_num = seed
        elif isinstance(seed, (list, tuple)) and seed and isinstance(seed[0], int) and not isinstance(seed[0], bool):
            first_num = seed[0]
        else:
            raise AssertionError(f"Missing or non-integer seed passed to default_rng: {seed!r}")
        assert first_num == EXAMPLE_SEED or 68730 <= first_num <= 68749
        seen_first.add(first_num)
    assert EXAMPLE_SEED in seen_first
    assert TIME_SEED in seen_first
    assert EXAMPLE_TWIN_SEED in seen_first
    assert EXAMPLE_TABLE_CHANCE_SEED in seen_first
    assert EXAMPLE_TABLE_LOWER_SEED in seen_first


def test_ledgers_roundtrip_and_refuse_existing(tmp_path: Path) -> None:
    st = _setting_for(1, 1)
    tbl = _uniform_check_table(per_month=5, plain_bp=12.0, no_rise_bp=9.0, excess_bp=4.0)
    cnt = SettingCounts(
        idea=st.idea,
        number=st.number,
        k=st.k,
        choice=st.choice,
        name=st.name,
        signals=45,
        no_order=0,
        skipped=0,
        refused=0,
        taken_back=0,
        gap=0,
        ran_out=0,
        filled=45,
    )
    out_dir = tmp_path / "rt_out"
    counts_sha = write_ledgers(
        out_dir,
        CHECK,
        TEST_COMMIT,
        searchcheck_mod._module_sha256s(),
        _sha256_bytes(b"fr"),
        (st,),
        {(1, 1, 1): cnt, (1, 1, 3): cnt},
        {(1, 1, 1): tbl, (1, 1, 3): tbl},
    )
    _counts_back, tables_back = read_ledgers(out_dir, counts_sha)
    assert tables_back[(1, 1)].equals(tbl)
    assert tables_back[(1, 3)].equals(tbl)
    led_back = _to_ledger(tables_back[(1, 1)], CHECK)
    assert isinstance(led_back, Ledger)
    assert len(led_back.plain) == 45

    # Existing output folder refused and stays untouched.
    marker = out_dir / "keep.txt"
    marker.write_bytes(b"keep")
    with pytest.raises(RefusalError, match="output directory already exists"):
        write_ledgers(
            out_dir,
            CHECK,
            TEST_COMMIT,
            searchcheck_mod._module_sha256s(),
            _sha256_bytes(b"fr"),
            (st,),
            {(1, 1, 1): cnt, (1, 1, 3): cnt},
            {(1, 1, 1): tbl, (1, 1, 3): tbl},
        )
    assert marker.read_bytes() == b"keep"

    # Existing .partial folder refused and stays untouched.
    p_target = tmp_path / "with_partial"
    p_dir = tmp_path / "with_partial.partial"
    p_dir.mkdir()
    p_marker = p_dir / "keep_p.txt"
    p_marker.write_bytes(b"keep_p")
    with pytest.raises(RefusalError, match="partial directory already exists"):
        write_ledgers(
            p_target,
            CHECK,
            TEST_COMMIT,
            searchcheck_mod._module_sha256s(),
            _sha256_bytes(b"fr"),
            (st,),
            {(1, 1, 1): cnt, (1, 1, 3): cnt},
            {(1, 1, 1): tbl, (1, 1, 3): tbl},
        )
    assert p_marker.read_bytes() == b"keep_p"

    # CHECK end guard holds.
    with pytest.raises(PartClosedError, match="exceeds CHECK.end_ms"):
        _CheckWindow([], symbol="BTCUSDT", first_ms=CHECK.first_ms, part_end_ms=CHECK.end_ms + DAY_MS)


def test_rows_to_table_puts_each_figure_into_its_column() -> None:
    f0 = CHECK.first_ms + 10_000
    s0 = CHECK.first_ms // 1_000 + 5

    twins_a = tuple(
        Twin(
            u=1_711_930_000 + j * 10,
            fill_ms=1_711_930_000_000 + j * 1_000,
            end_kind="target" if j % 2 == 0 else "stop",
            price=200.0 + j * 0.5,
            resting=(j % 2 == 0),
            end_ms=1_711_935_000_000 + j * 1_000,
            funding_bp=0.01 * (j + 1),
            result_bp=5.0 + j * 0.25,
            result_6_bp=3.5 + j * 0.25,
        )
        for j in range(20)
    )
    twins_b = tuple(
        Twin(
            u=1_711_940_000 + j * 10,
            fill_ms=1_711_940_000_000 + j * 1_000,
            end_kind="stop" if j % 2 == 0 else "target",
            price=300.0 + j * 0.5,
            resting=(j % 2 == 1),
            end_ms=1_711_945_000_000 + j * 1_000,
            funding_bp=0.02 * (j + 1),
            result_bp=8.0 + j * 0.25,
            result_6_bp=6.5 + j * 0.25,
        )
        for j in range(19)
    )
    twins_c = tuple(
        Twin(
            u=1_711_950_000 + j * 10,
            fill_ms=1_711_950_000_000 + j * 1_000,
            end_kind="target" if j % 2 == 0 else "stop",
            price=400.0 + j * 0.5,
            resting=(j % 2 == 0),
            end_ms=1_711_955_000_000 + j * 1_000,
            funding_bp=0.03 * (j + 1),
            result_bp=12.0 + j * 0.25,
            result_6_bp=10.5 + j * 0.25,
        )
        for j in range(20)
    )
    twins_d = tuple(
        Twin(
            u=1_711_960_000 + j * 10,
            fill_ms=1_711_960_000_000 + j * 1_000,
            end_kind="stop" if j % 2 == 0 else "target",
            price=500.0 + j * 0.5,
            resting=(j % 2 == 1),
            end_ms=1_711_965_000_000 + j * 1_000,
            funding_bp=0.04 * (j + 1),
            result_bp=16.0 + j * 0.25,
            result_6_bp=14.5 + j * 0.25,
        )
        for j in range(20)
    )

    r_a = _FilledRow(
        idea=3,
        setting=2,
        coin_idx=0,
        is_buy=True,
        s=s0,
        kind_code=KIND_CODE_TOUCH,
        rest_s=61,
        E=100.1,
        target=102.1,
        stop=98.1,
        take_back=None,
        F=f0,
        mu=1e-9,
        plain_exit=Exit("target", 101.1, True, f0 + 1_100, 0.11, 11.1, True),
        no_rise_exit=Exit("stop", 99.1, False, f0 + 2_100, 0.21, 12.1, False),
    )
    r_b = _FilledRow(
        idea=4,
        setting=5,
        coin_idx=2,
        is_buy=False,
        s=s0,
        kind_code=KIND_CODE_LAID,
        rest_s=902,
        E=100.2,
        target=97.2,
        stop=103.2,
        take_back=104.2,
        F=f0,
        mu=2e-9,
        plain_exit=Exit("stop", 98.2, False, f0 + 1_200, 0.12, 21.2, False),
        no_rise_exit=Exit("target", 100.4, True, f0 + 2_200, 0.22, 22.2, True),
    )
    r_c = _FilledRow(
        idea=6,
        setting=7,
        coin_idx=1,
        is_buy=True,
        s=s0 + 3,
        kind_code=KIND_CODE_TOUCH,
        rest_s=63,
        E=100.3,
        target=102.3,
        stop=98.3,
        take_back=None,
        F=f0 + 5_000,
        mu=3e-9,
        plain_exit=Exit("time", 101.3, False, f0 + 6_300, 0.13, 31.3, None),
        no_rise_exit=Exit("part_end", 99.3, True, f0 + 7_300, 0.23, 32.3, True),
    )
    r_d = _FilledRow(
        idea=8,
        setting=9,
        coin_idx=3,
        is_buy=False,
        s=s0 + 7,
        kind_code=KIND_CODE_LAID,
        rest_s=904,
        E=100.5,
        target=97.5,
        stop=103.5,
        take_back=104.5,
        F=f0 + 9_000,
        mu=4e-9,
        plain_exit=Exit("target", 98.5, True, f0 + 10_400, 0.14, 41.4, False),
        no_rise_exit=Exit("stop", 100.6, False, f0 + 11_400, 0.24, 42.4, True),
    )

    ff_a = FillFigures(111.1, True, 222.2, False, 333.3, True, False, True)
    ff_b = FillFigures(444.4, False, 555.5, False, math.nan, False, True, True)
    ff_c = FillFigures(666.6, True, 777.7, True, 888.8, False, False, False)
    ff_d = FillFigures(999.1, False, 999.2, True, 999.3, False, False, False)

    # Handed over in wrong order [r_d, r_c, r_a, r_b]; expected sorted order [r_a, r_b, r_c, r_d].
    tbl = _rows_to_table(
        [r_d, r_c, r_a, r_b],
        {
            0: (TwinSet(twins_d, 33), ff_d, 5.67),
            1: (TwinSet(twins_c, 32), ff_c, 3.45),
            2: (TwinSet(twins_a, 31), ff_a, 1.23),
            3: (TwinSet(twins_b, 400), ff_b, math.nan),
        },
        "test_mu",
    )
    assert tbl.schema.remove_metadata() == _CHECK_LEDGER_SCHEMA
    assert tbl.schema.metadata == {b"mu_source": b"test_mu"}

    expected: dict[str, list[Any]] = {
        "idea": [3, 4, 6, 8],
        "setting": [2, 5, 7, 9],
        "coin": ["AAVEUSDT", "BNBUSDT", "ADAUSDT", "BTCUSDT"],
        "side": [SIDE_BUY_SIGN, SIDE_SELL_SIGN, SIDE_BUY_SIGN, SIDE_SELL_SIGN],
        "s": [s0, s0, s0 + 3, s0 + 7],
        "F": [f0, f0, f0 + 5_000, f0 + 9_000],
        "end": [f0 + 1_100, f0 + 1_200, f0 + 6_300, f0 + 10_400],
        "E": [100.1, 100.2, 100.3, 100.5],
        "X": [101.1, 98.2, 101.3, 98.5],
        "result": [11.1, 21.2, 31.3, 41.4],
        "end_no_rise": [f0 + 2_100, f0 + 2_200, f0 + 7_300, f0 + 11_400],
        "X_no_rise": [99.1, 100.4, 99.3, 100.6],
        "result_no_rise": [12.1, 22.2, 32.3, 42.4],
        "excess": [1.23, None, 3.45, 5.67],
        "twins": [[t.u for t in twins_a], None, [t.u for t in twins_c], [t.u for t in twins_d]],
        "kind": [KIND_TOUCH, KIND_LAID, KIND_TOUCH, KIND_LAID],
        "rest_s": [61, 902, 63, 904],
        "target": [102.1, 97.2, 102.3, 97.5],
        "stop": [98.1, 103.2, 98.3, 103.5],
        "mu": [1e-9, 2e-9, 3e-9, 4e-9],
        "end_kind": ["target", "stop", "time", "target"],
        "resting": [True, False, False, True],
        "ahead": [True, False, None, False],
        "funding": [0.11, 0.12, 0.13, 0.14],
        "no_rise_end_kind": ["stop", "target", "part_end", "stop"],
        "no_rise_resting": [False, True, True, False],
        "no_rise_ahead": [False, True, True, True],
        "no_rise_funding": [0.21, 0.22, 0.23, 0.24],
        "beyond_value": [111.1, 444.4, 666.6, 999.1],
        "thin_beyond": [True, False, True, False],
        "fill_value": [222.2, 555.5, 777.7, 999.2],
        "thin_fill": [False, False, True, True],
        "exit_fill_value": [333.3, None, 888.8, 999.3],
        "thin_exit_fill": [True, False, False, False],
        "deep_later_ms": [False, True, False, False],
        "deep_same_ms": [True, True, False, False],
        "tried": [31, 400, 32, 33],
        "twin_price": [[t.price for t in twins_a], None, [t.price for t in twins_c], [t.price for t in twins_d]],
        "twin_resting": [
            [t.resting for t in twins_a],
            None,
            [t.resting for t in twins_c],
            [t.resting for t in twins_d],
        ],
        "twin_funding": [
            [t.funding_bp for t in twins_a],
            None,
            [t.funding_bp for t in twins_c],
            [t.funding_bp for t in twins_d],
        ],
        "twin_result": [
            [t.result_bp for t in twins_a],
            None,
            [t.result_bp for t in twins_c],
            [t.result_bp for t in twins_d],
        ],
        "twin_result_6": [
            [t.result_6_bp for t in twins_a],
            None,
            [t.result_6_bp for t in twins_c],
            [t.result_6_bp for t in twins_d],
        ],
    }
    assert set(expected.keys()) == set(_CHECK_LEDGER_SCHEMA.names)
    for col_name in _CHECK_LEDGER_SCHEMA.names:
        assert tbl.column(col_name).to_pylist() == expected[col_name], col_name
    bool_cols = (
        "resting",
        "ahead",
        "no_rise_resting",
        "no_rise_ahead",
        "thin_beyond",
        "thin_fill",
        "thin_exit_fill",
        "deep_later_ms",
        "deep_same_ms",
    )
    assert len({tuple(expected[c]) for c in bool_cols}) == len(bool_cols)


def test_to_ledger_counts_day_and_month_by_the_end() -> None:
    tbl = _hand_table(
        1,
        1,
        coin_idx=np.array([0, 1], dtype=np.int64),
        month_idx=np.array([0, 0], dtype=np.int64),
        side=np.array([SIDE_BUY_SIGN, SIDE_SELL_SIGN], dtype=np.int8),
        plain=np.array([10.0, 20.0], dtype=np.float64),
        no_rise=np.array([8.0, 18.0], dtype=np.float64),
        excess=[1.0, 2.0],
        funding=np.array([0.0, 0.0], dtype=np.float64),
        resting=np.array([True, True], dtype=np.bool_),
    )
    f0 = int(datetime(2024, 4, 30, 23, 58, 0, tzinfo=UTC).timestamp() * 1_000)
    e0 = int(datetime(2024, 4, 30, 23, 59, 59, 999_000, tzinfo=UTC).timestamp() * 1_000)
    f1 = int(datetime(2024, 4, 30, 23, 59, 0, tzinfo=UTC).timestamp() * 1_000)
    e1 = int(datetime(2024, 5, 1, 0, 0, 0, tzinfo=UTC).timestamp() * 1_000)
    f_idx = tbl.schema.get_field_index("F")
    e_idx = tbl.schema.get_field_index("end")
    tbl = tbl.set_column(f_idx, tbl.schema.field(f_idx), pa.array([f0, f1], type=pa.int64()))
    tbl = tbl.set_column(e_idx, tbl.schema.field(e_idx), pa.array([e0, e1], type=pa.int64()))

    led = _to_ledger(tbl, CHECK)
    assert led.day.tolist() == [29, 30]
    assert led.month.tolist() == [0, 1]
    assert led.fill_ms.tolist() == [f0, f1]
    assert led.end_ms.tolist() == [e0, e1]

    tbl_bad = tbl.set_column(e_idx, tbl.schema.field(e_idx), pa.array([e0, CHECK.end_ms], type=pa.int64()))
    with pytest.raises(RefusalError, match="falls outside part days"):
        _to_ledger(tbl_bad, CHECK)


def test_time_stays_inside_look(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    funding_dir = tmp_path / "funding"
    funding_list = tmp_path / "funding.list"
    data_dir.mkdir()
    funding_dir.mkdir()
    funding_list.write_bytes(b"")
    calls = _install_data_call_counter(monkeypatch, data_dir, funding_dir)

    cases: list[tuple[str, str, str, str]] = [
        ("AAVEUSDT", "2024-04", "1", "outside LOOK active months"),
        ("AAVEUSDT", "2023-01", "1", "outside LOOK active months"),
        ("XXXUSDT", "2023-02", "1", "Unknown coin symbol"),
        ("AAVEUSDT", "2023-02", "0", "Invalid --trades value"),
    ]
    for coin, month, trades_str, expected_msg in cases:
        stdout, stderr = io.StringIO(), io.StringIO()
        rc = main(
            [
                "time",
                "--data",
                str(data_dir),
                "--funding",
                str(funding_dir),
                "--funding-list",
                str(funding_list),
                "--coin",
                coin,
                "--month",
                month,
                "--trades",
                trades_str,
            ],
            stdout=stdout,
            stderr=stderr,
        )
        assert rc == EXIT_REFUSED
        assert stdout.getvalue() == ""
        err_text = stderr.getvalue()
        assert len(err_text.splitlines()) == 1
        assert expected_msg in err_text
        assert calls == []


def test_accounts_equal_step_b_on_random_orders() -> None:
    first_ms = LOOK.first_ms
    first_s = first_ms // 1_000
    part = Part(name="RAND-ACC", first_ms=first_ms, end_ms=first_ms + 2 * DAY_MS, warm_ms=0)
    settings_list = tuple(_setting_for(i, 1) for i in range(1, 9))

    rng = np.random.default_rng(68734)
    signal_map: dict[tuple[int, int], LookSignals] = {}
    for st in settings_list:
        n = 600
        s = first_s + 600 * rng.integers(0, 288, size=n)
        coin = rng.integers(0, 3, size=n)
        buy = rng.integers(0, 2, size=n) == 1
        price = 100.0 + rng.integers(0, 2, size=n)
        rest_s = 60 + 840 * rng.integers(0, 2, size=n)
        far = 110.0 + rng.integers(0, 2, size=n)
        near = 90.0 + rng.integers(0, 2, size=n)
        strength = 1.0 + rng.integers(0, 3, size=n)
        kind = rng.integers(0, 2, size=n)
        valid = rng.integers(0, 10, size=n) > 0
        back = np.where(rng.integers(0, 2, size=n) == 1, 105.0, np.nan)
        signal_map[(st.idea, st.number)] = LookSignals(
            s=s.astype(np.int64, copy=False),
            coin=coin.astype(np.int8, copy=False),
            side=np.where(buy, SIDE_BUY_SIGN, SIDE_SELL_SIGN).astype(np.int8, copy=False),
            price=price.astype(np.float64, copy=False),
            rest_s=rest_s.astype(np.int64, copy=False),
            target=np.where(buy, far, near).astype(np.float64, copy=False),
            stop=np.where(buy, near, far).astype(np.float64, copy=False),
            strength=strength.astype(np.float64, copy=False),
            kind=kind.astype(np.int8, copy=False),
            valid=valid,
            take_back=back.astype(np.float64, copy=False),
        )

    def outcome(coin: int, o: Order, d_ms: int) -> OrderOutcome:
        back_v = 0 if o.take_back is None else int(o.take_back)
        key = [68735, coin, int(o.is_buy), o.s, int(o.price), o.rest_s, int(o.target), int(o.stop), back_v, d_ms]
        way, x, y, z = (int(v) for v in np.random.default_rng(key).integers(0, 1_000, size=4))
        a_ms = o.s * 1_000 + d_ms
        if way < 100:
            return OrderOutcome(
                rest=Rest(kind="refused", end_ms=a_ms, index=-1),
                plain_exit=None,
                no_rise_exit=None,
                mu=None,
            )
        if way < 200:
            return OrderOutcome(
                rest=Rest(kind="taken_back", end_ms=o.s * 1_000 + 600_000, index=-1),
                plain_exit=None,
                no_rise_exit=None,
                mu=None,
            )
        if way < 300:
            return OrderOutcome(
                rest=Rest(kind="gap", end_ms=a_ms + 1 + 50 * x, index=-1),
                plain_exit=None,
                no_rise_exit=None,
                mu=None,
            )
        if way < 450:
            return OrderOutcome(
                rest=Rest(kind="ran_out", end_ms=a_ms + 1_000 * o.rest_s, index=-1),
                plain_exit=None,
                no_rise_exit=None,
                mu=None,
            )
        f_ms = a_ms + o.rest_s * x
        ex_kind = "part_end" if way >= 998 else "target"
        p_end = f_ms + d_ms + 2_000 * y
        nr_end = p_end if way >= 998 else f_ms + d_ms + 2_000 * z
        plain_ex = Exit(ex_kind, o.target, True, p_end, 0.0, 10.0, None)
        nr_ex = Exit(ex_kind, o.target, True, nr_end, 0.0, 9.0, None)
        return OrderOutcome(
            rest=Rest(kind="filled", end_ms=f_ms, index=0),
            plain_exit=plain_ex,
            no_rise_exit=nr_ex,
            mu=0.0,
        )

    sc_cnt, sc_rows = _run_accounts(settings_list, signal_map, part, run_order=outcome)

    expected_sums = {
        1: (468, 3_560, 80, 76, 66, 111, 439, 3, 33_632_400, 34_189_289_500),
        3: (468, 3_452, 84, 90, 89, 120, 497, 2, 40_692_600, 41_294_485_820),
    }
    for d_s, d_ms in ((1, DELAY_1S_MS), (3, DELAY_3S_MS)):
        sl_cnt, sl_tbl, _sl_stopped = run_accounts(
            settings_list,
            signal_map,
            part,
            run_order=lambda c, o, _d=d_ms: outcome(c, o, _d),
        )
        all_rows = []
        totals = [0, 0, 0, 0, 0, 0, 0]
        for st in settings_list:
            rk = (st.idea, st.number, d_s)
            cnt = sc_cnt[rk]
            assert cnt == sl_cnt[(st.idea, st.number)]
            totals[0] += cnt.no_order
            totals[1] += cnt.skipped
            totals[2] += cnt.refused
            totals[3] += cnt.taken_back
            totals[4] += cnt.gap
            totals[5] += cnt.ran_out
            totals[6] += cnt.filled

            tbl = sl_tbl[(st.idea, st.number)]
            r_list = sc_rows[rk]
            all_rows.extend(r_list)
            assert len(r_list) == tbl.num_rows
            assert [COINS[r.coin_idx] for r in r_list] == tbl.column("coin").to_pylist()
            assert [SIDE_BUY_SIGN if r.is_buy else SIDE_SELL_SIGN for r in r_list] == tbl.column("side").to_pylist()
            assert [r.s for r in r_list] == tbl.column("s").to_pylist()
            assert [r.F for r in r_list] == tbl.column("F").to_pylist()
            assert [r.plain_exit.end_ms for r in r_list] == tbl.column("end_ms").to_pylist()

        n_part_end = sum(1 for r in all_rows if r.plain_exit.kind == "part_end")
        sum_s = sum(r.s - first_s for r in all_rows)
        sum_end = sum(r.plain_exit.end_ms - 1_000 * first_s for r in all_rows)
        assert (*totals, n_part_end, sum_s, sum_end) == expected_sums[d_s]


def test_check_on_files_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    st = _setting_for(1, 1)
    freeze_path, freeze_sha = _make_freeze_file(tmp_path, (st,))
    data_dir = tmp_path / "tree_data"
    funding_dir = tmp_path / "tree_funding"
    scratch_dir = tmp_path / "scratch"
    scratch_dir.mkdir()
    list_lines: list[str] = []

    s0 = 1_733_832_000  # 2024-12-10T12:00:00Z
    s_ms = s0 * 1_000
    aave_extra: list[tuple[int, str, str, int, bool]] = [
        (25, "100.00", "2.0", s_ms - 1_000, True),
        (26, "99.90", "2.0", s_ms + 2_000, True),
        (27, "100.10", "2.0", s_ms + 2_500, False),
        (28, "100.60", "2.0", s_ms + 4_000, False),
        (29, "99.90", "2.0", s_ms + 10_000, True),
        (30, "100.60", "2.0", s_ms + 12_000, False),
        (31, "100.20", "2.0", s_ms + 15_000, True),
        (32, "100.60", "2.0", s_ms + 20_000, False),
    ]

    for sym in COINS:
        c_dir = data_dir / sym
        tid = 1
        for year in (2023, 2024):
            for month in range(1, 13):
                ym = f"{year:04d}-{month:02d}"
                trades = _month_dummy_trade(year, month, tid)
                if sym == "AAVEUSDT" and year == 2024 and month == 12:
                    trades = trades + aave_extra
                _write_reduced_month(c_dir, scratch_dir, sym, year, month, trades)
                tid += 1
                start_ms = int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1_000)
                zip_name = f"{sym}-fundingRate-{ym}.zip"
                zip_path = funding_dir / sym / zip_name
                sha = _write_zip_and_sha(
                    zip_path,
                    f"{sym}-fundingRate-{ym}.csv",
                    _write_funding_csv([(start_ms, 8, "0.0001")], with_header=True),
                )
                list_lines.append(f"{sha}  archive/{sym}/{zip_name}")

    # Closed 2025-01 files beside AAVEUSDT trade and funding files; nothing may read them.
    closed_2025 = (
        data_dir / "AAVEUSDT" / "AAVEUSDT-aggTrades-2025-01.parquet",
        data_dir / "AAVEUSDT" / "AAVEUSDT-aggTrades-2025-01.json",
        funding_dir / "AAVEUSDT" / "AAVEUSDT-fundingRate-2025-01.zip",
    )
    for closed_p in closed_2025:
        closed_p.write_bytes(b"closed")
    list_lines.append(f"{_sha256_bytes(b'closed')}  archive/AAVEUSDT/AAVEUSDT-fundingRate-2025-01.zip")

    funding_list = tmp_path / "funding-hashes.txt"
    funding_list.write_text("\n".join(list_lines) + "\n", encoding="ascii")

    dec_first_ms = int(datetime(2024, 12, 1, tzinfo=UTC).timestamp() * 1_000)
    short_check = Part(name=CHECK.name, first_ms=dec_first_ms, end_ms=CHECK.end_ms, warm_ms=CHECK.warm_ms)
    monkeypatch.setattr(searchcheck_mod, "CHECK", short_check)

    orig_collect = searchcheck_mod._collect_from_iterators
    one_sig = LookSignals(
        s=np.array([s0], dtype=np.int64),
        coin=np.array([0], dtype=np.int8),
        side=np.array([SIDE_BUY_SIGN], dtype=np.int8),
        price=np.array([100.0], dtype=np.float64),
        rest_s=np.array([60], dtype=np.int64),
        target=np.array([100.5], dtype=np.float64),
        stop=np.array([99.0], dtype=np.float64),
        strength=np.array([1.0], dtype=np.float64),
        kind=np.array([KIND_CODE_TOUCH], dtype=np.int8),
        valid=np.array([True], dtype=np.bool_),
        take_back=np.array([math.nan], dtype=np.float64),
    )

    def _collect_then_inject(*args: Any, **kwargs: Any) -> searchcheck_mod.CheckCollected:
        real = orig_collect(*args, **kwargs)
        return searchcheck_mod.CheckCollected(
            signals={(1, 1): one_sig},
            hourly=real.hourly,
            steps=real.steps,
            thirds=real.thirds,
        )

    monkeypatch.setattr(searchcheck_mod, "_collect_from_iterators", _collect_then_inject)

    step_b_bytes = b'{"event": "look", "mark": "B", "number": 1, "part": "LOOK"}\n'
    log_path = tmp_path / "e2e.jsonl"
    log_path.write_bytes(step_b_bytes)
    out_dir = tmp_path / "e2e_out"
    stdout = io.StringIO()
    with _closed_files(closed_2025):
        calls = _install_data_call_counter(monkeypatch, data_dir, funding_dir)
        rc = run_check(
            freeze_path=freeze_path,
            freeze_hash=freeze_sha,
            data_dir=data_dir,
            funding_dir=funding_dir,
            funding_list=funding_list,
            log_path=log_path,
            out_dir=out_dir,
            code_commit=TEST_COMMIT,
            open_check=True,
            twin_seed=TEST_SEED_B,
            stdout=stdout,
        )
    assert rc == EXIT_OK
    assert not any("2025-01" in c for c in calls)

    out_lines = stdout.getvalue().splitlines()
    assert len(out_lines) == 2
    assert out_lines[0].startswith("STEP E LEDGERS ")
    assert out_lines[1] == "STEP_E_DONE 0"
    counts_sha = out_lines[0].split(" ")[3]

    assert log_path.read_bytes().startswith(step_b_bytes)
    events = _read_log(log_path)
    assert len(events) == 2
    assert events[1]["event"] == "check"
    assert events[1]["number"] == 2
    assert events[1]["mark"] == "E"
    assert events[1]["idea"] == 1

    _counts_obj, tables = read_ledgers(out_dir, counts_sha)
    twin_cols = ("twins", "twin_price", "twin_resting", "twin_funding", "twin_result", "twin_result_6")
    for d_s, exp_f, exp_end, exp_beyond in (
        (1, s_ms + 2_000, s_ms + 4_000, 399.6),
        (3, s_ms + 10_000, s_ms + 20_000, 199.8),
    ):
        tbl = tables[(1, d_s)]
        assert tbl.num_rows == 1
        assert tbl.column("E")[0].as_py() == 100.0
        assert tbl.column("X")[0].as_py() == 100.5
        assert tbl.column("result")[0].as_py() == pytest.approx(45.99, abs=1e-12)
        assert tbl.column("F")[0].as_py() == exp_f
        assert tbl.column("end")[0].as_py() == exp_end
        assert tbl.column("beyond_value")[0].as_py() == pytest.approx(exp_beyond, abs=1e-9)
        assert tbl.column("fill_value")[0].as_py() == pytest.approx(199.8, abs=1e-9)
        assert tbl.column("exit_fill_value")[0].as_py() == pytest.approx(201.2, abs=1e-9)
        assert tbl.column("thin_beyond")[0].as_py() is True
        assert tbl.column("thin_fill")[0].as_py() is True
        assert tbl.column("thin_exit_fill")[0].as_py() is True
        assert tbl.column("deep_later_ms")[0].as_py() is False
        assert tbl.column("deep_same_ms")[0].as_py() is False
        assert tbl.column("mu")[0].as_py() == pytest.approx(2.240143369175629e-12, rel=1e-9, abs=0.0)
        assert tbl.column("tried")[0].as_py() == 0
        assert tbl.column("excess")[0].as_py() is None
        for tc in twin_cols:
            assert tbl.column(tc)[0].as_py() is None


def test_last_hour_has_no_decision_and_the_day_after_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    e_s = CHECK.end_ms // 1_000
    part = Part(
        name="DEC-END",
        first_ms=CHECK.end_ms - 2 * DAY_MS,
        end_ms=CHECK.end_ms,
        warm_ms=EXAMPLE_WARM_DAYS * DAY_MS,
    )
    warm_start_ms = CHECK.end_ms - 33 * DAY_MS
    coin_chunks: list[list[ChunkArrays]] = []
    before_part: list[float] = []
    before_end: list[float] = []
    after_end: list[float] = []
    for c in range(N_COINS):
        chunks_c: list[ChunkArrays] = []
        last_bp = math.nan
        last_be = math.nan
        first_ae: float | None = None
        for ids, t_ms, price, qty, bm in _example_coin_chunks(c, warm_start_ms, 34):
            mask = t_ms >= CHECK.end_ms
            if np.any(mask):
                price = price.copy()
                price[mask] = price[mask] * 2.0
            part_mask = t_ms < part.first_ms
            if np.any(part_mask):
                last_bp = float(price[part_mask][-1])
            end_mask = t_ms < CHECK.end_ms
            if np.any(end_mask):
                last_be = float(price[end_mask][-1])
            if first_ae is None and np.any(mask):
                first_ae = float(price[mask][0])
            chunks_c.append((ids, t_ms, price, qty, bm))
        assert first_ae is not None
        coin_chunks.append(chunks_c)
        before_part.append(last_bp)
        before_end.append(last_be)
        after_end.append(first_ae)

    day_iters = [
        days_from_chunks(coin_chunks[c], symbol=sym, warm_start_ms=warm_start_ms, end_ms=CHECK.end_ms + DAY_MS)
        for c, sym in enumerate(COINS)
    ]
    fundings = [_example_funding(c, warm_start_ms, CHECK.end_ms) for c in range(N_COINS)]
    st = _setting_for(1, 1)

    seen_days: list[int] = []
    candidate_secs = (e_s - 86_401, e_s - 3_602, e_s - 3_601, e_s - 3_600, e_s - 1)

    def _fake_signals(day: Any, *_a: Any, **_kw: Any) -> list[Signal]:
        seen_days.append(day.start_s)
        if day.symbol != "AAVEUSDT":
            return []
        day_end_s = day.start_s + DAY_S
        return [
            Signal(
                coin="AAVEUSDT",
                side=SIDE_BUY,
                s=sec,
                kind=KIND_TOUCH,
                price=100.0,
                rest_s=60,
                target=101.0,
                stop=99.0,
                strength=1.0,
                x_bp=1.0,
            )
            for sec in candidate_secs
            if day.start_s <= sec < day_end_s
        ]

    monkeypatch.setattr(searchcheck_mod, "signals", _fake_signals)
    collected = _collect_from_iterators(day_iters, fundings, (st,), part)

    assert collected.signals[(1, 1)].s.tolist() == [e_s - 86_401, e_s - 3_602, e_s - 3_601]
    assert seen_days == [e_s - 2 * DAY_S] * N_COINS + [e_s - DAY_S] * N_COINS
    assert collected.hourly.shape == (N_COINS, 49)
    for c in range(N_COINS):
        assert collected.hourly[c, -1] == before_end[c]
        assert collected.hourly[c, -1] != after_end[c]
        assert collected.hourly[c, 0] == before_part[c]
    assert collected.steps.shape == (N_COINS, 2)
    assert bool(np.all(collected.steps > 0))
    for c in range(N_COINS):
        assert len(collected.thirds[c]) == 1
        assert len(collected.thirds[c][0]) == 172_800


def test_end_of_december_window_account_and_twins(monkeypatch: pytest.MonkeyPatch) -> None:
    dec_start_ms = 1_733_011_200_000  # 2024-12-01T00:00:00Z
    e_s = 1_735_689_600  # CHECK.end_ms // 1_000
    s0 = 1_733_853_600  # 2024-12-10T18:00:00Z
    part = Part(name="DEC-2024", first_ms=dec_start_ms, end_ms=CHECK.end_ms, warm_ms=0)

    t_list: list[int] = []
    p_list: list[float] = []
    bm_list: list[bool] = []
    for sec in (*range(s0 - 30, s0 + 30), *range(e_s - 7_300, e_s)):
        sell_p = 99.90 if sec in (s0 + 4, e_s - 3_597) else 100.00
        if sec == s0 + 10:
            buy_p = 110.50
        elif sec == e_s - 1:
            buy_p = 100.30
        else:
            buy_p = 100.01
        t_list.append(sec * 1_000 + 200)
        p_list.append(sell_p)
        bm_list.append(True)
        t_list.append(sec * 1_000 + 600)
        p_list.append(buy_p)
        bm_list.append(False)
    for j in range(60):
        t_list.append((e_s + j) * 1_000 + 500)
        p_list.append(120.00)
        bm_list.append(False)

    n_tr = len(t_list)
    chunk: ChunkArrays = (
        np.arange(1, n_tr + 1, dtype=np.int64),
        np.array(t_list, dtype=np.int64),
        np.array(p_list, dtype=np.float64),
        np.full(n_tr, 2.0, dtype=np.float64),
        np.array(bm_list, dtype=np.bool_),
    )
    empty_fund = FundingHistory(times_ms=np.empty(0, dtype=np.int64), rates=np.empty(0, dtype=np.float64))
    fundings = [empty_fund] * N_COINS
    mus = np.zeros((N_COINS, 1), dtype=np.float64)
    st = _setting_for(1, 1)
    sig = LookSignals(
        s=np.array([s0, e_s - 3_605], dtype=np.int64),
        coin=np.array([0, 0], dtype=np.int8),
        side=np.array([SIDE_BUY_SIGN, SIDE_BUY_SIGN], dtype=np.int8),
        price=np.array([100.0, 100.0], dtype=np.float64),
        rest_s=np.array([60, 60], dtype=np.int64),
        target=np.array([110.0, 110.0], dtype=np.float64),
        stop=np.array([90.0, 90.0], dtype=np.float64),
        strength=np.array([1.0, 1.0], dtype=np.float64),
        kind=np.array([KIND_CODE_TOUCH, KIND_CODE_TOUCH], dtype=np.int8),
        valid=np.array([True, True], dtype=np.bool_),
        take_back=np.array([math.nan, math.nan], dtype=np.float64),
    )

    read_before_ends: list[int] = []
    orig_read_before = searchcheck_mod._DayTradeReader.read_before

    def _rec_read_before(self: Any, end_ms: int) -> Any:
        read_before_ends.append(end_ms)
        return orig_read_before(self, end_ms)

    monkeypatch.setattr(searchcheck_mod._DayTradeReader, "read_before", _rec_read_before)

    wins = [
        _CheckWindow([chunk] if c == 0 else [], symbol=sym, first_ms=dec_start_ms, part_end_ms=CHECK.end_ms)
        for c, sym in enumerate(COINS)
    ]
    _cnts, rows_by_key = _run_accounts((st,), {(1, 1): sig}, part, windows=wins, fundings=fundings, mus=mus)
    for d_s in (1, 3):
        rows = rows_by_key[(1, 1, d_s)]
        assert len(rows) == 2
        r_a, r_b = rows
        assert r_a.s == s0
        assert r_a.F == s0 * 1_000 + 4_200
        for ex in (r_a.plain_exit, r_a.no_rise_exit):
            assert ex.end_ms == s0 * 1_000 + 10_600
            assert ex.kind == "target"
            assert ex.resting is True
            assert ex.price == 110.0
            assert ex.result_bp == pytest.approx(995.8, abs=1e-12)
        assert r_b.s == e_s - 3_605
        assert r_b.F == (e_s - 3_597) * 1_000 + 200
        for ex in (r_b.plain_exit, r_b.no_rise_exit):
            assert ex.end_ms == (e_s - 1) * 1_000 + 600
            assert ex.kind == "part_end"
            assert ex.resting is False
            assert ex.price == 100.30
            assert ex.result_bp == pytest.approx(22.985, abs=1e-12)

    def _fake_draws(_seed: int, _coin: int, _s: int, n: int) -> np.ndarray:
        assert n == 669_600
        return np.array([n - 1, n - 3_600, *(n - j for j in range(3_601, 3_621))], dtype=np.int64)

    monkeypatch.setattr(searchcheck_mod, "draws", _fake_draws)
    steps = np.full((N_COINS, 31), 1_000_000, dtype=np.int64)
    thirds_by_m = tuple((np.zeros(2_678_400, dtype=np.int8),) for _ in range(N_COINS))
    twins_map = _run_third_reading(
        (st,),
        rows_by_key,
        fundings,
        steps,
        thirds_by_m,
        part,
        twin_seed=TEST_SEED_B,
        window_factory=lambda c: _CheckWindow(
            [chunk] if c == 0 else [],
            symbol=COINS[c],
            first_ms=dec_start_ms,
            part_end_ms=CHECK.end_ms,
            keep_qty=True,
        ),
    )
    for d_s in (1, 3):
        ts0, _ff0, ex0 = twins_map[(1, 1, d_s)][0]
        assert ts0.tried == 20
        assert [t.u for t in ts0.twins] == list(range(e_s - 3_601, e_s - 3_621, -1))
        for tw in ts0.twins:
            assert tw.fill_ms == (e_s - 3_597) * 1_000 + 200
            assert tw.end_kind == "part_end"
            assert tw.resting is False
            assert tw.price == 100.30
            assert tw.end_ms == (e_s - 1) * 1_000 + 600
            assert tw.result_bp == pytest.approx(22.985, abs=1e-12)
            assert tw.result_6_bp == pytest.approx(21.982, abs=1e-12)
        assert ex0 == pytest.approx(972.815, abs=1e-12)

        ts1, _ff1, ex1 = twins_map[(1, 1, d_s)][1]
        assert ts1.tried == 0
        assert ts1.twins == ()
        assert math.isnan(ex1)

    assert read_before_ends
    assert all(end_v <= CHECK.end_ms for end_v in read_before_ends)
    assert CHECK.end_ms in read_before_ends

    # The window by itself (checked via tape.loaded_end_ms; _CheckWindow has no loaded_end_ms property).
    win_first_ms = CHECK.end_ms - 3 * DAY_MS
    win1 = _CheckWindow([chunk], symbol=COINS[0], first_ms=win_first_ms, part_end_ms=CHECK.end_ms)
    t1 = win1.advance_to_span(win_first_ms, CHECK.end_ms - DAY_MS // 2)
    assert t1.loaded_end_ms == CHECK.end_ms - DAY_MS // 2
    assert win1.grow() is True
    assert win1.tape.loaded_end_ms == CHECK.end_ms
    assert float(win1.tape.price[-1]) == 100.30
    assert int(win1.tape.rt[-1]) == (e_s - 1) * 1_000 + 600
    n_loaded = len(win1.tape.rt)
    assert win1.grow() is False
    assert win1.tape.loaded_end_ms == CHECK.end_ms
    assert len(win1.tape.rt) == n_loaded
    assert float(win1.tape.price[-1]) == 100.30

    win2 = _CheckWindow([chunk], symbol=COINS[0], first_ms=win_first_ms, part_end_ms=CHECK.end_ms)
    t2 = win2.advance_to_span(win_first_ms, CHECK.end_ms + 4 * DAY_MS)
    assert t2.loaded_end_ms == CHECK.end_ms
    assert float(t2.price[-1]) == 100.30
    assert int(t2.rt[-1]) == (e_s - 1) * 1_000 + 600
