"""Tests for horizon.st1.fillrun: record loading, keys, pull/take-over, score, figures, and withholding."""

import errno
import functools
import hashlib
import http.client
import inspect
import io
import json
import os
import platform
import stat
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.st1 import aggtrades, fillfigures, fillorders, fillrun
from horizon.st1.aggtrades import (
    CSV_COLUMNS,
    DESIGN_END_MS,
    DESIGN_FIRST_MS,
    ChecksumError,
    FormatError,
    RefusedPeriod,
    reduce_zip,
)
from horizon.st1.coinlist import RETRY_WAITS_S, _NoRedirect
from horizon.st1.fillfigures import BOOT_SEED, measure
from horizon.st1.fillorders import (
    _ORDERS_SCHEMA,
    HOUR_MS,
    POST_SEED,
    CoinOrders,
    CoverageError,
    LongestInterval,
    RtDiffDistribution,
    StreamSummary,
    posting_times,
)
from horizon.st1.fillrun import (
    EXPECTED_RECORD_SHA256,
    EXPECTED_REGISTRATION_SHA256,
    SPEC_SHA256,
    RefusalError,
    allowed_keys,
    daily_keys,
    download_file,
    load_coins,
    main,
    read_jsonl_log,
    run_figures,
    run_pull,
    run_score,
    take_lock,
    take_over,
)

SYMBOLS_10 = tuple(f"COIN{chr(ord('A') + i)}USDT" for i in range(10))
TEST_COMMIT = "a" * 40
TEST_REG_SHA = "b" * 64
SPEC_LINES = (
    "# Small spec",
    "",
    "## 12. Before",
    "not a limit",
    "## 13. Known limits, printed with the result",
    "",
    "- first limit",
    "  its second line",
    "",
    "- second limit",
    "## 14. After",
    "not a limit either",
)
KNOWN_LIMITS = ["- first limit", "  its second line", "- second limit"]
FIXED_NOW = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)
REST_WINDOWS_S = (10, 60, 300)
MARK_MINUTES = (1, 5, 15, 60)
MONTH_STARTS_MS = tuple(
    int(datetime(y, m, 1, tzinfo=UTC).timestamp() * 1000) for y in (2023, 2024) for m in range(1, 13)
) + (DESIGN_END_MS,)


@pytest.fixture(autouse=True)
def _no_registered_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test draws with the registered seeds, also not through `main`."""
    monkeypatch.setattr(fillrun, "POST_SEED", 68_001)
    monkeypatch.setattr(fillrun, "BOOT_SEED", 68_002)


class _RegisteredSeedDrawn(BaseException):
    """Not an `Exception`, so no error handling in `main` can swallow it."""


@pytest.fixture(autouse=True)
def _no_draw_with_a_registered_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    real = np.random.default_rng

    def _guarded(seed: Any = None, *args: Any, **kwargs: Any) -> Any:
        first = seed[0] if isinstance(seed, (list, tuple)) and seed else seed
        if isinstance(first, (int, np.integer)) and int(first) in (20270401, 20270402):
            raise _RegisteredSeedDrawn
        return real(seed, *args, **kwargs)

    monkeypatch.setattr(np.random, "default_rng", _guarded)


def _swap_boot_seed(monkeypatch: pytest.MonkeyPatch, seed: int) -> None:
    def _measure(coins: Any, **kwargs: Any) -> Any:
        return fillfigures.measure(coins, **{**kwargs, "boot_seed": seed})

    monkeypatch.setattr(fillrun, "measure", _measure)


def _write_test_spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A small spec file of the test's own, with the expected hash replaced."""
    path = tmp_path / "spec.md"
    raw = "\n".join(SPEC_LINES).encode("ascii") + b"\n"
    path.write_bytes(raw)
    monkeypatch.setattr(fillrun, "SPEC_SHA256", hashlib.sha256(raw).hexdigest())
    return path


def _write_test_record(
    path: Path,
    *,
    symbols: list[str] | tuple[str, ...] = SYMBOLS_10,
    reg_sha: str = TEST_REG_SHA,
) -> tuple[Path, str]:
    payload = {
        "step_version": 1,
        "symbols": list(symbols),
        "skipped": [],
        "candidates": len(symbols),
        "left_out_rule_3": 0,
        "universe_digest": "0" * 64,
        "files": [],
        "requests": {"started": FIXED_NOW.isoformat(), "ended": FIXED_NOW.isoformat(), "retries": 0},
        "code": {
            "commit": TEST_COMMIT,
            "module_sha256": "c" * 64,
            "registration_sha256": reg_sha,
        },
    }
    raw = (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


class _FakeResponse:
    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        fail_after_bytes: int | None = None,
        fail_exc: BaseException | None = None,
    ) -> None:
        self._body = body
        self.status = status
        self.headers = dict(headers) if headers is not None else {"Content-Length": str(len(body))}
        self._pos = 0
        self._fail_after = fail_after_bytes
        self._fail_exc = fail_exc
        self.closed = False

    def read(self, amt: int = -1) -> bytes:
        if self._fail_after is not None and self._pos >= self._fail_after:
            assert self._fail_exc is not None
            raise self._fail_exc
        if self._pos >= len(self._body):
            return b""
        end = len(self._body) if amt < 0 else min(len(self._body), self._pos + amt)
        if self._fail_after is not None and end > self._fail_after:
            end = self._fail_after
        chunk = self._body[self._pos : end]
        self._pos = end
        return chunk

    def close(self) -> None:
        self.closed = True


