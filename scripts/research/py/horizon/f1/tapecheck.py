"""The tape manifest and the hash-log checks of the horizon-f1 lock (rule 1, R1.10)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from horizon.f1 import data, lock

__all__ = [
    "MANIFEST_NOT_BEFORE",
    "MANIFEST_VERSION",
    "build_manifest",
    "canonical",
    "check_rows",
    "check_tape",
    "digest",
    "parse_hash_log",
    "read_names",
    "span_gap_lines",
]

MANIFEST_VERSION = 1
MANIFEST_NOT_BEFORE = lock.JUDGE_LAST_DATE + dt.timedelta(days=2)


def read_names(tape: Path, day: dt.date) -> set[str]:
    """The names of the day folder that the readers open (R1.1): the union over lock.STREAMS of
    {f.name for f in data.stream_files(tape, day, stream)}."""
    names: set[str] = set()
    tape_path = Path(tape)
    for stream in lock.STREAMS:
        names.update(f.name for f in data.stream_files(tape_path, day, stream))
    return names


def build_manifest(tape: Path, today: dt.date) -> dict:
    """The command tape-manifest. GuardError when today < MANIFEST_NOT_BEFORE ("no earlier than two days after
    JUDGE_LAST_DATE"). For each day of data.span_dates() and each name of data.stream_like_names(tape, day) (every
    name that starts with a stream name and "-", published or not), one entry:
      {"name": f"{day.isoformat()}/{name}", "read": name in read_names(tape, day), "bytes": the file size,
       "sha256": data.sha256_file(path), "rows": int or None, "truncated": bool}
    For a file with read True: rows = the number of non-blank lines data.iter_lines parses (consume the generator
    with a fresh data.ReadLog and take log.files[rel]), truncated = rel in log.truncated (R1.7). For a name with
    read False: rows None, truncated False (it is never opened by a reader; its bytes are still hashed).
    Returns {"version": MANIFEST_VERSION, "first": lock.READ_FIRST_DATE.isoformat(), "last":
    lock.HARD_LAST_DATE.isoformat(), "files": [entries sorted by "name"]}."""
    if today < MANIFEST_NOT_BEFORE:
        raise data.GuardError(f"manifest cannot be built before {MANIFEST_NOT_BEFORE.isoformat()}")

    tape_path = Path(tape)
    entries: list[dict] = []

    for day in data.span_dates():
        rnames = read_names(tape_path, day)
        published_files: dict[str, data.StreamFile] = {}
        for stream in lock.STREAMS:
            for sf in data.stream_files(tape_path, day, stream):
                published_files[sf.name] = sf

        like_names = data.stream_like_names(tape_path, day)
        for name in like_names:
            rel = f"{day.isoformat()}/{name}"
            file_path = tape_path / day.isoformat() / name
            file_bytes = file_path.stat().st_size
            file_sha = data.sha256_file(file_path)
            is_read = name in rnames

            if is_read:
                sf = published_files[name]
                read_log = data.ReadLog()
                for _ in data.iter_lines(sf, read_log):
                    pass
                rows: int | None = read_log.files[rel]
                truncated = rel in read_log.truncated
            else:
                rows = None
                truncated = False

            entries.append(
                {
                    "name": rel,
                    "read": is_read,
                    "bytes": file_bytes,
                    "sha256": file_sha,
                    "rows": rows,
                    "truncated": truncated,
                }
            )

    entries.sort(key=lambda e: e["name"])
    return {
        "version": MANIFEST_VERSION,
        "first": lock.READ_FIRST_DATE.isoformat(),
        "last": lock.HARD_LAST_DATE.isoformat(),
        "files": entries,
    }


def canonical(obj: object) -> bytes:
    """json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(obj: object) -> str:
    """hashlib.sha256(canonical(obj)).hexdigest()."""
    return hashlib.sha256(canonical(obj)).hexdigest()


