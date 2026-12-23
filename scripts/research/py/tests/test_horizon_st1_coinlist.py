"""Tests for horizon.st1.coinlist: universe selection from July 2026 quote volume and design-year coverage."""

import hashlib
import http.client
import http.server
import io
import json
import re
import threading
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from email.message import Message
from fractions import Fraction
from pathlib import Path
from typing import TypedDict

import pytest

from horizon.st1 import coinlist
from horizon.st1.coinlist import (
    AGG_DAILY_PREFIX,
    DAY_MS,
    JULY_FIRST_MS,
    KLINE_HEADER,
    KLINES_PREFIX,
    AnchorAbort,
    ArchiveError,
    HttpArchive,
    IntegrityAbort,
    JulyResult,
    LongNameAbort,
    NotSigned,
    TooFewSymbols,
    design_day_keys,
    is_candidate_name,
    main,
    parse_july_file,
    record_bytes,
    run_step,
)

REG_SHA = "ab" * 32
COMMIT_SHA = "cd" * 20
FIXED_NOW_A = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
FIXED_NOW_B = datetime(2026, 8, 1, 12, 5, 0, tzinfo=UTC)


class FakeArchive:
    """In-memory fake Archive counting every call and supporting scripted ArchiveErrors."""

    def __init__(
        self,
        symbol_names: list[str],
        objects: dict[str, bytes],
        existing: set[str],
        *,
        list_errors: list[ArchiveError] | None = None,
        fetch_errors: dict[str, list[ArchiveError]] | None = None,
        exists_errors: dict[str, list[ArchiveError]] | None = None,
    ) -> None:
        self._symbol_names = list(symbol_names)
        self._objects = dict(objects)
        self._existing = set(existing)
        self._list_errors = list(list_errors or [])
        self._fetch_errors = {k: list(v) for k, v in (fetch_errors or {}).items()}
        self._exists_errors = {k: list(v) for k, v in (exists_errors or {}).items()}
        self.list_calls = 0
        self.fetch_keys: list[str] = []
        self.exists_keys: list[str] = []

    def list_page(self, marker: str | None) -> tuple[list[str], str | None]:
        assert marker is None
        self.list_calls += 1
        if self._list_errors:
            raise self._list_errors.pop(0)
        return (list(self._symbol_names), None)

    def fetch(self, key: str) -> bytes | None:
        self.fetch_keys.append(key)
        errs = self._fetch_errors.get(key)
        if errs:
            raise errs.pop(0)
        return self._objects.get(key)

    def exists(self, key: str) -> bool:
        self.exists_keys.append(key)
        errs = self._exists_errors.get(key)
        if errs:
            raise errs.pop(0)
        return key in self._existing


def july_zip(
    symbol: str,
    volumes: list[str],
    *,
    header: bool = True,
    days: int = 31,
    extra_rows: tuple[str, ...] = (),
    line_ending: str = "\n",
    member_name: str | None = None,
) -> bytes:
    """Build a monthly July 2026 klines zip with dummy non-decimal text in all fields except 0 and 7."""
    rows: list[str] = []
    if header:
        rows.append(KLINE_HEADER)
    for i in range(days):
        open_time = str(JULY_FIRST_MS + i * DAY_MS)
        vol = volumes[i]
        fields = [open_time, "x", "x", "x", "x", "x", "x", vol, "x", "x", "x", "x"]
        rows.append(",".join(fields))
    rows.extend(extra_rows)
    csv_text = line_ending.join(rows) + (line_ending if rows else "")
    buf = io.BytesIO()
    target_name = member_name if member_name is not None else f"{symbol}-1d-2026-07.csv"
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(target_name, csv_text.encode("ascii"))
    return buf.getvalue()


def checksum_for(zip_bytes: bytes, name: str) -> bytes:
    digest = hashlib.sha256(zip_bytes).hexdigest()
    return f"{digest}  {name}\n".encode("ascii")


class _FixtureMeta(TypedDict):
    ranked: list[str]
    volumes: dict[str, str]
    anchor_vols: dict[str, str]
    july_digests: dict[str, str]
    expected_symbols: list[str]
    expected_skipped: list[str]


def _make_clock() -> tuple[list[datetime], Callable[[], datetime]]:
    times = [FIXED_NOW_A, FIXED_NOW_B]
    idx = 0

    def clock() -> datetime:
        nonlocal idx
        val = times[min(idx, len(times) - 1)]
        idx += 1
        return val

    return times, clock


def _add_july_ok(objects: dict[str, bytes], symbol: str, vol: str, days: int = 31) -> str:
    zbytes = july_zip(symbol, [vol] * days, days=days)
    key = f"{KLINES_PREFIX}{symbol}/1d/{symbol}-1d-2026-07.zip"
    objects[key] = zbytes
    objects[key + ".CHECKSUM"] = checksum_for(zbytes, f"{symbol}-1d-2026-07.zip")
    return hashlib.sha256(zbytes).hexdigest()


def _build_full_step_fixture() -> tuple[FakeArchive, _FixtureMeta]:
    """Build the 16-candidate-name (18 listed) universe for tests 6, 7, and 14."""
    ranked = [f"COIN{i:02d}USDT" for i in range(1, 13)]
    # Distinct volumes descending from rank 1 to rank 12.
    volumes = {sym: f"{10000 - i * 100}.{i:02d}345" for i, sym in enumerate(ranked, start=1)}
    anchors = ["BTCUSDT", "ETHUSDT"]
    anchor_vols = {"BTCUSDT": "99999.11111", "ETHUSDT": "88888.22222"}

    listed = [
        *anchors,
        *ranked,
        "PARTIALUSDT",
        "BTCDOMUSDT",
        "BTCUSDT_260925",
        "NOJULYUSDT",
    ]
    objects: dict[str, bytes] = {}
    july_digests: dict[str, str] = {}

    for sym in anchors:
        july_digests[sym] = _add_july_ok(objects, sym, anchor_vols[sym])
    for sym in ranked:
        july_digests[sym] = _add_july_ok(objects, sym, volumes[sym])
    # Partial July file (10 days) for PARTIALUSDT.
    july_digests["PARTIALUSDT"] = _add_july_ok(objects, "PARTIALUSDT", "77777.33333", days=10)

    # All design days present except rank 2 and rank 5 each lack one day.
    existing: set[str] = set()
    for sym in [*anchors, *ranked]:
        keys = design_day_keys(sym)
        if sym == ranked[1]:  # rank 2
            existing.update(keys[:-1])
        elif sym == ranked[4]:  # rank 5
            existing.update(keys[:-1])
        else:
            existing.update(keys)

    archive = FakeArchive(listed, objects, existing)
    expected_accepted = [ranked[0], ranked[2], ranked[3], ranked[5], ranked[6], ranked[7], ranked[8], ranked[9]]
    meta: _FixtureMeta = {
        "ranked": ranked,
        "volumes": volumes,
        "anchor_vols": anchor_vols,
        "july_digests": july_digests,
        "expected_symbols": sorted([*anchors, *expected_accepted]),
        "expected_skipped": sorted([ranked[1], ranked[4]]),
    }
    return archive, meta