class _ScriptedOpener:
    """In-memory fake urllib opener recording requests and executing scripted responses."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = dict(objects)
        self.scripts: dict[str, list[Any]] = {}
        self.calls: list[str] = []
        self.headers_seen: list[dict[str, str]] = []

    def __call__(self, req: urllib.request.Request, timeout: float = 60.0) -> Any:
        assert req.get_method() == "GET"
        hdrs = {k.lower(): v for k, v in req.header_items()}
        assert hdrs == {"user-agent": "curl"}
        self.headers_seen.append(hdrs)
        key = req.full_url.split("://", 1)[1].split("/", 1)[1]
        self.calls.append(key)

        queue = self.scripts.get(key)
        if queue:
            action = queue.pop(0)
            if callable(action):
                return action(req)
            if isinstance(action, BaseException):
                raise action
            return action

        if key not in self.objects:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), None)
        return _FakeResponse(self.objects[key])


def _make_aggtrades_zip(
    symbol: str,
    period: str,
    rows: list[tuple[int, int, float, float, bool]],
) -> tuple[bytes, bytes]:
    lines = [",".join(CSV_COLUMNS)]
    for idx, (aid, t_ms, price, qty, maker) in enumerate(rows):
        lines.append(f"{aid},{price:.4f},{qty:.4f},{1000 + idx},{1000 + idx},{t_ms},{'true' if maker else 'false'}")
    csv_bytes = ("\n".join(lines) + "\n").encode("ascii")
    buf = io.BytesIO()
    zip_name = f"{symbol}-aggTrades-{period}.zip"
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{symbol}-aggTrades-{period}.csv", csv_bytes)
    zip_bytes = buf.getvalue()
    sha = hashlib.sha256(zip_bytes).hexdigest()
    csum_bytes = f"{sha}  {zip_name}\n".encode("ascii")
    return zip_bytes, csum_bytes


def _build_symbol_archive_objects(
    symbol: str,
    *,
    unordered_month: str | None = None,
) -> dict[str, bytes]:
    objects: dict[str, bytes] = {}
    agg_id = 1
    for m_idx in range(24):
        year = 2023 + m_idx // 12
        month = (m_idx % 12) + 1
        ym = f"{year:04d}-{month:02d}"
        m_start = MONTH_STARTS_MS[m_idx]
        m_key = f"data/futures/um/monthly/aggTrades/{symbol}/{symbol}-aggTrades-{ym}.zip"

        if ym == unordered_month:
            # 4 rows out of agg_id order (id decreases) -> triggers UnorderedInput when sort_limit_rows=2.
            u_rows = [
                (agg_id + 10, m_start + 1_000, 100.0, 1.0, True),
                (agg_id + 12, m_start + 2_000, 101.0, 1.0, False),
                (agg_id + 11, m_start + 3_000, 100.0, 1.0, True),
                (agg_id + 13, m_start + 4_000, 101.0, 1.0, False),
            ]
            zb, cb = _make_aggtrades_zip(symbol, ym, u_rows)
            objects[m_key] = zb
            objects[f"{m_key}.CHECKSUM"] = cb
            agg_id += 20

            d_keys = daily_keys(symbol, year, month)
            for d_idx, d_key in enumerate(d_keys):
                day_str = f"{ym}-{d_idx + 1:02d}"
                d_start = m_start + d_idx * 86_400_000
                d_rows = [
                    (agg_id, d_start + 1_000, 100.0, 1.0, True),
                    (agg_id + 1, d_start + 2_000, 101.0, 1.0, False),
                ]
                agg_id += 2
                dzb, dcb = _make_aggtrades_zip(symbol, day_str, d_rows)
                objects[d_key] = dzb
                objects[f"{d_key}.CHECKSUM"] = dcb
        else:
            m_rows = [
                (agg_id, m_start + 1_000, 100.0, 1.0, True),
                (agg_id + 1, m_start + 2_000, 101.0, 1.0, False),
            ]
            agg_id += 2
            zb, cb = _make_aggtrades_zip(symbol, ym, m_rows)
            objects[m_key] = zb
            objects[f"{m_key}.CHECKSUM"] = cb
    return objects


# --- Test 1: load_coins ---


def test_load_coins_validation(tmp_path: Path) -> None:
    assert EXPECTED_RECORD_SHA256 == "71f3fb8c55e43bf2122d15ba3bd009b94cd268cf3a38be41c4f6bb78ac4ac33b"
    assert EXPECTED_REGISTRATION_SHA256 == "1f20ca54772a9b8fd1fd003bf71cf2f3f6dbad65d5fddca8371d418002c2c00f"
    assert SPEC_SHA256 == "dfbde1900f9309727130fd7666360aad82258b50521cc2fa403bbeb4e9f3ecf6"

    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    loaded = load_coins(rec_path, expected_record_sha256=rec_sha, expected_registration_sha256=TEST_REG_SHA)
    assert loaded == SYMBOLS_10

    # Default expected hashes refuse a test record that doesn't match the signed record sha256.
    with pytest.raises(RefusalError) as refused:
        load_coins(rec_path)
    assert refused.value.rule == "record_hash_mismatch"

    # One changed byte.
    raw = bytearray(rec_path.read_bytes())
    raw[-3] ^= 1
    bad_byte_path = tmp_path / "record_changed.json"
    bad_byte_path.write_bytes(bytes(raw))
    with pytest.raises(RefusalError) as refused:
        load_coins(bad_byte_path, expected_record_sha256=rec_sha, expected_registration_sha256=TEST_REG_SHA)
    assert refused.value.rule == "record_hash_mismatch"

    # Another registration.
    reg_path, reg_sha = _write_test_record(tmp_path / "record_reg.json", reg_sha="d" * 64)
    with pytest.raises(RefusalError) as refused:
        load_coins(reg_path, expected_record_sha256=reg_sha, expected_registration_sha256=TEST_REG_SHA)
    assert refused.value.rule == "registration_mismatch"

    # Nine names.
    nine_path, nine_sha = _write_test_record(tmp_path / "record_nine.json", symbols=SYMBOLS_10[:9])
    with pytest.raises(RefusalError) as refused:
        load_coins(nine_path, expected_record_sha256=nine_sha, expected_registration_sha256=TEST_REG_SHA)
    assert refused.value.rule == "bad_symbols"

    # Names out of order.
    swapped = list(SYMBOLS_10)
    swapped[1], swapped[2] = swapped[2], swapped[1]
    ooo_path, ooo_sha = _write_test_record(tmp_path / "record_ooo.json", symbols=swapped)
    with pytest.raises(RefusalError) as refused:
        load_coins(ooo_path, expected_record_sha256=ooo_sha, expected_registration_sha256=TEST_REG_SHA)
    assert refused.value.rule == "symbols_not_rising"


# --- Test 2: Keys ---


def test_keys_and_disallowed_key_refused_before_opener(tmp_path: Path) -> None:
    sym = "BTCUSDT"
    m_keys = allowed_keys(sym)
    assert len(m_keys) == 24
    assert m_keys[0] == "data/futures/um/monthly/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2023-01.zip"
    assert m_keys[-1] == "data/futures/um/monthly/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2024-12.zip"
    assert all("2023-" in k or "2024-" in k for k in m_keys)

    feb_2024 = daily_keys(sym, 2024, 2)
    assert len(feb_2024) == 29
    assert feb_2024[0] == "data/futures/um/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2024-02-01.zip"
    assert feb_2024[-1] == "data/futures/um/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2024-02-29.zip"

    for bad_y, bad_m in ((2022, 12), (2025, 1), (2023, 0), (2024, 13)):
        with pytest.raises(RefusalError) as refused:
            daily_keys(sym, bad_y, bad_m)
        assert refused.value.rule == "bad_period"

    called = False

    def fail_if_called(req: urllib.request.Request, timeout: float = 60.0) -> Any:
        nonlocal called
        called = True
        raise AssertionError("opener must not be called for disallowed key")

    allowed = frozenset(m_keys)
    for bad_key in (
        "data/futures/um/monthly/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2022-12.zip",
        "data/futures/um/monthly/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2025-01.zip",
        "data/futures/um/monthly/aggTrades/ETHUSDT/ETHUSDT-aggTrades-2023-01.zip",
        feb_2024[0],
    ):
        with pytest.raises(RefusalError) as refused:
            download_file(bad_key, tmp_path / "x.zip", allowed=allowed, opener=fail_if_called)
        assert refused.value.rule == "disallowed_key"
    assert called is False


# --- Test 3: pull happy path, resume, and UnorderedInput daily fallback ---


def test_pull_24_months_resume_and_unordered_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)

    sym = SYMBOLS_10[0]
    objects = _build_symbol_archive_objects(sym, unordered_month="2023-02")
    opener = _ScriptedOpener(objects)

    data_dir = tmp_path / "data"
    scratch_dir = tmp_path / "scratch"
    data_dir.mkdir()
    scratch_dir.mkdir()

    # Cut off mid-run after 3 months (on 2023-04 zip): 4 cuts in a row -> exit 5.
    m4_key = f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-04.zip"
    opener.scripts[m4_key] = [urllib.error.URLError("cut")] * 4

    sleeps: list[float] = []
    out1, err1 = io.StringIO(), io.StringIO()
    rc1 = run_pull(
        record_path=rec_path,
        data_dir=data_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=1024,
        symbol=sym,
        opener=opener,
        sleep=sleeps.append,
        clock=lambda: FIXED_NOW,
        free_bytes_fn=lambda _p: 10_000_000,
        sort_limit_rows=2,
        stdout=out1,
        stderr=err1,
    )
    assert rc1 == 5
    assert sleeps == list(RETRY_WAITS_S)
    assert list(scratch_dir.iterdir()) == []
    assert not (data_dir / f"refused-{sym}.json").exists()

    # Check that 2023-02 became daily files (28 days) and 2023-04 did not finish.
    assert (data_dir / sym / f"{sym}-aggTrades-2023-01.parquet").is_file()
    assert not (data_dir / sym / f"{sym}-aggTrades-2023-02.parquet").exists()
    assert (data_dir / sym / f"{sym}-aggTrades-2023-02-28.parquet").is_file()
    assert (data_dir / sym / f"{sym}-aggTrades-2023-03.parquet").is_file()

    # Second run resumes from 2023-04 and finishes all 24 months without re-requesting 2023-01..2023-03.
    opener.calls.clear()
    out2, err2 = io.StringIO(), io.StringIO()
    rc2 = run_pull(
        record_path=rec_path,
        data_dir=data_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=1024,
        symbol=sym,
        opener=opener,
        sleep=sleeps.append,
        clock=lambda: FIXED_NOW,
        free_bytes_fn=lambda _p: 10_000_000,
        sort_limit_rows=2,
        stdout=out2,
        stderr=err2,
    )
    assert rc2 == 0
    assert err2.getvalue() == ""
    assert list(scratch_dir.iterdir()) == []
    assert not any("2023-01" in c or "2023-02" in c or "2023-03" in c for c in opener.calls)
    assert "taken_over 2023-01 monthly" in out2.getvalue()
    assert "taken_over 2023-02 daily" in out2.getvalue()
    assert "starts=2 retries=3" in out2.getvalue().splitlines()[-1]

    # Third run requests nothing at all.
    opener.calls.clear()
    out3, err3 = io.StringIO(), io.StringIO()
    rc3 = run_pull(
        record_path=rec_path,
        data_dir=data_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=1024,
        symbol=sym,
        opener=opener,
        sleep=sleeps.append,
        clock=lambda: FIXED_NOW,
        free_bytes_fn=lambda _p: 10_000_000,
        sort_limit_rows=2,
        stdout=out3,
        stderr=err3,
    )
    assert rc3 == 0
    assert opener.calls == []

    # Cut in the middle of daily files for an unordered month: resumes at first missing day, never re-asks monthly.
    sym2 = SYMBOLS_10[1]
    objects2 = _build_symbol_archive_objects(sym2, unordered_month="2023-02")
    opener2 = _ScriptedOpener(objects2)
    d5_key = f"data/futures/um/daily/aggTrades/{sym2}/{sym2}-aggTrades-2023-02-05.zip"
    opener2.scripts[d5_key] = [urllib.error.URLError("reset")] * 4
    rc_d1 = run_pull(
        record_path=rec_path,
        data_dir=data_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=1024,
        symbol=sym2,
        opener=opener2,
        sleep=[].append,
        clock=lambda: FIXED_NOW,
        free_bytes_fn=lambda _p: 10_000_000,
        sort_limit_rows=2,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_d1 == 5
    assert (data_dir / sym2 / f"{sym2}-aggTrades-2023-02-04.parquet").is_file()
    assert not (data_dir / sym2 / f"{sym2}-aggTrades-2023-02-05.parquet").exists()

    opener2.calls.clear()
    rc_d2 = run_pull(
        record_path=rec_path,
        data_dir=data_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=1024,
        symbol=sym2,
        opener=opener2,
        sleep=[].append,
        clock=lambda: FIXED_NOW,
        free_bytes_fn=lambda _p: 10_000_000,
        sort_limit_rows=2,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_d2 == 0
    m2_key = f"data/futures/um/monthly/aggTrades/{sym2}/{sym2}-aggTrades-2023-02.zip"
    assert m2_key not in opener2.calls
    assert f"data/futures/um/daily/aggTrades/{sym2}/{sym2}-aggTrades-2023-02-04.zip" not in opener2.calls
    assert opener2.calls[0] == d5_key


# --- Test 4 & 5: Cuts, retries/waits (10, 30, 90), refusals, space, foreign scratch ---


def test_cuts_waits_refusals_space_and_scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)

    sym = SYMBOLS_10[0]
    m1_key = f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-01.zip"
    m2_key = f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-02.zip"
    m3_key = f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-03.zip"

    objects = _build_symbol_archive_objects(sym)
    opener = _ScriptedOpener(objects)

    # Cuts on m1: short body, broken connection, 503, then good body without Content-Length!
    opener.scripts[m1_key] = [
        _FakeResponse(objects[m1_key][:-2], headers={"Content-Length": str(len(objects[m1_key]))}),
        _FakeResponse(
            objects[m1_key],
            fail_after_bytes=5,
            fail_exc=http.client.IncompleteRead(b"partial"),
        ),
        urllib.error.HTTPError(f"https://x/{m1_key}", 503, "Unavailable", Message(), None),
        _FakeResponse(objects[m1_key], headers={}),  # no stated Content-Length -> accepted!
    ]
    # Cut on m2 with 404/500? Use 4 cuts in a row on m2 to verify waits (10, 30, 90) and exit 5.
    opener.scripts[m2_key] = [TimeoutError("timed out")] * 4

    data_dir = tmp_path / "data"
    scratch_dir = tmp_path / "scratch"
    data_dir.mkdir()
    scratch_dir.mkdir()

    sleeps: list[float] = []
    rc = run_pull(
        record_path=rec_path,
        data_dir=data_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=1024,
        symbol=sym,
        opener=opener,
        sleep=sleeps.append,
        clock=lambda: FIXED_NOW,
        free_bytes_fn=lambda _p: 10_000_000,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc == 5
    # Test 5: waits are 10, 30, 90 for m1 (3 retries) and 10, 30, 90 for m2 (3 retries).
    assert sleeps == [10, 30, 90, 10, 30, 90]
    assert not (data_dir / f"refused-{sym}.json").exists()
    assert (data_dir / sym / f"{sym}-aggTrades-2023-01.parquet").is_file()

    # Low free space on resume -> exit 4, no refusal file.
    rc_space = run_pull(
        record_path=rec_path,
        data_dir=data_dir,
        scratch_dir=scratch_dir,
        min_free_bytes=5_000_000,
        symbol=sym,
        opener=opener,
        sleep=[].append,
        clock=lambda: FIXED_NOW,
        free_bytes_fn=lambda _p: 4_999_999,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_space == 4
    assert not (data_dir / f"refused-{sym}.json").exists()

    # Foreign files in scratch (including look-alike invalid date and another coin) -> exit 2, left untouched.
    for foreign_name in (
        "notes.txt",
        f"{sym}-aggTrades-2023-02-30.zip",
        f"{sym}-aggTrades-2022-12.zip",
        f"{SYMBOLS_10[1]}-aggTrades-2023-01.zip",
    ):
        f_dir = tmp_path / f"scratch_{hash(foreign_name)}"
        f_dir.mkdir()
        (f_dir / foreign_name).write_bytes(b"keep")
        rc_for = run_pull(
            record_path=rec_path,
            data_dir=data_dir,
            scratch_dir=f_dir,
            min_free_bytes=100,
            symbol=sym,
            opener=opener,
            sleep=[].append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            stdout=io.StringIO(),
            stderr=(err_for := io.StringIO()),
        )
        assert rc_for == 2
        assert f"foreign_scratch_file: {foreign_name}" in err_for.getvalue()
        assert (f_dir / foreign_name).read_bytes() == b"keep"

    # All refusal cases, each asked once only, leaving refused-<SYMBOL>.json, and subsequent start asks nothing.
    refusal_cases: list[tuple[str, dict[str, list[Any]]]] = [
        ("zip_404", {m1_key: [urllib.error.HTTPError(f"https://x/{m1_key}", 404, "NF", Message(), None)]}),
        (
            "csum_404",
            {
                f"{m1_key}.CHECKSUM": [
                    urllib.error.HTTPError(f"https://x/{m1_key}.CHECKSUM", 404, "NF", Message(), None)
                ]
            },
        ),
        ("http_403", {m1_key: [urllib.error.HTTPError(f"https://x/{m1_key}", 403, "Forbidden", Message(), None)]}),
        ("http_418", {m1_key: [urllib.error.HTTPError(f"https://x/{m1_key}", 418, "Teapot", Message(), None)]}),
        ("http_429", {m1_key: [urllib.error.HTTPError(f"https://x/{m1_key}", 429, "Slow", Message(), None)]}),
        ("redirect_err", {m1_key: [urllib.error.HTTPError(f"https://x/{m1_key}", 302, "Found", Message(), None)]}),
        ("redirect_status", {m1_key: [_FakeResponse(b"", status=302)]}),
        (
            "wrong_csum_stated_len",
            {f"{m1_key}.CHECKSUM": [_FakeResponse(f"{'0' * 64}  {sym}-aggTrades-2023-01.zip\n".encode("ascii"))]},
        ),
        (
            "wrong_csum_no_len",
            {
                m1_key: [_FakeResponse(objects[m1_key], headers={})],
                f"{m1_key}.CHECKSUM": [
                    _FakeResponse(f"{'0' * 64}  {sym}-aggTrades-2023-01.zip\n".encode("ascii"), headers={})
                ],
            },
        ),
        (
            "body_longer",
            {
                m1_key: [
                    _FakeResponse(
                        objects[m1_key] + b"extra",
                        headers={"Content-Length": str(len(objects[m1_key]))},
                    )
                ]
            },
        ),
    ]

    expected_rules = {
        "zip_404": "not_found",
        "csum_404": "not_found",
        "http_403": "http_403",
        "http_418": "http_418",
        "http_429": "http_429",
        "redirect_err": "http_302",
        "redirect_status": "http_302",
        "wrong_csum_stated_len": "reduce_ChecksumError",
        "wrong_csum_no_len": "reduce_ChecksumError",
        "body_longer": "body_too_long",
    }
    for case_idx, (label, script) in enumerate(refusal_cases):
        case_data = tmp_path / f"ref_data_{case_idx}"
        case_scratch = tmp_path / f"ref_scratch_{case_idx}"
        case_data.mkdir()
        case_scratch.mkdir()
        case_opener = _ScriptedOpener(objects)
        case_opener.scripts.update(script)
        case_sleeps: list[float] = []
        rc_ref = run_pull(
            record_path=rec_path,
            data_dir=case_data,
            scratch_dir=case_scratch,
            min_free_bytes=100,
            symbol=sym,
            opener=case_opener,
            sleep=case_sleeps.append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        assert rc_ref == 2
        assert case_sleeps == []
        assert case_opener.calls.count(m1_key) == 1
        assert list(case_scratch.iterdir()) == []
        ref_file = case_data / f"refused-{sym}.json"
        assert ref_file.is_file()
        ref_obj = json.loads(ref_file.read_text(encoding="utf-8"))
        assert {"file_name", "rule", "time"} <= set(ref_obj.keys())
        assert ref_obj["rule"] == expected_rules[label]

        # Subsequent start asks for nothing.
        case_opener.calls.clear()
        rc_again = run_pull(
            record_path=rec_path,
            data_dir=case_data,
            scratch_dir=case_scratch,
            min_free_bytes=100,
            symbol=sym,
            opener=case_opener,
            sleep=case_sleeps.append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            stdout=io.StringIO(),
            stderr=(err_again := io.StringIO()),
        )
        assert rc_again == 2
        assert "refusal_file_exists" in err_again.getvalue()
        assert case_opener.calls == []

    # Also verify m3_key was never even reached during the space/refusal tests.
    assert m3_key not in opener.calls


# --- Test 4b: Pull log counts and crash-truncated lines ---


def test_pull_log_starts_retries_and_truncated_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)

    sym = SYMBOLS_10[0]
    objects = _build_symbol_archive_objects(sym)
    data_dir = tmp_path / "data"
    scratch_dir = tmp_path / "scratch"
    data_dir.mkdir()
    scratch_dir.mkdir()

    # Start 1: 1 retry on m1, then 4 cuts on m2 -> exit 5.
    opener1 = _ScriptedOpener(objects)
    m1_key = f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-01.zip"
    m2_key = f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-02.zip"
    m3_key = f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-03.zip"
    opener1.scripts[m1_key] = [urllib.error.URLError("cut1")]
    opener1.scripts[m2_key] = [urllib.error.URLError("cut2")] * 4
    assert (
        run_pull(
            record_path=rec_path,
            data_dir=data_dir,
            scratch_dir=scratch_dir,
            min_free_bytes=100,
            symbol=sym,
            opener=opener1,
            sleep=[].append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 5
    )

    # Start 2: 2 retries on m2, then 4 cuts on m3 -> exit 5.
    opener2 = _ScriptedOpener(objects)
    opener2.scripts[m2_key] = [urllib.error.URLError("cut3")] * 2
    opener2.scripts[m3_key] = [urllib.error.URLError("cut4")] * 4
    assert (
        run_pull(
            record_path=rec_path,
            data_dir=data_dir,
            scratch_dir=scratch_dir,
            min_free_bytes=100,
            symbol=sym,
            opener=opener2,
            sleep=[].append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 5
    )

    # Simulate a crash cutting off the last line without a trailing '\n'.
    log_path = data_dir / f"pull-{sym}.jsonl"
    raw_log = log_path.read_bytes()
    cut_log = raw_log + b'{"event": "finis'
    log_path.write_bytes(cut_log)

    pre_state = read_jsonl_log(log_path)
    assert pre_state.truncated_lines == 1
    assert pre_state.starts == 2
    assert len(pre_state.retries) == 1 + 3 + 2 + 3

    # Start 3 finishes the remaining 22 months cleanly.
    opener3 = _ScriptedOpener(objects)
    out3 = io.StringIO()
    assert (
        run_pull(
            record_path=rec_path,
            data_dir=data_dir,
            scratch_dir=scratch_dir,
            min_free_bytes=100,
            symbol=sym,
            opener=opener3,
            sleep=[].append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            stdout=out3,
            stderr=io.StringIO(),
        )
        == 0
    )

    post_state = read_jsonl_log(log_path, allow_truncated_tail=False)
    assert post_state.truncated_lines == 1
    assert post_state.starts == 3
    assert len(post_state.retries) == 9
    assert len(post_state.finished) == 24
    assert "starts=3 retries=9" in out3.getvalue().splitlines()[-1]

    # A broken line in the middle (without repair marker) is refused.
    bad_mid_log = tmp_path / "bad_mid.jsonl"
    bad_mid_log.write_bytes(
        b'{"event": "start", "symbol": "COIN0USDT"}\n{broken_json\n{"event": "stop", "kind": "done"}\n'
    )
    with pytest.raises(RefusalError) as refused:
        read_jsonl_log(bad_mid_log)
    assert refused.value.rule == "corrupt_log"


# --- Test 4c: Crashes at every point of one month ---


def test_crash_recovery_at_every_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)

    sym = SYMBOLS_10[0]
    objects = _build_symbol_archive_objects(sym, unordered_month="2023-02")
    m1_zip_bytes = objects[f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-01.zip"]
    m1_csum_bytes = objects[f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-01.zip.CHECKSUM"]

    def _fresh_dirs(tag: str) -> tuple[Path, Path]:
        d = tmp_path / f"c_data_{tag}"
        s = tmp_path / f"c_scratch_{tag}"
        d.mkdir()
        s.mkdir()
        (d / sym).mkdir()
        return d, s

    def _run_ok(d: Path, s: Path, *, sort_limit: int = aggtrades.SORT_LIMIT_ROWS) -> _ScriptedOpener:
        op = _ScriptedOpener(objects)
        rc = run_pull(
            record_path=rec_path,
            data_dir=d,
            scratch_dir=s,
            min_free_bytes=100,
            symbol=sym,
            opener=op,
            sleep=[].append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            sort_limit_rows=sort_limit,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        assert rc == 0
        assert len(read_jsonl_log(d / f"pull-{sym}.jsonl", allow_truncated_tail=False).finished) in (24, 51)
        return op

    # 1. Crash after zip and before checksum file (zip + .CHECKSUM.part in scratch).
    d1, s1 = _fresh_dirs("zip_no_csum")
    (s1 / f"{sym}-aggTrades-2023-01.zip").write_bytes(m1_zip_bytes)
    (s1 / f"{sym}-aggTrades-2023-01.zip.CHECKSUM.part").write_bytes(b"half")
    op1 = _run_ok(d1, s1)
    assert op1.calls[0] == f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-01.zip"

    # 2. Crash during reduce_zip (.tmp files left in data dir).
    d2, s2 = _fresh_dirs("during_reduce")
    (d2 / sym / f".{sym}-aggTrades-2023-01.parquet.tmp").write_bytes(b"partial")
    (d2 / sym / f".{sym}-aggTrades-2023-01.json.tmp").write_bytes(b"partial")
    _run_ok(d2, s2)

    # 3. Crash after Parquet file and before its manifest (make Parquet by hand).
    d3, s3 = _fresh_dirs("parquet_no_manifest")
    (d3 / sym / f"{sym}-aggTrades-2023-01.parquet").write_bytes(b"stale_parquet")
    _run_ok(d3, s3)

    # 4. Crash after manifest and before the log line (both files whole, not in log).
    d4, s4 = _fresh_dirs("manifest_no_log")
    tmp_src = tmp_path / "src_4"
    tmp_src.mkdir()
    (tmp_src / f"{sym}-aggTrades-2023-01.zip").write_bytes(m1_zip_bytes)
    (tmp_src / f"{sym}-aggTrades-2023-01.zip.CHECKSUM").write_bytes(m1_csum_bytes)
    reduce_zip(tmp_src / f"{sym}-aggTrades-2023-01.zip", d4 / sym)
    op4 = _run_ok(d4, s4)
    assert f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-01.zip" in op4.calls

    # 5. Crash after UnorderedInput (month_unordered in log, 0 daily files) and between two daily files.
    d5, s5 = _fresh_dirs("unordered_crash")
    op5a = _ScriptedOpener(objects)
    d1_key = f"data/futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-2023-02-01.zip"
    op5a.scripts[d1_key] = [urllib.error.URLError("cut")] * 4
    assert (
        run_pull(
            record_path=rec_path,
            data_dir=d5,
            scratch_dir=s5,
            min_free_bytes=100,
            symbol=sym,
            opener=op5a,
            sleep=[].append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            sort_limit_rows=2,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 5
    )
    assert "2023-02" in read_jsonl_log(d5 / f"pull-{sym}.jsonl").unordered_months
    op5b = _run_ok(d5, s5, sort_limit=2)
    assert f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-02.zip" not in op5b.calls

    # 6. Tampered finished Parquet is refused and not downloaded again.
    pq_2023_01 = d1 / sym / f"{sym}-aggTrades-2023-01.parquet"
    pq_bytes = bytearray(pq_2023_01.read_bytes())
    pq_bytes[-1] ^= 0xFF
    pq_2023_01.write_bytes(bytes(pq_bytes))
    op_tamper = _ScriptedOpener(objects)
    rc_tamper = run_pull(
        record_path=rec_path,
        data_dir=d1,
        scratch_dir=s1,
        min_free_bytes=100,
        symbol=sym,
        opener=op_tamper,
        sleep=[].append,
        clock=lambda: FIXED_NOW,
        free_bytes_fn=lambda _p: 10_000_000,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_tamper == 2
    assert op_tamper.calls == []
    refused_file = json.loads((d1 / f"refused-{sym}.json").read_text(encoding="utf-8"))
    assert refused_file["rule"] == "parquet_sha256_mismatch"

    # 7. Both at once: crash cuts off the very log line naming 2023-02 as finished, while both files are whole.
    d7, s7 = _fresh_dirs("both_at_once")
    op7a = _ScriptedOpener(objects)
    m3_key = f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-03.zip"
    op7a.scripts[m3_key] = [urllib.error.URLError("cut")] * 4
    assert (
        run_pull(
            record_path=rec_path,
            data_dir=d7,
            scratch_dir=s7,
            min_free_bytes=100,
            symbol=sym,
            opener=op7a,
            sleep=[].append,
            clock=lambda: FIXED_NOW,
            free_bytes_fn=lambda _p: 10_000_000,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 5
    )
    log7 = d7 / f"pull-{sym}.jsonl"
    lines7 = log7.read_bytes().splitlines(keepends=True)
    # Remove the stop line and truncate the finished_file line for 2023-02 without '\n'.
    fin_m2_idx = max(i for i, ln in enumerate(lines7) if b'"period": "2023-02"' in ln)
    kept_bytes = b"".join(lines7[:fin_m2_idx]) + lines7[fin_m2_idx][:25]
    log7.write_bytes(kept_bytes)
    assert (d7 / sym / f"{sym}-aggTrades-2023-02.parquet").is_file()
    assert (d7 / sym / f"{sym}-aggTrades-2023-02.json").is_file()

    op7b = _run_ok(d7, s7)
    assert f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-01.zip" not in op7b.calls
    assert f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-2023-02.zip" in op7b.calls


# --- Helpers for score & figures tests ---


def _build_24_month_reduced_data(
    data_dir: Path,
    *,
    symbols: tuple[str, ...] = SYMBOLS_10,
    hour0_only_fills: bool = False,
    reverse_dir_creation: bool = False,
) -> Path:
    """Create 24 valid reduced monthly Parquets and pull logs for all 10 symbols."""
    data_dir.mkdir(exist_ok=True)
    sym_order = tuple(reversed(symbols)) if reverse_dir_creation else symbols

    for sym in sym_order:
        c_idx = symbols.index(sym)
        sym_dir = data_dir / sym
        sym_dir.mkdir()
        log_events: list[dict[str, Any]] = [
            {"event": "start", "symbol": sym, "time": FIXED_NOW.isoformat()},
        ]
        agg_id = 1
        for m_idx in range(24):
            year = 2023 + m_idx // 12
            month = (m_idx % 12) + 1
            ym = f"{year:04d}-{month:02d}"
            m_start = MONTH_STARTS_MS[m_idx]

            rows: list[tuple[int, int, float, float, bool]] = []
            if m_idx == 0 and hour0_only_fills:
                for hour in range(3):
                    h_start = DESIGN_FIRST_MS + hour * HOUR_MS
                    for sec in range(0, 3600, 30):
                        t_ms = h_start + sec * 1000
                        p_buy = 100.1234567 + c_idx * 1.1111111
                        p_sell = p_buy + 1.5
                        rows.append((agg_id, t_ms, p_buy, 1.0, True))
                        agg_id += 1
                        rows.append((agg_id, t_ms + 500, p_sell, 1.0, False))
                        agg_id += 1
                        if sec % 60 == 0:
                            ref_buy = p_buy * (1.0 - (0.00017 + c_idx * 0.000013))
                            rows.append((agg_id, t_ms + 700, ref_buy, 1.0, True))
                            agg_id += 1
                            rows.append((agg_id, t_ms + 800, p_buy, 1.0, True))
                            agg_id += 1
            else:
                rows.append((agg_id, m_start + 1_000, 100.0 + c_idx, 1.0, True))
                agg_id += 1
                rows.append((agg_id, m_start + 2_000, 101.0 + c_idx, 1.0, False))
                agg_id += 1

            src_dir = data_dir / f"_tmp_src_{sym}_{ym}"
            src_dir.mkdir()
            zb, cb = _make_aggtrades_zip(sym, ym, rows)
            zpath = src_dir / f"{sym}-aggTrades-{ym}.zip"
            zpath.write_bytes(zb)
            zpath.with_name(f"{zpath.name}.CHECKSUM").write_bytes(cb)
            manifest = reduce_zip(zpath, sym_dir)
            zpath.unlink()
            zpath.with_name(f"{zpath.name}.CHECKSUM").unlink()
            src_dir.rmdir()

            log_events.append(
                {
                    "event": "finished_file",
                    "period": ym,
                    "cadence": "monthly",
                    "source_name": manifest["source_name"],
                    "output_name": manifest["output_name"],
                    "output_sha256": manifest["output_sha256"],
                    "rows": manifest["rows"],
                    "path_taken": manifest["path_taken"],
                    "source_bytes": manifest["source_bytes"],
                    "output_bytes": manifest["output_bytes"],
                    "time": FIXED_NOW.isoformat(),
                }
            )
        log_events.append({"event": "stop", "kind": "done", "reason": "ok", "time": FIXED_NOW.isoformat()})
        log_bytes = "".join(json.dumps(e, sort_keys=True, ensure_ascii=True) + "\n" for e in log_events).encode("ascii")
        (data_dir / f"pull-{sym}.jsonl").write_bytes(log_bytes)

    return data_dir


def _dummy_stream(rows: int = 100) -> StreamSummary:
    return StreamSummary(
        rows=rows,
        gap_rows=1,
        missing_ids=2,
        rows_rt_above_t=3,
        dt_distribution=RtDiffDistribution(
            count=max(0, rows - 1),
            p50=10,
            p90=50,
            p99=100,
            p99_9=200,
            p99_99=300,
            longest=(LongestInterval(dt_ms=500, end_rt=DESIGN_FIRST_MS + 10_000),),
        ),
    )


def _make_orders_row(
    *,
    coin: int,
    t: int,
    side: str,
    window_s: int,
    status: str,
    price: float | None,
    touch_through: bool | None = None,
    touch_at: bool | None = None,
    fill_rt: int | None = None,
    marks: dict[int, tuple[float, int, bool, float]] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "coin": coin,
        "t": t,
        "side": side,
        "window_s": window_s,
        "status": status,
        "price": price,
        "touch_through": touch_through,
        "touch_at": touch_at,
        "fill_rt": fill_rt,
    }
    for m in MARK_MINUTES:
        if marks is not None and m in marks:
            ref_p, age, gap_b, loss = marks[m]
            row[f"ref_{m}"] = ref_p
            row[f"age_{m}"] = age
            row[f"gap_{m}"] = gap_b
            row[f"loss_{m}"] = loss
        else:
            row[f"ref_{m}"] = None
            row[f"age_{m}"] = None
            row[f"gap_{m}"] = None
            row[f"loss_{m}"] = None
    return row


def _make_filled_block(*, coin: int, t: int, buy_price: float, buy_ref_60: float) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for side in ("buy", "sell"):
        price = buy_price if side == "buy" else buy_price + 2.0
        for w in REST_WINDOWS_S:
            if side == "buy" and w == 60:
                loss = (price - buy_ref_60) / price * 10000
                marks = {m: (buy_ref_60, 1_000, False, loss) for m in MARK_MINUTES}
                rows.append(
                    _make_orders_row(
                        coin=coin,
                        t=t,
                        side=side,
                        window_s=w,
                        status="filled",
                        price=price,
                        touch_through=True,
                        touch_at=False,
                        fill_rt=t + 1_000,
                        marks=marks,
                    )
                )
            else:
                rows.append(
                    _make_orders_row(
                        coin=coin,
                        t=t,
                        side=side,
                        window_s=w,
                        status="unfilled",
                        price=price,
                        touch_through=False,
                        touch_at=False,
                    )
                )
    return rows


def _rows_to_table(rows: list[dict[str, Any]]) -> pa.Table:
    cols = {field.name: [r[field.name] for r in rows] for field in _ORDERS_SCHEMA}
    arrays = [pa.array(cols[field.name], type=field.type) for field in _ORDERS_SCHEMA]
    return pa.Table.from_arrays(arrays, schema=_ORDERS_SCHEMA)


def _write_scored_bundle(
    out_dir: Path,
    coins: list[tuple[str, CoinOrders]],
) -> str:
    out_dir.mkdir(exist_ok=True)
    files_meta: list[dict[str, Any]] = []
    symbols = [s for s, _ in coins]
    for sym, co in coins:
        o_name = f"orders-{sym}.parquet"
        buf = pa.BufferOutputStream()
        pq.write_table(co.orders, buf, compression="zstd")
        o_bytes = buf.getvalue().to_pybytes()
        (out_dir / o_name).write_bytes(o_bytes)
        files_meta.append({"name": o_name, "bytes": len(o_bytes), "sha256": hashlib.sha256(o_bytes).hexdigest()})

        s_name = f"stream-{sym}.json"
        s_bytes = (json.dumps(asdict(co.stream), sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
        (out_dir / s_name).write_bytes(s_bytes)
        files_meta.append({"name": s_name, "bytes": len(s_bytes), "sha256": hashlib.sha256(s_bytes).hexdigest()})

    scored_payload = {
        "files": files_meta,
        "sources": [],
        "pull": {sym: {"starts": 1, "retries": 0, "retry_details": [], "log_sha256": "0" * 64} for sym in symbols},
        "symbols": symbols,
        "code": {"commit": TEST_COMMIT, "modules": {}},
        "spec_sha256": SPEC_SHA256,
        "record_sha256": "1" * 64,
        "versions": {"python": "3.12.0", "numpy": np.__version__, "pyarrow": pa.__version__},
        "started_at": FIXED_NOW.isoformat(),
        "ended_at": FIXED_NOW.isoformat(),
    }
    scored_bytes = (json.dumps(scored_payload, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    (out_dir / "scored.json").write_bytes(scored_bytes)
    return hashlib.sha256(scored_bytes).hexdigest()


# --- Test 6: score and figures end-to-end, pre-checks, tamper detection, modes, main ---


def test_score_and_figures_e2e_and_prechecks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)
    monkeypatch.setattr(np, "__version__", "2.5.4")
    run_score = functools.partial(fillrun.run_score, post_seed=68200)

    def run_figures(**kwargs: Any) -> str:
        with monkeypatch.context() as patched:
            spec_path = _write_test_spec(tmp_path, patched)
            return fillrun.run_figures(spec_path=spec_path, **kwargs)

    data_dir = _build_24_month_reduced_data(tmp_path / "data", hour0_only_fills=True)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    score_stdout = io.StringIO()
    scored_coins: list[tuple[str, CoinOrders]] = []
    real_score_coin = fillrun.score_coin

    def _capture(paths: Any, **kwargs: Any) -> CoinOrders:
        coin = real_score_coin(paths, **kwargs)
        scored_coins.append((kwargs["symbol"], coin))
        return coin

    monkeypatch.setattr(fillrun, "score_coin", _capture)

    run_score(
        record_path=rec_path,
        data_dir=data_dir,
        out_dir=out_dir,
        spec_sha256=SPEC_SHA256,
        code_commit=TEST_COMMIT,
        post_seed=68200,
        first_hour=0,
        last_hour=1,
        partial=True,
        clock=lambda: FIXED_NOW,
        stdout=score_stdout,
    )

    # Check stdout: 10 coin lines + 1 scored.json line, no fill count or loss.
    s_lines = score_stdout.getvalue().splitlines()
    assert len(s_lines) == 11
    assert s_lines[:10] == list(SYMBOLS_10)
    scored_path = out_dir / "scored.json"
    scored_sha = hashlib.sha256(scored_path.read_bytes()).hexdigest()
    assert s_lines[10].startswith(f"scored.json {scored_sha} ")
    assert "do not open" in s_lines[10].lower()

    # Check file modes are 0o400.
    assert stat.S_IMODE((out_dir / "started.json").stat().st_mode) == 0o400
    assert stat.S_IMODE(scored_path.stat().st_mode) == 0o400
    for sym in SYMBOLS_10:
        assert stat.S_IMODE((out_dir / f"orders-{sym}.parquet").stat().st_mode) == 0o400
        assert stat.S_IMODE((out_dir / f"stream-{sym}.json").stat().st_mode) == 0o400

    scored_obj = json.loads(scored_path.read_text(encoding="utf-8"))
    assert scored_obj["symbols"] == list(SYMBOLS_10)
    assert len(scored_obj["files"]) == 20
    assert len(scored_obj["sources"]) == 240
    assert set(scored_obj["code"]["modules"].keys()) == {
        "aggtrades.py",
        "fillorders.py",
        "fillfigures.py",
        "fillrun.py",
    }

    # `figures` is compared with `measure` on the very objects `score_coin` returned, never read from a file.
    monkeypatch.setattr(fillrun, "score_coin", real_score_coin)
    assert [sym for sym, _ in scored_coins] == list(SYMBOLS_10)
    expected_meas = measure(scored_coins, boot_seed=68201)

    rep_a = tmp_path / "rep_a"
    rep_a.mkdir()
    # Report folder with check.json is accepted.
    (rep_a / "check.json").write_text("{}", encoding="utf-8")
    rec_a_text = run_figures(
        out_dir=out_dir,
        scored_sha256=scored_sha,
        report_dir=rep_a,
        code_commit=TEST_COMMIT,
        boot_seed=68201,
        clock=lambda: FIXED_NOW,
    )
    rec_a = json.loads(rec_a_text)
    assert rec_a["result"] == json.loads(json.dumps(expected_meas.result))
    assert rec_a["known_limits"] == KNOWN_LIMITS
    assert rec_a["scored"] == scored_obj
    assert rec_a["scored_sha256"] == scored_sha
    assert stat.S_IMODE((rep_a / "withheld.json").stat().st_mode) == 0o400

    # Second call on same files (fresh report dir) gives identical result.
    rep_b = tmp_path / "rep_b"
    rep_b.mkdir()
    rec_b = json.loads(
        run_figures(
            out_dir=out_dir,
            scored_sha256=scored_sha,
            report_dir=rep_b,
            code_commit=TEST_COMMIT,
            boot_seed=68201,
            clock=lambda: FIXED_NOW,
        )
    )
    assert rec_b["result"] == rec_a["result"]

    # Report folder holding anything other than check.json is refused.
    rep_bad = tmp_path / "rep_bad"
    rep_bad.mkdir()
    (rep_bad / "stray.txt").write_text("x", encoding="utf-8")
    with pytest.raises(RefusalError) as refused:
        run_figures(
            out_dir=out_dir,
            scored_sha256=scored_sha,
            report_dir=rep_bad,
            code_commit=TEST_COMMIT,
            boot_seed=68201,
        )
    assert refused.value.rule == "unexpected_report_entry"

    # One changed byte in orders, stream, or scored.json is refused.
    rep_c = tmp_path / "rep_c"
    rep_c.mkdir()
    with pytest.raises(RefusalError) as refused:
        run_figures(
            out_dir=out_dir,
            scored_sha256=("0" if scored_sha[0] != "0" else "1") + scored_sha[1:],
            report_dir=rep_c,
            code_commit=TEST_COMMIT,
            boot_seed=68201,
        )
    assert refused.value.rule == "scored_sha256_mismatch"

    tamper_dir = tmp_path / "out_tamper"
    tamper_dir.mkdir()
    for p in out_dir.iterdir():
        (tamper_dir / p.name).write_bytes(p.read_bytes())
    o0 = tamper_dir / f"orders-{SYMBOLS_10[0]}.parquet"
    ob = bytearray(o0.read_bytes())
    ob[-1] ^= 1
    o0.write_bytes(bytes(ob))
    rep_t1 = tmp_path / "rep_t1"
    rep_t1.mkdir()
    with pytest.raises(RefusalError) as refused:
        run_figures(
            out_dir=tamper_dir,
            scored_sha256=scored_sha,
            report_dir=rep_t1,
            code_commit=TEST_COMMIT,
            boot_seed=68201,
        )
    assert refused.value.rule == "orders_sha256_mismatch"

    # Restore orders, tamper stream.
    o0.write_bytes((out_dir / o0.name).read_bytes())
    s0 = tamper_dir / f"stream-{SYMBOLS_10[0]}.json"
    sb = bytearray(s0.read_bytes())
    sb[2] ^= 1
    s0.write_bytes(bytes(sb))
    with pytest.raises(RefusalError) as refused:
        run_figures(
            out_dir=tamper_dir,
            scored_sha256=scored_sha,
            report_dir=rep_t1,
            code_commit=TEST_COMMIT,
            boot_seed=68201,
        )
    assert refused.value.rule == "stream_sha256_mismatch"

    # Second score into same non-empty folder refused.
    with pytest.raises(RefusalError) as refused:
        run_score(
            record_path=rec_path,
            data_dir=data_dir,
            out_dir=out_dir,
            spec_sha256=SPEC_SHA256,
            code_commit=TEST_COMMIT,
            post_seed=68200,
            first_hour=0,
            last_hour=1,
            partial=True,
        )
    assert refused.value.rule == "out_dir_not_empty"

    # Pre-check failures leave output folder empty.
    empty_out = tmp_path / "empty_out"
    empty_out.mkdir()
    with pytest.raises(RefusalError) as refused:
        run_score(
            record_path=rec_path,
            data_dir=data_dir,
            out_dir=empty_out,
            spec_sha256="0" * 64,
            code_commit=TEST_COMMIT,
        )
    assert refused.value.rule == "bad_spec_sha256"
    assert list(empty_out.iterdir()) == []

    monkeypatch.setattr(np, "__version__", "2.5.3")
    with pytest.raises(RefusalError) as refused:
        run_score(
            record_path=rec_path,
            data_dir=data_dir,
            out_dir=empty_out,
            spec_sha256=SPEC_SHA256,
            code_commit=TEST_COMMIT,
        )
    assert refused.value.rule == "bad_numpy_version"
    assert list(empty_out.iterdir()) == []
    monkeypatch.setattr(np, "__version__", "2.5.4")

    # Second score into fresh empty folder on already-spent data_dir is refused.
    with pytest.raises(RefusalError) as refused:
        run_score(
            record_path=rec_path,
            data_dir=data_dir,
            out_dir=empty_out,
            spec_sha256=SPEC_SHA256,
            code_commit=TEST_COMMIT,
        )
    assert refused.value.rule == "start_mark_exists"
    assert list(empty_out.iterdir()) == []

    # Fresh data_dir for the remaining pre-check and error tests.
    pre_data = _build_24_month_reduced_data(tmp_path / "pre_data", hour0_only_fills=True)

    # Refusal file blocks score with empty out_dir.
    (pre_data / f"refused-{SYMBOLS_10[0]}.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RefusalError) as refused:
        run_score(
            record_path=rec_path,
            data_dir=pre_data,
            out_dir=empty_out,
            spec_sha256=SPEC_SHA256,
            code_commit=TEST_COMMIT,
        )
    assert refused.value.rule == "refusal_file_exists"
    assert list(empty_out.iterdir()) == []
    (pre_data / f"refused-{SYMBOLS_10[0]}.json").unlink()

    # Changed Parquet byte refused with empty out_dir.
    c0_m1 = pre_data / SYMBOLS_10[0] / f"{SYMBOLS_10[0]}-aggTrades-2023-01.parquet"
    orig_c0_m1 = c0_m1.read_bytes()
    bad_c0 = bytearray(orig_c0_m1)
    bad_c0[-1] ^= 1
    c0_m1.write_bytes(bytes(bad_c0))
    with pytest.raises(FormatError, match="sha256 mismatch"):
        run_score(
            record_path=rec_path,
            data_dir=pre_data,
            out_dir=empty_out,
            spec_sha256=SPEC_SHA256,
            code_commit=TEST_COMMIT,
        )
    assert list(empty_out.iterdir()) == []
    c0_m1.write_bytes(orig_c0_m1)

    # Missing day refused before anything is scored.
    c0_m2_pq = pre_data / SYMBOLS_10[0] / f"{SYMBOLS_10[0]}-aggTrades-2023-02.parquet"
    c0_m2_js = pre_data / SYMBOLS_10[0] / f"{SYMBOLS_10[0]}-aggTrades-2023-02.json"
    c0_m2_pq_bytes = c0_m2_pq.read_bytes()
    c0_m2_js_bytes = c0_m2_js.read_bytes()
    c0_m2_pq.unlink()
    c0_m2_js.unlink()
    with pytest.raises(CoverageError, match="Incomplete coverage"):
        run_score(
            record_path=rec_path,
            data_dir=pre_data,
            out_dir=empty_out,
            spec_sha256=SPEC_SHA256,
            code_commit=TEST_COMMIT,
        )
    assert list(empty_out.iterdir()) == []
    c0_m2_pq.write_bytes(c0_m2_pq_bytes)
    c0_m2_js.write_bytes(c0_m2_js_bytes)

    # Error raised in first coin leaves started.json, and next call refuses.
    err_out = tmp_path / "err_out"
    err_out.mkdir()
    monkeypatch.setattr(fillrun, "score_coin", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")))
    rc_err = main(
        [
            "score",
            "--record",
            str(rec_path),
            "--data",
            str(pre_data),
            "--out",
            str(err_out),
            "--spec-sha256",
            SPEC_SHA256,
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    assert rc_err == 2
    assert (err_out / "started.json").is_file()
    rc_err2 = main(
        [
            "score",
            "--record",
            str(rec_path),
            "--data",
            str(pre_data),
            "--out",
            str(err_out),
            "--spec-sha256",
            SPEC_SHA256,
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    assert rc_err2 == 2


def test_main_passes_registered_constants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    # The registered numbers, set back for this one test: every inner function below is a fake and draws nothing.
    monkeypatch.setattr(fillrun, "POST_SEED", fillorders.POST_SEED)
    monkeypatch.setattr(fillrun, "BOOT_SEED", fillfigures.BOOT_SEED)
    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)
    monkeypatch.setattr(np, "__version__", "2.5.4")

    data_dir = _build_24_month_reduced_data(tmp_path / "data")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    score_calls: list[dict[str, Any]] = []
    check_calls: list[dict[str, Any]] = []

    def fake_score_coin(paths: Any, **kwargs: Any) -> CoinOrders:
        score_calls.append({"paths": list(paths), "kwargs": dict(kwargs)})
        c_idx = kwargs["coin_index"]
        rows = _make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[0] + 10_000, buy_price=100.0, buy_ref_60=99.98)
        return CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())

    def fake_check_posting(table: pa.Table, **kwargs: Any) -> None:
        check_calls.append({"kwargs": dict(kwargs), "rows": table.num_rows})

    monkeypatch.setattr(fillrun, "score_coin", fake_score_coin)
    monkeypatch.setattr(fillrun, "check_posting_times", fake_check_posting)

    rc_s = main(
        [
            "score",
            "--record",
            str(rec_path),
            "--data",
            str(data_dir),
            "--out",
            str(out_dir),
            "--spec-sha256",
            SPEC_SHA256,
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    assert rc_s == 0
    assert len(score_calls) == 10
    assert len(check_calls) == 10
    for idx, (sym, call) in enumerate(zip(SYMBOLS_10, score_calls, strict=True)):
        assert call["kwargs"] == {"symbol": sym, "coin_index": idx, "seed": POST_SEED}
        assert call["paths"] == fillorders.coin_files(data_dir / sym, sym)
        assert check_calls[idx]["kwargs"] == {"seed": POST_SEED, "coin_index": idx}

    scored_sha = hashlib.sha256((out_dir / "scored.json").read_bytes()).hexdigest()
    capsys.readouterr()

    measure_calls: list[dict[str, Any]] = []

    def fake_measure(coins: Any, **kwargs: Any) -> Any:
        measure_calls.append({"n_coins": len(coins), "kwargs": dict(kwargs)})
        return fillfigures.Measurement(result={"valid": True}, withheld=None)

    monkeypatch.setattr(fillrun, "measure", fake_measure)
    rep_dir = tmp_path / "rep"
    rep_dir.mkdir()
    spec_path = _write_test_spec(tmp_path, monkeypatch)
    rc_f = main(
        [
            "figures",
            "--spec",
            str(spec_path),
            "--out",
            str(out_dir),
            "--scored-sha256",
            scored_sha,
            "--report",
            str(rep_dir),
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    assert rc_f == 0
    assert len(measure_calls) == 1
    assert measure_calls[0]["kwargs"] == {"boot_seed": BOOT_SEED}
    default_min_fills = inspect.signature(fillfigures.measure).parameters["min_fills"].default
    assert default_min_fills == 20_000


# --- Test 7: Coin number follows record order regardless of disk order ---


def test_coin_number_from_record_order_not_disk_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)
    monkeypatch.setattr(np, "__version__", "2.5.4")

    data_dir = _build_24_month_reduced_data(tmp_path / "data", reverse_dir_creation=True)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    seed = 68210

    run_score(
        record_path=rec_path,
        data_dir=data_dir,
        out_dir=out_dir,
        spec_sha256=SPEC_SHA256,
        code_commit=TEST_COMMIT,
        post_seed=seed,
        first_hour=0,
        last_hour=0,
        partial=True,
        stdout=io.StringIO(),
    )

    for c_idx, sym in enumerate(SYMBOLS_10):
        tbl = pq.read_table(out_dir / f"orders-{sym}.parquet")
        assert set(tbl.column("coin").to_pylist()) == {c_idx}

    tbl3 = pq.read_table(out_dir / f"orders-{SYMBOLS_10[3]}.parquet")
    unique_t = sorted(set(tbl3.column("t").to_pylist()))
    expected_t = [DESIGN_FIRST_MS + int(s) * 1000 for s in posting_times(seed, 3, 0)]
    assert unique_t == expected_t


# --- Test 8: Withholding ---


def _collect_loss_and_interval_texts(withheld: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for cell in withheld["cells"]:
        for m in ("1", "5", "15", "60"):
            mk = cell["marks"][m]
            for k in ("pooled_mean", "mean_of_coin_means", "clean_mean", "clean_mean_of_coin_means"):
                val = mk.get(k)
                if isinstance(val, float):
                    texts.append(repr(val))
    for cm in withheld["registered"]["coin_means"]:
        if isinstance(cm["mean"], float):
            texts.append(repr(cm["mean"]))
    if withheld["registered"]["interval"] is not None:
        for end in withheld["registered"]["interval"]:
            texts.append(repr(end))
    if withheld["registered"]["exact"] is not None:
        texts.append(withheld["registered"]["exact"]["decimal"])
    return texts


def test_withholding_and_valid_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr(np, "__version__", "2.5.4")
    spec_path = _write_test_spec(tmp_path, monkeypatch)
    _swap_boot_seed(monkeypatch, 68_220)

    coins: list[tuple[str, CoinOrders]] = []
    for c_idx, sym in enumerate(SYMBOLS_10):
        rows: list[dict[str, Any]] = []
        for mo in range(24):
            bp = 101.1234567 + c_idx * 1.1111111 + mo * 0.0135791
            br = bp * (1.0 - (0.00017 + c_idx * 0.000013 + mo * 0.0000017))
            rows.extend(_make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[mo] + 10_000, buy_price=bp, buy_ref_60=br))
        coins.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream(100 + c_idx))))

    out_dir = tmp_path / "out"
    scored_sha = _write_scored_bundle(out_dir, coins)

    # Not valid run (default min_fills=20_000 via main): prints no loss.
    rep_inv = tmp_path / "rep_inv"
    rep_inv.mkdir()
    rc = main(
        [
            "figures",
            "--out",
            str(out_dir),
            "--scored-sha256",
            scored_sha,
            "--report",
            str(rep_inv),
            "--code-commit",
            TEST_COMMIT,
            "--spec",
            str(spec_path),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    rec_inv = json.loads(captured.out)
    assert rec_inv["result"]["valid"] is False
    assert rec_inv["result"]["losses_withheld"] is True
    assert rec_inv["withheld_note"] == (
        "The owner's ruling of 2026-12-24: \"A not valid run shows only how many orders were placed and filled, "
        'and why it is not valid. Losses, their range and the 2 bp result stay hidden unless you ask for them." '
        "The ten order tables hold losses and stay closed as well."
    )
    assert rec_inv["result"]["registered"]
    assert all(value is None for value in rec_inv["result"]["registered"].values())
    assert rec_inv["result"]["stream"] is None
    assert rec_inv["result"]["withheld_reason"] == (
        "The measurement is not valid. Its losses, their interval and the comparison with 2.0 bp "
        "are withheld until the owner asks for them. "
        "The touches and the counts of the trade stream are withheld as well."
    )
    touch_keys = (
        "touch_through",
        "touch_at",
        "touch_through_rate",
        "touch_at_rate",
        "cut_off_touch_through",
        "cut_off_touch_at",
        "coverage_unknown_touch_through",
        "coverage_unknown_touch_at",
    )
    for cell in rec_inv["result"]["cells"]:
        for tk in touch_keys:
            assert cell[tk] is None
        for mk_dict in cell["marks"].values():
            assert all(v is None for v in mk_dict.values())
    assert rec_inv["result"]["first_line"] == fillfigures._INVALID_FIRST_LINE
    assert set(rec_inv["withheld_file"]) == {"name", "sha256"}
    assert rec_inv["withheld_file"]["sha256"] == hashlib.sha256((rep_inv / "withheld.json").read_bytes()).hexdigest()
    assert "Line met" not in captured.out
    assert "Line not met" not in captured.out

    withheld = json.loads((rep_inv / "withheld.json").read_text(encoding="utf-8"))
    assert withheld["stream"] is not None
    assert all(c["touch_through"] is not None for c in withheld["cells"])
    texts = _collect_loss_and_interval_texts(withheld)
    long_texts = [t for t in texts if len(t.replace(".", "").replace("-", "").lstrip("0")) >= 10]
    assert len(long_texts) >= 100
    for txt in long_texts:
        assert txt not in captured.out
        assert txt not in captured.err
    assert "Line met: " in withheld["first_line"] or "Line not met: " in withheld["first_line"]
    assert withheld["first_line"] not in captured.out
    assert withheld["first_line"].split(": ", 1)[1] not in captured.out
    exact = withheld["registered"]["exact"]
    assert exact is None or exact["fraction"] not in captured.out

    # Item 6: unique stream counts never appear in invalid `main` output.
    u_coins: list[tuple[str, CoinOrders]] = []
    unique_secrets: list[str] = []
    for c_idx, sym in enumerate(SYMBOLS_10):
        rows = []
        for mo in range(24):
            bp = 101.1234567 + c_idx * 1.1111111 + mo * 0.0135791
            br = bp * (1.0 - (0.00017 + c_idx * 0.000013 + mo * 0.0000017))
            rows.extend(_make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[mo] + 10_000, buy_price=bp, buy_ref_60=br))
        s_rows = 91827300 + c_idx * 111
        s_gap = 82736400 + c_idx * 131
        s_miss = 73645500 + c_idx * 151
        s_rt = 64554600 + c_idx * 171
        s_cnt = 55463700 + c_idx * 191
        unique_secrets.extend(str(x) for x in (s_rows, s_gap, s_miss, s_rt, s_cnt))
        stream = StreamSummary(
            rows=s_rows,
            gap_rows=s_gap,
            missing_ids=s_miss,
            rows_rt_above_t=s_rt,
            dt_distribution=RtDiffDistribution(
                count=s_cnt,
                p50=11,
                p90=51,
                p99=101,
                p99_9=201,
                p99_99=301,
                longest=(LongestInterval(dt_ms=44556677 + c_idx, end_rt=DESIGN_FIRST_MS + 10_000),),
            ),
        )
        unique_secrets.append(str(44556677 + c_idx))
        u_coins.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=stream)))
    u_out = tmp_path / "u_out"
    u_sha = _write_scored_bundle(u_out, u_coins)
    u_rep = tmp_path / "u_rep"
    u_rep.mkdir()
    rc_u = main(
        [
            "figures",
            "--out",
            str(u_out),
            "--scored-sha256",
            u_sha,
            "--report",
            str(u_rep),
            "--code-commit",
            TEST_COMMIT,
            "--spec",
            str(spec_path),
        ]
    )
    assert rc_u == 0
    u_cap = capsys.readouterr()
    assert u_cap.err == ""
    u_rec = json.loads(u_cap.out)
    assert u_rec["result"]["stream"] is None
    for sec in unique_secrets:
        assert sec not in u_cap.out
    u_withheld = json.loads((u_rep / "withheld.json").read_text(encoding="utf-8"))
    for c_idx, sym in enumerate(SYMBOLS_10):
        assert u_withheld["stream"][sym]["rows"] == 91827300 + c_idx * 111

    # Valid run with small min_fills prints all figures and writes no withheld.json.
    rep_val = tmp_path / "rep_val"
    rep_val.mkdir()
    rec_val_text = run_figures(
        spec_path=spec_path,
        out_dir=out_dir,
        scored_sha256=scored_sha,
        report_dir=rep_val,
        code_commit=TEST_COMMIT,
        boot_seed=68221,
        min_fills=1,
    )
    rec_val = json.loads(rec_val_text)
    assert rec_val["result"]["valid"] is True
    assert rec_val["result"]["stream"] is not None
    assert all(c["touch_through"] is not None for c in rec_val["result"]["cells"])
    assert rec_val["withheld_file"] is None
    assert not (rep_val / "withheld.json").exists()
    registered = rec_val["result"]["registered"]
    assert registered["binary64"] is not None
    assert len(registered["coin_means"]) == 10
    for coin_mean in registered["coin_means"]:
        assert repr(coin_mean["mean"]) in rec_val_text
    assert len(registered["interval"]) == 2
    for end in registered["interval"]:
        assert repr(end) in rec_val_text


# --- Test 9: Exception with loss text leaves only its type on stderr ---


def test_scoring_exception_hides_message_on_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    rec_path, rec_sha = _write_test_record(tmp_path / "record.json")
    monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
    monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)
    monkeypatch.setattr(np, "__version__", "2.5.4")

    data_dir = _build_24_month_reduced_data(tmp_path / "data")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("secret_loss=123.4567890123")

    monkeypatch.setattr(fillrun, "score_coin", _boom)
    rc = main(
        [
            "score",
            "--record",
            str(rec_path),
            "--data",
            str(data_dir),
            "--out",
            str(out_dir),
            "--spec-sha256",
            SPEC_SHA256,
            "--code-commit",
            TEST_COMMIT,
        ]
    )
    assert rc == 2
    cap = capsys.readouterr()
    assert cap.out == ""
    assert "ValueError" in cap.err
    assert "score" in cap.err
    assert "123.4567890123" not in cap.err
    assert "secret_loss" not in cap.err
    assert "Traceback" not in cap.err
    assert len(cap.err.strip().splitlines()) == 1


# --- Test 9b: Exact fraction > 4,300 digits through figures ---


def _first_n_primes_from(start: int, n: int) -> list[int]:
    primes: list[int] = []
    cand = start if start % 2 == 1 else start + 1
    while len(primes) < n:
        is_p = True
        d = 3
        while d * d <= cand:
            if cand % d == 0:
                is_p = False
                break
            d += 2
        if is_p:
            primes.append(cand)
        cand += 2
    return primes


def test_figures_exact_fraction_exceeds_4300_digits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(np, "__version__", "2.5.4")
    spec_path = _write_test_spec(tmp_path, monkeypatch)
    _swap_boot_seed(monkeypatch, 68_241)
    primes = _first_n_primes_from(10_007, 2_500)
    c0_prices = [float(p) for p in primes]
    c0_refs = [float(round(p * 0.9998, 2)) for p in primes]

    c0_rows: list[dict[str, Any]] = []
    for k in range(2_500):
        t_post = MONTH_STARTS_MS[0] + 10_000 + k * 1_000 if k < 2_477 else MONTH_STARTS_MS[k - 2_476] + 10_000
        if k == 0:
            # Sell loss >= 10_000 bp forces exact path.
            p = c0_prices[0]
            ref = 3.0 * p
            loss = (ref - p) / p * 10000
            for side in ("buy", "sell"):
                sp = p if side == "sell" else p - 1.0
                for w in REST_WINDOWS_S:
                    if side == "sell" and w == 60:
                        c0_rows.append(
                            _make_orders_row(
                                coin=0,
                                t=t_post,
                                side=side,
                                window_s=w,
                                status="filled",
                                price=sp,
                                touch_through=True,
                                touch_at=False,
                                fill_rt=t_post + 1_000,
                                marks={m: (ref, 1_000, False, loss) for m in MARK_MINUTES},
                            )
                        )
                    else:
                        c0_rows.append(
                            _make_orders_row(
                                coin=0,
                                t=t_post,
                                side=side,
                                window_s=w,
                                status="unfilled",
                                price=sp,
                                touch_through=False,
                                touch_at=False,
                            )
                        )
        else:
            c0_rows.extend(_make_filled_block(coin=0, t=t_post, buy_price=c0_prices[k], buy_ref_60=c0_refs[k]))

    coins: list[tuple[str, CoinOrders]] = [
        (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(c0_rows), stream=_dummy_stream(2500)))
    ]
    for c_idx in range(1, 10):
        rows: list[dict[str, Any]] = []
        for mo in range(24):
            rows.extend(
                _make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[mo] + 10_000, buy_price=100.0, buy_ref_60=99.98)
            )
        coins.append((SYMBOLS_10[c_idx], CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream(100 + c_idx))))

    out_dir = tmp_path / "out_4300"
    scored_sha = _write_scored_bundle(out_dir, coins)

    # Not valid: exit 0, whole record, huge fraction only in withheld.json.
    rep_inv = tmp_path / "rep_4300_inv"
    rep_inv.mkdir()
    rc_inv = main(
        [
            "figures",
            "--out",
            str(out_dir),
            "--scored-sha256",
            scored_sha,
            "--report",
            str(rep_inv),
            "--code-commit",
            TEST_COMMIT,
            "--spec",
            str(spec_path),
        ]
    )
    assert rc_inv == 0
    cap_inv = capsys.readouterr()
    rec_inv = json.loads(cap_inv.out)
    assert rec_inv["result"]["valid"] is False
    assert rec_inv["result"]["registered"]["exact"] is None
    withheld = json.loads((rep_inv / "withheld.json").read_text(encoding="utf-8"))
    frac_text = withheld["registered"]["exact"]["fraction"]
    p_str, q_str = frac_text.split("/")
    assert len(p_str) > 4300 or len(q_str) > 4300
    assert frac_text not in cap_inv.out
    assert frac_text not in cap_inv.err

    # Valid (small min_fills): huge fraction stands in the record and no withheld.json.
    rep_val = tmp_path / "rep_4300_val"
    rep_val.mkdir()
    rec_val = json.loads(
        run_figures(
            spec_path=spec_path,
            out_dir=out_dir,
            scored_sha256=scored_sha,
            report_dir=rep_val,
            code_commit=TEST_COMMIT,
            boot_seed=68240,
            min_fills=1,
        )
    )
    assert rec_val["result"]["valid"] is True
    assert rec_val["result"]["registered"]["exact"]["fraction"] == frac_text
    assert not (rep_val / "withheld.json").exists()


# --- Second round: pull ---


def _month_key(sym: str, ym: str) -> str:
    return f"data/futures/um/monthly/aggTrades/{sym}/{sym}-aggTrades-{ym}.zip"


def _day_key(sym: str, day: str) -> str:
    return f"data/futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-{day}.zip"


class _Pull:
    """One coin's data and scratch folders, and a `pull` on them."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, *, unordered_month: str | None = None) -> None:
        self.rec_path, rec_sha = _write_test_record(root / "record.json")
        monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
        monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)
        self.sym = SYMBOLS_10[0]
        self.objects = _build_symbol_archive_objects(self.sym, unordered_month=unordered_month)
        self.data = root / "data"
        self.scratch = root / "scratch"
        self.data.mkdir()
        self.scratch.mkdir()
        self.log = self.data / f"pull-{self.sym}.jsonl"
        self.refused = self.data / f"refused-{self.sym}.json"
        self.opener = _ScriptedOpener(self.objects)
        self.err = ""

    def run(self, opener: Any = None, **kwargs: Any) -> int:
        self.opener = _ScriptedOpener(self.objects) if opener is None else opener
        err = io.StringIO()
        args: dict[str, Any] = {
            "record_path": self.rec_path,
            "data_dir": self.data,
            "scratch_dir": self.scratch,
            "min_free_bytes": 100,
            "symbol": self.sym,
            "opener": self.opener,
            "sleep": [].append,
            "clock": lambda: FIXED_NOW,
            "free_bytes_fn": lambda _p: 10_000_000,
            "stdout": io.StringIO(),
            "stderr": err,
        }
        args.update(kwargs)
        code = run_pull(**args)
        self.err = err.getvalue()
        assert len(self.err.splitlines()) == (0 if code == 0 else 1)
        assert "Traceback" not in self.err
        return code

    def rule(self) -> str:
        return json.loads(self.refused.read_text(encoding="utf-8"))["rule"]


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_pull_refuses_a_coin_outside_the_signed_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    assert "LTCUSDT" not in SYMBOLS_10
    assert pull.run(symbol="LTCUSDT") == 2
    assert pull.err == "REFUSED pull setup unknown_symbol: LTCUSDT\n"
    assert pull.opener.calls == []
    assert list(pull.data.iterdir()) == []
    assert list(pull.scratch.iterdir()) == []


