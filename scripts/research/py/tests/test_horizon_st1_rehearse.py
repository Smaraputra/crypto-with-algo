"""Tests for horizon.st1.rehearse: synthetic archive generation and offline CLI wrapper."""

import csv
import dataclasses
import hashlib
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from horizon.st1 import aggtrades, fillorders, fillrun, quotes, rehearse
from horizon.st1.quotes import DayBook

TEST_COMMIT = "a" * 40
TEST_REG_SHA = "b" * 64
SPEC_TEXT = "# Rehearsal spec\n\n## 13. Known limits, printed with the result\n\n- rehearsal limit\n\n## 14. End\n"
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MS = timedelta(milliseconds=1)
_REQUIRED_REPORT_KEYS = frozenset(
    {
        "step",
        "argv",
        "started_at",
        "ended_at",
        "wall_seconds",
        "cpu_seconds",
        "exit_code",
        "error",
        "maxrss_bytes",
        "cgroup",
        "requests",
    }
)


class _RegisteredSeedDrawn(BaseException):
    """Not an Exception, so no error handler in main can swallow it."""


@pytest.fixture(autouse=True)
def _guard_registered_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    real = np.random.default_rng

    def _guarded(seed: Any = None, *args: Any, **kwargs: Any) -> Any:
        first = seed[0] if isinstance(seed, (list, tuple)) and seed else seed
        if isinstance(first, (int, np.integer)) and int(first) in rehearse.REGISTERED_SEEDS:
            raise _RegisteredSeedDrawn
        return real(seed, *args, **kwargs)

    monkeypatch.setattr(np.random, "default_rng", _guarded)


@pytest.fixture(autouse=True)
def _no_waiting_for_the_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands flush some thousand small files. That is no subject here and takes most of the time."""
    monkeypatch.setattr(os, "fsync", lambda _fd: None)


def _utc_ms(year: int, month: int, day: int) -> int:
    return int((datetime(year, month, day, tzinfo=UTC) - _EPOCH_UTC) // _ONE_MS)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_base(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "REHEARSAL").write_text("rehearsal\n", encoding="ascii")
    return root


def _write_inputs(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, str, str]:
    root.mkdir(parents=True, exist_ok=True)
    rec_obj = {
        "step_version": 1,
        "symbols": list(rehearse.COINS),
        "code": {"registration_sha256": TEST_REG_SHA},
    }
    rec_bytes = (json.dumps(rec_obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    rec_path = root / "record.json"
    rec_path.write_bytes(rec_bytes)
    rec_sha = hashlib.sha256(rec_bytes).hexdigest()

    spec_bytes = SPEC_TEXT.encode("ascii")
    spec_path = root / "spec.md"
    spec_path.write_bytes(spec_bytes)
    spec_sha = hashlib.sha256(spec_bytes).hexdigest()

    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)
    monkeypatch.setattr(fillrun, "SPEC_SHA256", spec_sha)
    monkeypatch.setattr(fillrun, "MIN_OUT_FREE_BYTES", 0)
    return (rec_path, spec_path, rec_sha, spec_sha)


def _run(base: Path, name: str, step: str, *options: str) -> int:
    """One `run` of the tool. After each one the three replaced names have to be what they were before."""
    before = (fillrun._build_default_opener, fillrun.POST_SEED, fillrun.BOOT_SEED)
    code = rehearse.main(["run", "--base", str(base), "--name", name, step, *options])
    assert (fillrun._build_default_opener, fillrun.POST_SEED, fillrun.BOOT_SEED) == before
    return code


def _record_seeds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every seed given to `default_rng` from now on. A registered one is never handed on."""
    seen: list[int] = []
    real = np.random.default_rng

    def _recording(seed: Any = None, *args: Any, **kwargs: Any) -> Any:
        first = seed[0] if isinstance(seed, (list, tuple)) and seed else seed
        if isinstance(first, (int, np.integer)):
            if int(first) in rehearse.REGISTERED_SEEDS:
                raise _RegisteredSeedDrawn
            seen.append(int(first))
        return real(seed, *args, **kwargs)

    monkeypatch.setattr(np.random, "default_rng", _recording)
    return seen


def _small_plan(
    *,
    coins: tuple[str, ...] = rehearse.COINS,
    rows_per_month: int = 248,
    unordered_coin: str | None = None,
    unordered_months: list[str] | None = None,
) -> dict[str, Any]:
    plan: dict[str, Any] = {}
    for sym in coins:
        entry: dict[str, Any] = {"rows": [rows_per_month] * 24}
        if sym == unordered_coin and unordered_months:
            entry["unordered"] = list(unordered_months)
        plan[sym] = entry
    return plan