def test_not_signed_refuses_before_any_archive_call(monkeypatch: pytest.MonkeyPatch) -> None:
    archive = FakeArchive(["BTCUSDT"], {}, set())
    sleeps: list[float] = []
    _, clock = _make_clock()

    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", None)
    with pytest.raises(NotSigned):
        run_step(archive, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=sleeps.append)
    assert archive.list_calls == 0
    assert archive.fetch_keys == []
    assert archive.exists_keys == []

    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    with pytest.raises(NotSigned):
        run_step(
            archive,
            registration_sha256="00" * 32,
            code_commit=COMMIT_SHA,
            clock=clock,
            sleep=sleeps.append,
        )
    assert archive.list_calls == 0
    assert archive.fetch_keys == []
    assert archive.exists_keys == []


def test_july_first_ms_constant() -> None:
    assert JULY_FIRST_MS == int(datetime(2026, 7, 1, tzinfo=UTC).timestamp() * 1000)
    keys = design_day_keys("BTCUSDT")
    assert len(keys) == 731
    assert keys[0].endswith("BTCUSDT-aggTrades-2023-01-01.zip")
    assert keys[-1].endswith("BTCUSDT-aggTrades-2024-12-31.zip")
    assert f"{AGG_DAILY_PREFIX}BTCUSDT/BTCUSDT-aggTrades-2024-02-29.zip" in keys


def test_candidate_names() -> None:
    assert is_candidate_name("BTCUSDT") is True
    assert is_candidate_name("1000PEPEUSDT") is True

    for rejected in (
        "BTCUSDT_260925",
        "BTCUSDC",
        "ETHBUSD",
        "btcusdt",
        "BTCDOMUSDT",
        "DEFIUSDT",
        "USDCUSDT",
        "USDT",
        "BTC",
        "ETH",
    ):
        assert is_candidate_name(rejected) is False


def test_parse_july_file_sums_field_seven_exactly() -> None:
    vols = ["0.1"] * 30 + ["12345678901.23456"]
    expected = JulyResult(status="ok", quote_volume=Decimal("12345678904.23456"))

    for header in (True, False):
        for ending in ("\n", "\r\n"):
            zbytes = july_zip("BTCUSDT", vols, header=header, line_ending=ending)
            res = parse_july_file(zbytes, "BTCUSDT")
            assert res == expected


def test_parse_july_file_partial_and_integrity() -> None:
    partial_20 = july_zip("BTCUSDT", ["1.5"] * 20, days=20)
    assert parse_july_file(partial_20, "BTCUSDT") == JulyResult(status="partial", quote_volume=None)

    partial_0 = july_zip("BTCUSDT", [], days=0, header=True)
    assert parse_july_file(partial_0, "BTCUSDT") == JulyResult(status="partial", quote_volume=None)

    def _row(open_ms: int, vol: str, num_fields: int = 12) -> str:
        fields = [str(open_ms), "x", "x", "x", "x", "x", "x", vol, "x", "x", "x", "x"]
        return ",".join(fields[:num_fields])

    # 32 rows (extra day)
    z32 = july_zip("BTCUSDT", ["10"] * 31, extra_rows=(_row(JULY_FIRST_MS + 31 * DAY_MS, "99.123"),))
    # Repeated day (30 distinct + repeat day 0)
    z_dup = july_zip("BTCUSDT", ["10"] * 30, days=30, extra_rows=(_row(JULY_FIRST_MS, "99.123"),))
    # open_time = July 1 + 1ms
    z_ms = july_zip("BTCUSDT", [], days=0, extra_rows=(_row(JULY_FIRST_MS + 1, "99.123"),))
    # open_time = 2026-08-01
    z_aug = july_zip("BTCUSDT", [], days=0, extra_rows=(_row(JULY_FIRST_MS + 31 * DAY_MS, "99.123"),))
    # 11 fields
    z_11 = july_zip("BTCUSDT", [], days=0, extra_rows=(_row(JULY_FIRST_MS, "99.123", num_fields=11),))
    # Changed header
    z_hdr = july_zip("BTCUSDT", [], days=0, header=False, extra_rows=("wrong,header,line",))
    # Negative, NaN, non-numeric volumes
    z_neg = july_zip("BTCUSDT", [], days=0, extra_rows=(_row(JULY_FIRST_MS, "-1.987"),))
    z_nan = july_zip("BTCUSDT", [], days=0, extra_rows=(_row(JULY_FIRST_MS, "NaN"),))
    z_abc = july_zip("BTCUSDT", [], days=0, extra_rows=(_row(JULY_FIRST_MS, "abc"),))

    # Zip with two members
    buf_two = io.BytesIO()
    with zipfile.ZipFile(buf_two, "w") as zf:
        zf.writestr("BTCUSDT-1d-2026-07.csv", b"")
        zf.writestr("other.csv", b"")
    z_two = buf_two.getvalue()

    # Zip with wrong member name
    z_wrong_name = july_zip("BTCUSDT", ["10"] * 31, member_name="ETHUSDT-1d-2026-07.csv")

    bad_cases = [
        (z32, "99.123"),
        (z_dup, "99.123"),
        (z_ms, "99.123"),
        (z_aug, "99.123"),
        (z_11, "99.123"),
        (z_hdr, "wrong"),
        (z_neg, "-1.987"),
        (z_nan, "NaN"),
        (z_abc, "abc"),
        (z_two, "other.csv"),
        (z_wrong_name, "ETHUSDT"),
        (b"not a zip", "not a zip"),
    ]
    for zbytes, forbidden in bad_cases:
        with pytest.raises(IntegrityAbort) as exc_info:
            parse_july_file(zbytes, "BTCUSDT")
        msg = str(exc_info.value)
        assert "BTCUSDT" not in msg
        assert forbidden not in msg