def test_fixed_values_of_the_download() -> None:
    assert fillrun.OBJECT_BASE == "https://data.binance.vision"
    assert aggtrades.SORT_LIMIT_ROWS == 10_000_000


def test_pull_stops_under_the_floor_after_the_first_month(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    first, second = _month_key(pull.sym, "2023-01"), _month_key(pull.sym, "2023-02")
    opener = _ScriptedOpener(pull.objects)

    assert pull.run(opener, free_bytes_fn=lambda _p: 99 if len(opener.calls) >= 2 else 100) == 4
    assert opener.calls == [first, f"{first}.CHECKSUM"]
    assert pull.err == f"STOPPED pull month 2023-02 no_space: {second.rsplit('/', 1)[-1]}\n"
    assert set(read_jsonl_log(pull.log, allow_truncated_tail=False).finished) == {"2023-01"}
    pair = [f"{pull.sym}-aggTrades-2023-01.json", f"{pull.sym}-aggTrades-2023-01.parquet"]
    assert sorted(p.name for p in (pull.data / pull.sym).iterdir()) == pair
    assert list(pull.scratch.iterdir()) == []
    assert not pull.refused.exists()

    # Exactly at the floor it goes on, with the next file. A zip left from a finished month is cleared, not used.
    (pull.scratch / first.rsplit("/", 1)[-1]).write_bytes(b"left")
    assert pull.run(free_bytes_fn=lambda _p: 100) == 0
    assert list(pull.scratch.iterdir()) == []
    assert pull.opener.calls[0] == second
    assert first not in pull.opener.calls
    assert len(read_jsonl_log(pull.log, allow_truncated_tail=False).finished) == 24


@pytest.mark.parametrize("left", ["staging files", "pair without its log line"])
def test_crash_while_a_daily_file_is_reduced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: str) -> None:
    pull = _Pull(tmp_path, monkeypatch, unordered_month="2023-02")
    day_3 = _day_key(pull.sym, "2023-02-03")
    opener = _ScriptedOpener(pull.objects)
    opener.scripts[day_3] = [_Crash()]
    with pytest.raises(_Crash):
        pull.run(opener, sort_limit_rows=2)
    folder = pull.data / pull.sym
    stem = f"{pull.sym}-aggTrades-2023-02-03"
    if left == "staging files":
        (folder / f".{stem}.parquet.tmp").write_bytes(b"half")
        (folder / f".{stem}.json.tmp").write_bytes(b"half")
    else:
        source = tmp_path / "source"
        source.mkdir()
        (source / f"{stem}.zip").write_bytes(pull.objects[day_3])
        (source / f"{stem}.zip.CHECKSUM").write_bytes(pull.objects[f"{day_3}.CHECKSUM"])
        reduce_zip(source / f"{stem}.zip", folder)

    assert pull.run(sort_limit_rows=2) == 0
    assert pull.opener.calls[:2] == [day_3, f"{day_3}.CHECKSUM"]
    assert len(read_jsonl_log(pull.log, allow_truncated_tail=False).finished) == 51
    assert len(list(folder.iterdir())) == 2 * 51
    assert not list(folder.glob(".*"))

    finished = folder / f"{pull.sym}-aggTrades-2023-02-01.parquet"
    raw = bytearray(finished.read_bytes())
    raw[-1] ^= 0xFF
    finished.write_bytes(bytes(raw))
    assert pull.run(sort_limit_rows=2) == 2
    assert pull.rule() == "parquet_sha256_mismatch"
    assert finished.name in pull.err
    assert pull.opener.calls == []


