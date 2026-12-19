"""The f1 facts command of horizon-zf1 (Part D1b, lock draft 16, rule 12 and rule 13 item 3), run as
`python -m horizon.zf1.f1facts`. It reads three facts about `horizon-f1` from ONE commit of a git working tree and
either prints them (`--anchor`, for the lead to copy into the `f1` field of the registration anchor at signing) or
writes them beside the result record (`--result`). It reads no data file of the study and makes no network call.

WHERE IT RUNS. Outside the research container, by the session that started the run, on a host where `git` is installed.
It imports only the standard library of Python 3.10 or later, nothing of `horizon.zf1` and nothing of `horizon.f1`, so
it runs on a host Python that is older than the package's 3.12 and has no numpy or pyarrow. The operator fetches before
BOTH modes (`git fetch`), because the command reads the ref as it stands in the local repository and never fetches.

THE THREE FACTS, bound to one commit (arguments `--repo PATH`, the top folder of a git working tree, and `--ref NAME`,
a full ref name starting with `refs/heads/` or `refs/remotes/`, for example `refs/remotes/origin/main`):
- `head`: the commit that `git rev-parse --verify <ref>^{commit}` names. Every later git call names that commit, never
  the ref again.
- `lock_digest`: the digest of `scripts/research/py/horizon/f1/` AT THAT COMMIT, computed as `horizon/f1/lock.py`
  computes `lock_digest()` (for each `.py` file of the folder in name order: the name in UTF-8, a NUL byte, the bytes of
  the file and a NUL byte, then sha256), from the blobs of the commit and not from the working tree.
- `code_signature_record_exists`: whether `scripts/research/py/records/horizon_f1_code_signature.json` is a blob of
  that commit.
The text of rule 12 and of rule 13 item 3 (second bullet) says "two" f1 facts, while the anchor of rule 13 item 3 first
bullet holds three (the digest, the head and whether the record exists). This command records all three, and the lead
carries the difference of the text to the next lock errata draft.

MODES, exactly one:
- `--anchor`: prints one JSON object on stdout, `{"code_signature_record_exists": ..., "head": ..., "lock_digest":
  ...}`, with sorted keys, and writes nothing. `--output` is refused with it.
- `--result --output FOLDER`: reads `horizon_zf1_attempts.json` in the folder with `read_attempts`, finds the one mark
  line, reads the three facts, and writes `horizon_zf1_result_f1facts.json` into the same folder, atomically, with the
  study id, the mark's sha256 and UTC time, the facts, the ref and the UTC time at which the facts were read. It refuses
  when that file exists and never overwrites it. It never opens, reads or stats the result record
  `horizon_zf1_result.json`. Run it as soon as the result record is first written (rule 12).

THE NOTE `horizon_zf1_result_f1note.json` of rule 13 item 3 (a later signed f1 digest that differs from the anchor's,
with the list of the changed files) is a manual step of the research lead, bound to the result record by the same sha256
of the mark. This command does not write it.

THE ATTEMPTS FILE FORMAT is the contract that Part D2's `run_study.py` writes and reuses `read_attempts` to parse: JSON
lines, each a JSON object with a string `kind`. The mark is the one line with `"kind": "mark"`, a 64 lowercase hex
`"sha256"` (of the rendered result record) and a non-empty string `"utc"`.

WHAT AN ERROR HOLDS. An `F1FactsError` names the stage, a count or a line number and never the content of a line, the
output of git or its stderr. `main` returns 2 on it, prints one line to stderr, and for any other exception prints its
class name only.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import Any, NoReturn

STUDY = "horizon-zf1"
F1_FOLDER = "scripts/research/py/horizon/f1/"
F1_RECORD = "scripts/research/py/records/horizon_f1_code_signature.json"
ATTEMPTS_NAME = "horizon_zf1_attempts.json"
FACTS_NAME = "horizon_zf1_result_f1facts.json"
REF_PREFIXES = ("refs/heads/", "refs/remotes/")

_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
# characters that a git ref name may not hold, and the braces of `@{` and `^{`
_BAD_REF_CHARS = re.compile(r"[\x00-\x20\x7f~^:?*\[\\{}]")


class F1FactsError(Exception):
    """A refusal or a failure of this command. Its text holds no content of a line, of a git output or of an stderr."""


# ---------------------------------------------------------------- git


def _git_environment() -> dict[str, str]:
    """The process environment without any `GIT_` variable (an inherited `GIT_DIR` or `GIT_WORK_TREE` would point git at
    another repository), with the system and global configuration and the replace refs switched off."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def _subcommand(args: list[str]) -> str:
    rest = args[2:] if args[:1] == ["-C"] else args
    return rest[0] if rest else "git"