def test_full_step_names_the_ten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    archive, meta = _build_full_step_fixture()
    sleeps: list[float] = []
    _, clock = _make_clock()

    record = run_step(archive, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=sleeps.append)

    # Universe math:
    # 18 listed names -> 2 filtered by is_candidate_name (BTCDOMUSDT excluded, BTCUSDT_260925 dated future)
    # -> 16 candidate names: 2 anchors (ok) + 12 ranked (ok) + 1 partial (PARTIALUSDT) + 1 absent (NOJULYUSDT).
    # Names with a July file (ok or partial): 2 + 12 + 1 = 15 -> candidates == 15, left_out_rule_3 == 1.
    assert record["step_version"] == 1
    assert record["symbols"] == meta["expected_symbols"]
    assert record["skipped"] == meta["expected_skipped"]
    assert record["candidates"] == 15
    assert record["left_out_rule_3"] == 1
    assert record["requests"] == {
        "started": FIXED_NOW_A.isoformat(),
        "ended": FIXED_NOW_B.isoformat(),
        "retries": 0,
    }
    module_sha = hashlib.sha256(Path(coinlist.__file__).read_bytes()).hexdigest()
    assert record["code"] == {"commit": COMMIT_SHA, "module_sha256": module_sha, "registration_sha256": REG_SHA}

    july_digests = meta["july_digests"]
    expected_record_syms = sorted([*record["symbols"], *record["skipped"]])
    assert record["files"] == [
        {"name": f"{sym}-1d-2026-07.zip", "sha256": july_digests[sym]} for sym in expected_record_syms
    ]
    assert len(record["files"]) == 12

    digest_input = "".join(f"{sym},{july_digests[sym]}\n" for sym in sorted(july_digests)).encode("ascii")
    assert record["universe_digest"] == hashlib.sha256(digest_input).hexdigest()

    raw_bytes = record_bytes(record)
    assert raw_bytes.endswith(b"}\n")
    raw_text = raw_bytes.decode("ascii")

    ranked = meta["ranked"]
    volumes = meta["volumes"]
    anchor_vols = meta["anchor_vols"]
    for vol_text in [*volumes.values(), *anchor_vols.values(), "77777.33333"]:
        assert vol_text not in raw_text
    for hidden_name in [ranked[10], ranked[11], "PARTIALUSDT", "BTCDOMUSDT", "BTCUSDT_260925", "NOJULYUSDT"]:
        assert hidden_name not in raw_text


def test_only_allowed_keys_are_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    archive, meta = _build_full_step_fixture()
    sleeps: list[float] = []
    _, clock = _make_clock()

    run_step(archive, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=sleeps.append)

    fetch_re = re.compile(
        r"^data/futures/um/monthly/klines/[A-Z0-9]+USDT/1d/[A-Z0-9]+USDT-1d-2026-07\.zip(\.CHECKSUM)?$"
    )
    exists_re = re.compile(
        r"^data/futures/um/daily/aggTrades/[A-Z0-9]+USDT/[A-Z0-9]+USDT-aggTrades-20(23|24)-\d\d-\d\d\.zip$"
    )

    assert archive.list_calls == 1
    assert archive.fetch_keys
    assert all(fetch_re.fullmatch(k) for k in archive.fetch_keys)
    assert archive.exists_keys
    assert all(exists_re.fullmatch(k) for k in archive.exists_keys)

    fetched_text = "\n".join(archive.fetch_keys)
    assert "BTCDOMUSDT" not in fetched_text
    assert "BTCUSDT_260925" not in fetched_text

    ranked = meta["ranked"]
    exists_text = "\n".join(archive.exists_keys)
    for untouched in (ranked[10], ranked[11], "PARTIALUSDT", "NOJULYUSDT"):
        assert untouched not in exists_text


def test_ties_are_ordered_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    highs = [f"HIGH{i}USDT" for i in range(1, 8)]
    tied = ["ZETAUSDT", "ALFAUSDT"]  # listed in reverse alphabetical order, equal volume
    listed = ["BTCUSDT", "ETHUSDT", *highs, *tied]
    objects: dict[str, bytes] = {}
    _add_july_ok(objects, "BTCUSDT", "50000")
    _add_july_ok(objects, "ETHUSDT", "40000")
    for i, sym in enumerate(highs, start=1):
        _add_july_ok(objects, sym, str(10000 - i))
    for sym in tied:
        _add_july_ok(objects, sym, "500")

    existing: set[str] = set()
    for sym in listed:
        existing.update(design_day_keys(sym))

    archive = FakeArchive(listed, objects, existing)
    sleeps: list[float] = []
    _, clock = _make_clock()
    record = run_step(archive, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=sleeps.append)

    assert "ALFAUSDT" in record["symbols"]
    assert "ZETAUSDT" not in record["symbols"]
    assert all("ZETAUSDT" not in k for k in archive.exists_keys)


def test_anchor_failures_abort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    sleeps: list[float] = []
    _, clock = _make_clock()

    # 1. BTCUSDT has a partial July file.
    objects_1: dict[str, bytes] = {}
    _add_july_ok(objects_1, "BTCUSDT", "50000", days=15)
    _add_july_ok(objects_1, "ETHUSDT", "40000")
    arch_1 = FakeArchive(["BTCUSDT", "ETHUSDT"], objects_1, set())
    with pytest.raises(AnchorAbort, match="BTCUSDT"):
        run_step(arch_1, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=sleeps.append)

    # 2. ETHUSDT has no July file.
    objects_2: dict[str, bytes] = {}
    _add_july_ok(objects_2, "BTCUSDT", "50000")
    arch_2 = FakeArchive(["BTCUSDT", "ETHUSDT"], objects_2, set(design_day_keys("BTCUSDT")))
    with pytest.raises(AnchorAbort, match="ETHUSDT"):
        run_step(arch_2, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=sleeps.append)

    # 3. BTCUSDT lacks one design-year day.
    objects_3: dict[str, bytes] = {}
    _add_july_ok(objects_3, "BTCUSDT", "50000")
    _add_july_ok(objects_3, "ETHUSDT", "40000")
    existing_3 = set(design_day_keys("BTCUSDT")[:-1]) | set(design_day_keys("ETHUSDT"))
    arch_3 = FakeArchive(["BTCUSDT", "ETHUSDT"], objects_3, existing_3)
    with pytest.raises(AnchorAbort, match="BTCUSDT"):
        run_step(arch_3, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=sleeps.append)


def test_too_few_and_long_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    sleeps: list[float] = []
    _, clock = _make_clock()

    # Only 7 other names pass.
    seven = [f"PASS{i}USDT" for i in range(1, 8)]
    listed_few = ["BTCUSDT", "ETHUSDT", *seven, "FAIL1USDT"]
    obj_few: dict[str, bytes] = {}
    _add_july_ok(obj_few, "BTCUSDT", "50000")
    _add_july_ok(obj_few, "ETHUSDT", "40000")
    for i, sym in enumerate(seven, start=1):
        _add_july_ok(obj_few, sym, str(1000 - i))
    _add_july_ok(obj_few, "FAIL1USDT", "100")
    ex_few: set[str] = set()
    for sym in ["BTCUSDT", "ETHUSDT", *seven]:
        ex_few.update(design_day_keys(sym))
    ex_few.update(design_day_keys("FAIL1USDT")[:-1])
    with pytest.raises(TooFewSymbols):
        run_step(
            FakeArchive(listed_few, obj_few, ex_few),
            registration_sha256=REG_SHA,
            code_commit=COMMIT_SHA,
            clock=clock,
            sleep=sleeps.append,
        )

    # 21-char base name reached before 8 accepted -> LongNameAbort.
    long_sym = ("A" * 21) + "USDT"
    eight = [f"GOOD{i}USDT" for i in range(1, 9)]
    obj_long: dict[str, bytes] = {}
    _add_july_ok(obj_long, "BTCUSDT", "50000")
    _add_july_ok(obj_long, "ETHUSDT", "40000")
    _add_july_ok(obj_long, long_sym, "9999")
    for i, sym in enumerate(eight, start=1):
        _add_july_ok(obj_long, sym, str(1000 - i))
    ex_long: set[str] = set()
    for sym in ["BTCUSDT", "ETHUSDT", *eight, long_sym]:
        ex_long.update(design_day_keys(sym))
    with pytest.raises(LongNameAbort) as exc_info:
        run_step(
            FakeArchive(["BTCUSDT", "ETHUSDT", long_sym, *eight], obj_long, ex_long),
            registration_sha256=REG_SHA,
            code_commit=COMMIT_SHA,
            clock=clock,
            sleep=sleeps.append,
        )
    assert long_sym not in str(exc_info.value)

    # Same 21-char base name ranked below the 8th accepted -> no error.
    _add_july_ok(obj_long, long_sym, "1")
    record = run_step(
        FakeArchive(["BTCUSDT", "ETHUSDT", long_sym, *eight], obj_long, ex_long),
        registration_sha256=REG_SHA,
        code_commit=COMMIT_SHA,
        clock=clock,
        sleep=sleeps.append,
    )
    assert record["symbols"] == sorted(["BTCUSDT", "ETHUSDT", *eight])