def test_pull_leaves_a_foreign_file_in_the_folder_of_the_coin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    folder = pull.data / pull.sym
    folder.mkdir()
    foreign = ("notes.txt", f"{pull.sym}-aggTrades-2025-01.parquet", f".{pull.sym}-aggTrades-2025-01.json.tmp")
    for name in foreign:
        (folder / name).write_text(name, encoding="utf-8")
    assert pull.run() == 0
    assert pull.run() == 0
    assert [(folder / name).read_text(encoding="utf-8") for name in foreign] == list(foreign)
    assert len(list(folder.iterdir())) == 2 * 24 + len(foreign)


def test_take_over_refuses_another_valid_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    assert pull.run() == 0
    folder = pull.data / pull.sym
    name = f"{pull.sym}-aggTrades-2023-01"
    source, other = tmp_path / "source", tmp_path / "other"
    source.mkdir()
    other.mkdir()
    rows = [(1, MONTH_STARTS_MS[0] + 1_000, 100.0, 1.0, True), (2, MONTH_STARTS_MS[0] + 2_000, 102.0, 1.0, False)]
    zip_bytes, checksum = _make_aggtrades_zip(pull.sym, "2023-01", rows)
    (source / f"{name}.zip").write_bytes(zip_bytes)
    (source / f"{name}.zip.CHECKSUM").write_bytes(checksum)
    reduce_zip(source / f"{name}.zip", other)
    for suffix in ("parquet", "json"):
        assert (other / f"{name}.{suffix}").read_bytes() != (folder / f"{name}.{suffix}").read_bytes()
        (other / f"{name}.{suffix}").replace(folder / f"{name}.{suffix}")

    assert pull.run() == 2
    assert pull.rule() == "parquet_sha256_mismatch"
    assert pull.opener.calls == []


