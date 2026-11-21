"""Tests for horizon.f1.tapecheck (rules 1, R1.9, R1.10)."""

from __future__ import annotations

import ast
import datetime as dt
import gzip
import json
from pathlib import Path

import pytest

from horizon.f1 import data, lock, tapecheck

D0 = lock.READ_FIRST_DATE
D1 = D0 + dt.timedelta(days=1)
OK_DAY = tapecheck.MANIFEST_NOT_BEFORE


def put(tape: Path, day: dt.date, name: str, lines: list[str]) -> Path:
    path = tape / day.isoformat() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if name.endswith(".jsonl.gz"):
        with gzip.open(path, "wt") as fh:
            fh.write("".join(line + "\n" for line in lines))
    else:
        path.write_text("".join(line + "\n" for line in lines))
    return path


def small_tape(tmp_path: Path) -> Path:
    tape = tmp_path / "tape"
    put(tape, D0, "lighter-100ms-00.jsonl.gz", ['{"a": 1}', "", '{"a": 2}', "[3]"])  # 3 parsed lines
    put(tape, D0, "lighter-100ms-00.part2.jsonl.gz", ['{"a": 1}', "{broken", '{"a": 2}'])  # 1 parsed, truncated
    put(tape, D0, "binance-100ms-07.jsonl.gz", ['{"b": 1}'])
    put(tape, D1, "lighter-trades-23.jsonl.gz", ['{"c": 1}', '{"c": 2}'])
    put(tape, D1, "lighter-100ms-05.jsonl.gz.1795.tmp", ["partial"])  # unpublished
    put(tape, D1, "lighter-1s-00.jsonl.gz", ['{"x": 1}'])  # another stream: ignored
    put(tape, D0 - dt.timedelta(days=1), "lighter-100ms-00.jsonl.gz", ['{"old": 1}'])  # before the span
    return tape


def hash_log_for(manifest: dict, tmp_path: Path, extra: tuple[str, ...] | list[str] = ()) -> Path:
    lines = [f"2026-12-28T01:20:00Z {e['name']} {e['bytes']} {e['sha256']}" for e in manifest["files"] if e["read"]]
    path = tmp_path / "hashes.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in [*lines, *extra]))
    return path


def test_manifest_not_before(tmp_path: Path) -> None:
    tape = small_tape(tmp_path)
    assert tapecheck.MANIFEST_NOT_BEFORE == dt.date(2026, 12, 28)
    with pytest.raises(data.GuardError):
        tapecheck.build_manifest(tape, OK_DAY - dt.timedelta(days=1))
    res = tapecheck.build_manifest(tape, OK_DAY)
    assert isinstance(res, dict)


def test_manifest_lists_every_stream_like_name(tmp_path: Path) -> None:
    tape = small_tape(tmp_path)
    m = tapecheck.build_manifest(tape, OK_DAY)
    assert m["version"] == 1
    assert m["first"] == D0.isoformat()
    assert m["last"] == lock.HARD_LAST_DATE.isoformat()

    expected_names = sorted(
        [
            f"{D0.isoformat()}/binance-100ms-07.jsonl.gz",
            f"{D0.isoformat()}/lighter-100ms-00.jsonl.gz",
            f"{D0.isoformat()}/lighter-100ms-00.part2.jsonl.gz",
            f"{D1.isoformat()}/lighter-100ms-05.jsonl.gz.1795.tmp",
            f"{D1.isoformat()}/lighter-trades-23.jsonl.gz",
        ]
    )
    assert [e["name"] for e in m["files"]] == expected_names

    by_name = {e["name"]: e for e in m["files"]}

    first_lighter = by_name[f"{D0.isoformat()}/lighter-100ms-00.jsonl.gz"]
    assert first_lighter["read"] is True
    assert first_lighter["rows"] == 3
    assert first_lighter["truncated"] is False

    part2_lighter = by_name[f"{D0.isoformat()}/lighter-100ms-00.part2.jsonl.gz"]
    assert part2_lighter["rows"] == 1
    assert part2_lighter["truncated"] is True

    tmp_entry = by_name[f"{D1.isoformat()}/lighter-100ms-05.jsonl.gz.1795.tmp"]
    assert tmp_entry["read"] is False
    assert tmp_entry["rows"] is None
    assert tmp_entry["truncated"] is False
    tmp_path_disk = tape / D1.isoformat() / "lighter-100ms-05.jsonl.gz.1795.tmp"
    assert tmp_entry["sha256"] == data.sha256_file(tmp_path_disk)

    for e in m["files"]:
        entry_path = tape / e["name"]
        assert e["bytes"] == entry_path.stat().st_size

    dumped = json.dumps(m)
    assert isinstance(dumped, str)