def test_missing_checksum_and_mismatch_abort_after_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    _, clock = _make_clock()

    # 1. Missing checksum file -> IntegrityAbort.
    zbytes = july_zip("BTCUSDT", ["10"] * 31)
    key = f"{KLINES_PREFIX}BTCUSDT/1d/BTCUSDT-1d-2026-07.zip"
    arch_missing = FakeArchive(["BTCUSDT", "ETHUSDT"], {key: zbytes}, set())
    with pytest.raises(IntegrityAbort):
        run_step(arch_missing, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=[].append)

    # 2. Checksum never matches -> IntegrityAbort after 3 retries with sleep 10, 30, 90.
    bad_csum = ("0" * 64 + "  BTCUSDT-1d-2026-07.zip\n").encode("ascii")
    arch_bad = FakeArchive(["BTCUSDT", "ETHUSDT"], {key: zbytes, key + ".CHECKSUM": bad_csum}, set())
    sleeps_bad: list[float] = []
    with pytest.raises(IntegrityAbort):
        run_step(arch_bad, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=clock, sleep=sleeps_bad.append)
    assert sleeps_bad == [10, 30, 90]

    # 3. Checksum matches on second try -> succeeds and retries == 1.
    eight = [f"SYM{i}USDT" for i in range(1, 9)]
    listed = ["BTCUSDT", "ETHUSDT", *eight]
    objects: dict[str, bytes] = {}
    for i, sym in enumerate(listed):
        _add_july_ok(objects, sym, str(10000 - i))
    existing: set[str] = set()
    for sym in listed:
        existing.update(design_day_keys(sym))

    btc_csum_key = f"{KLINES_PREFIX}BTCUSDT/1d/BTCUSDT-1d-2026-07.zip.CHECKSUM"
    good_csum = objects[btc_csum_key]

    class SecondTryChecksumArchive(FakeArchive):
        def __init__(self) -> None:
            super().__init__(listed, objects, existing)
            self._csum_reads = 0

        def fetch(self, k: str) -> bytes | None:
            if k == btc_csum_key:
                self.fetch_keys.append(k)
                self._csum_reads += 1
                if self._csum_reads == 1:
                    return bad_csum
                return good_csum
            return super().fetch(k)

    sleeps_ok: list[float] = []
    rec = run_step(
        SecondTryChecksumArchive(),
        registration_sha256=REG_SHA,
        code_commit=COMMIT_SHA,
        clock=clock,
        sleep=sleeps_ok.append,
    )
    assert sleeps_ok == [10]
    assert rec["requests"]["retries"] == 1


def test_archive_errors_are_retried_then_abort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    _, clock = _make_clock()
    eight = [f"SYM{i}USDT" for i in range(1, 9)]
    listed = ["BTCUSDT", "ETHUSDT", *eight]
    objects: dict[str, bytes] = {}
    for i, sym in enumerate(listed):
        _add_july_ok(objects, sym, str(10000 - i))
    existing: set[str] = set()
    for sym in listed:
        existing.update(design_day_keys(sym))

    btc_zip_key = f"{KLINES_PREFIX}BTCUSDT/1d/BTCUSDT-1d-2026-07.zip"
    btc_day_key = design_day_keys("BTCUSDT")[0]

    # Fetch: 2 errors succeed, 4 errors abort.
    sleeps: list[float] = []
    rec = run_step(
        FakeArchive(listed, objects, existing, fetch_errors={btc_zip_key: [ArchiveError("500"), ArchiveError("502")]}),
        registration_sha256=REG_SHA,
        code_commit=COMMIT_SHA,
        clock=clock,
        sleep=sleeps.append,
    )
    assert sleeps == [10, 30]
    assert rec["requests"]["retries"] == 2

    sleeps_fail: list[float] = []
    with pytest.raises(IntegrityAbort):
        run_step(
            FakeArchive(listed, objects, existing, fetch_errors={btc_zip_key: [ArchiveError("500")] * 4}),
            registration_sha256=REG_SHA,
            code_commit=COMMIT_SHA,
            clock=clock,
            sleep=sleeps_fail.append,
        )
    assert sleeps_fail == [10, 30, 90]

    # Exists: 2 errors succeed, 4 errors abort.
    sleeps_ex: list[float] = []
    rec_ex = run_step(
        FakeArchive(listed, objects, existing, exists_errors={btc_day_key: [ArchiveError("503")] * 2}),
        registration_sha256=REG_SHA,
        code_commit=COMMIT_SHA,
        clock=clock,
        sleep=sleeps_ex.append,
    )
    assert sleeps_ex == [10, 30]
    assert rec_ex["requests"]["retries"] == 2

    sleeps_ex_fail: list[float] = []
    with pytest.raises(IntegrityAbort):
        run_step(
            FakeArchive(listed, objects, existing, exists_errors={btc_day_key: [ArchiveError("503")] * 4}),
            registration_sha256=REG_SHA,
            code_commit=COMMIT_SHA,
            clock=clock,
            sleep=sleeps_ex_fail.append,
        )
    assert sleeps_ex_fail == [10, 30, 90]

    # Listing: 2 errors succeed, 4 errors abort.
    sleeps_ls: list[float] = []
    rec_ls = run_step(
        FakeArchive(listed, objects, existing, list_errors=[ArchiveError("500")] * 2),
        registration_sha256=REG_SHA,
        code_commit=COMMIT_SHA,
        clock=clock,
        sleep=sleeps_ls.append,
    )
    assert sleeps_ls == [10, 30]
    assert rec_ls["requests"]["retries"] == 2

    sleeps_ls_fail: list[float] = []
    with pytest.raises(IntegrityAbort):
        run_step(
            FakeArchive(listed, objects, existing, list_errors=[ArchiveError("500")] * 4),
            registration_sha256=REG_SHA,
            code_commit=COMMIT_SHA,
            clock=clock,
            sleep=sleeps_ls_fail.append,
        )
    assert sleeps_ls_fail == [10, 30, 90]