def test_unordered_daily_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch, unordered_month="2023-02")
    key = _day_key(pull.sym, "2023-02-01")
    rows = [(i, MONTH_STARTS_MS[1] + 1_000 * n, 100.0, 1.0, True) for n, i in enumerate((10, 12, 11, 13))]
    pull.objects[key], pull.objects[f"{key}.CHECKSUM"] = _make_aggtrades_zip(pull.sym, "2023-02-01", rows)

    assert pull.run(sort_limit_rows=2) == 2
    assert pull.rule() == "reduce_UnorderedInput"
    assert "reduce_UnorderedInput" in pull.err
    assert pull.run(sort_limit_rows=2) == 2
    assert pull.opener.calls == []
    assert "refusal_file_exists" in pull.err


@pytest.mark.parametrize("error", [RefusedPeriod, FormatError, ChecksumError])
def test_every_reduce_error_is_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    pull = _Pull(tmp_path, monkeypatch)

    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise error("content that must not be printed")

    monkeypatch.setattr(fillrun, "reduce_zip", _raise)
    assert pull.run() == 2
    assert pull.rule() == f"reduce_{error.__name__}"
    assert f"reduce_{error.__name__}: {pull.sym}-aggTrades-2023-01.zip" in pull.err
    assert "content" not in pull.err


def _no_space(code: int = errno.ENOSPC) -> OSError:
    return OSError(code, "no space left")


@pytest.mark.parametrize("where", ["zip", "quota", "reduce", "reduce_wrapped", "log"])
def test_full_disk_is_exit_4_and_a_new_start_ends_well(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    with monkeypatch.context() as patched:
        if where in ("zip", "quota"):
            code = errno.ENOSPC if where == "zip" else errno.EDQUOT

            class _FullFile:
                def __init__(self, fh: Any) -> None:
                    self.fh = fh

                def __enter__(self) -> "_FullFile":
                    return self

                def __exit__(self, *_exc: object) -> None:
                    self.fh.close()

                def write(self, _data: bytes) -> int:
                    raise _no_space(code)

            real_open = Path.open

            def _open(path: Path, *args: Any, **kwargs: Any) -> Any:
                fh = real_open(path, *args, **kwargs)
                return _FullFile(fh) if path.name.endswith(".zip.part") else fh

            patched.setattr(Path, "open", _open)
        elif where == "reduce":

            def _full(*_args: Any, **_kwargs: Any) -> Any:
                raise _no_space()

            patched.setattr(fillrun, "reduce_zip", _full)
        elif where == "reduce_wrapped":

            def _wrapped(*_args: Any, **_kwargs: Any) -> Any:
                raise FormatError("wrapped") from _no_space()

            patched.setattr(fillrun, "reduce_zip", _wrapped)
        else:
            real_write = fillrun._write_all

            def _half(fd: int, data: bytes) -> None:
                if b'"finished_file"' in data:
                    real_write(fd, data[: len(data) // 2])
                    raise _no_space()
                real_write(fd, data)

            patched.setattr(fillrun, "_write_all", _half)
        assert pull.run() == 4
    assert "no_space" in pull.err
    assert not pull.refused.exists()
    assert pull.run() == 0
    assert not pull.refused.exists()
    state = read_jsonl_log(pull.log, allow_truncated_tail=False)
    assert state.starts == 2
    assert len(state.finished) == 24
    assert state.truncated_lines == (1 if where == "log" else 0)


@pytest.mark.parametrize("error", [RuntimeError, PermissionError])
def test_unplanned_error_is_exit_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]) -> None:
    pull = _Pull(tmp_path, monkeypatch)

    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise error("content that must not be printed")

    with monkeypatch.context() as patched:
        patched.setattr(fillrun, "reduce_zip", _raise)
        assert pull.run() == 1
    assert error.__name__ in pull.err
    assert "content" not in pull.err
    assert not pull.refused.exists()
    assert b'"kind": "error"' in pull.log.read_bytes()
    assert pull.run() == 0


def test_read_error_wrapped_by_reduce_zip_is_not_a_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)

    def _wrapped(*_args: Any, **_kwargs: Any) -> Any:
        raise FormatError("wrapped") from OSError(errno.EIO, "content that must not be printed")

    with monkeypatch.context() as patched:
        patched.setattr(fillrun, "reduce_zip", _wrapped)
        assert pull.run() == 1
    assert "OSError" in pull.err
    assert "content" not in pull.err
    assert not pull.refused.exists()
    assert pull.run() == 0


def test_a_failing_log_or_refusal_file_does_not_hide_the_first_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    real_write = fillrun._write_all

    def _stop_lines_fail(fd: int, data: bytes) -> None:
        if b'"stop"' in data:
            raise _no_space()
        real_write(fd, data)

    def _no_refusal_file(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("no")

    monkeypatch.setattr(fillrun, "_write_all", _stop_lines_fail)
    monkeypatch.setattr(fillrun, "_write_refusal_bytes", _no_refusal_file)
    del pull.objects[_month_key(pull.sym, "2023-01")]
    assert pull.run() == 2
    assert "not_found" in pull.err
    assert "refusal file not written" in pull.err


P1 = b'{"event": "retr'
MARKED = b'{"event": "start", "repaired_truncated_line": true, "symbol": "COINAUSDT"}'
# name: (bytes of the log after two crashes, broken lines, starts)
TAILS = {
    "newline": (P1 + b"\n", 1, 0),
    "two_partials": (P1 + b"\n" + MARKED[:20], 2, 0),
    "whole_start": (P1 + b"\n" + MARKED, 1, 1),
    "alone": (P1, 1, 0),
}


@pytest.mark.parametrize("tail", sorted(TAILS))
def test_log_after_two_crashes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tail: str) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    raw, broken, starts = TAILS[tail]
    pull.log.write_bytes(raw)
    assert pull.run() == 0
    state = read_jsonl_log(pull.log, allow_truncated_tail=False)
    assert (state.truncated_lines, state.starts, len(state.finished)) == (broken, starts + 1, 24)


@pytest.mark.parametrize("tail", sorted(TAILS))
def test_log_after_three_crashes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tail: str) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    raw, broken, starts = TAILS[tail]
    pull.log.write_bytes(raw + (b"" if raw.endswith(b"\n") else b"\n") + MARKED[:30])
    assert pull.run() == 0
    state = read_jsonl_log(pull.log, allow_truncated_tail=False)
    assert (state.truncated_lines, state.starts, len(state.finished)) == (broken + 1, starts + 1, 24)


@pytest.mark.parametrize(
    "follower",
    [
        b'{"event": "start", "symbol": "COINAUSDT"}\n',
        b'{"event": "start", "symbol": "COINAUSDT"}',
        b'{"event": "finished_file", "period": "2023-01"}\n',
    ],
)
def test_broken_line_followed_by_anything_else_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, follower: bytes
) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    pull.log.write_bytes(P1 + b"\n" + follower)
    assert pull.run() == 2
    assert pull.rule() == "corrupt_log"
    assert "corrupt_log" in pull.err
    assert pull.opener.calls == []


def test_contradicting_log_leaves_the_refusal_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    pull.log.write_bytes(b'{"event": "finished_file", "period": "2023-01-01"}\n')
    assert pull.run() == 2
    assert pull.rule() == "conflicting_log"
    state = read_jsonl_log(pull.log, allow_truncated_tail=False)
    assert state.starts == 1
    assert state.events[-1]["kind"] == "refusal"


def test_refusal_file_whose_content_failed_still_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    real_fsync = fillrun.os.fsync

    def _fsync(fd: int) -> None:
        if pull.refused.exists():
            raise _no_space()
        real_fsync(fd)

    good = pull.objects.pop(_month_key(pull.sym, "2023-01"))
    with monkeypatch.context() as patched:
        patched.setattr(fillrun.os, "fsync", _fsync)
        assert pull.run() == 2
    assert pull.refused.is_file()
    assert "not_found" in pull.err

    pull.objects[_month_key(pull.sym, "2023-01")] = good
    pull.refused.write_bytes(b"")
    assert pull.run() == 2
    assert pull.opener.calls == []
    assert "refusal_file_exists" in pull.err


class _Crash(BaseException):
    pass


def test_crash_between_two_daily_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch, unordered_month="2023-02")
    opener = _ScriptedOpener(pull.objects)
    opener.scripts[_day_key(pull.sym, "2023-02-03")] = [_Crash()]
    with pytest.raises(_Crash):
        pull.run(opener, sort_limit_rows=2)
    assert pull.run(sort_limit_rows=2) == 0
    assert pull.opener.calls[0] == _day_key(pull.sym, "2023-02-03")
    assert _month_key(pull.sym, "2023-02") not in pull.opener.calls
    assert len(read_jsonl_log(pull.log, allow_truncated_tail=False).finished) == 51


def test_cut_checksum_file_is_asked_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    key = f"{_month_key(pull.sym, '2023-01')}.CHECKSUM"
    body = pull.objects[key]
    opener = _ScriptedOpener(pull.objects)
    opener.scripts[key] = [
        _FakeResponse(body[:-3], headers={"Content-Length": str(len(body))}),
        _FakeResponse(body, fail_after_bytes=4, fail_exc=ConnectionResetError()),
    ]
    assert pull.run(opener) == 0
    assert opener.calls.count(key) == 3
    assert len(read_jsonl_log(pull.log).retries) == 2


def test_default_opener_refuses_redirects_and_body_is_read_in_blocks(tmp_path: Path) -> None:
    assert any(isinstance(handler, _NoRedirect) for handler in fillrun._build_default_opener().handlers)

    sizes: list[int] = []

    class _Sized(_FakeResponse):
        def read(self, amt: int = -1) -> bytes:
            sizes.append(amt)
            return super().read(amt)

    body = bytes(3 * 1024 * 1024 + 5)
    got = download_file("k", tmp_path / "x.zip", allowed={"k"}, opener=lambda *_a, **_k: _Sized(body))
    assert got == len(body)
    assert len(sizes) >= 4
    assert all(0 < size <= 1024 * 1024 for size in sizes)


def test_daily_keys_of_february_2024() -> None:
    expected = tuple(
        f"data/futures/um/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2024-02-{day:02d}.zip" for day in range(1, 30)
    )
    assert daily_keys("BTCUSDT", 2024, 2) == expected


def test_lock_stops_a_second_pull_of_the_same_coin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    seen: list[tuple[int, str, int]] = []
    other = SYMBOLS_10[1]
    other_objects = _build_symbol_archive_objects(other)
    key = _month_key(pull.sym, "2023-02")

    def _while_held(_req: Any) -> Any:
        before = (_snapshot(pull.data), _snapshot(pull.scratch))
        second = _ScriptedOpener(pull.objects)
        code = pull.run(second)
        second_err = pull.err
        assert (_snapshot(pull.data), _snapshot(pull.scratch)) == before
        assert second.calls == []
        scratch = tmp_path / "scratch_other"
        scratch.mkdir()
        other_code = pull.run(_ScriptedOpener(other_objects), symbol=other, scratch_dir=scratch)
        seen.append((code, second_err, other_code))
        return _FakeResponse(pull.objects[key])

    opener = _ScriptedOpener(pull.objects)
    opener.scripts[key] = [_while_held]
    assert pull.run(opener) == 0
    assert len(seen) == 1
    assert seen[0][0] == 1
    assert "locked" in seen[0][1]
    assert seen[0][2] == 0