def span_gap_lines(lines: list[dict]) -> list[dict]:
    """R1.9: the gap lines that touch the read span, in file order: "from" and "to" are ints or floats (not bools)
    with from <= to, to >= lock.READ_START_MS and from < lock.HARD_END_MS. Every other line is left out."""
    out: list[dict] = []
    for line in lines:
        if not isinstance(line, dict):
            continue
        f = line.get("from")
        to = line.get("to")
        if isinstance(f, bool) or not isinstance(f, (int, float)):
            continue
        if isinstance(to, bool) or not isinstance(to, (int, float)):
            continue
        if f <= to and to >= lock.READ_START_MS and f < lock.HARD_END_MS:
            out.append(line)
    return out


def parse_hash_log(path: Path) -> dict[str, list[tuple[int, str]]]:
    """The hash log of rule 1: plain text, one line per file: "<logged at> <day>/<file> <bytes> <sha256>" separated
    by single spaces. Returns name -> [(bytes, sha256), ...] in file order (a name may be logged more than once).
    Blank lines are skipped. A line that does not have exactly four fields, whose bytes field is not a decimal
    integer, or whose sha256 is not 64 lowercase hex characters, is a GuardError naming the line number (not its
    content). A missing file is a GuardError."""
    p = Path(path)
    if not p.is_file():
        raise data.GuardError(f"hash log file does not exist: {p}")

    out: dict[str, list[tuple[int, str]]] = {}
    with open(p, encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, 1):
            line = raw_line.rstrip("\r\n")
            if not line.strip():
                continue
            fields = line.split(" ")
            if len(fields) != 4:
                raise data.GuardError(f"hash log line {line_no} does not have exactly four fields")
            _, name, bytes_str, sha_str = fields
            if not (bytes_str.isdecimal() and bytes_str.isascii()):
                raise data.GuardError(f"hash log line {line_no} bytes field is not a decimal integer")
            if not (len(sha_str) == 64 and all(c in "0123456789abcdef" for c in sha_str)):
                raise data.GuardError(f"hash log line {line_no} sha256 is not 64 lowercase hex characters")
            out.setdefault(name, []).append((int(bytes_str), sha_str))

    return out