def _listing(
    names: list[str],
    *,
    marker: str = "",
    truncated: bool = False,
    prefix: str = KLINES_PREFIX,
    delimiter: str = "/",
    flag: str | None = None,
    next_marker: str | None = None,
    extra: str = "",
    bucket: str = "data.binance.vision",
) -> bytes:
    """Build a listing page in the archive's own shape (read on 2026-12-23 on a prefix without symbol names)."""
    shown = flag if flag is not None else ("true" if truncated else "false")
    following = next_marker if next_marker is not None else (f"{KLINES_PREFIX}{names[-1]}/" if truncated else None)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>{bucket}</Name>'
        f"<Prefix>{prefix}</Prefix><Marker>{marker}</Marker>"
        + (f"<NextMarker>{following}</NextMarker>" if following is not None else "")
        + f"<MaxKeys>1000</MaxKeys><Delimiter>{delimiter}</Delimiter>"
        + (f"<IsTruncated>{shown}</IsTruncated>" if shown else "")
        + extra
        + "".join(f"<CommonPrefixes><Prefix>{KLINES_PREFIX}{n}/</Prefix></CommonPrefixes>" for n in names)
        + "</ListBucketResult>"
    ).encode()


def test_http_archive_lists_names_only_and_pages() -> None:
    page1 = _listing(["BTCUSDT", "\u5e01USDT"], truncated=True)
    page2 = _listing(["\u5e02USDT"], marker=f"{KLINES_PREFIX}\u5e01USDT/")

    seen_requests: list[urllib.request.Request] = []

    class FakeResp:
        def __init__(self, body: bytes, status: int = 200) -> None:
            self._body = body
            self.status = status

        def read(self) -> bytes:
            return self._body

        def close(self) -> None:
            pass

    def list_opener(req: urllib.request.Request, timeout: float) -> FakeResp:
        seen_requests.append(req)
        return FakeResp(page1 if len(seen_requests) == 1 else page2)

    arch = HttpArchive(opener=list_opener)
    names, following = arch.list_page(None)
    assert (names, following) == (["BTCUSDT", "\u5e01USDT"], f"{KLINES_PREFIX}\u5e01USDT/")
    assert arch.list_page(following) == (["\u5e02USDT"], None)
    assert len(seen_requests) == 2
    for req in seen_requests:
        assert "delimiter=/" in req.full_url
        assert KLINES_PREFIX in req.full_url
        assert dict(req.header_items()) == {"User-agent": "curl"}
    assert seen_requests[1].full_url.endswith(f"&marker={KLINES_PREFIX}%E5%B8%81USDT/")

    # fetch and exists responses
    secret_url = "https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1d/x.zip"

    def status_opener(mode: str) -> Callable[[urllib.request.Request, float], FakeResp]:
        def _open(req: urllib.request.Request, timeout: float) -> FakeResp:
            assert req.get_header("User-agent") == "curl"
            if mode == "200":
                return FakeResp(b"payload", status=200)
            if mode == "404":
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), None)
            if mode == "500":
                raise urllib.error.HTTPError(req.full_url, 500, "Server Error", Message(), None)
            if mode == "urlerr":
                raise urllib.error.URLError(f"failed {req.full_url}")
            if mode == "head_200":
                assert req.get_method() == "HEAD"
                return FakeResp(b"", status=200)
            assert req.get_method() == "HEAD"
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), None)

        return _open

    assert HttpArchive(opener=status_opener("200")).fetch("data/x.zip") == b"payload"
    assert HttpArchive(opener=status_opener("404")).fetch("data/x.zip") is None

    for err_mode in ("500", "urlerr"):
        with pytest.raises(ArchiveError) as exc_info:
            HttpArchive(opener=status_opener(err_mode)).fetch("data/futures/um/monthly/klines/BTCUSDT/1d/x.zip")
        assert secret_url not in str(exc_info.value)
        assert "data.binance.vision" not in str(exc_info.value)

    assert HttpArchive(opener=status_opener("head_200")).exists("data/x.zip") is True
    assert HttpArchive(opener=status_opener("head_404")).exists("data/x.zip") is False