def test_digest_is_canonical() -> None:
    assert tapecheck.digest({"b": 1, "a": [1, 2]}) == tapecheck.digest({"a": [1, 2], "b": 1})
    assert tapecheck.canonical({"b": 1, "a": 2}) == b'{"a":2,"b":1}'
    with pytest.raises(ValueError):
        tapecheck.canonical({"a": float("nan")})
    d = tapecheck.digest({"b": 1, "a": 2})
    assert len(d) == 64 and all(c in "0123456789abcdef" for c in d)


def test_span_gap_lines() -> None:
    s = lock.READ_START_MS
    e = lock.HARD_END_MS
    d_out1 = {"from": s - 10, "to": s - 1}
    d_in1 = {"from": s - 10, "to": s}
    d_in2 = {"from": e - 1, "to": e + 5}
    d_out2 = {"from": e, "to": e + 5}
    d_out3 = {"from": "a", "to": s + 5}
    d_out4 = {"from": s + 9, "to": s + 5}
    d_out5 = {"from": True, "to": s + 5}
    d_in3 = {"venue": "lighter", "from": s + 1.5, "to": s + 2.5}
    lines = [d_out1, d_in1, d_in2, d_out2, d_out3, d_out4, d_out5, d_in3]
    res = tapecheck.span_gap_lines(lines)
    assert res == [d_in1, d_in2, d_in3]


def test_parse_hash_log(tmp_path: Path) -> None:
    name1 = f"{D0.isoformat()}/lighter-100ms-00.jsonl.gz"
    name2 = f"{D1.isoformat()}/lighter-trades-23.jsonl.gz"
    sha1 = "a" * 64
    sha2 = "b" * 64
    content = (
        f"2026-12-28T01:20:00Z {name1} 100 {sha1}\n"
        "\n"
        f"2026-12-28T01:21:00Z {name1} 100 {sha1}\n"
        f"2026-12-28T01:22:00Z {name2} 200 {sha2}\n"
    )
    p = tmp_path / "valid.log"
    p.write_text(content)
    parsed = tapecheck.parse_hash_log(p)
    assert parsed == {
        name1: [(100, sha1), (100, sha1)],
        name2: [(200, sha2)],
    }

    p_three = tmp_path / "three.log"
    p_three.write_text(f"2026-12-28T01:20:00Z {name1} 100\n")
    with pytest.raises(data.GuardError):
        tapecheck.parse_hash_log(p_three)

    p_bytes = tmp_path / "bad_bytes.log"
    p_bytes.write_text(f"2026-12-28T01:20:00Z {name1} 12x {sha1}\n")
    with pytest.raises(data.GuardError):
        tapecheck.parse_hash_log(p_bytes)

    p_sha63 = tmp_path / "bad_sha63.log"
    p_sha63.write_text(f"2026-12-28T01:20:00Z {name1} 100 {'a' * 63}\n")
    with pytest.raises(data.GuardError):
        tapecheck.parse_hash_log(p_sha63)

    p_upper = tmp_path / "bad_upper.log"
    p_upper.write_text(f"2026-12-28T01:20:00Z {name1} 100 {'A' * 64}\n")
    with pytest.raises(data.GuardError):
        tapecheck.parse_hash_log(p_upper)

    with pytest.raises(data.GuardError):
        tapecheck.parse_hash_log(tmp_path / "nonexistent.log")


def test_check_tape_returns_the_expect_map(tmp_path: Path) -> None:
    tape = small_tape(tmp_path)
    m = tapecheck.build_manifest(tape, OK_DAY)
    log = tapecheck.parse_hash_log(hash_log_for(m, tmp_path))
    expect = tapecheck.check_tape(tape, m, log)
    assert expect == {e["name"]: e["sha256"] for e in m["files"] if e["read"]}
    assert len(expect) == 4
    assert not any(n.endswith(".tmp") for n in expect)


def _make_fresh(tmp_path: Path, tag: str) -> tuple[Path, dict, dict[str, list[tuple[int, str]]], Path]:
    case_dir = tmp_path / tag
    case_dir.mkdir(parents=True, exist_ok=True)
    tape = small_tape(case_dir)
    m = tapecheck.build_manifest(tape, OK_DAY)
    log_path = hash_log_for(m, case_dir)
    log = tapecheck.parse_hash_log(log_path)
    return tape, m, log, case_dir