def _git(args: list[str]) -> bytes:
    """Run git with the argument list (no shell) and return its stdout. A non-zero return code is an `F1FactsError`
    that names the subcommand and the code only, never git's stderr."""
    try:
        done = subprocess.run(["git", *args], capture_output=True, check=False, shell=False, env=_git_environment())
    except OSError:
        raise F1FactsError("git cannot be started") from None
    if done.returncode != 0:
        raise F1FactsError(f"git {_subcommand(args)} failed with return code {done.returncode}")
    return done.stdout


def _list_tree(repo: str, commit: str, path: str) -> list[tuple[str, str, str, bytes]]:
    """The entries `git ls-tree` lists for a path at a commit, as (mode, type, object id, path as printed)."""
    # CHOICE: `--full-tree` makes the path relative to the top of the repository whatever the current folder. Without
    # it `ls-tree` limits the listing to the folder given to `-C`, so a subfolder `--repo` would record a missing
    # record silently (gate 226 finding 1). `-z` gives the names with no quoting.
    raw = _git(["-C", repo, "ls-tree", "--full-tree", "-z", commit, "--", path])
    entries: list[tuple[str, str, str, bytes]] = []
    for chunk in raw.split(b"\0"):
        if not chunk:
            continue
        meta, tab, name = chunk.partition(b"\t")
        fields = meta.split(b" ")
        if not tab or len(fields) != 3:
            raise F1FactsError("git ls-tree printed an entry that cannot be read")
        mode, kind, object_id = (field.decode("ascii", "replace") for field in fields)
        entries.append((mode, kind, object_id, name))
    return entries


def read_head(repo: str, ref: str) -> str:
    out = _git(["-C", repo, "rev-parse", "--verify", f"{ref}^{{commit}}"]).decode("ascii", "replace").strip()
    if not _HEX40.fullmatch(out):
        raise F1FactsError("git rev-parse did not print a 40 hex commit (return code 0)")
    return out


def f1_lock_digest(repo: str, commit: str) -> str:
    """The digest of `horizon/f1/*.py` at a commit, the one `horizon/f1/lock.py` computes (see the module docstring)."""
    files: list[tuple[bytes, str]] = []
    for mode, kind, object_id, name in _list_tree(repo, commit, F1_FOLDER):
        base = name.rsplit(b"/", 1)[-1]
        if kind == "blob" and base.endswith(b".py"):
            # CHOICE: a symlink is a blob of mode 120000 whose bytes are the link text, while f1's lock_digest reads
            # the target through the file system, so the two digests would differ: refused (gate 228 note 4).
            if mode == "120000":
                raise F1FactsError("the f1 folder holds a .py symlink, which this digest cannot read as f1 does")
            files.append((base, object_id))
    if not files:
        raise F1FactsError("the f1 folder holds no .py blob at that commit")
    files.sort()
    digest = hashlib.sha256()
    for base, object_id in files:
        if not _OBJECT_ID.fullmatch(object_id):
            raise F1FactsError("git ls-tree printed an object id that cannot be read")
        content = _git(["-C", repo, "cat-file", "blob", object_id])
        digest.update(base + b"\0")
        digest.update(content)
        digest.update(b"\0")
    return digest.hexdigest()


def record_exists(repo: str, commit: str) -> bool:
    """Whether the f1 code signature record is a blob of the commit."""
    # CHOICE: `ls-tree` gives a clean empty answer for a path that is not there, where `cat-file -e` mixes a missing
    # path with an error of git, so a failure of git is never read as "the record does not exist".
    entries = _list_tree(repo, commit, F1_RECORD)
    if not entries:
        return False
    if len(entries) == 1 and entries[0][1] == "blob":
        return True
    raise F1FactsError("git ls-tree listed more than one entry, or a folder, for the f1 code signature record")


def check_ref(ref: str) -> str:
    if ref.startswith("-"):
        raise F1FactsError("--ref must not start with a hyphen")
    if not any(ref.startswith(prefix) and len(ref) > len(prefix) for prefix in REF_PREFIXES):
        raise F1FactsError("--ref must be a full ref name starting with refs/heads/ or refs/remotes/")
    if _BAD_REF_CHARS.search(ref) or ".." in ref:
        raise F1FactsError("--ref holds a character that a ref name may not hold")
    return ref


def read_facts(repo: str, ref: str) -> dict[str, Any]:
    """The three facts at the commit that `ref` names now. The repository's top folder is required."""
    check_ref(ref)
    if _git(["-C", repo, "rev-parse", "--show-prefix"]).strip() != b"":
        raise F1FactsError("--repo must be the top folder of the git working tree")
    head = read_head(repo, ref)
    return {
        "code_signature_record_exists": record_exists(repo, head),
        "head": head,
        "lock_digest": f1_lock_digest(repo, head),
    }


# ---------------------------------------------------------------- the attempts file