def test_take_over_read_error_is_not_a_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    assert pull.run() == 0
    real_read = Path.read_text

    def _read(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.name.endswith("-2023-01.json"):
            raise PermissionError("no")
        return real_read(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", _read)
        assert pull.run() == 1
    assert "PermissionError" in pull.err
    assert not pull.refused.exists()
    assert pull.run() == 0


@pytest.mark.parametrize("short", ["data", "scratch"])
def test_free_space_of_both_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short: str) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    assert pull.run(free_bytes_fn=lambda p: 99 if p.name == short else 10_000_000) == 4
    assert pull.opener.calls == []
    assert not pull.refused.exists()


def test_take_over_removes_only_unfinished_paths(tmp_path: Path) -> None:
    paths = {name: tmp_path / name for name in ("done", "half", "absent", "other")}
    for name in ("done", "half", "other"):
        paths[name].write_bytes(b"x")
    verified: list[tuple[str, Any]] = []
    take_over(
        [("p1", [paths["done"]]), ("p2", [paths["half"], paths["absent"]])],
        {"p1": {"k": 1}},
        lambda period, entry: verified.append((period, entry)),
    )
    assert verified == [("p1", {"k": 1})]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["done", "other"]


# --- Second round: score ---


class _Score:
    """Small reduced data of ten coins and a `score` through `main` with fake scoring."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.rec_path, rec_sha = _write_test_record(root / "record.json")
        monkeypatch.setattr(fillrun, "EXPECTED_RECORD_SHA256", rec_sha)
        monkeypatch.setattr(fillrun, "EXPECTED_REGISTRATION_SHA256", TEST_REG_SHA)
        monkeypatch.setattr(np, "__version__", "2.5.4")
        self.data = _build_24_month_reduced_data(root / "data")
        self.out = root / "out"
        self.out.mkdir()
        self.scored: list[str] = []
        monkeypatch.setattr(fillrun, "score_coin", self.fake_score_coin)
        monkeypatch.setattr(fillrun, "check_posting_times", lambda *_a, **_k: None)

    def fake_score_coin(self, _paths: Any, **kwargs: Any) -> CoinOrders:
        self.scored.append(kwargs["symbol"])
        rows = _make_filled_block(
            coin=kwargs["coin_index"], t=MONTH_STARTS_MS[0] + 10_000, buy_price=100.0, buy_ref_60=99.98
        )
        return CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())

    def run(self, *, commit: str = TEST_COMMIT, spec: str | None = None) -> int:
        return main(
            [
                "score",
                "--record",
                str(self.rec_path),
                "--data",
                str(self.data),
                "--out",
                str(self.out),
                "--spec-sha256",
                fillrun.SPEC_SHA256 if spec is None else spec,
                "--code-commit",
                commit,
            ]
        )


def _rewrite_reduced(path: Path, ids: list[int] | None = None, *, rows_in_manifest: int | None = None) -> None:
    """Change one reduced file and keep its manifest's hash right, so only the named rule is broken."""
    manifest_path = path.with_suffix(".json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if ids is not None:
        table = pq.read_table(path)
        table = table.set_column(0, table.schema.field(0), pa.array(ids, type=pa.int64()))
        pq.write_table(table, path)
        new_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest["output_sha256"] = new_sha
        log_path = path.parents[1] / f"pull-{manifest['symbol']}.jsonl"
        period = manifest["period"]
        lines = []
        for line in log_path.read_text(encoding="utf-8").splitlines():
            ev = json.loads(line)
            if ev.get("event") == "finished_file" and ev.get("period") == period:
                ev["output_sha256"] = new_sha
            lines.append(json.dumps(ev, sort_keys=True, ensure_ascii=True) + "\n")
        log_path.write_text("".join(lines), encoding="utf-8")
    if rows_in_manifest is not None:
        manifest["rows"] = rows_in_manifest
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


PRE_CHECKS = {
    "ids_overlap": "StreamError",
    "ids_repeat": "StreamError",
    "missing_day": "CoverageError",
    "row_count": "FormatError",
    "space": "out_space",
    "no_log": "missing_pull_log",
    "commit": "bad_code_commit",
    "refusal": "refusal_file_exists",
    "changed_byte": "FormatError",
    "numpy": "bad_numpy_version",
    "spec": "bad_spec_sha256",
    "manifest_nan": "bad_manifest",
    "manifest_inf": "bad_manifest",
    "manifest_no_path_taken": "bad_manifest",
    "cut_log": "corrupt_log",
}


def test_score_pre_checks_leave_the_output_folder_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    score = _Score(tmp_path, monkeypatch)
    sym = SYMBOLS_10[-1]
    february = score.data / sym / f"{sym}-aggTrades-2023-02.parquet"
    original = _snapshot(score.data)

    def _restore() -> None:
        for p in [p for p in score.data.rglob("*") if p.is_file()]:
            p.unlink()
        for name, body in original.items():
            (score.data / name).write_bytes(body)

    def _missing_day() -> None:
        src = tmp_path / "days"
        src.mkdir()
        for day in range(1, 29):
            period = f"2023-02-{day:02d}"
            t_ms = MONTH_STARTS_MS[1] + (day - 1) * 86_400_000
            zb, cb = _make_aggtrades_zip(sym, period, [(2 + day, t_ms, 100.0, 1.0, True)])
            zpath = src / f"{sym}-aggTrades-{period}.zip"
            zpath.write_bytes(zb)
            zpath.with_name(f"{zpath.name}.CHECKSUM").write_bytes(cb)
            reduce_zip(zpath, score.data / sym)
        february.unlink()
        february.with_suffix(".json").unlink()
        (score.data / sym / f"{sym}-aggTrades-2023-02-14.parquet").unlink()

    for case, expected in PRE_CHECKS.items():
        with monkeypatch.context() as patched:
            kwargs: dict[str, Any] = {}
            if case == "ids_overlap":
                _rewrite_reduced(february, [2, 3])
            elif case == "ids_repeat":
                _rewrite_reduced(february, [50, 50])
            elif case == "missing_day":
                _missing_day()
            elif case == "row_count":
                _rewrite_reduced(february, rows_in_manifest=3)
            elif case == "space":
                patched.setattr(fillrun, "MIN_OUT_FREE_BYTES", 2**62)
            elif case == "no_log":
                (score.data / f"pull-{sym}.jsonl").unlink()
            elif case == "commit":
                kwargs["commit"] = "abc"
            elif case == "refusal":
                (score.data / f"refused-{sym}.json").write_bytes(b"")
            elif case == "changed_byte":
                raw = bytearray(february.read_bytes())
                raw[-1] ^= 1
                february.write_bytes(bytes(raw))
            elif case == "numpy":
                patched.setattr(np, "__version__", "2.5.3")
            elif case == "spec":
                kwargs["spec"] = "0" * 64
            elif case in ("manifest_nan", "manifest_inf"):
                manifest_path = february.with_suffix(".json")
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["rows_outside_period"] = float("nan") if case == "manifest_nan" else float("inf")
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            elif case == "manifest_no_path_taken":
                manifest_path = february.with_suffix(".json")
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                del manifest["path_taken"]
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            elif case == "cut_log":
                log_path = score.data / f"pull-{sym}.jsonl"
                log_path.write_bytes(log_path.read_bytes() + b'{"event": "finis')
            assert score.run(**kwargs) == 2, case
        captured = capsys.readouterr()
        assert captured.out == "", case
        assert len(captured.err.splitlines()) == 1, case
        coin_step = expected.endswith("Error") or case == "no_log" or expected in ("bad_manifest", "corrupt_log")
        step = f"pre-check {sym}" if coin_step else "pre-check"
        assert f"STOPPED score {step}, start not spent: {expected}" in captured.err, case
        assert expected in captured.err, case
        assert list(score.out.iterdir()) == [], case
        assert score.scored == [], case
        _restore()

    assert score.run() == 0


class _BrokenStdout(io.StringIO):
    def __init__(self, fail_on: str) -> None:
        super().__init__()
        self.fail_on = fail_on

    def write(self, text: str) -> int:
        if text.startswith(self.fail_on):
            raise BrokenPipeError
        return super().write(text)


@pytest.mark.parametrize("fail_on", [SYMBOLS_10[0], "scored.json"])
def test_printing_never_stops_the_scoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, fail_on: str
) -> None:
    score = _Score(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "stdout", _BrokenStdout(fail_on))
    assert score.run() == 1
    assert score.scored == list(SYMBOLS_10)
    assert len(json.loads((score.out / "scored.json").read_text(encoding="utf-8"))["files"]) == 20
    assert capsys.readouterr().err == "scored, output not printed\n"


def test_silenced_stdout_keeps_the_exit_code_of_a_broken_pipe() -> None:
    # In a process of its own, because the fault is the flush Python does at exit.
    code = (
        "import sys\n"
        "from horizon.st1 import fillrun\n"
        "sys.stdin.readline()\n"
        "try:\n"
        "    print('line', flush=True)\n"
        "except OSError:\n"
        "    fillrun._silence_stdout()\n"
        "    raise SystemExit(1)\n"
    )
    root = Path(fillrun.__file__).parents[2]
    pipe = subprocess.PIPE
    with subprocess.Popen([sys.executable, "-c", code], cwd=root, stdin=pipe, stdout=pipe, stderr=pipe) as proc:
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        proc.stdout.close()
        proc.stdin.write(b"go\n")
        proc.stdin.close()
        assert proc.stderr.read() == b""
        assert proc.wait() == 1


def test_full_read_before_the_start_scores_and_prints_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    score = _Score(tmp_path, monkeypatch)
    real_iter = fillrun.iter_rows
    seen: list[tuple[list[str], str, bool, str]] = []

    def _iter(paths: Any, **kwargs: Any) -> Any:
        for chunk in real_iter(paths, **kwargs):
            started = (score.out / "started.json").exists()
            seen.append((list(score.scored), capsys.readouterr().out, started, kwargs["symbol"]))
            yield chunk

    monkeypatch.setattr(fillrun, "iter_rows", _iter)
    assert score.run() == 0
    assert len(seen) == 240
    assert all(entry[:3] == ([], "", False) for entry in seen)
    assert sorted({entry[3] for entry in seen}) == list(SYMBOLS_10)


def test_guard_stops_score_before_a_draw_with_the_registered_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_score_coin = fillrun.score_coin
    score = _Score(tmp_path, monkeypatch)
    monkeypatch.setattr(fillrun, "score_coin", real_score_coin)
    monkeypatch.setattr(fillrun, "POST_SEED", 20270401)
    with pytest.raises(_RegisteredSeedDrawn):
        score.run()
    assert [p.name for p in score.out.iterdir()] == ["started.json"]
    assert (score.data / "score-started.json").is_file()


def _assert_all_pull_locks_free(data_dir: Path) -> None:
    fds: list[int] = []
    try:
        for sym in SYMBOLS_10:
            fd = take_lock(data_dir / f".pull-{sym}.lock")
            assert fd is not None, f"lock for {sym} was still held"
            fds.append(fd)
    finally:
        for fd in fds:
            os.close(fd)


def test_item1_score_holds_ten_locks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    score = _Score(tmp_path, monkeypatch)

    # 1. One lock held from outside -> pull_running, empty out, no mark, other nine locks free.
    held_sym = SYMBOLS_10[5]
    held_fd = take_lock(score.data / f".pull-{held_sym}.lock")
    assert held_fd is not None
    try:
        assert score.run() == 2
        err = capsys.readouterr().err
        assert err == f"STOPPED score pre-check, start not spent: pull_running: .pull-{held_sym}.lock\n"
        assert list(score.out.iterdir()) == []
        assert not (score.data / "score-started.json").exists()
        for sym in SYMBOLS_10:
            if sym == held_sym:
                continue
            fd = take_lock(score.data / f".pull-{sym}.lock")
            assert fd is not None, f"lock for {sym} leaked"
            os.close(fd)
    finally:
        os.close(held_fd)

    # 2. The search for refusal files and the reading of the logs happen while all ten locks are held.
    held_at: list[tuple[str, bool]] = []
    real_present = fillrun._present
    real_read_log = fillrun.read_jsonl_log

    def _all_held() -> bool:
        for sym in SYMBOLS_10:
            fd = take_lock(score.data / f".pull-{sym}.lock")
            if fd is not None:
                os.close(fd)
                return False
        return True

    def _spy_present(path: Path) -> bool:
        if path.name.startswith("refused-"):
            held_at.append(("refused", _all_held()))
        return real_present(path)

    def _spy_read_log(path: Path, **kwargs: Any) -> Any:
        held_at.append(("log", _all_held()))
        return real_read_log(path, **kwargs)

    ref_path = score.data / f"refused-{SYMBOLS_10[2]}.json"
    ref_path.write_text("{}", encoding="utf-8")
    with monkeypatch.context() as patched:
        patched.setattr(fillrun, "_present", _spy_present)
        patched.setattr(fillrun, "read_jsonl_log", _spy_read_log)
        assert score.run() == 2
        assert "refusal_file_exists" in capsys.readouterr().err
        _assert_all_pull_locks_free(score.data)
        ref_path.unlink()
        (score.data / f"pull-{SYMBOLS_10[1]}.jsonl").rename(tmp_path / "log_aside")
        assert score.run() == 2
        assert "missing_pull_log" in capsys.readouterr().err
        _assert_all_pull_locks_free(score.data)
    assert held_at == [("refused", True)] * 13 + [("log", True)]

    # 3. Error in fourth coin -> all ten locks free afterward.
    score_err = _Score(tmp_path / "err_case", monkeypatch)

    def _boom_fourth(paths: Any, **kwargs: Any) -> CoinOrders:
        if kwargs["coin_index"] == 3:
            raise RuntimeError("fourth failed")
        return score_err.fake_score_coin(paths, **kwargs)

    monkeypatch.setattr(fillrun, "score_coin", _boom_fourth)
    assert score_err.run() == 2
    assert f"STOPPED score scoring {SYMBOLS_10[3]}, start spent: RuntimeError" in capsys.readouterr().err
    _assert_all_pull_locks_free(score_err.data)

    # 4. While scoring a coin, all ten locks are held; after normal exit, all ten are free.
    score_ok = _Score(tmp_path / "ok_case", monkeypatch)
    seen_held: list[bool] = []

    def _check_held(paths: Any, **kwargs: Any) -> CoinOrders:
        for sym in SYMBOLS_10:
            fd = take_lock(score_ok.data / f".pull-{sym}.lock")
            seen_held.append(fd is None)
            if fd is not None:
                os.close(fd)
        return score_ok.fake_score_coin(paths, **kwargs)

    monkeypatch.setattr(fillrun, "score_coin", _check_held)
    assert score_ok.run() == 0
    capsys.readouterr()
    assert len(seen_held) == 100
    assert all(seen_held)
    _assert_all_pull_locks_free(score_ok.data)


def test_item2_score_files_against_pull_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    score = _Score(tmp_path, monkeypatch)
    sym = SYMBOLS_10[1]
    log_path = score.data / f"pull-{sym}.jsonl"
    orig_log = log_path.read_bytes()
    feb_pq = score.data / sym / f"{sym}-aggTrades-2023-02.parquet"

    def _rewrite_log(transform: Any) -> None:
        events = [json.loads(line) for line in orig_log.decode("ascii").splitlines()]
        new_events = transform(events)
        log_path.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in new_events), encoding="ascii")

    # 1. not_in_pull_log
    _rewrite_log(
        lambda evs: [e for e in evs if not (e.get("event") == "finished_file" and e.get("period") == "2023-02")]
    )
    assert score.run() == 2
    err = capsys.readouterr().err
    assert err == f"STOPPED score pre-check {sym}, start not spent: not_in_pull_log: {feb_pq.name}\n"
    assert list(score.out.iterdir()) == []
    assert not (score.data / "score-started.json").exists()

    # 2. pull_log_sha256_mismatch (different hash)
    def _bad_sha(evs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for e in evs:
            if e.get("event") == "finished_file" and e.get("period") == "2023-02":
                e["output_sha256"] = "0" * 64
        return evs

    _rewrite_log(_bad_sha)
    assert score.run() == 2
    err = capsys.readouterr().err
    assert err == f"STOPPED score pre-check {sym}, start not spent: pull_log_sha256_mismatch: {feb_pq.name}\n"

    # 3. pull_log_sha256_mismatch (missing hash)
    def _no_sha(evs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for e in evs:
            if e.get("event") == "finished_file" and e.get("period") == "2023-02":
                del e["output_sha256"]
        return evs

    _rewrite_log(_no_sha)
    assert score.run() == 2
    err = capsys.readouterr().err
    assert err == f"STOPPED score pre-check {sym}, start not spent: pull_log_sha256_mismatch: {feb_pq.name}\n"

    # 4. pull_log_extra_period
    def _extra(evs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        evs.insert(
            -1,
            {
                "event": "finished_file",
                "period": "2023-02-01",
                "output_sha256": "1" * 64,
                "time": FIXED_NOW.isoformat(),
            },
        )
        return evs

    _rewrite_log(_extra)
    assert score.run() == 2
    err = capsys.readouterr().err
    assert err == f"STOPPED score pre-check {sym}, start not spent: pull_log_extra_period: {log_path.name}\n"

    # 5. Month made of 31 daily files (2024-12, the last month) all in the log succeeds.
    log_path.write_bytes(orig_log)
    dec_pq = score.data / sym / f"{sym}-aggTrades-2024-12.parquet"
    dec_js = dec_pq.with_suffix(".json")
    dec_pq.unlink()
    dec_js.unlink()
    src = tmp_path / "daily_src"
    src.mkdir()
    daily_events: list[dict[str, Any]] = [
        {"event": "month_unordered", "period": "2024-12", "source_name": f"{sym}-aggTrades-2024-12.zip"}
    ]
    for day in range(1, 32):
        period = f"2024-12-{day:02d}"
        t_ms = MONTH_STARTS_MS[23] + (day - 1) * 86_400_000
        zb, cb = _make_aggtrades_zip(sym, period, [(100 + day, t_ms, 100.0, 1.0, True)])
        zp = src / f"{sym}-aggTrades-{period}.zip"
        zp.write_bytes(zb)
        zp.with_name(f"{zp.name}.CHECKSUM").write_bytes(cb)
        manifest = reduce_zip(zp, score.data / sym)
        daily_events.append(
            {
                "event": "finished_file",
                "period": period,
                "cadence": "daily",
                "source_name": manifest["source_name"],
                "output_name": manifest["output_name"],
                "output_sha256": manifest["output_sha256"],
                "rows": manifest["rows"],
                "path_taken": manifest["path_taken"],
                "source_bytes": manifest["source_bytes"],
                "output_bytes": manifest["output_bytes"],
                "time": FIXED_NOW.isoformat(),
            }
        )
    _rewrite_log(
        lambda evs: (
            [e for e in evs if not (e.get("event") == "finished_file" and e.get("period") == "2024-12")][:-1]
            + daily_events
            + [evs[-1]]
        )
    )
    assert score.run() == 0
    capsys.readouterr()


def test_free_space_for_the_output_is_five_gib() -> None:
    assert fillrun.MIN_OUT_FREE_BYTES == 5_368_709_120


def test_item3_score_free_space_checked_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    score = _Score(tmp_path, monkeypatch)
    real_iter = fillrun.iter_rows
    read_coins: list[str] = []

    def _spy_iter(paths: Any, **kwargs: Any) -> Any:
        read_coins.append(kwargs["symbol"])
        yield from real_iter(paths, **kwargs)

    disk_calls = 0

    def _disk_usage(_path: Path) -> Any:
        nonlocal disk_calls
        disk_calls += 1
        free = fillrun.MIN_OUT_FREE_BYTES if disk_calls == 1 else fillrun.MIN_OUT_FREE_BYTES - 1
        return type("_Usage", (), {"free": free})()

    monkeypatch.setattr(fillrun, "iter_rows", _spy_iter)
    monkeypatch.setattr(fillrun.shutil, "disk_usage", _disk_usage)
    assert score.run() == 2
    assert capsys.readouterr().err == f"STOPPED score pre-check, start not spent: out_space: {score.out.name}\n"
    assert disk_calls == 2
    assert read_coins == list(SYMBOLS_10)
    assert not (score.data / "score-started.json").exists()
    assert not (score.out / "started.json").exists()
    assert list(score.out.iterdir()) == []


def test_item4_start_mark_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    # 1. Mark content, mode 400, same time as started.json, clock called twice only, second start refused.
    score = _Score(tmp_path / "normal", monkeypatch)
    t_start = datetime(2026, 9, 2, 10, 0, 0, tzinfo=UTC)
    t_end = datetime(2026, 9, 2, 10, 5, 0, tzinfo=UTC)
    clock_calls = 0

    def _clock() -> datetime:
        nonlocal clock_calls
        clock_calls += 1
        return t_start if clock_calls == 1 else t_end

    assert run_score(
        record_path=score.rec_path,
        data_dir=score.data,
        out_dir=score.out,
        spec_sha256=SPEC_SHA256,
        code_commit=TEST_COMMIT,
        post_seed=68_401,
        clock=_clock,
        stdout=io.StringIO(),
    )
    assert clock_calls == 2
    mark_path = score.data / "score-started.json"
    assert stat.S_IMODE(mark_path.stat().st_mode) == 0o400
    mark_bytes = mark_path.read_bytes()
    mark = json.loads(mark_bytes.decode("utf-8"))
    started = json.loads((score.out / "started.json").read_text(encoding="utf-8"))
    assert mark == {
        "time": started["time"],
        "commit": TEST_COMMIT,
        "spec_sha256": SPEC_SHA256,
        "out_dir": str(score.out.resolve()),
    }

    # status.spent is True at the beginning when mark exists (even with new empty out_dir).
    fresh_out = tmp_path / "fresh_out"
    fresh_out.mkdir()
    st_mark = fillrun.RunStatus()
    with pytest.raises(RefusalError) as exc_mark:
        run_score(
            record_path=score.rec_path,
            data_dir=score.data,
            out_dir=fresh_out,
            spec_sha256=SPEC_SHA256,
            code_commit=TEST_COMMIT,
            post_seed=68_401,
            status=st_mark,
        )
    assert exc_mark.value.rule == "start_mark_exists"
    assert exc_mark.value.file_name == "score-started.json"
    assert st_mark.step == "pre-check"
    assert st_mark.spent is True
    assert mark_path.read_bytes() == mark_bytes
    assert list(fresh_out.iterdir()) == []

    # Through main with fresh empty out_dir.
    score.out = fresh_out
    assert score.run() == 2
    assert capsys.readouterr().err == "STOPPED score pre-check, start spent: start_mark_exists: score-started.json\n"
    assert mark_path.read_bytes() == mark_bytes

    # 2. First run dies in fourth coin -> second start into empty out_dir refused and mark byte-identical.
    s_die = _Score(tmp_path / "die4", monkeypatch)

    def _die_fourth(paths: Any, **kwargs: Any) -> CoinOrders:
        if kwargs["coin_index"] == 3:
            raise RuntimeError("boom")
        return s_die.fake_score_coin(paths, **kwargs)

    monkeypatch.setattr(fillrun, "score_coin", _die_fourth)
    assert s_die.run() == 2
    capsys.readouterr()
    die_mark = (s_die.data / "score-started.json").read_bytes()
    s_die.out = tmp_path / "die4_out2"
    s_die.out.mkdir()
    assert s_die.run() == 2
    assert capsys.readouterr().err == "STOPPED score pre-check, start spent: start_mark_exists: score-started.json\n"
    assert (s_die.data / "score-started.json").read_bytes() == die_mark

    # 3. Failing flush of data_dir -> mark removed, start not spent, next start succeeds.
    s_dsync = _Score(tmp_path / "dsync", monkeypatch)
    real_sync = fillrun._sync_dir
    sync_calls: list[Path] = []

    def _fail_data_sync(folder: Path) -> None:
        sync_calls.append(folder)
        if folder == s_dsync.data and len(sync_calls) == 1:
            raise OSError(errno.EIO, "data sync fail")
        real_sync(folder)

    monkeypatch.setattr(fillrun, "_sync_dir", _fail_data_sync)
    assert s_dsync.run() == 2
    assert capsys.readouterr().err == "STOPPED score pre-check, start not spent: OSError\n"
    assert not (s_dsync.data / "score-started.json").exists()
    assert not (s_dsync.out / "started.json").exists()
    assert s_dsync.run() == 0
    capsys.readouterr()

    # 4. Failing write of started.json -> mark removed, data_dir flushed, start not spent, next start succeeds.
    s_wfail = _Score(tmp_path / "wfail", monkeypatch)
    real_wjson = fillrun._write_exclusive_json
    w_syncs: list[tuple[Path, bool]] = []

    def _spy_sync_w(folder: Path) -> None:
        w_syncs.append((folder, (s_wfail.data / "score-started.json").exists()))
        real_sync(folder)

    def _fail_started_write(path: Path, payload: Any, *, readonly: bool = False) -> tuple[int, str]:
        if path.name == "started.json":
            raise OSError(errno.ENOSPC, "no space")
        return real_wjson(path, payload, readonly=readonly)

    monkeypatch.setattr(fillrun, "_sync_dir", _spy_sync_w)
    monkeypatch.setattr(fillrun, "_write_exclusive_json", _fail_started_write)
    assert s_wfail.run() == 2
    assert capsys.readouterr().err == "STOPPED score pre-check, start not spent: OSError\n"
    assert not (s_wfail.data / "score-started.json").exists()
    assert not (s_wfail.out / "started.json").exists()
    assert w_syncs == [(s_wfail.data, True), (s_wfail.data, False)]
    monkeypatch.setattr(fillrun, "_write_exclusive_json", real_wjson)
    monkeypatch.setattr(fillrun, "_sync_dir", real_sync)
    assert s_wfail.run() == 0
    capsys.readouterr()

    # An interrupt right after the mark was written, and one at the writing of started.json:
    # the mark goes, the start is not spent, the next start succeeds.
    for number, name in enumerate(("score-started.json", "started.json")):
        s_int = _Score(tmp_path / f"interrupt{number}", monkeypatch)

        def _interrupt(path: Path, payload: Any, *, readonly: bool = False, at: str = name) -> tuple[int, str]:
            if path.name == at == "started.json":
                raise KeyboardInterrupt
            done = real_wjson(path, payload, readonly=readonly)
            if path.name == at:
                raise KeyboardInterrupt
            return done

        with monkeypatch.context() as patched:
            patched.setattr(fillrun, "_write_exclusive_json", _interrupt)
            assert s_int.run() == 2
        assert capsys.readouterr().err == "STOPPED score pre-check, start not spent: KeyboardInterrupt\n"
        assert not (s_int.data / "score-started.json").exists()
        assert list(s_int.out.iterdir()) == []
        assert s_int.run() == 0
        capsys.readouterr()

    # A mark that appears after the first look is not this command's: it is refused and never removed.
    s_foreign = _Score(tmp_path / "foreign", monkeypatch)
    foreign = s_foreign.data / "score-started.json"

    def _foreign_mark(path: Path, payload: Any, *, readonly: bool = False) -> tuple[int, str]:
        if path == foreign:
            foreign.write_bytes(b"another start")
        return real_wjson(path, payload, readonly=readonly)

    with monkeypatch.context() as patched:
        patched.setattr(fillrun, "_write_exclusive_json", _foreign_mark)
        assert s_foreign.run() == 2
    assert capsys.readouterr().err == "STOPPED score pre-check, start spent: start_mark_exists: score-started.json\n"
    assert foreign.read_bytes() == b"another start"
    assert list(s_foreign.out.iterdir()) == []

    # The output folder fails at the writing of started.json and at every look after it: nobody can tell
    # whether the file is there, so the mark stays and the line says that the start is spent.
    s_blind = _Score(tmp_path / "blind", monkeypatch)
    real_present = fillrun._present
    failed = False

    def _fail_out(path: Path, payload: Any, *, readonly: bool = False) -> tuple[int, str]:
        nonlocal failed
        if path.name == "started.json":
            failed = True
            raise OSError(errno.EIO, "out folder fails")
        return real_wjson(path, payload, readonly=readonly)

    def _blind_present(path: Path) -> bool:
        if failed and path.name == "started.json":
            raise OSError(errno.EIO, "out folder fails")
        return real_present(path)

    with monkeypatch.context() as patched:
        patched.setattr(fillrun, "_write_exclusive_json", _fail_out)
        patched.setattr(fillrun, "_present", _blind_present)
        assert s_blind.run() == 2
        assert capsys.readouterr().err == "STOPPED score pre-check, start spent: OSError\n"
        assert (s_blind.data / "score-started.json").is_file()
        # The same look at the beginning of the next start: the mark alone decides.
        assert s_blind.run() == 2
    assert capsys.readouterr().err == ("STOPPED score pre-check, start spent: start_mark_exists: score-started.json\n")

    # 5. Failing flush of out_dir after started.json -> mark and started.json stay, start spent.
    s_osync = _Score(tmp_path / "osync", monkeypatch)

    def _fail_out_sync(folder: Path) -> None:
        if folder == s_osync.out:
            raise OSError(errno.EIO, "out sync fail")
        real_sync(folder)

    monkeypatch.setattr(fillrun, "_sync_dir", _fail_out_sync)
    assert s_osync.run() == 2
    assert capsys.readouterr().err == "STOPPED score started, start spent: OSError\n"
    assert (s_osync.data / "score-started.json").is_file()
    assert (s_osync.out / "started.json").is_file()

    # 6. status.spent is True at the beginning when only started.json is present.
    s_only_st = _Score(tmp_path / "only_st", monkeypatch)
    (s_only_st.out / "started.json").write_text("{}", encoding="utf-8")
    st_only = fillrun.RunStatus()
    with pytest.raises(RefusalError) as exc_ne:
        run_score(
            record_path=s_only_st.rec_path,
            data_dir=s_only_st.data,
            out_dir=s_only_st.out,
            spec_sha256=SPEC_SHA256,
            code_commit=TEST_COMMIT,
            post_seed=68_402,
            status=st_only,
        )
    assert exc_ne.value.rule == "out_dir_not_empty"
    assert st_only.spent is True

    # 7. At the beginning each of the two files is looked at by itself: when the look at one fails, the other
    # one still says that the start is spent.
    for there, blind in (("started.json", "score-started.json"), ("score-started.json", "started.json")):
        s_one = _Score(tmp_path / f"blind_{there}", monkeypatch)
        folder = s_one.out if there == "started.json" else s_one.data
        (folder / there).write_text("{}", encoding="utf-8")

        def _blind_to_one(path: Path, name: str = blind) -> bool:
            if path.name == name:
                raise OSError(errno.EIO, "look fails")
            return real_present(path)

        st_one = fillrun.RunStatus()
        with monkeypatch.context() as patched:
            patched.setattr(fillrun, "_present", _blind_to_one)
            patched.setattr(np, "__version__", "0.0.0")
            with pytest.raises(RefusalError) as exc_one:
                run_score(
                    record_path=s_one.rec_path,
                    data_dir=s_one.data,
                    out_dir=s_one.out,
                    spec_sha256=SPEC_SHA256,
                    code_commit=TEST_COMMIT,
                    post_seed=68_404,
                    status=st_one,
                )
        assert exc_one.value.rule == "bad_numpy_version"
        assert st_one.spent is True, there


def test_item5_score_flush_order_before_prints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    score = _Score(tmp_path, monkeypatch)
    real_sync = fillrun._sync_dir
    events: list[str] = []

    class _SpyOut(io.StringIO):
        def write(self, text: str) -> int:
            line = text.strip()
            if line.startswith("scored.json "):
                events.append("print:scored.json")
            elif line:
                events.append(f"print:{line}")
            return super().write(text)

    def _spy_sync(folder: Path) -> None:
        if folder == score.data:
            has_mark = (score.data / "score-started.json").is_file()
            has_started = (score.out / "started.json").is_file()
            events.append(f"sync:data:mark={has_mark}:started={has_started}")
        else:
            has_started = (score.out / "started.json").is_file()
            has_scored = (score.out / "scored.json").is_file()
            pairs = [
                sym
                for sym in SYMBOLS_10
                if (score.out / f"orders-{sym}.parquet").is_file() and (score.out / f"stream-{sym}.json").is_file()
            ]
            events.append(f"sync:out:started={has_started}:n={len(pairs)}:scored={has_scored}")
        real_sync(folder)

    monkeypatch.setattr(fillrun, "_sync_dir", _spy_sync)
    out = _SpyOut()
    assert run_score(
        record_path=score.rec_path,
        data_dir=score.data,
        out_dir=score.out,
        spec_sha256=SPEC_SHA256,
        code_commit=TEST_COMMIT,
        post_seed=68_403,
        stdout=out,
    )
    expected: list[str] = [
        "sync:data:mark=True:started=False",
        "sync:out:started=True:n=0:scored=False",
    ]
    for idx, sym in enumerate(SYMBOLS_10, start=1):
        expected.append(f"sync:out:started=True:n={idx}:scored=False")
        expected.append(f"print:{sym}")
    expected.append("sync:out:started=True:n=10:scored=True")
    expected.append("print:scored.json")
    assert events == expected


def test_guard_stops_figures_before_a_draw_with_the_registered_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(np, "__version__", "2.5.4")
    monkeypatch.setattr(fillrun, "BOOT_SEED", 20270402)
    spec_path = _write_test_spec(tmp_path, monkeypatch)
    coins = []
    for i, sym in enumerate(SYMBOLS_10):
        rows: list[dict[str, Any]] = []
        for start in MONTH_STARTS_MS[:24]:
            rows.extend(_make_filled_block(coin=i, t=start + 10_000, buy_price=100.0, buy_ref_60=99.98))
        coins.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())))
    out_dir = tmp_path / "out"
    scored_sha = _write_scored_bundle(out_dir, coins)
    report = tmp_path / "report"
    report.mkdir()
    argv = ["figures", "--out", str(out_dir), "--scored-sha256", scored_sha, "--report", str(report)]
    with pytest.raises(_RegisteredSeedDrawn):
        main([*argv, "--code-commit", TEST_COMMIT, "--spec", str(spec_path)])
    assert list(report.iterdir()) == []