def test_main_prints_the_record_and_refuses_unsigned(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    archive, meta = _build_full_step_fixture()
    monkeypatch.setattr(coinlist, "HttpArchive", lambda: archive)
    monkeypatch.chdir(tmp_path)
    args = ["run", "--registration-sha256", REG_SHA, "--code-commit", COMMIT_SHA]

    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", None)
    assert main(args) == 3
    unsigned = capsys.readouterr()
    assert unsigned.out == ""
    assert unsigned.err.startswith("ABORTED NotSigned:")
    assert archive.list_calls == 0

    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    assert main(args) == 0
    done = capsys.readouterr()
    parsed = json.loads(done.out)
    assert parsed["symbols"] == meta["expected_symbols"]
    assert (done.out.encode("ascii"), done.err) == (record_bytes(parsed), "")
    assert list(tmp_path.iterdir()) == []


# Tests added by the short-horizon seat after the worker's run.


class SequenceArchive(FakeArchive):
    """A fake whose `fetch` can answer a key with a different object on each call."""

    def __init__(self, *args: object, sequences: dict[str, list[bytes | None]], **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._sequences = {k: list(v) for k, v in sequences.items()}

    def fetch(self, key: str) -> bytes | None:
        seq = self._sequences.get(key)
        if seq:
            self.fetch_keys.append(key)
            return seq.pop(0) if len(seq) > 1 else seq[0]
        return super().fetch(key)


def _one_row(open_time: str, volume: str) -> bytes:
    line = ",".join([open_time, "x", "x", "x", "x", "x", "x", volume, "x", "x", "x", "x"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("BTCUSDT-1d-2026-07.csv", (line + "\n").encode("ascii"))
    return buf.getvalue()


@pytest.mark.parametrize(
    ("open_time", "volume"),
    [
        ("1_782_864_000_000", "5"),
        (" 1782864000000", "5"),
        ("+1782864000000", "5"),
        ("1782864000000.0", "5"),
        (str(JULY_FIRST_MS), "1e3"),
        (str(JULY_FIRST_MS), "1_000"),
        (str(JULY_FIRST_MS), " 5"),
        (str(JULY_FIRST_MS), "+5"),
        (str(JULY_FIRST_MS), "Infinity"),
        (str(JULY_FIRST_MS), ".5"),
        (str(JULY_FIRST_MS), "5."),
        (str(JULY_FIRST_MS), ""),
    ],
)
def test_number_texts_must_be_plain(open_time: str, volume: str) -> None:
    with pytest.raises(IntegrityAbort):
        coinlist.parse_july_file(_one_row(open_time, volume), "BTCUSDT")


def test_plain_number_texts_are_accepted_as_a_partial_month() -> None:
    result = coinlist.parse_july_file(_one_row(str(JULY_FIRST_MS), "0"), "BTCUSDT")
    assert (result.status, result.quote_volume) == ("partial", None)


def test_an_integrity_failure_is_fetched_again_and_can_recover() -> None:
    symbol = "BTCUSDT"
    name = f"{symbol}-1d-2026-07.zip"
    key = f"{coinlist.KLINES_PREFIX}{symbol}/1d/{name}"
    good = july_zip(symbol, ["2.5"] * 31)
    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w") as zf:
        zf.writestr(f"{symbol}-1d-2026-07.csv", b"open_time,changed\n")
    bad_header = bad_buf.getvalue()
    sleeps: list[float] = []

    archive = SequenceArchive(
        [symbol],
        {},
        set(),
        sequences={
            key: [bad_header, b"not a zip", good],
            key + ".CHECKSUM": [
                checksum_for(bad_header, name),
                checksum_for(b"not a zip", name),
                checksum_for(good, name),
            ],
        },
    )
    result, digest, retries = coinlist.fetch_july(archive, symbol, sleeps.append)
    assert result is not None and result.status == "ok"
    assert result.quote_volume == Decimal("77.5")
    assert digest == hashlib.sha256(good).hexdigest()
    assert retries == 2
    assert sleeps == [10, 30]
    assert archive.fetch_keys.count(key) == 3

    stuck = SequenceArchive(
        [symbol],
        {},
        set(),
        sequences={key: [bad_header], key + ".CHECKSUM": [checksum_for(bad_header, name)]},
    )
    sleeps.clear()
    with pytest.raises(IntegrityAbort) as caught:
        coinlist.fetch_july(stuck, symbol, sleeps.append)
    assert sleeps == [10, 30, 90]
    assert stuck.fetch_keys.count(key) == 4
    assert symbol not in str(caught.value)

    no_checksum = SequenceArchive([symbol], {}, set(), sequences={key: [good]})
    sleeps.clear()
    with pytest.raises(IntegrityAbort):
        coinlist.fetch_july(no_checksum, symbol, sleeps.append)
    assert sleeps == [10, 30, 90]


def test_a_long_name_without_design_years_is_skipped_not_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", "ab" * 32)
    long_name = "A" * 21 + "USDT"
    names = [*coinlist.ANCHORS, long_name, *[f"C{i:02d}USDT" for i in range(8)]]
    objects: dict[str, bytes] = {}
    existing: set[str] = set()
    for rank, name in enumerate(names):
        volume = "1000000" if name in coinlist.ANCHORS else str(900 - rank)
        zip_bytes = july_zip(name, [volume] * 31)
        file_name = f"{name}-1d-2026-07.zip"
        key = f"{coinlist.KLINES_PREFIX}{name}/1d/{file_name}"
        objects[key] = zip_bytes
        objects[key + ".CHECKSUM"] = checksum_for(zip_bytes, file_name)
        if name != long_name:
            existing.update(coinlist.design_day_keys(name))
    archive = FakeArchive(names, objects, existing)
    record = coinlist.run_step(
        archive,
        registration_sha256="ab" * 32,
        code_commit="c" * 40,
        clock=lambda: datetime(2027, 1, 1, tzinfo=UTC),
        sleep=lambda _s: None,
    )
    assert record["skipped"] == [long_name]
    assert record["symbols"] == sorted([*coinlist.ANCHORS, *[f"C{i:02d}USDT" for i in range(8)]])
    assert len([k for k in archive.exists_keys if long_name in k]) == 1

    existing.update(coinlist.design_day_keys(long_name))
    with pytest.raises(coinlist.LongNameAbort) as caught:
        coinlist.run_step(
            FakeArchive(names, objects, existing),
            registration_sha256="ab" * 32,
            code_commit="c" * 40,
            clock=lambda: datetime(2027, 1, 1, tzinfo=UTC),
            sleep=lambda _s: None,
        )
    assert long_name not in str(caught.value)


def test_names_with_other_characters_are_not_candidates() -> None:
    for name in ("BTC_USDT", "BTC-USDT", "BTC.USDT", "BTCUSDT ", " BTCUSDT", "BTC/USDT", "\u00c9USDT"):
        assert coinlist.is_candidate_name(name) is False, name


def test_thirty_rows_are_a_partial_month() -> None:
    result = coinlist.parse_july_file(july_zip("BTCUSDT", ["1"] * 30, days=30), "BTCUSDT")
    assert (result.status, result.quote_volume) == ("partial", None)
    full = coinlist.parse_july_file(july_zip("BTCUSDT", ["1"] * 31), "BTCUSDT")
    assert (full.status, full.quote_volume) == ("ok", Decimal(31))


def test_checksum_file_must_name_its_zip() -> None:
    digest = "a" * 64
    assert coinlist.parse_checksum(f"{digest}  X-1d-2026-07.zip\n".encode(), "X-1d-2026-07.zip") == digest
    for text in (
        f"{digest}  Y-1d-2026-07.zip\n",
        f"{digest}\n",
        f"{digest}  X-1d-2026-07.zip\n{digest}  X-1d-2026-07.zip\n",
        f"\n{digest}  X-1d-2026-07.zip\n",
        f"{digest}  X-1d-2026-07.zip\n\n",
        f"\r{digest}  X-1d-2026-07.zip\n",
        "",
    ):
        with pytest.raises(IntegrityAbort):
            coinlist.parse_checksum(text.encode(), "X-1d-2026-07.zip")


def test_a_listing_answered_not_found_is_an_archive_error() -> None:
    def opener(req: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), None)

    with pytest.raises(coinlist.ArchiveError) as caught:
        coinlist.HttpArchive(opener=opener).list_page(None)
    assert "http" not in str(caught.value).lower().replace("http 404", "")


def test_request_failures_and_integrity_failures_share_one_retry_budget() -> None:
    symbol = "BTCUSDT"
    name = f"{symbol}-1d-2026-07.zip"
    key = f"{coinlist.KLINES_PREFIX}{symbol}/1d/{name}"
    good = july_zip(symbol, ["1"] * 31)
    objects = {key: good, key + ".CHECKSUM": b"malformed"}
    sleeps: list[float] = []
    archive = FakeArchive([symbol], objects, set(), fetch_errors={key: [ArchiveError("500"), ArchiveError("500")]})
    with pytest.raises(IntegrityAbort, match="bad checksum file"):
        coinlist.fetch_july(archive, symbol, sleeps.append)
    assert sleeps == [10, 30, 90]
    assert archive.fetch_keys.count(key) == 4

    objects[key + ".CHECKSUM"] = checksum_for(good, name)
    sleeps.clear()
    archive = FakeArchive([symbol], objects, set(), fetch_errors={key + ".CHECKSUM": [ArchiveError("500")] * 4})
    with pytest.raises(coinlist.RetriesExhausted):
        coinlist.fetch_july(archive, symbol, sleeps.append)
    assert sleeps == [10, 30, 90]


def test_a_cut_off_answer_is_an_archive_error() -> None:
    class CutOff:
        status = 200

        def read(self) -> bytes:
            raise http.client.IncompleteRead(b"secret")

        def close(self) -> None:
            return None

    with pytest.raises(ArchiveError) as caught:
        HttpArchive(opener=lambda req, timeout: CutOff()).fetch("data/x.zip")
    assert str(caught.value) == "IncompleteRead"

    def bad_status(req: urllib.request.Request, timeout: float) -> object:
        raise http.client.BadStatusLine("secret")

    with pytest.raises(ArchiveError) as caught:
        HttpArchive(opener=bad_status).fetch("data/x.zip")
    assert str(caught.value) == "BadStatusLine"


def test_the_volume_sum_is_not_rounded() -> None:
    big = "9" * 24 + "." + "9" * 12
    result = parse_july_file(july_zip("BTCUSDT", [big] * 31), "BTCUSDT")
    assert result.quote_volume is not None
    scaled = 31 * int("9" * 36)
    assert Fraction(result.quote_volume) == Fraction(scaled, 10**12)


def test_ranking_uses_every_digit_and_repeated_names_count_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    base = "1" + "0" * 23
    names = [*coinlist.ANCHORS, *[f"C{i}USDT" for i in range(9)]]
    objects: dict[str, bytes] = {}
    existing: set[str] = set()
    for sym in names:
        # The ninth coin is larger than the others in the last digit only, so rounding would drop it by name.
        _add_july_ok(objects, sym, base + (".000000000002" if sym == "C8USDT" else ".000000000001"))
        existing.update(design_day_keys(sym))
    record = run_step(
        FakeArchive([*names, "C0USDT"], objects, existing),
        registration_sha256=REG_SHA,
        code_commit=COMMIT_SHA,
        clock=lambda: FIXED_NOW_A,
        sleep=lambda _s: None,
    )
    assert record["symbols"] == sorted([*coinlist.ANCHORS, *[f"C{i}USDT" for i in range(7)], "C8USDT"])
    assert record["candidates"] == 11


def test_main_hides_error_texts_and_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(*args: object, **kwargs: object) -> dict[str, object]:
        raise ValueError("secret 123.45")

    args = ["run", "--registration-sha256", REG_SHA, "--code-commit", COMMIT_SHA]
    monkeypatch.setattr(coinlist, "HttpArchive", lambda: FakeArchive(["ETHUSDT"], {}, set()))
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    assert main(args) == 2
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "ABORTED AnchorAbort: anchor fails the July test: BTCUSDT\n")

    monkeypatch.setattr(coinlist, "run_step", fail)
    assert main(args) == 2
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "ABORTED unexpected ValueError\n")
    with pytest.raises(SystemExit) as stopped:
        main([*args, "--secret"])
    assert stopped.value.code == 64
    assert capsys.readouterr().err == "ABORTED: bad command line\n"


def test_a_record_that_cannot_be_printed_is_not_a_success(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    archive, _meta = _build_full_step_fixture()
    monkeypatch.setattr(coinlist, "HttpArchive", lambda: archive)
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)

    class FullDisk(io.StringIO):
        def flush(self) -> None:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(coinlist.sys, "stdout", FullDisk())
    assert main(["run", "--registration-sha256", REG_SHA, "--code-commit", COMMIT_SHA]) == 1
    assert capsys.readouterr().err == "ABORTED OSError: the record could not be printed\n"


@pytest.mark.parametrize("commit", ["cd" * 19, "CD" * 20, "main", "BTCUSDT", "cd" * 20 + "\n"])
def test_a_commit_that_is_not_a_full_id_is_refused(monkeypatch: pytest.MonkeyPatch, commit: str) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    archive = FakeArchive([], {}, set())
    with pytest.raises(NotSigned):
        run_step(archive, registration_sha256=REG_SHA, code_commit=commit, clock=lambda: FIXED_NOW_A, sleep=[].append)
    assert archive.list_calls == 0


_CONTENTS = f"<Contents><Key>{KLINES_PREFIX}x.zip</Key><Size>1</Size></Contents>"
_TWO = f"<CommonPrefixes><Prefix>{KLINES_PREFIX}A/</Prefix><Prefix>{KLINES_PREFIX}B/</Prefix></CommonPrefixes>"


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html></html>",
        b'<?xml version="1.0" encoding="no-such"?><a/>',
        _listing([]),
        _listing(["BTCUSDT"], extra=_CONTENTS),
        _listing(["BTCUSDT"], extra=_TWO),
        _listing(["BTCUSDT"], flag=""),
        _listing(["BTCUSDT"], flag="maybe"),
        _listing(["BTCUSDT"], flag="maybe", next_marker=f"{KLINES_PREFIX}BTCUSDT/"),
        _listing(["BTCUSDT"], extra="<IsTruncated>false</IsTruncated>"),
        _listing(["BTCUSDT"], prefix="data/futures/um/monthly/"),
        _listing(["BTCUSDT"], delimiter=""),
        _listing(["BTCUSDT"], marker="other"),
        _listing(["BTCUSDT", "AUSDT"]),
        _listing(["BTCUSDT", "BTCUSDT"]),
        _listing(["BTCUSDT/1d"]),
        _listing(["BTCUSDT"], bucket="another"),
        _listing(["BTCUSDT"], next_marker=f"{KLINES_PREFIX}BTCUSDT/"),
        _listing(["BTCUSDT"], extra="<Unknown/>"),
        _listing(["AUSDT", "BTCUSDT"]).replace(b"<CommonPrefixes>", b'<CommonPrefixes xmlns="">', 1),
        _listing(["BTCUSDT"]).replace(b"1000</MaxKeys>", b"1000<Contents/></MaxKeys>"),
        _listing(["BTCUSDT/<b/>"]),
        _listing(["BTCUSDT"]).replace(b"<Marker></Marker>", b"<Marker><b/></Marker>"),
        _listing([""]),
        _listing(["BTCUSDT"], flag="true"),
        _listing(["BTCUSDT"], truncated=True, next_marker="other"),
        _listing(["BTCUSDT"]).replace(b"ListBucketResult", b"Error"),
    ],
)
def test_a_listing_page_of_another_shape_is_refused(body: bytes) -> None:
    class Resp:
        status = 200

        def read(self) -> bytes:
            return body

        def close(self) -> None:
            return None

    with pytest.raises(ArchiveError):
        HttpArchive(opener=lambda req, timeout: Resp()).list_page(None)