def read_attempts(path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """The records of the attempts file, one per line. The ONLY parser of that file: Part D2's `run_study.py` reuses it.

    The line format (a JSON object with a string `kind`, and for the mark the `sha256` and `utc`) is the contract that
    Part D2 writes. A final newline is allowed. Every refusal names a 1-based line number and never a line's content: an
    empty line, a line that is not valid UTF-8 or JSON (a `RecursionError` of `json.loads` included), a line that is not
    an object with a string `kind`, and a last line with no final newline that is not valid JSON (a torn append). A
    missing file is refused, and so is an empty one (no first real run).
    """
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError:
        raise F1FactsError("the attempts file is missing") from None
    except OSError:
        raise F1FactsError("the attempts file cannot be read") from None
    if not raw:
        raise F1FactsError("the attempts file is empty: no first real run")
    lines = raw.split(b"\n")
    complete = raw.endswith(b"\n")
    if complete:
        lines.pop()
    records: list[dict[str, Any]] = []
    for number, line in enumerate(lines, start=1):
        if not line:
            raise F1FactsError(f"attempts file line {number} is empty")
        try:
            record = json.loads(line.decode("utf-8"))
        except UnicodeDecodeError:
            raise F1FactsError(f"attempts file line {number} is not valid UTF-8") from None
        except (ValueError, RecursionError):
            if not complete and number == len(lines):
                raise F1FactsError(f"attempts file line {number}: the last line is incomplete, a torn append") from None
            raise F1FactsError(f"attempts file line {number} is not valid JSON") from None
        if not isinstance(record, dict) or not isinstance(record.get("kind"), str):
            raise F1FactsError(f"attempts file line {number} is not a JSON object with a string kind")
        records.append(record)
    return records


def find_mark(records: list[dict[str, Any]]) -> dict[str, Any]:
    """The one mark line, checked. Line numbers are the 1-based positions in `records` (an empty line is refused)."""
    marks = [(number, record) for number, record in enumerate(records, start=1) if record["kind"] == "mark"]
    if not marks:
        raise F1FactsError("the attempts file holds no mark line: no first real run")
    if len(marks) > 1:
        raise F1FactsError("the attempts file holds more than one mark line")
    number, mark = marks[0]
    sha = mark.get("sha256")
    if not (isinstance(sha, str) and _HEX64.fullmatch(sha)):
        raise F1FactsError(f"attempts file line {number}: the mark has no 64 lowercase hex sha256")
    utc = mark.get("utc")
    if not (isinstance(utc, str) and utc):
        raise F1FactsError(f"attempts file line {number}: the mark has no utc time")
    return mark


# ---------------------------------------------------------------- writing


def write_json_atomic(path: str, payload: Any) -> None:
    """Write a JSON file with sorted keys, never over an existing file.

    The target is checked first with `os.path.lexists` (a dangling link counts). The content goes to a temporary file in
    the same folder, is flushed and fsynced, and is then linked to the target with `os.link`, which fails when the
    target exists, so a race cannot overwrite it either. The temporary file is removed on every path.
    """
    if os.path.lexists(path):
        raise F1FactsError("the target file exists and is never overwritten")
    content = (json.dumps(payload, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8")
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=folder, prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            raise F1FactsError("the target file exists and is never overwritten") from None
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def _utc_now() -> str:
    # CHOICE: `datetime.timezone.utc` and not `datetime.UTC`, which Python 3.10 does not have (this command runs on a
    # host Python that may be older than the package's 3.12). Ruff's UP017 targets py312, hence the waiver.
    now = datetime.datetime.now(datetime.timezone.utc)  # noqa: UP017
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def write_result(repo: str, ref: str, output: str) -> str:
    """The `--result` mode. Returns the path of the file written."""
    target = os.path.join(output, FACTS_NAME)
    if os.path.lexists(target):
        raise F1FactsError("the f1 facts file exists and is never overwritten")
    mark = find_mark(read_attempts(os.path.join(output, ATTEMPTS_NAME)))
    facts = read_facts(repo, ref)
    payload = {
        "study": STUDY,
        "mark_sha256": mark["sha256"],
        "mark_utc": mark["utc"],
        "f1": facts,
        "ref": ref,
        "read_utc": _utc_now(),
    }
    write_json_atomic(target, payload)
    return target


# ---------------------------------------------------------------- the command


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise F1FactsError(f"arguments refused: {message}")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m horizon.zf1.f1facts", description="Read the three f1 facts at one commit.")
    parser.add_argument("--repo", required=True, help="the top folder of a git working tree")
    parser.add_argument("--ref", required=True, help="a full ref name, refs/heads/... or refs/remotes/...")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--anchor", action="store_true", help="print the three facts as JSON")
    mode.add_argument("--result", action="store_true", help="write the f1 facts file beside the result record")
    parser.add_argument("--output", help="the run's output folder (with --result)")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.anchor and args.output is not None:
            raise F1FactsError("--output is refused with --anchor")
        if args.result and args.output is None:
            raise F1FactsError("--result needs --output")
        if args.anchor:
            print(json.dumps(read_facts(args.repo, args.ref), sort_keys=True))
        else:
            write_result(args.repo, args.ref, args.output)
    except F1FactsError as exc:
        print(f"f1facts: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"f1facts: {type(exc).__name__}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