def test_second_score_and_scored_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    score = _Score(tmp_path, monkeypatch)
    sym = SYMBOLS_10[0]
    log = score.data / f"pull-{sym}.jsonl"
    retry = {"event": "retry", "file_name": "f.zip", "reason": "URLError"}
    marked = {"event": "start", "repaired_truncated_line": True}
    log.write_bytes(
        log.read_bytes() + (json.dumps(retry) + "\n").encode() + P1 + b"\n" + (json.dumps(marked) + "\n").encode()
    )
    order: list[str] = []
    real_sync = fillrun._sync_dir

    def _sync(folder: Path) -> None:
        if folder == score.data:
            order.append(
                f"data mark={(folder / 'score-started.json').is_file()} "
                f"started={(score.out / 'started.json').is_file()}"
            )
        else:
            order.append(
                f"out started={(folder / 'started.json').is_file()} "
                f"coins={len(score.scored)} scored={(folder / 'scored.json').is_file()}"
            )
        real_sync(folder)

    monkeypatch.setattr(fillrun, "_sync_dir", _sync)
    assert score.run() == 0
    assert order == [
        "data mark=True started=False",
        "out started=True coins=0 scored=False",
        *[f"out started=True coins={i} scored=False" for i in range(1, 11)],
        "out started=True coins=10 scored=True",
    ]
    capsys.readouterr()

    scored = json.loads((score.out / "scored.json").read_text(encoding="utf-8"))
    assert scored["pull"][sym] == {
        "starts": 2,
        "retries": 1,
        "retry_details": [{"file_name": "f.zip", "reason": "URLError"}],
        "log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
        "truncated_lines": 1,
    }
    assert scored["pull"][SYMBOLS_10[1]]["truncated_lines"] == 0
    assert set(scored["pull"]) == set(SYMBOLS_10)
    keys = ("source_name", "source_sha256", "output_sha256", "rows", "path_taken", "rows_outside_period")
    expected_sources = []
    for coin in SYMBOLS_10:
        for manifest_path in sorted((score.data / coin).glob("*.json")):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            expected_sources.append({key: manifest[key] for key in keys})
    assert scored["sources"] == expected_sources
    assert scored["versions"] == {"python": platform.python_version(), "numpy": "2.5.4", "pyarrow": pa.__version__}
    assert scored["record_sha256"] == hashlib.sha256(score.rec_path.read_bytes()).hexdigest()
    module_dir = Path(fillrun.__file__).parent
    assert scored["code"]["modules"] == {
        name: hashlib.sha256((module_dir / name).read_bytes()).hexdigest()
        for name in ("aggtrades.py", "fillorders.py", "fillfigures.py", "fillrun.py")
    }

    started = (score.out / "started.json").read_bytes()
    assert score.run() == 2
    err = capsys.readouterr().err
    assert "out_dir_not_empty" in err
    assert "start spent" in err
    assert (score.out / "started.json").read_bytes() == started


@pytest.mark.parametrize("error", [ValueError("secret 1.2345"), KeyboardInterrupt()])
def test_error_in_the_fourth_coin_names_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, error: BaseException
) -> None:
    score = _Score(tmp_path, monkeypatch)

    def _fourth(paths: Any, **kwargs: Any) -> CoinOrders:
        if kwargs["coin_index"] == 3:
            raise error
        return score.fake_score_coin(paths, **kwargs)

    monkeypatch.setattr(fillrun, "score_coin", _fourth)
    assert score.run() == 2
    err = capsys.readouterr().err
    assert err == f"STOPPED score scoring {SYMBOLS_10[3]}, start spent: {type(error).__name__}\n"


# --- Second round: figures ---


def _small_bundle(tmp_path: Path) -> tuple[Path, str]:
    coins = []
    for i, sym in enumerate(SYMBOLS_10):
        rows = _make_filled_block(coin=i, t=MONTH_STARTS_MS[0] + 10_000, buy_price=100.0, buy_ref_60=99.98)
        coins.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())))
    out_dir = tmp_path / "out"
    return out_dir, _write_scored_bundle(out_dir, coins)


def test_figures_scored_json_and_spec_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr(np, "__version__", "2.5.4")
    measured: list[int] = []

    def _measure(coins: Any, **kwargs: Any) -> Any:
        measured.append(len(coins))
        return fillfigures.measure(coins, **{**kwargs, "boot_seed": 68_250})

    monkeypatch.setattr(fillrun, "measure", _measure)
    spec_path = _write_test_spec(tmp_path, monkeypatch)
    out_dir, scored_sha = _small_bundle(tmp_path)

    def _run(tag: str, spec: Path) -> tuple[int, str, str]:
        report = tmp_path / f"rep_{tag}"
        report.mkdir()
        argv = ["figures", "--out", str(out_dir), "--scored-sha256", scored_sha, "--report", str(report)]
        code = main([*argv, "--code-commit", TEST_COMMIT, "--spec", str(spec)])
        captured = capsys.readouterr()
        if code:
            assert captured.out == ""
            assert len(captured.err.splitlines()) == 1
            assert list(report.iterdir()) == []
        return code, captured.out, captured.err

    code, out, _err = _run("good", spec_path)
    assert code == 0
    assert json.loads(out)["known_limits"] == KNOWN_LIMITS

    wrong = tmp_path / "wrong.md"
    wrong.write_bytes(spec_path.read_bytes() + b"x\n")
    assert measured == [10]
    code, _out, err = _run("wrong_spec", wrong)
    assert code == 2
    assert "spec_sha256_mismatch" in err
    assert measured == [10]

    for tag, heading in (("no13", SPEC_LINES[4]), ("no14", SPEC_LINES[10])):
        raw = "\n".join(line for line in SPEC_LINES if line != heading).encode("ascii")
        other = tmp_path / f"{tag}.md"
        other.write_bytes(raw)
        with monkeypatch.context() as patched:
            patched.setattr(fillrun, "SPEC_SHA256", hashlib.sha256(raw).hexdigest())
            code, _out, err = _run(tag, other)
        assert code == 2
        assert "missing_spec_heading" in err

    scored_path = out_dir / "scored.json"
    changed = bytearray(scored_path.read_bytes())
    changed[5] ^= 1
    scored_path.write_bytes(bytes(changed))
    code, _out, err = _run("changed", spec_path)
    assert code == 2
    assert "scored_sha256_mismatch: scored.json" in err