def check_tape(tape: Path, manifest: dict, hash_log: Mapping[str, list[tuple[int, str]]]) -> dict[str, str]:
    """R1.10, before anything is parsed. Returns the expect map {name: sha256} of every manifest entry with read
    True (what data.read_quote_day and data.read_print_day take). GuardError, naming the file, when:
    - manifest["version"] != MANIFEST_VERSION, or its "first"/"last" are not the lock's dates;
    - a name of data.stream_like_names(tape, day) of some span day is not in the manifest (a file without a
      manifest line), or the manifest holds a name whose day is outside the span;
    - a manifest entry with read True is missing on disk, or its size differs from "bytes", or its
      data.sha256_file differs from "sha256";
    - a manifest entry's "read" flag differs from what read_names says now (a file was published or unpublished
      since the manifest was written);
    - a manifest entry with read True has no hash-log line, or any of its hash-log lines differs from the
      manifest in bytes or sha256 (so two disagreeing lines for one name always refuse).
    - the hash log holds a name of a span day that is not in the manifest (a file that was published and logged
      has gone from its folder, so the tape is no longer the one the log recorded).
    A manifest entry with read False that has since disappeared from disk is not an error."""
    if manifest.get("version") != MANIFEST_VERSION:
        raise data.GuardError(f"manifest version invalid: {manifest.get('version')}")
    if manifest.get("first") != lock.READ_FIRST_DATE.isoformat():
        raise data.GuardError(f"manifest first date invalid: {manifest.get('first')}")
    if manifest.get("last") != lock.HARD_LAST_DATE.isoformat():
        raise data.GuardError(f"manifest last date invalid: {manifest.get('last')}")

    files_list = manifest.get("files")
    if not isinstance(files_list, list):
        raise data.GuardError("manifest files field is not a list")

    manifest_by_name: dict[str, dict] = {}
    for entry in files_list:
        ename = entry.get("name")
        if not isinstance(ename, str):
            raise data.GuardError("manifest entry missing string name")
        manifest_by_name[ename] = entry

    span_dates = data.span_dates()
    span_date_set = set(span_dates)

    for ename in manifest_by_name:
        parts = ename.split("/", 1)
        if len(parts) != 2:
            raise data.GuardError(f"manifest entry name invalid: {ename}")
        try:
            entry_day = dt.date.fromisoformat(parts[0])
        except ValueError:
            raise data.GuardError(f"manifest entry day invalid: {ename}") from None
        if entry_day not in span_date_set:
            raise data.GuardError(f"manifest contains file outside span: {ename}")

    tape_path = Path(tape)

    for day in span_dates:
        for name in data.stream_like_names(tape_path, day):
            rel = f"{day.isoformat()}/{name}"
            if rel not in manifest_by_name:
                raise data.GuardError(f"file without manifest line: {rel}")

    for ename, entry in manifest_by_name.items():
        day_str, fname = ename.split("/", 1)
        entry_day = dt.date.fromisoformat(day_str)
        is_read = entry.get("read")
        current_read_names = read_names(tape_path, entry_day)
        current_is_read = fname in current_read_names

        if is_read != current_is_read:
            raise data.GuardError(f"file read flag differs from current tape state: {ename}")

        if is_read:
            file_path = tape_path / ename
            if not file_path.is_file():
                raise data.GuardError(f"read file missing on disk: {ename}")
            if file_path.stat().st_size != entry.get("bytes"):
                raise data.GuardError(f"file bytes mismatch: {ename}")
            if data.sha256_file(file_path) != entry.get("sha256"):
                raise data.GuardError(f"file sha256 mismatch: {ename}")

            if ename not in hash_log or not hash_log[ename]:
                raise data.GuardError(f"manifest entry with read True has no hash-log line: {ename}")
            for log_bytes, log_sha in hash_log[ename]:
                if log_bytes != entry.get("bytes") or log_sha != entry.get("sha256"):
                    raise data.GuardError(f"hash-log line differs from manifest for file: {ename}")

    # A file the hash log recorded on a span day and that has no manifest line has gone from its folder since.
    for lname in hash_log:
        try:
            logged_day = dt.date.fromisoformat(lname.split("/", 1)[0])
        except ValueError:
            continue
        if logged_day in span_date_set and lname not in manifest_by_name:
            raise data.GuardError(f"file of the hash log has no manifest line: {lname}")

    expect: dict[str, str] = {entry["name"]: entry["sha256"] for entry in files_list if entry.get("read") is True}
    return expect


def check_rows(manifest: dict, files: Mapping[str, int], truncated: Sequence[str]) -> None:
    """After the ingest: for every manifest entry with read True, files[name] must exist and equal its "rows", and
    (name in truncated) must equal its "truncated". GuardError otherwise. (files and truncated are data.ReadLog.files
    and .truncated of the run.)"""
    truncated_set = set(truncated)
    manifest_truncated_read: set[str] = set()

    for entry in manifest.get("files", []):
        if entry.get("read") is True:
            name = entry.get("name")
            if not isinstance(name, str):
                raise data.GuardError("manifest entry missing name")
            if name not in files:
                raise data.GuardError(f"missing from files: {name}")
            if files[name] != entry.get("rows"):
                raise data.GuardError(f"row count mismatch for {name}")  # R1.11: the name, never the counts
            is_trunc = name in truncated_set
            if is_trunc != bool(entry.get("truncated")):
                raise data.GuardError(f"truncated mismatch for {name}")
            if entry.get("truncated"):
                manifest_truncated_read.add(name)

    for name in truncated:
        if name not in manifest_truncated_read:
            raise data.GuardError(f"truncated contains unexpected file: {name}")