def _tree_hashes(folder: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            hashes[p.relative_to(folder).as_posix()] = _sha256_file(p)
    return hashes


def _hidden_files(folder: Path) -> list[Path]:
    found: list[Path] = []
    for p in folder.rglob("*"):
        if p.name.startswith("."):
            found.append(p)
    return found


def _read_report(base: Path, name: str) -> dict[str, Any]:
    data = json.loads((base / "runs" / f"{name}.json").read_text(encoding="ascii"))
    assert _REQUIRED_REPORT_KEYS <= set(data)
    assert set(data["cgroup"]) == {"memory.peak", "memory.max", "memory.events"}
    assert isinstance(data["maxrss_bytes"], int) and data["maxrss_bytes"] > 0
    return data


@dataclasses.dataclass(frozen=True)
class _Scored:
    base: Path
    rec_path: Path
    spec_path: Path
    rec_sha: str
    spec_sha: str
    seeds: tuple[int, ...]


@pytest.fixture(scope="module")
def scored(tmp_path_factory: pytest.TempPathFactory) -> _Scored:
    """Ten small coins, one month out of order, after `pull` and `score`. Each test works on its own copy."""
    root = tmp_path_factory.mktemp("scored")
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(os, "fsync", lambda _fd: None)
        seeds = _record_seeds(patched)
        base = _make_base(root / "base")
        rec_path, spec_path, rec_sha, spec_sha = _write_inputs(root / "inputs", patched)
        patched.setattr(rehearse, "BLOCK_ROWS", 100)
        patched.setattr(aggtrades, "SORT_LIMIT_ROWS", 200)
        plan_path = root / "plan.json"
        plan = _small_plan(unordered_coin="BTCUSDT", unordered_months=["2023-05"])
        plan_path.write_text(json.dumps(plan), encoding="ascii")
        assert rehearse.main(["make-trades", "--base", str(base), "--plan", str(plan_path), "--seed", "68010"]) == 0
        for sym in rehearse.COINS:
            options = ("--record", str(rec_path), "--symbol", sym, "--min-free-bytes", "0")
            assert _run(base, f"pull-{sym}", "pull", *options) == 0
        assert _run(base, "score", "score", "--record", str(rec_path), "--code-commit", TEST_COMMIT) == 0
    return _Scored(base, rec_path, spec_path, rec_sha, spec_sha, tuple(seeds))


def _copy_scored(scored: _Scored, target: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An own copy of the scored base, with the pinned hashes set as they were when it was made."""
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", scored.rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)
    monkeypatch.setattr(fillrun, "SPEC_SHA256", scored.spec_sha)
    monkeypatch.setattr(fillrun, "MIN_OUT_FREE_BYTES", 0)
    monkeypatch.setattr(rehearse, "BLOCK_ROWS", 100)
    monkeypatch.setattr(aggtrades, "SORT_LIMIT_ROWS", 200)
    shutil.copytree(scored.base, target)
    return target


def _expected_btc_trades(seed: int, rows_per_month: int, block_rows: int) -> tuple[np.ndarray, np.ndarray]:
    coin_idx = rehearse.COIN_TO_IDX["BTCUSDT"]
    all_ids: list[np.ndarray] = []
    all_prices: list[np.ndarray] = []
    next_id = 1
    for month_idx in range(24):
        _y, _m, _nd, start_ms, length_ms = rehearse._month_bounds(month_idx)
        n_blocks = (rows_per_month + block_rows - 1) // block_rows
        for b_idx in range(n_blocks):
            blk = rehearse.make_trade_block(
                seed=seed,
                coin_idx=coin_idx,
                period_idx=month_idx,
                block_idx=b_idx,
                total_rows=rows_per_month,
                start_ms=start_ms,
                length_ms=length_ms,
                first_id=next_id,
                block_rows=block_rows,
            )
            all_ids.append(blk["id"])
            all_prices.append(blk["price_ticks"].astype(np.float64) / 10.0)
        next_id += rows_per_month
    return (np.concatenate(all_ids), np.concatenate(all_prices))


def test_end_to_end_ten_coins_unordered_month_and_all_six_steps(
    scored: _Scored,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test 1: ten coins, one unordered month taken by days, all six steps end with 0."""
    base = _copy_scored(scored, tmp_path / "base", monkeypatch)
    rec_path, spec_path = scored.rec_path, scored.spec_path
    assert (
        rehearse.main(
            [
                "make-quotes",
                "--base",
                str(base),
                "--symbol",
                "BTCUSDT",
                "--first",
                quotes.QUOTES_DATES[0],
                "--last",
                quotes.QUOTES_DATES[-1],
                "--rows",
                "4",
                "--seed",
                "68011",
            ]
        )
        == 0
    )

    btc_dir = base / "data" / "BTCUSDT"
    assert not (btc_dir / "BTCUSDT-aggTrades-2023-05.parquet").exists()
    may_dailies = sorted(btc_dir.glob("BTCUSDT-aggTrades-2023-05-*.parquet"))
    assert len(may_dailies) == 31
    pull_events = [
        json.loads(line)
        for line in (base / "data" / "pull-BTCUSDT.jsonl").read_text(encoding="ascii").splitlines()
        if line.strip()
    ]
    assert any(ev.get("event") == "month_unordered" and ev.get("period") == "2023-05" for ev in pull_events)

    btc_paths = fillorders.coin_files(btc_dir, "BTCUSDT")
    got_ids = []
    got_prices = []
    for ids, _t_ms, price, _qty, _maker in fillorders.iter_rows(btc_paths, symbol="BTCUSDT"):
        got_ids.append(ids)
        got_prices.append(price)
    exp_ids, exp_prices = _expected_btc_trades(68010, 248, 100)
    assert np.array_equal(np.concatenate(got_ids), exp_ids)
    assert np.array_equal(np.concatenate(got_prices), exp_prices)

    capsys.readouterr()
    rc = rehearse.main(
        [
            "run",
            "--base",
            str(base),
            "--name",
            "fig1",
            "figures",
            "--spec",
            str(spec_path),
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    assert rc == 0
    fig_stdout = capsys.readouterr().out
    fig_out_text = (base / "runs" / "fig1.out").read_text(encoding="ascii")
    assert fig_stdout == fig_out_text
    fig_rec = json.loads(fig_out_text)
    assert fig_rec["result"]["valid"] is False
    assert fig_rec["result"]["losses_withheld"] is True

    for sym in rehearse.COINS:
        rc = rehearse.main(
            [
                "run",
                "--base",
                str(base),
                "--name",
                f"quotes-{sym}",
                "quotes",
                "--symbol",
                sym,
                "--min-free-bytes",
                "0",
            ]
        )
        assert rc == 0

    rc = rehearse.main(
        [
            "run",
            "--base",
            str(base),
            "--name",
            "check1",
            "check",
            "--record",
            str(rec_path),
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    assert rc == 0

    # show refuses when --figures-name output file is missing
    assert (
        rehearse.main(["run", "--base", str(base), "--name", "show-missing", "show", "--figures-name", "no_such_fig"])
        == 2
    )

    capsys.readouterr()
    rc = rehearse.main(["run", "--base", str(base), "--name", "show1", "show", "--figures-name", "fig1"])
    assert rc == 0
    show_stdout = capsys.readouterr().out
    show_out_text = (base / "runs" / "show1.out").read_text(encoding="ascii")
    assert show_stdout == show_out_text
    shown = json.loads(show_out_text)
    assert shown["valid"] is False
    assert shown["losses_withheld"] is True
    assert "table_3" in shown
    assert "table_1" not in shown and "table_2" not in shown and "table_4" not in shown

    for r_name in ("pull-BTCUSDT", "score", "fig1", "quotes-BTCUSDT", "check1", "show1"):
        rep = _read_report(base, r_name)
        assert rep["exit_code"] == 0
        assert rep["error"] is None


def test_real_pace_day_is_valid_and_fills_in_range(tmp_path: Path) -> None:
    """Test 2: one day at 4 rows/s beside 4-row filler days has >90% valid posts and 40%-97% 60s fills."""
    zip_dir = tmp_path / "zips"
    red_dir = tmp_path / "reduced"
    zip_dir.mkdir()
    red_dir.mkdir()

    symbol = "BTCUSDT"
    coin_idx = rehearse.COIN_TO_IDX[symbol]
    next_id = 1
    reduced_paths: list[Path] = []
    for day_num in range(1, 31):
        date_str = f"2023-06-{day_num:02d}"
        n_rows = 345_600 if day_num == 15 else 4
        start_ms = _utc_ms(2023, 6, day_num)
        blk = rehearse.make_trade_block(
            seed=68020,
            coin_idx=coin_idx,
            period_idx=day_num - 1,
            block_idx=0,
            total_rows=n_rows,
            start_ms=start_ms,
            length_ms=rehearse.DAY_MS,
            first_id=next_id,
            block_rows=1_000_000,
        )
        zip_path = zip_dir / f"{symbol}-aggTrades-{date_str}.zip"
        writer = rehearse._StreamingZipPair(zip_path, f"{zip_path.stem}.csv", rehearse._TRADE_HEADER)
        writer.write_trade_slice(blk, 0, n_rows)
        writer.finish()
        aggtrades.reduce_zip(zip_path, red_dir)
        reduced_paths.append(red_dir / f"{symbol}-aggTrades-{date_str}.parquet")
        next_id += n_rows

    day15_start_ms = _utc_ms(2023, 6, 15)
    first_hour = (day15_start_ms - aggtrades.DESIGN_FIRST_MS) // fillorders.HOUR_MS
    last_hour = first_hour + 23
    co = fillorders.score_coin(
        reduced_paths,
        symbol=symbol,
        coin_index=coin_idx,
        seed=68021,
        first_hour=first_hour,
        last_hour=last_hour,
        partial=True,
    )
    orders = co.orders
    st_arr = orders.column("status").to_numpy(zero_copy_only=False)
    win_arr = orders.column("window_s").to_numpy(zero_copy_only=False)

    assert len(st_arr) == 144 * 6
    post_status = st_arr.reshape(144, 6)[:, 0]
    invalid_set = ["seller_print", "buyer_print", "crossed", "gap"]
    valid_posts = int(np.count_nonzero(~np.isin(post_status, invalid_set)))
    assert valid_posts / 144 > 0.90

    valid_statuses = ["cut_off", "coverage_unknown", "filled", "unfilled"]
    w60_valid = (win_arr == 60) & np.isin(st_arr, valid_statuses)
    n_valid = int(np.count_nonzero(w60_valid))
    assert n_valid > 0
    n_filled = int(np.count_nonzero(st_arr[w60_valid] == "filled"))
    fill_frac = n_filled / n_valid
    assert 0.40 <= fill_frac <= 0.97


def test_determinism_and_resume_after_stops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 3: identical bytes for same seed, different for other seed, identical after stops."""
    monkeypatch.setattr(rehearse, "BLOCK_ROWS", 100)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(_small_plan(coins=("BTCUSDT",), unordered_coin="BTCUSDT", unordered_months=["2023-05"])),
        encoding="ascii",
    )

    base1 = _make_base(tmp_path / "b1")
    base2 = _make_base(tmp_path / "b2")
    base3 = _make_base(tmp_path / "b3")
    assert rehearse.main(["make-trades", "--base", str(base1), "--plan", str(plan_path), "--seed", "68030"]) == 0
    assert rehearse.main(["make-trades", "--base", str(base2), "--plan", str(plan_path), "--seed", "68030"]) == 0
    assert rehearse.main(["make-trades", "--base", str(base3), "--plan", str(plan_path), "--seed", "68031"]) == 0

    h1 = _tree_hashes(base1 / "archive")
    h2 = _tree_hashes(base2 / "archive")
    h3 = _tree_hashes(base3 / "archive")
    assert h1 == h2
    assert set(h1) == set(h3)
    assert any(h1[k] != h3[k] for k in h1 if k.endswith(".zip"))

    # Stop before first rename: hidden temp files left behind
    base4 = _make_base(tmp_path / "b4")
    m_rel = f"{fillrun.AGG_MONTHLY_PREFIX}BTCUSDT"
    m_dir4 = base4 / "archive" / m_rel
    m_dir4.mkdir(parents=True)
    (m_dir4 / ".BTCUSDT-aggTrades-2023-01.zip.tmp").write_bytes(b"partial-zip")
    (m_dir4 / ".BTCUSDT-aggTrades-2023-01.zip.CHECKSUM.tmp").write_bytes(b"partial-csum")
    assert rehearse.main(["make-trades", "--base", str(base4), "--plan", str(plan_path), "--seed", "68030"]) == 0
    assert _hidden_files(base4 / "archive") == []
    assert _tree_hashes(base4 / "archive") == h1

    # Stop between zip and checksum: bare zip without checksum
    base5 = _make_base(tmp_path / "b5")
    m_dir5 = base5 / "archive" / m_rel
    m_dir5.mkdir(parents=True)
    (m_dir5 / "BTCUSDT-aggTrades-2023-01.zip").write_bytes(b"corrupt-zip")
    (m_dir5 / ".BTCUSDT-aggTrades-2023-01.zip.CHECKSUM.tmp").write_bytes(b"partial-csum")
    assert rehearse.main(["make-trades", "--base", str(base5), "--plan", str(plan_path), "--seed", "68030"]) == 0
    assert _hidden_files(base5 / "archive") == []
    assert _tree_hashes(base5 / "archive") == h1

    # Stop between two days of an unordered month
    base6 = _make_base(tmp_path / "b6")
    d_rel = f"{fillrun.AGG_DAILY_PREFIX}BTCUSDT"
    d_dir1 = base1 / "archive" / d_rel
    d_dir6 = base6 / "archive" / d_rel
    d_dir6.mkdir(parents=True)
    for day_num in range(1, 11):
        zname = f"BTCUSDT-aggTrades-2023-05-{day_num:02d}.zip"
        shutil.copy2(d_dir1 / zname, d_dir6 / zname)
        shutil.copy2(d_dir1 / f"{zname}.CHECKSUM", d_dir6 / f"{zname}.CHECKSUM")
    kept_path = d_dir6 / "BTCUSDT-aggTrades-2023-05-01.zip"
    kept_ino = kept_path.stat().st_ino
    (d_dir6 / ".BTCUSDT-aggTrades-2023-05-11.zip.tmp").write_bytes(b"partial-day")
    (d_dir6 / "BTCUSDT-aggTrades-2023-05-12.zip").write_bytes(b"bare-day")
    assert rehearse.main(["make-trades", "--base", str(base6), "--plan", str(plan_path), "--seed", "68030"]) == 0
    assert _hidden_files(base6 / "archive") == []
    assert kept_path.stat().st_ino == kept_ino
    assert _tree_hashes(base6 / "archive") == h1

    # make-quotes determinism
    qb1 = _make_base(tmp_path / "qb1")
    qb2 = _make_base(tmp_path / "qb2")
    qb3 = _make_base(tmp_path / "qb3")
    d0 = quotes.QUOTES_DATES[0]
    assert (
        rehearse.main(
            [
                "make-quotes",
                "--base",
                str(qb1),
                "--symbol",
                "BTCUSDT",
                "--first",
                d0,
                "--last",
                d0,
                "--rows",
                "248",
                "--seed",
                "68032",
            ]
        )
        == 0
    )
    assert (
        rehearse.main(
            [
                "make-quotes",
                "--base",
                str(qb2),
                "--symbol",
                "BTCUSDT",
                "--first",
                d0,
                "--last",
                d0,
                "--rows",
                "248",
                "--seed",
                "68032",
            ]
        )
        == 0
    )
    assert (
        rehearse.main(
            [
                "make-quotes",
                "--base",
                str(qb3),
                "--symbol",
                "BTCUSDT",
                "--first",
                d0,
                "--last",
                d0,
                "--rows",
                "248",
                "--seed",
                "68033",
            ]
        )
        == 0
    )
    assert _tree_hashes(qb1 / "archive") == _tree_hashes(qb2 / "archive")
    assert _tree_hashes(qb1 / "archive") != _tree_hashes(qb3 / "archive")


def test_block_order_independence_size_cap_and_unordered_quotes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 4: block order independence, <=BLOCK_ROWS array size, unordered quotes match via sorted pass."""
    monkeypatch.setattr(rehearse, "BLOCK_ROWS", 100)
    coin_idx = rehearse.COIN_TO_IDX["BTCUSDT"]
    _y, _m, _nd, m_start, m_len = rehearse._month_bounds(0)

    t_fwd = {
        b: rehearse.make_trade_block(
            seed=68040,
            coin_idx=coin_idx,
            period_idx=0,
            block_idx=b,
            total_rows=300,
            start_ms=m_start,
            length_ms=m_len,
            first_id=1,
        )
        for b in (0, 1, 2)
    }
    t_rev = {
        b: rehearse.make_trade_block(
            seed=68040,
            coin_idx=coin_idx,
            period_idx=0,
            block_idx=b,
            total_rows=300,
            start_ms=m_start,
            length_ms=m_len,
            first_id=1,
        )
        for b in (2, 0, 1)
    }
    for b in (0, 1, 2):
        for col, arr in t_fwd[b].items():
            assert len(arr) <= 100
            assert np.array_equal(arr, t_rev[b][col])

    d0 = quotes.QUOTES_DATES[0]
    d_start = quotes.QUOTES_FIRST_MS
    q_fwd = {
        b: rehearse.make_quote_block(
            seed=68041,
            coin_idx=coin_idx,
            day_idx=0,
            block_idx=b,
            total_rows=300,
            start_ms=d_start,
            length_ms=rehearse.DAY_MS,
        )
        for b in (0, 1, 2)
    }
    q_rev = {
        b: rehearse.make_quote_block(
            seed=68041,
            coin_idx=coin_idx,
            day_idx=0,
            block_idx=b,
            total_rows=300,
            start_ms=d_start,
            length_ms=rehearse.DAY_MS,
        )
        for b in (2, 1, 0)
    }
    for b in (0, 1, 2):
        for col, arr in q_fwd[b].items():
            assert len(arr) <= 100
            assert np.array_equal(arr, q_rev[b][col])

    # Multi-block ordered vs unordered quotes
    needed_x = np.linspace(d_start + 1000, d_start + rehearse.DAY_MS - 1000, 10, dtype=np.int64)
    sorted_calls = 0
    real_sorted = quotes._parse_sorted_pass

    def _spy_sorted(*args: Any, **kwargs: Any) -> quotes.DayBook:
        nonlocal sorted_calls
        sorted_calls += 1
        return real_sorted(*args, **kwargs)

    monkeypatch.setattr(quotes, "_parse_sorted_pass", _spy_sorted)

    q_ord_base = _make_base(tmp_path / "q_ord")
    q_unord_base = _make_base(tmp_path / "q_unord")
    assert (
        rehearse.main(
            [
                "make-quotes",
                "--base",
                str(q_ord_base),
                "--symbol",
                "BTCUSDT",
                "--first",
                d0,
                "--last",
                d0,
                "--rows",
                "248",
                "--seed",
                "68042",
            ]
        )
        == 0
    )
    assert (
        rehearse.main(
            [
                "make-quotes",
                "--base",
                str(q_unord_base),
                "--symbol",
                "BTCUSDT",
                "--first",
                d0,
                "--last",
                d0,
                "--rows",
                "248",
                "--seed",
                "68042",
                "--unordered",
            ]
        )
        == 0
    )
    rel_key = quotes.quote_key("BTCUSDT", d0)
    z_ord = q_ord_base / "archive" / rel_key
    z_unord = q_unord_base / "archive" / rel_key

    day_ord = quotes.parse_book_zip(
        z_ord,
        symbol="BTCUSDT",
        date_str=d0,
        zip_sha256=_sha256_file(z_ord),
        carry_in=None,
        needed_x=needed_x,
    )
    assert sorted_calls == 0
    day_unord = quotes.parse_book_zip(
        z_unord,
        symbol="BTCUSDT",
        date_str=d0,
        zip_sha256=_sha256_file(z_unord),
        carry_in=None,
        needed_x=needed_x,
    )
    assert sorted_calls == 1
    assert day_ord.zip_sha256 != day_unord.zip_sha256
    assert dataclasses.replace(day_unord, zip_sha256=day_ord.zip_sha256) == day_ord

    # A day of a single block swaps its two halves and also goes through the sorted pass. The block size is part of
    # what the made-up rows follow from, so the day in order is made with the same one.
    monkeypatch.setattr(rehearse, "BLOCK_ROWS", 1000)
    single_days: list[DayBook] = []
    for name, extra in (("q_single_ord", []), ("q_single", ["--unordered"])):
        q_base = _make_base(tmp_path / name)
        argv = ["make-quotes", "--base", str(q_base), "--symbol", "BTCUSDT", "--first", d0, "--last", d0]
        assert rehearse.main([*argv, "--rows", "248", "--seed", "68042", *extra]) == 0
        z_day = q_base / "archive" / rel_key
        sorted_calls = 0
        single_days.append(
            quotes.parse_book_zip(
                z_day,
                symbol="BTCUSDT",
                date_str=d0,
                zip_sha256=_sha256_file(z_day),
                carry_in=None,
                needed_x=needed_x,
            )
        )
        assert sorted_calls == len(extra)
    in_order, halves = single_days
    assert halves.zip_sha256 != in_order.zip_sha256
    assert dataclasses.replace(halves, zip_sha256=in_order.zip_sha256) == in_order


def _wait_for_part_file(scratch_dir: Path, min_bytes: int, timeout_s: float = 15.0) -> Path:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if scratch_dir.is_dir():
            for entry in scratch_dir.iterdir():
                if entry.name.endswith(".part"):
                    try:
                        if entry.stat().st_size >= min_bytes:
                            return entry
                    except OSError:
                        pass
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for .part >= {min_bytes} bytes in {scratch_dir}")


def _write_child_script(tmp_path: Path) -> Path:
    script = tmp_path / "child_rehearse.py"
    script.write_text(
        "import os\n"
        "import sys\n"
        "from horizon.st1 import aggtrades, fillrun, rehearse\n"
        'fillrun.EXPECTED_RECORD_SHA256 = os.environ["REHEARSE_TEST_REC_SHA"]\n'
        'fillrun.EXPECTED_REGISTRATION_SHA256 = os.environ["REHEARSE_TEST_REG_SHA"]\n'
        'fillrun.SPEC_SHA256 = os.environ["REHEARSE_TEST_SPEC_SHA"]\n'
        "fillrun.MIN_OUT_FREE_BYTES = 0\n"
        "aggtrades.SORT_LIMIT_ROWS = 200\n"
        "raise SystemExit(rehearse.main(sys.argv[1:]))\n",
        encoding="ascii",
    )
    return script


def test_sigint_and_sigkill_during_slow_download(
    scored: _Scored,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 5: real SIGINT and SIGKILL mid-download for pull and quotes."""
    py_root = Path(__file__).resolve().parents[1]
    child_script = _write_child_script(tmp_path)

    # Prepare pull base with a large month 0 (~400 KB compressed) so download spans several 65,536-byte chunks.
    pull_base = _make_base(tmp_path / "pull_base")
    rec_path, _spec_path, rec_sha, spec_sha = _write_inputs(tmp_path / "inputs", monkeypatch)
    plan = _small_plan(coins=("BTCUSDT",))
    plan["BTCUSDT"]["rows"][0] = 40_000
    plan_path = tmp_path / "pull_plan.json"
    plan_path.write_text(json.dumps(plan), encoding="ascii")
    assert rehearse.main(["make-trades", "--base", str(pull_base), "--plan", str(plan_path), "--seed", "68050"]) == 0
    m0_zip = pull_base / "archive" / fillrun.AGG_MONTHLY_PREFIX / "BTCUSDT" / "BTCUSDT-aggTrades-2023-01.zip"
    m0_size = m0_zip.stat().st_size
    assert m0_size > 2 * rehearse.SLOW_READ_CHUNK_BYTES

    child_env = {
        **os.environ,
        "PYTHONPATH": str(py_root),
        "REHEARSE_TEST_REC_SHA": rec_sha,
        "REHEARSE_TEST_REG_SHA": TEST_REG_SHA,
        "REHEARSE_TEST_SPEC_SHA": spec_sha,
    }

    def _run_and_signal(base: Path, name: str, step_argv: list[str], sig: int) -> int:
        proc = subprocess.Popen(
            [
                sys.executable,
                str(child_script),
                "run",
                "--base",
                str(base),
                "--name",
                name,
                "--bytes-per-second",
                str(rehearse.SLOW_READ_CHUNK_BYTES),
                *step_argv,
            ],
            env=child_env,
        )
        try:
            _wait_for_part_file(base / "scratch" / "BTCUSDT", rehearse.SLOW_READ_CHUNK_BYTES)
            proc.send_signal(sig)
            return proc.wait(timeout=10)
        except BaseException:
            proc.kill()
            proc.wait(timeout=5)
            raise

    pull_argv = [
        "pull",
        "--record",
        str(rec_path),
        "--symbol",
        "BTCUSDT",
        "--min-free-bytes",
        "0",
    ]
    rc = _run_and_signal(pull_base, "pull_sigint", pull_argv, signal.SIGINT)
    assert rc == 1
    assert list((pull_base / "scratch" / "BTCUSDT").iterdir()) == []
    rep = _read_report(pull_base, "pull_sigint")
    assert rep["exit_code"] == 1
    assert rep["requests"]
    assert rep["requests"][-1][1] == 200
    assert 0 < rep["requests"][-1][2] < m0_size
    # At 65,536 bytes a second the first of them take a second, most of it asleep.
    assert 1.0 <= rep["wall_seconds"] < 60.0
    assert 0.0 < rep["cpu_seconds"] < 60.0
    assert rehearse.main(["run", "--base", str(pull_base), "--name", "pull_after_sigint", *pull_argv]) == 0

    # Fresh pull base for SIGKILL
    pull_kill_base = _make_base(tmp_path / "pull_kill_base")
    shutil.copytree(pull_base / "archive", pull_kill_base / "archive")
    rc = _run_and_signal(pull_kill_base, "pull_sigkill", pull_argv, signal.SIGKILL)
    assert rc == -signal.SIGKILL
    assert not (pull_kill_base / "runs" / "pull_sigkill.json").exists()
    assert rehearse.main(["run", "--base", str(pull_kill_base), "--name", "pull_after_sigkill", *pull_argv]) == 0

    # Prepare quotes base with scored.json and one large quote day zip
    q_base = _copy_scored(scored, tmp_path / "q_base", monkeypatch)
    d0 = quotes.QUOTES_DATES[0]
    assert (
        rehearse.main(
            [
                "make-quotes",
                "--base",
                str(q_base),
                "--symbol",
                "BTCUSDT",
                "--first",
                d0,
                "--last",
                d0,
                "--rows",
                "40000",
                "--seed",
                "68052",
            ]
        )
        == 0
    )
    q0_zip = q_base / "archive" / quotes.quote_key("BTCUSDT", d0)
    q0_size = q0_zip.stat().st_size
    assert q0_size > 2 * rehearse.SLOW_READ_CHUNK_BYTES

    q_argv = ["quotes", "--symbol", "BTCUSDT", "--min-free-bytes", "0"]
    rc = _run_and_signal(q_base, "quotes_sigint", q_argv, signal.SIGINT)
    assert rc == 1
    assert list((q_base / "scratch" / "BTCUSDT").iterdir()) == []
    q_rep = _read_report(q_base, "quotes_sigint")
    assert q_rep["exit_code"] == 1
    assert q_rep["requests"]
    assert q_rep["requests"][-1][1] == 200
    assert 0 < q_rep["requests"][-1][2] < q0_size
    assert rehearse.main(["run", "--base", str(q_base), "--name", "quotes_after_sigint", *q_argv]) == 0

    # Reset books/ for quotes SIGKILL
    shutil.rmtree(q_base / "books")
    rc = _run_and_signal(q_base, "quotes_sigkill", q_argv, signal.SIGKILL)
    assert rc == -signal.SIGKILL
    assert not (q_base / "runs" / "quotes_sigkill.json").exists()
    assert rehearse.main(["run", "--base", str(q_base), "--name", "quotes_after_sigkill", *q_argv]) == 0


def test_base_folder_and_symlink_refusals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 6: missing/link/folder REHEARSAL, links at subdirs/coin dir, and bad names are refused."""
    rec_path, _spec_path, _rec_sha, _spec_sha = _write_inputs(tmp_path / "inputs", monkeypatch)

    # No REHEARSAL file
    no_mark = tmp_path / "no_mark"
    no_mark.mkdir()
    assert (
        rehearse.main(
            [
                "run",
                "--base",
                str(no_mark),
                "--name",
                "n1",
                "pull",
                "--record",
                str(rec_path),
                "--symbol",
                "BTCUSDT",
                "--min-free-bytes",
                "0",
            ]
        )
        == 2
    )
    assert list(no_mark.iterdir()) == []

    # The folder of the real run is refused although it is marked, below it and through a link to it.
    real_run = _make_base(tmp_path / "st1-run")
    below = _make_base(tmp_path / "St1-Run" / "deep")
    copied = _make_base(tmp_path / "st1-run-old")
    through_link = tmp_path / "harmless"
    through_link.symlink_to(real_run)
    for folder in (real_run, below, copied, through_link):
        before = sorted(p.name for p in folder.iterdir())
        argv = ["make-quotes", "--base", str(folder), "--symbol", "BTCUSDT", "--first", quotes.QUOTES_DATES[0]]
        assert rehearse.main([*argv, "--last", quotes.QUOTES_DATES[0], "--rows", "4", "--seed", "68060"]) == 2
        assert sorted(p.name for p in folder.iterdir()) == before

    # REHEARSAL is a symlink
    outside_file = tmp_path / "outside_marker"
    outside_file.write_text("x\n", encoding="ascii")
    link_mark = tmp_path / "link_mark"
    link_mark.mkdir()
    (link_mark / "REHEARSAL").symlink_to(outside_file)
    assert (
        rehearse.main(
            [
                "run",
                "--base",
                str(link_mark),
                "--name",
                "n2",
                "pull",
                "--record",
                str(rec_path),
                "--symbol",
                "BTCUSDT",
                "--min-free-bytes",
                "0",
            ]
        )
        == 2
    )
    assert [p.name for p in link_mark.iterdir()] == ["REHEARSAL"]

    # REHEARSAL is a directory
    dir_mark = tmp_path / "dir_mark"
    (dir_mark / "REHEARSAL").mkdir(parents=True)
    assert (
        rehearse.main(
            [
                "run",
                "--base",
                str(dir_mark),
                "--name",
                "n3",
                "pull",
                "--record",
                str(rec_path),
                "--symbol",
                "BTCUSDT",
                "--min-free-bytes",
                "0",
            ]
        )
        == 2
    )
    assert [p.name for p in dir_mark.iterdir()] == ["REHEARSAL"]

    # Symlink checks for top-level folders, scratch/<COIN>, and data/<COIN>
    link_cases = [
        ("data",),
        ("out",),
        ("books",),
        ("scratch", "BTCUSDT"),
        ("runs",),
        ("data", "BTCUSDT"),
    ]
    for idx, rel in enumerate(link_cases):
        base = _make_base(tmp_path / f"link_case_{idx}")
        target = tmp_path / f"target_{idx}"
        target.mkdir()
        link_path = base.joinpath(*rel)
        link_path.parent.mkdir(parents=True, exist_ok=True)
        link_path.symlink_to(target)
        rc = rehearse.main(
            [
                "run",
                "--base",
                str(base),
                "--name",
                f"linkrun{idx}",
                "pull",
                "--record",
                str(rec_path),
                "--symbol",
                "BTCUSDT",
                "--min-free-bytes",
                "0",
            ]
        )
        assert rc == 2
        assert list(target.iterdir()) == []

    # Invalid --name and --figures-name, and abbreviated flags
    ok_base = _make_base(tmp_path / "ok_base")
    for bad_name in ("", "-bad", "../evil", "a/b", "a" * 65):
        assert (
            rehearse.main(
                [
                    "run",
                    "--base",
                    str(ok_base),
                    "--name",
                    bad_name,
                    "pull",
                    "--record",
                    str(rec_path),
                    "--symbol",
                    "BTCUSDT",
                    "--min-free-bytes",
                    "0",
                ]
            )
            == 2
        )
    assert rehearse.main(["run", "--bas", str(ok_base), "--name", "x", "show", "--figures-name", "y"]) == 2


def test_min_free_bytes_floor_and_zero(
    scored: _Scored,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test 7: a floor above the free space ends pull and quotes with 4 and without a request, 0 goes to the end.

    `capsys` stands in for the standard output, because both commands point it at nothing when they do not end with 0.
    """
    q_base = _copy_scored(scored, tmp_path / "q_base", monkeypatch)
    p_base = _make_base(tmp_path / "p_base")
    shutil.copytree(q_base / "archive", p_base / "archive")
    floor = str(shutil.disk_usage(tmp_path).free + 10**12)
    pull = ("pull", "--record", str(scored.rec_path), "--symbol", "BTCUSDT", "--min-free-bytes")
    quote = ("quotes", "--symbol", "BTCUSDT", "--min-free-bytes")
    for base, step in ((p_base, pull), (q_base, quote)):
        capsys.readouterr()
        assert _run(base, "no_space", *step, floor) == 4
        assert "no_space" in capsys.readouterr().err
        report = _read_report(base, "no_space")
        assert (report["exit_code"], report["requests"]) == (4, [])
        assert list((base / "scratch" / "BTCUSDT").iterdir()) == []
        assert _run(base, "with_space", *step, "0") == 0
        assert _read_report(base, "with_space")["requests"]


def test_foreign_address_and_missing_quote_day(
    scored: _Scored,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test 8: foreign address stops immediately with report and exit 70; 404 quote day is missing."""
    base = _copy_scored(scored, tmp_path / "base", monkeypatch)
    rec_path = scored.rec_path

    # Foreign address unit checks on _LocalOpener
    reqs: list[list[Any]] = []
    opener = rehearse._LocalOpener(base / "archive", reqs, bytes_per_second=None)
    for bad_url in (
        f"{fillrun.OBJECT_BASE}/data/../secret.zip",
        f"{fillrun.OBJECT_BASE}/data/%2e%2e/secret.zip",
        f"{fillrun.OBJECT_BASE}/data/x.zip?a=1",
    ):
        with pytest.raises(rehearse._ForeignAddress):
            opener.open(bad_url)
    assert len(reqs) == 3

    # Foreign address during pull on a fresh base (so month 0 is requested) via download_file override
    f_base = _make_base(tmp_path / "foreign_base")
    real_dl = fillrun.download_file
    foreign_base = "https://evil.example"

    def _foreign_dl(*args: Any, **kwargs: Any) -> int:
        kwargs["object_base"] = foreign_base
        return real_dl(*args, **kwargs)

    monkeypatch.setattr(fillrun, "download_file", _foreign_dl)
    capsys.readouterr()
    rc = rehearse.main(
        [
            "run",
            "--base",
            str(f_base),
            "--name",
            "foreign_pull",
            "pull",
            "--record",
            str(rec_path),
            "--symbol",
            "BTCUSDT",
            "--min-free-bytes",
            "0",
        ]
    )
    err = capsys.readouterr().err
    assert rc == 70
    assert "STOPPED run foreign address" in err
    assert "evil.example" not in err
    rep_text = (f_base / "runs" / "foreign_pull.json").read_text(encoding="ascii")
    assert "evil.example" not in rep_text
    rep = json.loads(rep_text)
    assert rep["exit_code"] is None
    assert rep["error"] == "_ForeignAddress"
    assert len(rep["requests"]) == 1

    monkeypatch.setattr(fillrun, "download_file", real_dl)

    # 404 on day 0, present on day 1
    d1 = quotes.QUOTES_DATES[1]
    assert (
        rehearse.main(
            [
                "make-quotes",
                "--base",
                str(base),
                "--symbol",
                "BTCUSDT",
                "--first",
                d1,
                "--last",
                d1,
                "--rows",
                "4",
                "--seed",
                "68081",
            ]
        )
        == 0
    )
    assert (
        rehearse.main(
            [
                "run",
                "--base",
                str(base),
                "--name",
                "q_missing",
                "quotes",
                "--symbol",
                "BTCUSDT",
                "--min-free-bytes",
                "0",
            ]
        )
        == 0
    )
    summary = json.loads((base / "books" / "quotes-BTCUSDT.json").read_text(encoding="ascii"))
    by_date = {entry["date"]: entry for entry in summary["dates"]}
    assert by_date[quotes.QUOTES_DATES[0]]["reason"] == "missing"
    assert by_date[quotes.QUOTES_DATES[0]]["zip_sha256"] is None
    assert by_date[d1]["reason"] is None


def test_no_registered_seed_is_drawn_and_an_error_puts_everything_back(
    scored: _Scored,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 9: `score` draws with 68950 and `figures` with 68951. `_run` checks the replaced names after every step."""
    assert (fillrun.POST_SEED, fillrun.BOOT_SEED) == rehearse.REGISTERED_SEEDS == (20270401, 20270402)
    assert (rehearse.REHEARSE_POST_SEED, rehearse.REHEARSE_BOOT_SEED) == (68950, 68951)
    assert set(scored.seeds) == {68010, 68950}

    base = _copy_scored(scored, tmp_path / "base", monkeypatch)
    seen = _record_seeds(monkeypatch)
    options = ("--spec", str(scored.spec_path), "--code-commit", TEST_COMMIT)
    assert _run(base, "fig", "figures", *options) == 0
    assert set(seen) == {68951}

    def _boom(_argv: list[str]) -> int:
        assert (fillrun.POST_SEED, fillrun.BOOT_SEED) == (68950, 68951)
        raise RuntimeError("boom")

    monkeypatch.setattr(fillrun, "main", _boom)
    pull = ("pull", "--record", str(scored.rec_path), "--symbol", "BTCUSDT", "--min-free-bytes", "0")
    assert _run(base, "failed", *pull) == 1
    report = _read_report(base, "failed")
    assert (report["exit_code"], report["error"]) == (None, "RuntimeError")


def test_memory_is_reported_in_bytes_on_both_systems(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rehearse.resource, "getrusage", lambda _who: SimpleNamespace(ru_maxrss=1_234))
    monkeypatch.setattr(rehearse.sys, "platform", "linux")
    assert rehearse._maxrss_bytes() == 1_263_616
    monkeypatch.setattr(rehearse.sys, "platform", "darwin")
    assert rehearse._maxrss_bytes() == 1_234


def _csv_rows(path: Path) -> list[list[str]]:
    """The rows of a made-up zip as text, header first, read without any code of the package."""
    with zipfile.ZipFile(path) as zf:
        (info,) = zf.infolist()
        assert info.filename == f"{path.stem}.csv"
        assert info.compress_type == zipfile.ZIP_DEFLATED
        text = zf.read(info).decode("ascii")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert path.with_name(f"{path.name}.CHECKSUM").read_text(encoding="ascii").split() == [digest, path.name]
    return list(csv.reader(io.StringIO(text)))


def _plain_mid_ticks(t_ms: int) -> int:
    """The middle price of the brief in tenths, by plain arithmetic."""
    waves = ((0.02, 86_400_000), (0.003, 3_600_000), (0.0005, 600_000))
    return round(300_000 * (1 + sum(a * math.sin(2 * math.pi * (t_ms % period) / period) for a, period in waves)))


def test_made_up_rows_follow_the_written_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each row of a month of trades and of a day of quotes against the rules of the brief, in plain loops."""
    monkeypatch.setattr(rehearse, "BLOCK_ROWS", 100)
    base = _make_base(tmp_path / "base")
    plan = {"BTCUSDT": {"rows": [248, 400, *[248] * 22]}}
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="ascii")
    argv = ["make-trades", "--base", str(base), "--plan", str(tmp_path / "plan.json"), "--seed", "68091"]
    assert rehearse.main(argv) == 0
    folder = base / "archive" / "data/futures/um/monthly/aggTrades/BTCUSDT"
    header, *rows = _csv_rows(folder / "BTCUSDT-aggTrades-2023-02.zip")
    assert header == (
        "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker".split(",")
    )
    assert [int(r[0]) for r in rows] == list(range(249, 649))
    assert all(r[0] == r[3] == r[4] for r in rows)
    first, last = _utc_ms(2023, 2, 1), _utc_ms(2023, 3, 1)
    times = [int(r[5]) for r in rows]
    assert times == sorted(times) and first <= times[0] and times[-1] < last
    walks: set[int] = set()
    sides: set[str] = set()
    for i, (_id, price, qty, _f, _l, t_ms, seller) in enumerate(rows):
        burst = rows[i - i % 4]
        assert (t_ms, seller) == (burst[5], burst[6])
        assert re.fullmatch(r"\d{5}\.\d", price) and re.fullmatch(r"[0-4]\.\d{3}", qty) and qty != "0.000"
        slot = (last - first) / 100
        assert abs(int(t_ms) - first - (i // 4 + 0.5) * slot) <= slot / 2 + 1
        ticks, mid = int(price.replace(".", "")), _plain_mid_ticks(int(t_ms))
        walk = mid - 5 - ticks if seller == "true" else ticks - (mid + 5)
        assert -1 <= walk <= 4, "beyond the walk of 0 to 3 ticks and one of rounding"
        walks.add(walk)
        sides.add(seller)
    assert {0, 1, 2, 3} <= walks and sides == {"true", "false"}
    # Each block of 100 rows draws its own numbers.
    assert len({tuple(r[2] for r in rows[i : i + 100]) for i in range(0, 400, 100)}) == 4

    day = quotes.QUOTES_DATES[1]
    argv = ["make-quotes", "--base", str(base), "--symbol", "ETHUSDT", "--first", day, "--last", day, "--rows", "248"]
    assert rehearse.main([*argv, "--seed", "68092"]) == 0
    header, *rows = _csv_rows(base / "archive" / quotes.quote_key("ETHUSDT", day))
    names = "update_id,best_bid_price,best_bid_qty,best_ask_price,best_ask_qty,transaction_time,event_time"
    assert header == names.split(",")
    assert [int(r[0]) for r in rows] == list(range(1_000_000_001, 1_000_000_249))
    first = _utc_ms(2023, 5, 17)
    for _uid, bid, bid_qty, ask, ask_qty, t_ms, event_ms in rows:
        assert first <= int(t_ms) < first + 86_400_000 and int(event_ms) == int(t_ms) + 2
        assert int(ask.replace(".", "")) - int(bid.replace(".", "")) == 10
        assert abs(int(bid.replace(".", "")) + 5 - _plain_mid_ticks(int(t_ms))) <= 1
        assert float(bid_qty) > 0 and float(ask_qty) > 0


@pytest.mark.parametrize(
    "plan",
    [
        {"XXXUSDT": {"rows": [248] * 24}},
        {"BTCUSDT": {"rows": [248] * 23}},
        {"BTCUSDT": {"rows": [244, *[248] * 23]}},
        {"BTCUSDT": {"rows": [250, *[248] * 23]}},
        {"BTCUSDT": {"rows": [248.0, *[248] * 23]}},
        {"BTCUSDT": {"rows": [248] * 24, "unordered": ["2025-01"]}},
        {"BTCUSDT": {"rows": [248] * 24, "other": 1}},
        [],
    ],
)
def test_a_wrong_plan_is_refused_before_anything_is_written(tmp_path: Path, plan: Any) -> None:
    base = _make_base(tmp_path / "base")
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="ascii")
    argv = ["make-trades", "--base", str(base), "--plan", str(tmp_path / "plan.json"), "--seed", "68093"]
    assert rehearse.main(argv) == 2
    assert [p.name for p in base.iterdir()] == ["REHEARSAL"]


def test_wrong_days_rows_and_registered_seeds_are_refused(tmp_path: Path) -> None:
    base = _make_base(tmp_path / "base")
    (tmp_path / "plan.json").write_text(json.dumps(_small_plan()), encoding="ascii")
    good = {"--symbol": "BTCUSDT", "--first": "2023-05-16", "--last": "2023-05-16", "--rows": "4", "--seed": "68094"}
    wrong = [
        ("--symbol", "XXXUSDT"),
        ("--first", "2023-05-15"),
        ("--last", "2024-03-31"),
        ("--first", "2023-05-17"),
        ("--rows", "6"),
        ("--rows", "0"),
        ("--seed", "20270401"),
        ("--seed", "20270402"),
    ]
    for key, value in wrong:
        options = [part for item in {**good, key: value}.items() for part in item]
        assert rehearse.main(["make-quotes", "--base", str(base), *options]) == 2, (key, value)
    for seed in ("20270401", "20270402"):
        argv = ["make-trades", "--base", str(base), "--plan", str(tmp_path / "plan.json"), "--seed", seed]
        assert rehearse.main(argv) == 2
    assert not list(base.rglob("*.zip"))


def test_a_name_that_was_used_is_refused_before_the_command_starts(
    scored: _Scored, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _copy_scored(scored, tmp_path / "base", monkeypatch)
    monkeypatch.setattr(fillrun, "main", lambda _argv: pytest.fail("the command was started"))
    options = ("--spec", str(scored.spec_path), "--code-commit", TEST_COMMIT)
    before = (base / "runs" / "score.json").read_bytes()
    assert _run(base, "score", "figures", *options) == 2
    assert (base / "runs" / "score.json").read_bytes() == before
    (base / "runs" / "left.out").write_text("old", encoding="ascii")
    assert _run(base, "left", "figures", *options) == 2
    assert not (base / "runs" / "left.json").exists()

    # A step that does not end with 0 leaves its report and no `.out` file.
    monkeypatch.setattr(fillrun, "main", lambda _argv: 2)
    assert _run(base, "ended_with_2", "figures", *options) == 2
    assert _read_report(base, "ended_with_2")["exit_code"] == 2
    assert not (base / "runs" / "ended_with_2.out").exists()


@pytest.mark.parametrize("place", ["data/pull-BTCUSDT.jsonl", "data/.pull-BTCUSDT.lock", "scratch/x", "report/y"])
def test_a_link_below_the_folders_of_the_commands_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    rec_path, _spec_path, _rec_sha, _spec_sha = _write_inputs(tmp_path / "inputs", monkeypatch)
    base = _make_base(tmp_path / "base")
    outside = tmp_path / "outside"
    outside.write_bytes(b"of the real run")
    (base / place).parent.mkdir(parents=True, exist_ok=True)
    (base / place).symlink_to(outside)
    options = ("--record", str(rec_path), "--symbol", "BTCUSDT", "--min-free-bytes", "0")
    assert _run(base, "linked", "pull", *options) == 2
    assert outside.read_bytes() == b"of the real run"
    assert not (base / "runs" / "linked.json").exists()


def test_a_sigint_after_the_command_does_not_lose_the_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec_path, _spec_path, _rec_sha, _spec_sha = _write_inputs(tmp_path / "inputs", monkeypatch)
    base = _make_base(tmp_path / "base")
    before = signal.getsignal(signal.SIGINT)
    monkeypatch.setattr(fillrun, "main", lambda _argv: 0)
    real_read = rehearse._read_cgroup_text

    def _interrupted() -> dict[str, str | None]:
        os.kill(os.getpid(), signal.SIGINT)
        return real_read()

    monkeypatch.setattr(rehearse, "_read_cgroup_text", _interrupted)
    options = ("--record", str(rec_path), "--symbol", "BTCUSDT", "--min-free-bytes", "0")
    assert _run(base, "late", "pull", *options) == 0
    assert _read_report(base, "late")["exit_code"] == 0
    assert signal.getsignal(signal.SIGINT) is before


def test_no_measurement_module_names_rehearse() -> None:
    """Test 10: no module in horizon/st1/ except rehearse.py names rehearse."""
    st1_dir = Path(rehearse.__file__).parent
    for py_file in sorted(st1_dir.glob("*.py")):
        if py_file.name == "rehearse.py":
            continue
        assert "rehearse" not in py_file.read_text(encoding="utf-8"), py_file.name