# --- Third round: lock, score, main, figures, pull log, download, load_coins, take-over ---


def test_take_lock_contended_released_and_preserves_content(tmp_path: Path) -> None:
    lock_path = tmp_path / ".pull.lock"
    lock_path.write_bytes(b"kept")
    first = take_lock(lock_path)
    assert first is not None
    try:
        assert take_lock(lock_path) is None
    finally:
        os.close(first)
    third = take_lock(lock_path)
    assert third is not None
    os.close(third)
    assert lock_path.read_bytes() == b"kept"


def test_score_sync_error_after_start_reports_started_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    score = _Score(tmp_path, monkeypatch)
    real_sync = fillrun._sync_dir

    def _fail_out_sync(folder: Path) -> None:
        if folder == score.out:
            raise OSError(errno.EIO, "sync failed")
        real_sync(folder)

    monkeypatch.setattr(fillrun, "_sync_dir", _fail_out_sync)
    assert score.run() == 2
    assert (score.data / "score-started.json").is_file()
    assert (score.out / "started.json").is_file()
    assert score.scored == []
    assert capsys.readouterr().err == "STOPPED score started, start spent: OSError\n"


def test_score_output_files_are_mode_400_as_each_coin_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    score = _Score(tmp_path, monkeypatch)
    real_fake = score.fake_score_coin
    checks: list[tuple[str, int]] = []

    def _checking_score(paths: Any, **kwargs: Any) -> CoinOrders:
        if kwargs["coin_index"] >= 1:
            entries = sorted(score.out.iterdir())
            expected_count = 1 + 2 * kwargs["coin_index"]
            assert len(entries) == expected_count
            assert (score.out / "started.json").is_file()
            for entry in entries:
                assert stat.S_IMODE(entry.stat().st_mode) == 0o400, entry.name
            checks.append((kwargs["symbol"], len(entries)))
        return real_fake(paths, **kwargs)

    monkeypatch.setattr(fillrun, "score_coin", _checking_score)
    assert score.run() == 0
    assert checks == [(sym, 1 + 2 * idx) for idx, sym in enumerate(SYMBOLS_10) if idx >= 1]


def test_started_and_scored_metadata_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    score = _Score(tmp_path, monkeypatch)
    t_start = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)
    t_end = datetime(2026, 9, 1, 12, 5, 0, tzinfo=UTC)
    times = iter([t_start, t_end])
    assert run_score(
        record_path=score.rec_path,
        data_dir=score.data,
        out_dir=score.out,
        spec_sha256=SPEC_SHA256,
        code_commit=TEST_COMMIT,
        post_seed=68_300,
        clock=lambda: next(times),
        stdout=io.StringIO(),
    )
    started = json.loads((score.out / "started.json").read_text(encoding="utf-8"))
    assert started == {
        "time": t_start.isoformat(),
        "commit": TEST_COMMIT,
        "spec_sha256": SPEC_SHA256,
    }
    scored = json.loads((score.out / "scored.json").read_text(encoding="utf-8"))
    assert scored["spec_sha256"] == SPEC_SHA256
    assert scored["code"]["commit"] == TEST_COMMIT
    assert scored["started_at"] == started["time"]
    assert scored["ended_at"] == t_end.isoformat()


def test_main_pull_passes_args_exit_codes_and_silences_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    calls: list[dict[str, Any]] = []
    silenced = 0

    def _silence() -> None:
        nonlocal silenced
        silenced += 1

    monkeypatch.setattr(fillrun, "_silence_stdout", _silence)
    rec = tmp_path / "record.json"
    data = tmp_path / "data"
    scratch = tmp_path / "scratch"
    argv = [
        "pull",
        "--record",
        str(rec),
        "--data",
        str(data),
        "--scratch",
        str(scratch),
        "--min-free-bytes",
        "1234",
        "--symbol",
        SYMBOLS_10[0],
    ]
    expected_kwargs = {
        "record_path": rec,
        "data_dir": data,
        "scratch_dir": scratch,
        "min_free_bytes": 1234,
        "symbol": SYMBOLS_10[0],
    }

    def _make_fake(rc: int) -> Any:
        def _fake_pull(**kwargs: Any) -> int:
            calls.append(kwargs)
            return rc

        return _fake_pull

    for ret_code in (0, 1, 2, 4, 5):
        calls.clear()
        silenced = 0
        monkeypatch.setattr(fillrun, "run_pull", _make_fake(ret_code))
        assert main(argv) == ret_code
        assert calls == [expected_kwargs]
        assert silenced == (0 if ret_code == 0 else 1)

    def _interrupt(**_kwargs: Any) -> int:
        raise KeyboardInterrupt

    silenced = 0
    monkeypatch.setattr(fillrun, "run_pull", _interrupt)
    assert main(argv) == 1
    assert capsys.readouterr().err == "STOPPED pull interrupted KeyboardInterrupt\n"
    assert silenced == 0


_PULL_BAD_ARGS = ["--record", "r", "--data", "d", "--scratch", "s", "--symbol", "COINAUSDT"]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["boguscmd"],
        ["pull", "--symbol", "COINAUSDT"],
        ["pull", *_PULL_BAD_ARGS, "--min-free-bytes", "-1"],
        ["pull", *_PULL_BAD_ARGS, "--min-free-bytes", "1.5"],
        ["pull", *_PULL_BAD_ARGS, "--min-free-bytes", "notanint"],
    ],
)
def test_main_bad_command_line_exits_64_without_echo(capsys: Any, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        main(argv)
    assert exited.value.code == 64
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "STOPPED: bad command line\n"


def test_figures_broken_stdout_exits_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr(np, "__version__", "2.5.4")
    spec_path = _write_test_spec(tmp_path, monkeypatch)
    out_dir, scored_sha = _small_bundle(tmp_path)
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    _swap_boot_seed(monkeypatch, 68_310)
    monkeypatch.setattr(sys, "stdout", _BrokenStdout("{"))
    rc = main(
        [
            "figures",
            "--out",
            str(out_dir),
            "--scored-sha256",
            scored_sha,
            "--report",
            str(report_dir),
            "--code-commit",
            TEST_COMMIT,
            "--spec",
            str(spec_path),
        ]
    )
    assert rc == 1
    assert capsys.readouterr().err == "STOPPED figures print BrokenPipeError\n"


def _rehash_bundle(out_dir: Path, file_name: str, data: bytes) -> str:
    (out_dir / file_name).write_bytes(data)
    scored_path = out_dir / "scored.json"
    scored = json.loads(scored_path.read_text(encoding="utf-8"))
    for entry in scored["files"]:
        if entry["name"] == file_name:
            entry["bytes"] = len(data)
            entry["sha256"] = hashlib.sha256(data).hexdigest()
            break
    scored_bytes = (json.dumps(scored, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    scored_path.write_bytes(scored_bytes)
    return hashlib.sha256(scored_bytes).hexdigest()


def test_figures_pre_checks_refuse_with_exit_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr(np, "__version__", "2.5.4")
    spec_path = _write_test_spec(tmp_path, monkeypatch)
    good_root = tmp_path / "good"
    good_root.mkdir()
    out_dir, scored_sha = _small_bundle(good_root)

    bad_o_root = tmp_path / "bad_o"
    bad_o_root.mkdir()
    bad_o_dir, _ = _small_bundle(bad_o_root)
    o_name = f"orders-{SYMBOLS_10[0]}.parquet"
    o_buf = pa.BufferOutputStream()
    pq.write_table(pa.table({"coin": pa.array([0], type=pa.int8())}), o_buf, compression="zstd")
    bad_o_sha = _rehash_bundle(bad_o_dir, o_name, o_buf.getvalue().to_pybytes())

    bad_s_root = tmp_path / "bad_s"
    bad_s_root.mkdir()
    bad_s_dir, _ = _small_bundle(bad_s_root)
    s_name = f"stream-{SYMBOLS_10[0]}.json"
    s_obj = json.loads((bad_s_dir / s_name).read_text(encoding="utf-8"))
    s_obj["rows"] = True
    s_bytes = (json.dumps(s_obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    bad_s_sha = _rehash_bundle(bad_s_dir, s_name, s_bytes)

    cases = (
        ("bad_sha_form", out_dir, "not-a-sha", TEST_COMMIT, "2.5.4", True, "pre-check", "bad_scored_sha256"),
        ("bad_commit", out_dir, scored_sha, "abc", "2.5.4", True, "pre-check", "bad_code_commit"),
        ("bad_numpy", out_dir, scored_sha, TEST_COMMIT, "2.5.3", True, "pre-check", "bad_numpy_version"),
        ("missing_out", tmp_path / "no_out", scored_sha, TEST_COMMIT, "2.5.4", True, "pre-check", "missing_out_dir"),
        ("missing_report", out_dir, scored_sha, TEST_COMMIT, "2.5.4", False, "pre-check", "missing_report_dir"),
        ("bad_orders_schema", bad_o_dir, bad_o_sha, TEST_COMMIT, "2.5.4", True, "verify", "bad_orders_schema"),
        ("bad_stream_bool", bad_s_dir, bad_s_sha, TEST_COMMIT, "2.5.4", True, "verify", "bad_stream"),
    )
    for tag, target_out, target_sha, commit, np_ver, make_rep, step, rule in cases:
        report = tmp_path / f"rep_{tag}"
        if make_rep:
            report.mkdir()
        argv = ["figures", "--out", str(target_out), "--scored-sha256", target_sha, "--report", str(report)]
        with monkeypatch.context() as patched:
            patched.setattr(np, "__version__", np_ver)
            rc = main([*argv, "--code-commit", commit, "--spec", str(spec_path)])
        assert rc == 2, tag
        captured = capsys.readouterr()
        assert captured.out == "", tag
        assert captured.err.startswith(f"STOPPED figures {step} {rule}: "), (tag, captured.err)
        assert len(captured.err.splitlines()) == 1, tag
        if make_rep:
            assert list(report.iterdir()) == [], tag
        else:
            assert not report.exists(), tag


def test_figures_valid_record_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(np, "__version__", "2.5.4")
    spec_path = _write_test_spec(tmp_path, monkeypatch)
    out_dir, scored_sha = _small_bundle(tmp_path)
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    monkeypatch.setattr(
        fillrun,
        "measure",
        lambda *_a, **_k: fillfigures.Measurement(result={"valid": True}, withheld=None),
    )
    record = json.loads(
        run_figures(
            out_dir=out_dir,
            scored_sha256=scored_sha,
            report_dir=report_dir,
            code_commit=TEST_COMMIT,
            spec_path=spec_path,
            boot_seed=68_320,
            clock=lambda: FIXED_NOW,
        )
    )
    module_dir = Path(fillrun.__file__).parent
    assert record["result"]["valid"] is True
    assert record["code"] == {
        "commit": TEST_COMMIT,
        "modules": {
            name: hashlib.sha256((module_dir / name).read_bytes()).hexdigest()
            for name in ("fillfigures.py", "fillrun.py")
        },
    }
    assert record["versions"] == {
        "python": platform.python_version(),
        "numpy": "2.5.4",
        "pyarrow": pa.__version__,
    }
    assert record["time"] == FIXED_NOW.isoformat()
    assert record["withheld_file"] is None
    assert record["withheld_note"] is None
    assert not (report_dir / "withheld.json").exists()


def test_pull_log_events_for_refusal_done_take_over_cut_and_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref_root = tmp_path / "ref"
    ref_root.mkdir()
    ref_pull = _Pull(ref_root, monkeypatch)
    ref_pull.refused.write_bytes(b"{}")
    assert ref_pull.run() == 2
    assert ref_pull.opener.calls == []
    ref_events = read_jsonl_log(ref_pull.log, allow_truncated_tail=False).events
    assert [e["event"] for e in ref_events] == ["start", "stop"]
    assert ref_events[1]["kind"] == "refusal"

    done_root = tmp_path / "done"
    done_root.mkdir()
    done_pull = _Pull(done_root, monkeypatch)
    assert done_pull.run() == 0
    first_events = read_jsonl_log(done_pull.log, allow_truncated_tail=False).events
    assert first_events[-1]["event"] == "stop"
    assert first_events[-1]["kind"] == "done"
    assert done_pull.run() == 0
    assert done_pull.opener.calls == []
    second_events = read_jsonl_log(done_pull.log, allow_truncated_tail=False).events[len(first_events) :]
    assert sum(1 for e in second_events if e["event"] == "month_taken_over") == 24
    assert second_events[-1]["event"] == "stop"
    assert second_events[-1]["kind"] == "done"

    cut_root = tmp_path / "cut"
    cut_root.mkdir()
    cut_pull = _Pull(cut_root, monkeypatch)
    cut_opener = _ScriptedOpener(cut_pull.objects)
    cut_opener.scripts[_month_key(cut_pull.sym, "2023-01")] = [urllib.error.URLError("cut")] * 4
    assert cut_pull.run(cut_opener) == 5
    cut_events = read_jsonl_log(cut_pull.log, allow_truncated_tail=False).events
    assert cut_events[-1]["event"] == "stop"
    assert cut_events[-1]["kind"] == "cut"

    space_root = tmp_path / "space"
    space_root.mkdir()
    space_pull = _Pull(space_root, monkeypatch)
    assert space_pull.run(free_bytes_fn=lambda _p: 99) == 4
    space_events = read_jsonl_log(space_pull.log, allow_truncated_tail=False).events
    assert space_events[-1]["event"] == "stop"
    assert space_events[-1]["kind"] == "no_space"


def test_download_file_headers_and_statuses(tmp_path: Path) -> None:
    dest = tmp_path / "x.zip"
    for bad in ("abc", "-1", ""):
        calls = 0

        def _make_bad(bad_val: str) -> Any:
            def _open(*_args: Any, **_kwargs: Any) -> _FakeResponse:
                nonlocal calls
                calls += 1
                return _FakeResponse(b"ok", headers={"Content-Length": bad_val})

            return _open

        with pytest.raises(RefusalError) as refused:
            fillrun.download_with_retries("k", dest, allowed={"k"}, opener=_make_bad(bad), sleep=[].append)
        assert refused.value.rule == "bad_content_length", bad
        assert calls == 1, bad

    with pytest.raises(RefusalError) as refused:
        download_file(
            "k",
            dest,
            allowed={"k"},
            opener=lambda *_a, **_k: _FakeResponse(b"12345", headers={"content-length": "3"}),
        )
    assert refused.value.rule == "body_too_long"

    with pytest.raises(RefusalError) as refused:
        download_file("k", dest, allowed={"k"}, opener=lambda *_a, **_k: _FakeResponse(b"ok", status=201))
    assert refused.value.rule == "http_201"

    with pytest.raises(fillrun.NotFoundError) as refused:
        download_file("k", dest, allowed={"k"}, opener=lambda *_a, **_k: _FakeResponse(b"", status=404))
    assert refused.value.rule == "not_found"

    with pytest.raises(fillrun.ArchiveError):
        download_file("k", dest, allowed={"k"}, opener=lambda *_a, **_k: _FakeResponse(b"", status=503))


def test_load_coins_extra_refusals(tmp_path: Path) -> None:
    with pytest.raises(RefusalError) as refused:
        load_coins(tmp_path / "missing.json", expected_registration_sha256=TEST_REG_SHA)
    assert refused.value.rule == "bad_record"

    for name, raw, rule in (
        ("not_json.json", b"{not json", "bad_record_json"),
        ("list.json", b"[]", "bad_record"),
    ):
        path = tmp_path / name
        path.write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        with pytest.raises(RefusalError) as refused:
            load_coins(path, expected_record_sha256=sha, expected_registration_sha256=TEST_REG_SHA)
        assert refused.value.rule == rule, name

    repeated = list(SYMBOLS_10)
    repeated[1] = repeated[0]
    rep_path, rep_sha = _write_test_record(tmp_path / "repeated.json", symbols=repeated)
    with pytest.raises(RefusalError) as refused:
        load_coins(rep_path, expected_record_sha256=rep_sha, expected_registration_sha256=TEST_REG_SHA)
    assert refused.value.rule == "symbols_not_rising"

    bad_sym = list(SYMBOLS_10)
    bad_sym[0] = "lowerusdt"
    bad_path, bad_sha = _write_test_record(tmp_path / "bad_sym.json", symbols=bad_sym)
    with pytest.raises(RefusalError) as refused:
        load_coins(bad_path, expected_record_sha256=bad_sha, expected_registration_sha256=TEST_REG_SHA)
    assert refused.value.rule == "bad_symbol"


@pytest.mark.parametrize(
    ("fault", "rule"),
    [
        ("missing_parquet", "missing_finished_parquet"),
        ("missing_manifest", "missing_finished_manifest"),
        ("wrong_period", "bad_finished_manifest"),
    ],
)
def test_take_over_refuses_broken_finished_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str, rule: str
) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    assert pull.run() == 0
    pq_path = pull.data / pull.sym / f"{pull.sym}-aggTrades-2023-01.parquet"
    js_path = pull.data / pull.sym / f"{pull.sym}-aggTrades-2023-01.json"
    if fault == "missing_parquet":
        pq_path.unlink()
    elif fault == "missing_manifest":
        js_path.unlink()
    else:
        manifest = json.loads(js_path.read_text(encoding="utf-8"))
        manifest["period"] = "2023-02"
        js_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert pull.run() == 2
    assert pull.rule() == rule
    assert rule in pull.err
    assert pull.opener.calls == []


def test_take_over_refuses_monthly_and_unordered_in_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _Pull(tmp_path, monkeypatch)
    entries = [
        {"event": "finished_file", "period": "2023-01"},
        {"event": "month_unordered", "period": "2023-01"},
    ]
    pull.log.write_bytes(b"".join((json.dumps(e) + "\n").encode("ascii") for e in entries))
    assert pull.run() == 2
    assert pull.rule() == "conflicting_log"
    assert "conflicting_log" in pull.err
    assert pull.opener.calls == []