def test_a_repeated_page_is_refused() -> None:
    class Resp:
        status = 200

        def read(self) -> bytes:
            return _listing(["BTCUSDT"], marker=f"{KLINES_PREFIX}BTCUSDT/", truncated=True)

        def close(self) -> None:
            return None

    with pytest.raises(ArchiveError):
        HttpArchive(opener=lambda req, timeout: Resp()).list_page(f"{KLINES_PREFIX}BTCUSDT/")


def test_a_failed_page_is_asked_again_alone() -> None:
    asked: list[str | None] = []

    class Paged(FakeArchive):
        def list_page(self, marker: str | None) -> tuple[list[str], str | None]:
            asked.append(marker)
            if marker is None:
                return (["BTCUSDT", "BTCDOMUSDT"], "m1")
            if asked.count("m1") < 3:
                raise ArchiveError("500")
            return (["ETHUSDT"], None)

    assert coinlist.list_candidates(Paged([], {}, set()), [].append) == (["BTCUSDT", "ETHUSDT"], 2)
    assert asked == [None, "m1", "m1", "m1"]


def test_a_redirect_causes_no_second_request() -> None:
    paths: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            paths.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere" if self.path == "/a.zip" else "http://[broken")
            self.end_headers()

        do_HEAD = do_GET

        def log_message(self, format: str, *args: object) -> None:
            return None

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        archive = HttpArchive(listing_base=base, object_base=base, timeout_s=5)
        with pytest.raises(ArchiveError, match="HTTP 302"):
            archive.fetch("a.zip")
        with pytest.raises(ArchiveError, match="HTTP 302"):
            archive.exists("b.zip")
        server.shutdown()
        thread.join()
    assert paths == ["/a.zip", "/b.zip"]