def test_check_tape_refusals(tmp_path: Path) -> None:
    # (a) a new published file appears after the manifest
    tape, m, log, _ = _make_fresh(tmp_path, "case_a")
    put(tape, D1, "binance-100ms-00.jsonl.gz", ['{"n": 1}'])
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log)

    # (b) a new unpublished name appears
    tape, m, log, _ = _make_fresh(tmp_path, "case_b")
    put(tape, D0, "lighter-trades-01.jsonl.gz.9.tmp", ["x"])
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log)

    # (c) a read file is deleted
    tape, m, log, _ = _make_fresh(tmp_path, "case_c")
    (tape / D0.isoformat() / "lighter-100ms-00.jsonl.gz").unlink()
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log)

    # (d) a read file is rewritten with other content of the same length
    tape, m, log, _ = _make_fresh(tmp_path, "case_d")
    target_d = tape / D0.isoformat() / "lighter-100ms-00.jsonl.gz"
    old_len = len(target_d.read_bytes())
    target_d.write_bytes(bytes(old_len))
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log)

    # (e) a read file is appended to
    tape, m, log, _ = _make_fresh(tmp_path, "case_e")
    target_e = tape / D0.isoformat() / "lighter-100ms-00.jsonl.gz"
    with open(target_e, "ab") as fh:
        fh.write(b"extra")
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log)

    # (f) the hash log lacks the line of one read file
    tape, m, log, _ = _make_fresh(tmp_path, "case_f")
    read_name = f"{D0.isoformat()}/lighter-100ms-00.jsonl.gz"
    log_f = {k: v for k, v in log.items() if k != read_name}
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log_f)

    # (g) the hash log has a second line for one read file with another sha256
    tape, m, _, case_dir = _make_fresh(tmp_path, "case_g")
    entry0 = [e for e in m["files"] if e["read"]][0]
    extra_g = [f"2026-12-29T01:20:00Z {entry0['name']} {entry0['bytes']} {'0' * 64}"]
    log_g = tapecheck.parse_hash_log(hash_log_for(m, case_dir / "sub_g", extra=extra_g))
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log_g)

    # (h) the hash log's line has other bytes
    tape, m, _, case_dir = _make_fresh(tmp_path, "case_h")
    entry0 = [e for e in m["files"] if e["read"]][0]
    bad_bytes_path = case_dir / "bad_bytes.log"
    lines_h = [
        f"2026-12-28T01:20:00Z {e['name']} "
        f"{e['bytes'] + 1 if e['name'] == entry0['name'] else e['bytes']} {e['sha256']}"
        for e in m["files"]
        if e["read"]
    ]
    bad_bytes_path.write_text("".join(line + "\n" for line in lines_h))
    log_h = tapecheck.parse_hash_log(bad_bytes_path)
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log_h)

    # (i) m["version"] = 2
    tape, m, log, _ = _make_fresh(tmp_path, "case_i")
    m_i = dict(m)
    m_i["version"] = 2
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m_i, log)

    # (j) m["first"] = "2026-11-23"
    tape, m, log, _ = _make_fresh(tmp_path, "case_j")
    m_j = dict(m)
    m_j["first"] = "2026-11-23"
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m_j, log)

    # (k) the .tmp file is renamed to the published name lighter-100ms-05.jsonl.gz
    tape, m, log, _ = _make_fresh(tmp_path, "case_k")
    tmp_path_k = tape / D1.isoformat() / "lighter-100ms-05.jsonl.gz.1795.tmp"
    published_path_k = tape / D1.isoformat() / "lighter-100ms-05.jsonl.gz"
    tmp_path_k.rename(published_path_k)
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log)

    # (l) a manifest entry is added with a name outside the span
    tape, m, log, _ = _make_fresh(tmp_path, "case_l")
    m_l = json.loads(json.dumps(m))
    outside_name = f"{(D0 - dt.timedelta(days=1)).isoformat()}/lighter-100ms-00.jsonl.gz"
    m_l["files"].append(
        {
            "name": outside_name,
            "read": True,
            "bytes": 10,
            "sha256": "0" * 64,
            "rows": 1,
            "truncated": False,
        }
    )
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m_l, log)

    # One case that must NOT raise: the .tmp file (read False) is deleted
    tape, m, log, _ = _make_fresh(tmp_path, "case_not_raise")
    (tape / D1.isoformat() / "lighter-100ms-05.jsonl.gz.1795.tmp").unlink()
    tapecheck.check_tape(tape, m, log)


