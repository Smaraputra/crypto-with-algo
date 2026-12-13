"""The logged brief-count check of the scan (build brief 44).

Every brief file in the briefs folder that states a charged count in a fixed header line counts at the scan's start,
gated or not: the largest count over a module's drafts, once. The check refuses a scan when the folder holds more than
the scan code holds, and it writes the record of what it read beside the scan. It changes no selection logic: N is
computed from the scan code alone, and nothing here raises or lowers a number that the scan uses.

Standard library only. The scan imports this module, never the other way round, with one exception: the command at
the end of this file (`python -m sandbox.briefcount`) reads the scan's two tables when it is called, to print the record
of the check without scanning anything.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HEADER_LINES = 12  # the header zone: the first 12 lines of a file
PREFIX = "Charged count:"
LINE_RE = re.compile(r"^Charged count: (0|[1-9][0-9]*), study key ([a-z][a-z0-9_]*)$")
UNRUN_SUFFIX = "_unrun"
DRAFTS_SUFFIX = "_drafts"
LOG_FILE = "brief-count.json"
RULE = (
    "every brief file that states a charged count in a fixed header line counts, "
    "the largest count over a module's drafts, once"
)


class BriefCountError(Exception):
    """The one error of this module: the message is one line and holds file names, keys and counts only."""


@dataclass(frozen=True)
class BriefLine:
    """One brief file: its name, the sha256 of its bytes, and the study key and count of its count line, if any."""

    name: str
    sha256: str
    key: str | None
    count: int | None


def _read_file(path: Path) -> BriefLine:
    if path.is_symlink() or not path.is_file():
        raise BriefCountError(f"{path.name} is a symbolic link or not a regular file")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BriefCountError(f"{path.name} is not valid UTF-8") from exc
    header = [line.removesuffix("\r") for line in text.split("\n")[:HEADER_LINES]]
    count_lines = [line for line in header if line.startswith(PREFIX)]
    if not count_lines:
        return BriefLine(path.name, digest, None, None)
    if len(count_lines) > 1:
        raise BriefCountError(f"{path.name} has more than one count line")
    match = LINE_RE.fullmatch(count_lines[0])
    if match is None:
        raise BriefCountError(f"{path.name} has a malformed count line")
    key = match.group(2)
    if key.endswith((UNRUN_SUFFIX, DRAFTS_SUFFIX)):
        raise BriefCountError(f"{path.name} names the key {key}: a held key is not a study key")
    return BriefLine(path.name, digest, key, int(match.group(1)))


def read_folder(briefs_dir: Path) -> list[BriefLine]:
    """Read every `.md` file directly in the folder, in ascending order of name. Subfolders are not entered."""
    folder = Path(briefs_dir)
    if not folder.is_dir():
        raise BriefCountError(f"the briefs folder {folder} is not a folder")
    paths = sorted((p for p in folder.iterdir() if p.name.endswith(".md")), key=lambda p: p.name)
    return [_read_file(path) for path in paths]


def folder_counts(lines: Sequence[BriefLine]) -> dict[str, int]:
    """For each key, the largest count over the files that carry it. Keys in ascending order."""
    largest: dict[str, int] = {}
    for line in lines:
        if line.key is None or line.count is None:
            continue
        largest[line.key] = max(largest.get(line.key, 0), line.count)
    return dict(sorted(largest.items()))


def code_count(key: str, registered: Mapping[str, int], briefs: Mapping[str, int]) -> int:
    """What the scan code holds for one study key: its registered cells, its brief count and its two held remainders."""
    return (
        registered.get(key, 0)
        + briefs.get(key, 0)
        + briefs.get(key + UNRUN_SUFFIX, 0)
        + briefs.get(key + DRAFTS_SUFFIX, 0)
    )


def check(briefs_dir: Path, registered: Mapping[str, int], briefs: Mapping[str, int]) -> dict[str, Any]:
    """Refuse when the folder holds more than the code does, otherwise return the log record."""
    lines = read_folder(briefs_dir)
    per_key = folder_counts(lines)
    keys = [
        {"key": key, "folder": count, "code": code_count(key, registered, briefs)} for key, count in per_key.items()
    ]
    short = [entry for entry in keys if entry["folder"] > 0 and entry["folder"] > entry["code"]]
    folder_total = sum(per_key.values())
    code_total = sum(registered.values()) + sum(briefs.values())
    if short:
        raise BriefCountError(
            ", ".join(f"brief count: {e['key']} folder {e['folder']} code {e['code']}" for e in short)
        )
    if folder_total > code_total:
        raise BriefCountError(f"brief count: folder total {folder_total} exceeds code total {code_total}")
    return {
        "rule": RULE,
        "headerLines": HEADER_LINES,
        "files": [{"name": ln.name, "sha256": ln.sha256, "key": ln.key, "count": ln.count} for ln in lines],
        "keys": keys,
        "folderTotal": folder_total,
        "codeTotal": code_total,
        "filesRead": len(lines),
        "filesWithCount": sum(ln.key is not None for ln in lines),
    }


def record_text(record: Mapping[str, Any]) -> str:
    """The one text form of a record: what `write_log` writes and what the command prints, byte for byte."""
    return json.dumps(record, indent=2, allow_nan=False) + "\n"


def write_log(folder: Path, record: Mapping[str, Any]) -> Path:
    """Write the record as `brief-count.json` in the folder, replacing a file of that name. Returns its path."""
    text = record_text(record)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / LOG_FILE
    path.write_bytes(text.encode("utf-8"))
    return path


def main(argv: Sequence[str] | None = None) -> int:
    """Print the record of the check of a briefs folder against the scan code. Scans nothing and writes no file.

    For the helper that starts a scan: it runs this first and keeps the output with the run, so the check is on record
    even when the scan that follows ends without a record. The text printed is the text the scan writes as
    `brief-count.json` after a scan of the same folder with the same code. Exit 0 with the record on stdout, exit 2
    with one line on stderr when the check refuses.
    """
    from sandbox import scan  # here and not at the top: the scan imports this module

    parser = argparse.ArgumentParser(prog="python -m sandbox.briefcount")
    parser.add_argument("--briefs-dir", required=True)
    args = parser.parse_args(argv)
    registered = {name: spec.planned_cells for name, spec in scan.STUDIES.items()}
    try:
        record = check(Path(args.briefs_dir), registered, scan.PLANNED_BRIEFS)
    except BriefCountError as exc:
        print(f"brief count refused: {exc}".splitlines()[0], file=sys.stderr)
        return 2
    sys.stdout.write(record_text(record))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