def _raw_zip(symbol: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{symbol}-1d-2026-07.csv", content)
    return buf.getvalue()


def test_an_empty_member_aborts_and_a_header_alone_is_partial() -> None:
    for content in (b"", b"\n", b"\r\n\n"):
        with pytest.raises(IntegrityAbort):
            parse_july_file(_raw_zip("BTCUSDT", content), "BTCUSDT")
    assert parse_july_file(_raw_zip("BTCUSDT", KLINE_HEADER.encode()), "BTCUSDT").status == "partial"


def test_other_fields_are_never_decoded() -> None:
    rows = [f"{JULY_FIRST_MS + i * DAY_MS},x,x,x,x,x,x,2,x,x,x,x".encode() for i in range(31)]
    rows[3] = rows[3].replace(b",x", b",\xff")
    result = parse_july_file(_raw_zip("BTCUSDT", b"\n".join(rows)), "BTCUSDT")
    assert result.quote_volume == Decimal(62)


def test_an_archive_with_an_undecodable_member_name_is_an_integrity_failure() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("\u00e9.csv", b"x")
    broken = buf.getvalue().replace("\u00e9".encode(), b"\xff\xff")
    with pytest.raises(IntegrityAbort):
        parse_july_file(broken, "BTCUSDT")


def test_an_uppercase_digest_is_read_as_its_lowercase_form() -> None:
    line = f"{'AB' * 32}  X-1d-2026-07.zip\n".encode()
    assert coinlist.parse_checksum(line, "X-1d-2026-07.zip") == "ab" * 32


def test_a_july_file_that_disappears_during_the_run_aborts() -> None:
    symbol = "BTCUSDT"
    key = f"{KLINES_PREFIX}{symbol}/1d/{symbol}-1d-2026-07.zip"
    sleeps: list[float] = []
    archive = SequenceArchive([symbol], {}, set(), sequences={key: [july_zip(symbol, ["1"] * 31), None]})
    with pytest.raises(IntegrityAbort, match="disappeared"):
        coinlist.fetch_july(archive, symbol, sleeps.append)
    assert sleeps == [10, 30, 90]


def test_a_failing_anchor_ends_the_step_before_other_july_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    objects: dict[str, bytes] = {}
    for sym in ("AUSDT", "BTCUSDT", "ETHUSDT"):
        _add_july_ok(objects, sym, "1")
    archive = FakeArchive(["AUSDT", "BTCUSDT", "ETHUSDT"], objects, set())
    with pytest.raises(AnchorAbort):
        run_step(
            archive, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=lambda: FIXED_NOW_A, sleep=[].append
        )
    assert {k.split("/")[5] for k in archive.fetch_keys} == {"BTCUSDT"}
    assert archive.exists_keys == design_day_keys("BTCUSDT")[:1]


def test_a_listing_without_an_anchor_ends_before_any_july_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coinlist, "SIGNED_REGISTRATION_SHA256", REG_SHA)
    archive = FakeArchive(["AUSDT", "BTCUSDT"], {}, set())
    with pytest.raises(AnchorAbort, match="ETHUSDT"):
        run_step(
            archive, registration_sha256=REG_SHA, code_commit=COMMIT_SHA, clock=lambda: FIXED_NOW_A, sleep=[].append
        )
    assert archive.fetch_keys == []


def test_a_july_file_cut_off_once_is_not_absent_later() -> None:
    answers: list[str] = []

    class CutOff:
        status = 200

        def read(self) -> bytes:
            raise http.client.IncompleteRead(b"")

        def close(self) -> None:
            raise OSError("close failed")

    def opener(req: urllib.request.Request, timeout: float) -> CutOff:
        answers.append(req.full_url)
        if len(answers) == 1:
            return CutOff()
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), None)

    sleeps: list[float] = []
    with pytest.raises(IntegrityAbort, match="disappeared"):
        coinlist.fetch_july(HttpArchive(opener=opener), "BTCUSDT", sleeps.append)
    assert sleeps == [10, 30, 90]

    def refused(req: urllib.request.Request, timeout: float) -> CutOff:
        if len(answers) == 4:
            answers.append("refused")
            raise urllib.error.URLError("refused")
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), None)

    # A request that never reached an answer says nothing about the file, so "not found" after it is an absence.
    assert coinlist.fetch_july(HttpArchive(opener=refused), "BTCUSDT", sleeps.append) == (None, None, 1)


@pytest.mark.parametrize(("status", "message"), [(206, "disappeared"), (503, None)])
def test_only_a_success_answer_shows_that_a_july_file_exists(status: int, message: str | None) -> None:
    answers: list[str] = []

    class Other:
        def __init__(self) -> None:
            self.status = status

        def close(self) -> None:
            return None

    def opener(req: urllib.request.Request, timeout: float) -> Other:
        answers.append(req.full_url)
        if len(answers) == 1:
            return Other()
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), None)

    if message is None:
        assert coinlist.fetch_july(HttpArchive(opener=opener), "BTCUSDT", [].append) == (None, None, 1)
    else:
        with pytest.raises(IntegrityAbort, match=message):
            coinlist.fetch_july(HttpArchive(opener=opener), "BTCUSDT", [].append)


def test_checksum_line_endings() -> None:
    digest = "a" * 64
    for ending in ("", "\n", "\r\n"):
        assert coinlist.parse_checksum(f"{digest}  X.zip{ending}".encode(), "X.zip") == digest