def test_more_refusals_that_no_other_check_catches(tmp_path: Path) -> None:
    # a manifest entry outside the span is refused even when it is marked as not read and does not exist
    tape, m, log, _ = _make_fresh(tmp_path, "outside")
    outside = f"{(D0 - dt.timedelta(days=1)).isoformat()}/lighter-100ms-09.jsonl.gz.3.tmp"
    m["files"].append(
        {"name": outside, "read": False, "bytes": 1, "sha256": "0" * 64, "rows": None, "truncated": False}
    )
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log)

    # a published file whose manifest entry says it is not read: the readers would open it without a check
    tape, m, log, _ = _make_fresh(tmp_path, "flag")
    entry = next(e for e in m["files"] if e["name"].endswith("binance-100ms-07.jsonl.gz"))
    entry["read"] = False
    with pytest.raises(data.GuardError):
        tapecheck.check_tape(tape, m, log)

    # the run reports a truncated file the manifest does not know at all
    tape, m, log, _ = _make_fresh(tmp_path, "rows")
    files = {e["name"]: e["rows"] for e in m["files"] if e["read"]}
    truncated = [e["name"] for e in m["files"] if e["truncated"]]
    tapecheck.check_rows(m, files, truncated)
    with pytest.raises(data.GuardError):
        tapecheck.check_rows(m, files, [*truncated, f"{D0.isoformat()}/lighter-trades-11.jsonl.gz"])

    # a hash-log line with a fifth field
    bad = tmp_path / "five.log"
    bad.write_text(f"2026-12-28T01:20:00Z {D0.isoformat()}/lighter-100ms-00.jsonl.gz 12 {'a' * 64} extra\n")
    with pytest.raises(data.GuardError):
        tapecheck.parse_hash_log(bad)


def test_a_logged_file_that_has_gone_from_the_tape_is_refused(tmp_path: Path) -> None:
    # the hash log saw a published file of a span day, the folder no longer holds it when the manifest is written
    tape, m, log, _ = _make_fresh(tmp_path, "gone")
    gone = f"{D1.isoformat()}/lighter-trades-19.jsonl.gz"
    assert gone not in {e["name"] for e in m["files"]}
    with pytest.raises(data.GuardError, match="hash log"):
        tapecheck.check_tape(tape, m, {**log, gone: [(10, "a" * 64)]})
    # a logged file of a day outside the span, and a name that is no day folder, say nothing about this tape
    before = f"{(D0 - dt.timedelta(days=1)).isoformat()}/lighter-trades-19.jsonl.gz"
    tapecheck.check_tape(tape, m, {**log, before: [(10, "a" * 64)], "notes/readme": [(1, "b" * 64)]})
    # a whole day folder removed after the log was written
    tape, m, log, _ = _make_fresh(tmp_path, "folder")
    victim = next(e["name"] for e in m["files"] if e["read"])
    (tape / victim).unlink()
    with pytest.raises(data.GuardError, match="hash log"):
        tapecheck.check_tape(tape, tapecheck.build_manifest(tape, OK_DAY), log)


def test_the_last_date_of_the_manifest_is_checked(tmp_path: Path) -> None:
    tape, m, log, _ = _make_fresh(tmp_path, "last")
    with pytest.raises(data.GuardError, match="last"):
        tapecheck.check_tape(tape, {**m, "last": (lock.HARD_LAST_DATE - dt.timedelta(days=1)).isoformat()}, log)


def test_check_rows(tmp_path: Path) -> None:
    tape = small_tape(tmp_path)
    m = tapecheck.build_manifest(tape, OK_DAY)
    files = {e["name"]: e["rows"] for e in m["files"] if e["read"]}
    truncated = [e["name"] for e in m["files"] if e["truncated"]]

    assert tapecheck.check_rows(m, files, truncated) is None

    first_name = [e["name"] for e in m["files"] if e["read"]][0]
    bad_files = dict(files)
    bad_files[first_name] += 1
    with pytest.raises(data.GuardError):
        tapecheck.check_rows(m, bad_files, truncated)

    missing_files = {k: v for k, v in files.items() if k != first_name}
    with pytest.raises(data.GuardError):
        tapecheck.check_rows(m, missing_files, truncated)

    with pytest.raises(data.GuardError):
        tapecheck.check_rows(m, files, [])

    extra_truncated = [*truncated, first_name]
    with pytest.raises(data.GuardError):
        tapecheck.check_rows(m, files, extra_truncated)


def test_imports_stay_inside_the_package() -> None:
    tree = ast.parse(Path(tapecheck.__file__).read_text())
    allowed_modules = {
        "__future__",
        "collections.abc",
        "datetime",
        "hashlib",
        "json",
        "pathlib",
        "typing",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name in allowed_modules
        elif isinstance(node, ast.ImportFrom):
            if node.module == "horizon.f1":
                for alias in node.names:
                    assert alias.name in {"data", "lock"}
            else:
                assert node.module in allowed_modules
