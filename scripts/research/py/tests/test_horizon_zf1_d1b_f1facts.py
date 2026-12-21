"""Tests of `horizon/zf1/f1facts.py` (Part D1b item 2). Most tests replace `f1facts._git` with a scripted function (the
pattern of `tests/test_lighter_lock.py`) and build the expected digest by hand from the scripted blobs. One test runs a
real git repository made under `tmp_path`: it is a runtime condition, not a skip mark. When `git` is not installed it
returns, unless `HORIZON_ZF1_REQUIRE_GIT=1`, then it fails. The lead runs it once with that variable set on a machine
with git 2.32 or later, as the repository's owner (with the global config dropped, a `safe.directory` entry is lost).
The Python 3.10 compatibility of `f1facts` is not tested here: the suite runs on 3.12.
"""

from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import f1facts

REPO = "/work/repo"
REF = "refs/remotes/origin/main"
HEAD = "a1" * 20
F1_DIR = "scripts/research/py/horizon/f1/"
RECORD = "scripts/research/py/records/horizon_f1_code_signature.json"
OID_A = "1" * 40
OID_B = "2" * 40
OID_TXT = "3" * 40
OID_TREE = "4" * 40
OID_PYDIR = "5" * 40
OID_REC = "6" * 40
BLOBS = {OID_A: b"alpha code\n", OID_B: b"beta code\nsecond line\n"}
MARK_SHA = "ab" * 32
ATTEMPTS = "horizon_zf1_attempts.json"
FACTS = "horizon_zf1_result_f1facts.json"
RESULT = "horizon_zf1_result.json"
ANCHOR = ["--repo", REPO, "--ref", REF, "--anchor"]


def entry(mode: str, kind: str, oid: str, path: str) -> bytes:
    return f"{mode} {kind} {oid}\t{path}".encode() + b"\0"


# two `.py` blobs listed out of order, a `.txt` blob, a folder, and a folder whose name ends in `.py`
FOLDER = (
    entry("100644", "blob", OID_B, F1_DIR + "b_second.py")
    + entry("100644", "blob", OID_TXT, F1_DIR + "notes.txt")
    + entry("040000", "tree", OID_TREE, F1_DIR + "sub")
    + entry("040000", "tree", OID_PYDIR, F1_DIR + "pkg.py")
    + entry("100755", "blob", OID_A, F1_DIR + "a_first.py")
)
RECORD_LISTING = entry("100644", "blob", OID_REC, RECORD)


def digest_of(files: list[tuple[str, bytes]]) -> str:
    """The digest of `horizon/f1/lock.py`: for each file in name order, the name, a NUL, the bytes and a NUL."""
    digest = hashlib.sha256()
    for name, content in sorted(files):
        digest.update(name.encode() + b"\0")
        digest.update(content)
        digest.update(b"\0")
    return digest.hexdigest()


EXPECTED = digest_of([("a_first.py", BLOBS[OID_A]), ("b_second.py", BLOBS[OID_B])])


class ScriptedGit:
    """A scripted `_git`: it collects every argument list and answers the five calls the command makes."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.prefix = b"\n"
        self.head = HEAD
        self.folder = FOLDER
        self.record: bytes = RECORD_LISTING

    def __call__(self, args: list[str]) -> bytes:
        self.calls.append(list(args))
        assert args[:2] == ["-C", REPO], args
        sub = args[2]
        if sub == "rev-parse" and args[3] == "--show-prefix":
            return self.prefix
        if sub == "rev-parse":
            return (self.head + "\n").encode("ascii")
        if sub == "ls-tree" and args[-1] == F1_DIR:
            return self.folder
        if sub == "ls-tree" and args[-1] == RECORD:
            return self.record
        if sub == "cat-file":
            return BLOBS[args[-1]]
        raise AssertionError(args)


@pytest.fixture
def git(monkeypatch: pytest.MonkeyPatch) -> ScriptedGit:
    scripted = ScriptedGit()
    monkeypatch.setattr(f1facts, "_git", scripted)
    return scripted


def run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    """The exit code, stdout and stderr of `main`. argparse may refuse by `SystemExit(2)` and `main` returns 2 for
    the other refusals: both are read as the code 2."""
    try:
        code = f1facts.main(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# ---------------------------------------------------------------- --anchor, with a scripted git


def test_anchor_prints_the_three_facts_as_one_json_object(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(ANCHOR, capsys)
    assert (code, err) == (0, "")
    facts = json.loads(out)
    assert facts == {"code_signature_record_exists": True, "head": HEAD, "lock_digest": EXPECTED}
    assert out == json.dumps(facts, sort_keys=True) + "\n"


def test_anchor_says_false_when_the_record_is_not_there(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    git.record = b""
    code, out, _ = run(ANCHOR, capsys)
    assert code == 0
    assert json.loads(out)["code_signature_record_exists"] is False


def test_the_digest_ignores_the_files_that_are_not_py_blobs_and_does_not_depend_on_the_listing_order(
    git: ScriptedGit, capsys: pytest.CaptureFixture[str]
) -> None:
    git.folder = b"".join(reversed([part + b"\0" for part in FOLDER.split(b"\0") if part]))
    code, out, _ = run(ANCHOR, capsys)
    assert code == 0
    assert json.loads(out)["lock_digest"] == EXPECTED


def test_every_git_call_has_the_expected_argument_list(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, _ = run(ANCHOR, capsys)
    assert code == 0
    assert git.calls == [
        ["-C", REPO, "rev-parse", "--show-prefix"],
        ["-C", REPO, "rev-parse", "--verify", REF + "^{commit}"],
        ["-C", REPO, "ls-tree", "--full-tree", "-z", HEAD, "--", RECORD],
        ["-C", REPO, "ls-tree", "--full-tree", "-z", HEAD, "--", F1_DIR],
        ["-C", REPO, "cat-file", "blob", OID_A],
        ["-C", REPO, "cat-file", "blob", OID_B],
    ]
    # the ref is used once, to read the head: every later call names the commit
    assert not any(REF in argument for call in git.calls[2:] for argument in call)
    assert all(call[:2] == ["-C", REPO] for call in git.calls)


@pytest.mark.parametrize("head", ["not-a-commit", "A1" * 20, "a1" * 19, "a1" * 21, ""])
def test_a_head_that_is_not_40_lowercase_hex_is_refused_without_its_text(
    git: ScriptedGit, capsys: pytest.CaptureFixture[str], head: str
) -> None:
    git.head = head
    code, out, err = run(ANCHOR, capsys)
    assert code == 2
    assert out == ""
    assert "40 hex" in err and "return code" in err
    assert head not in err or head == ""


def test_a_non_empty_show_prefix_is_refused(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    git.prefix = b"scripts/research/\n"
    code, out, err = run(ANCHOR, capsys)
    assert code == 2 and out == ""
    assert "top folder" in err
    assert len(git.calls) == 1


def test_a_folder_without_a_py_blob_is_refused(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    for listing in (
        b"",
        entry("100644", "blob", OID_TXT, F1_DIR + "notes.txt"),
        entry("040000", "tree", OID_PYDIR, F1_DIR + "x.py"),
    ):
        git.folder = listing
        code, _, err = run(ANCHOR, capsys)
        assert code == 2
        assert "no .py blob" in err


def test_a_py_symlink_in_the_f1_folder_is_refused(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    git.folder = FOLDER + entry("120000", "blob", OID_TXT, F1_DIR + "c_link.py")
    code, out, err = run(ANCHOR, capsys)
    assert code == 2 and out == ""
    assert "symlink" in err


def test_a_listing_that_cannot_be_read_is_refused(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    git.folder = b"garbage with no tab\0"
    code, _, err = run(ANCHOR, capsys)
    assert code == 2
    assert "cannot be read" in err
    assert "garbage" not in err


def test_a_record_listing_that_is_a_folder_is_refused(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    git.record = entry("040000", "tree", OID_TREE, RECORD)
    code, _, err = run(ANCHOR, capsys)
    assert code == 2
    assert "signature record" in err


@pytest.mark.parametrize(
    "ref",
    [
        "main",
        "origin/main",
        "refs/tags/v1",
        "refs/heads/",
        "refs/remotes/",
        "refs/heads/a..b",
        "refs/heads/a b",
        "refs/heads/a^{tree}",
        "refs/heads/x~1",
        "heads/main",
        "-refs/heads/main",
    ],
)
def test_a_ref_that_is_not_a_full_branch_name_is_refused_before_any_git_call(
    git: ScriptedGit, capsys: pytest.CaptureFixture[str], ref: str
) -> None:
    code, out, _ = run(["--repo", REPO, f"--ref={ref}", "--anchor"], capsys)
    assert code == 2 and out == ""
    assert git.calls == []


def test_a_ref_that_starts_with_a_hyphen_is_refused_by_either_route(
    git: ScriptedGit, capsys: pytest.CaptureFixture[str]
) -> None:
    for argv in (["--repo", REPO, "--ref", "-refs/heads/main", "--anchor"], ["--repo", REPO, "--ref=-x", "--anchor"]):
        code, _, _ = run(argv, capsys)
        assert code == 2, argv
    assert git.calls == []


def test_both_full_ref_forms_are_accepted(git: ScriptedGit, capsys: pytest.CaptureFixture[str]) -> None:
    for ref in ("refs/heads/research/horizon-zf1-code", "refs/remotes/origin/main"):
        code, _, err = run(["--repo", REPO, "--ref", ref, "--anchor"], capsys)
        assert code == 0, err


def test_arguments_that_do_not_fit_together_are_refused_before_any_git_call(
    git: ScriptedGit, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    base = ["--repo", REPO, "--ref", REF]
    refused = [
        [*base, "--anchor", "--output", str(tmp_path)],
        [*base, "--result"],
        [*base],
        [*base, "--anchor", "--result", "--output", str(tmp_path)],
        ["--ref", REF, "--anchor"],
        ["--repo", REPO, "--anchor"],
        [*base, "--anchor", "--unknown"],
    ]
    for argv in refused:
        code, out, _ = run(argv, capsys)
        assert code == 2 and out == "", argv
    assert git.calls == []


# ---------------------------------------------------------------- _git itself


def test_git_runs_with_an_argument_list_and_no_shell_in_a_scrubbed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
    monkeypatch.setenv("GIT_WORK_TREE", "/elsewhere")
    monkeypatch.setenv("F1FACTS_TEST_KEEP", "kept")
    seen: dict[str, Any] = {}

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen["args"] = args
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 0, stdout=b"out\n", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert f1facts._git(["-C", REPO, "status"]) == b"out\n"
    assert seen["args"] == ["git", "-C", REPO, "status"]
    kwargs = seen["kwargs"]
    assert kwargs["shell"] is False
    assert kwargs["capture_output"] is True
    assert kwargs["check"] is False
    env = kwargs["env"]
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert env["GIT_NO_REPLACE_OBJECTS"] == "1"
    assert "GIT_DIR" not in env and "GIT_WORK_TREE" not in env
    assert sorted(name for name in env if name.startswith("GIT_")) == [
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_NO_REPLACE_OBJECTS",
    ]
    assert env["F1FACTS_TEST_KEEP"] == "kept"


def test_a_failing_git_gives_the_subcommand_and_the_code_and_never_its_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(args, 128, stdout=b"", stderr=b"fatal: SECRET-7777771 in /secret/place")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(f1facts.F1FactsError) as caught:
        f1facts._git(["-C", REPO, "rev-parse", "--verify", "refs/heads/x^{commit}"])
    assert str(caught.value) == "git rev-parse failed with return code 128"
    with pytest.raises(f1facts.F1FactsError) as caught:
        f1facts._git(["ls-tree", "x"])
    assert str(caught.value) == "git ls-tree failed with return code 128"


def test_git_that_cannot_be_started_is_an_f1facts_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(f1facts.F1FactsError, match="git cannot be started") as caught:
        f1facts._git(["status"])
    assert caught.value.__cause__ is None


def test_main_reports_a_failing_git_without_its_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(args, 128, stdout=b"", stderr=b"SECRET-7777771")

    monkeypatch.setattr(subprocess, "run", fake_run)
    code, out, err = run(ANCHOR, capsys)
    assert code == 2 and out == ""
    assert err == "f1facts: git rev-parse failed with return code 128\n"


def test_main_prints_the_class_name_only_for_any_other_exception(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(repo: str, ref: str) -> dict[str, Any]:
        raise KeyError("SECRET-7777771")

    monkeypatch.setattr(f1facts, "read_facts", broken)
    code, out, err = run(ANCHOR, capsys)
    assert code == 2 and out == ""
    assert err == "f1facts: KeyError\n"


def test_the_utc_time_is_iso_8601_with_a_z() -> None:
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", f1facts._utc_now())


# ---------------------------------------------------------------- --result, the attempts file


START_LINE = b'{"kind": "start", "utc": "2026-12-20T00:00:00Z"}\n'
MARK_LINE = json.dumps({"kind": "mark", "sha256": MARK_SHA, "utc": "2026-12-20T01:00:00Z"}).encode() + b"\n"


def out_folder(tmp_path: Path, content: bytes | None) -> Path:
    folder = tmp_path / "out"
    folder.mkdir()
    if content is not None:
        (folder / ATTEMPTS).write_bytes(content)
    return folder


def result_args(folder: Path) -> list[str]:
    return ["--repo", REPO, "--ref", REF, "--result", "--output", str(folder)]


def names_in(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def test_result_mode_writes_the_facts_beside_the_result_record(
    tmp_path: Path, git: ScriptedGit, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = out_folder(tmp_path, START_LINE + MARK_LINE)
    calls_when_read: list[int] = []

    def fake_now() -> str:
        calls_when_read.append(len(git.calls))
        return "2026-12-20T02:00:00Z"

    monkeypatch.setattr(f1facts, "_utc_now", fake_now)
    code, out, err = run(result_args(folder), capsys)
    assert (code, out, err) == (0, "", "")
    # the time is taken after all six git reads
    assert calls_when_read == [6] and len(git.calls) == 6
    text = (folder / FACTS).read_text(encoding="utf-8")
    record = json.loads(text)
    assert record == {
        "study": "horizon-zf1",
        "mark_sha256": MARK_SHA,
        "mark_utc": "2026-12-20T01:00:00Z",
        "f1": {"code_signature_record_exists": True, "head": HEAD, "lock_digest": EXPECTED},
        "ref": REF,
        "read_utc": "2026-12-20T02:00:00Z",
    }
    assert list(record) == sorted(record)
    assert text.endswith("}\n")
    assert names_in(folder) == [ATTEMPTS, FACTS]


def test_a_last_line_with_no_final_newline_is_accepted_when_it_is_valid(
    tmp_path: Path, git: ScriptedGit, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = out_folder(tmp_path, START_LINE + MARK_LINE.rstrip(b"\n"))
    code, _, err = run(result_args(folder), capsys)
    assert code == 0, err
    assert json.loads((folder / FACTS).read_text(encoding="utf-8"))["mark_sha256"] == MARK_SHA


def test_read_attempts_returns_the_records_in_order(tmp_path: Path) -> None:
    path = tmp_path / ATTEMPTS
    path.write_bytes(START_LINE + MARK_LINE)
    records = f1facts.read_attempts(path)
    assert [record["kind"] for record in records] == ["start", "mark"]
    assert records[1]["sha256"] == MARK_SHA
    assert f1facts.find_mark(records) is records[1]


REFUSED = [
    ("an empty file", b"", "no first real run"),
    ("a single newline", b"\n", "line 1 is empty"),
    ("no mark", START_LINE, "no mark line"),
    ("two marks", START_LINE + MARK_LINE + MARK_LINE, "more than one mark"),
    ("a malformed line", START_LINE + b'{"kind": "SECRET-MALFORMED"\n' + MARK_LINE, "line 2 is not valid JSON"),
    ("an empty line in the middle", START_LINE + b"\n" + MARK_LINE, "line 2 is empty"),
    ("an empty line at the end", START_LINE + MARK_LINE + b"\n", "line 3 is empty"),
    (
        "a line nested too deep",
        START_LINE + b"[" * 100_000 + b"]" * 100_000 + b"\n" + MARK_LINE,
        "line 2 is not valid JSON",
    ),
    ("a torn last line", START_LINE + b'{"kind": "mark", "sha256": "ab', "line 2: the last line is incomplete"),
    ("a line that is not UTF-8", START_LINE + b"\xff\xfe\n" + MARK_LINE, "line 2 is not valid UTF-8"),
    ("a line that is not an object", START_LINE + b"[1, 2]\n" + MARK_LINE, "line 2 is not a JSON object"),
    ("a kind that is not a string", START_LINE + b'{"kind": 5}\n' + MARK_LINE, "line 2 is not a JSON object"),
    (
        "a mark without sha256",
        START_LINE + b'{"kind": "mark", "utc": "2026-12-20T01:00:00Z"}\n',
        "line 2: the mark has no 64 lowercase hex sha256",
    ),
    (
        "a mark with a short sha256",
        START_LINE + b'{"kind": "mark", "sha256": "abab", "utc": "2026-12-20T01:00:00Z"}\n',
        "line 2: the mark has no 64 lowercase hex sha256",
    ),
    (
        "a mark with an upper case sha256",
        START_LINE + json.dumps({"kind": "mark", "sha256": "AB" * 32, "utc": "x"}).encode() + b"\n",
        "line 2: the mark has no 64 lowercase hex sha256",
    ),
    (
        "a mark without utc",
        START_LINE + json.dumps({"kind": "mark", "sha256": MARK_SHA}).encode() + b"\n",
        "line 2: the mark has no utc time",
    ),
    (
        "a mark with an empty utc",
        START_LINE + json.dumps({"kind": "mark", "sha256": MARK_SHA, "utc": ""}).encode() + b"\n",
        "line 2: the mark has no utc time",
    ),
]


@pytest.mark.parametrize(
    ("content", "text"), [(content, text) for _, content, text in REFUSED], ids=[r[0] for r in REFUSED]
)
def test_an_attempts_file_that_cannot_give_one_mark_is_refused_by_its_line_number(
    tmp_path: Path, git: ScriptedGit, capsys: pytest.CaptureFixture[str], content: bytes, text: str
) -> None:
    folder = out_folder(tmp_path, content)
    code, out, err = run(result_args(folder), capsys)
    assert code == 2 and out == ""
    assert text in err
    assert "SECRET" not in err
    assert names_in(folder) == [ATTEMPTS]
    assert git.calls == []


def test_a_missing_attempts_file_is_refused(
    tmp_path: Path, git: ScriptedGit, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = out_folder(tmp_path, None)
    code, _, err = run(result_args(folder), capsys)
    assert code == 2
    assert "the attempts file is missing" in err
    assert names_in(folder) == []
    assert git.calls == []


def test_an_existing_facts_file_is_refused_and_kept(
    tmp_path: Path, git: ScriptedGit, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = out_folder(tmp_path, START_LINE + MARK_LINE)
    (folder / FACTS).write_bytes(b"keep")
    code, _, err = run(result_args(folder), capsys)
    assert code == 2
    assert "exists" in err
    assert (folder / FACTS).read_bytes() == b"keep"
    assert names_in(folder) == [ATTEMPTS, FACTS]


def test_a_dangling_symlink_at_the_target_is_refused(
    tmp_path: Path, git: ScriptedGit, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = out_folder(tmp_path, START_LINE + MARK_LINE)
    os.symlink(folder / "nowhere", folder / FACTS)
    code, _, err = run(result_args(folder), capsys)
    assert code == 2
    assert "exists" in err
    assert (folder / FACTS).is_symlink()
    assert not (folder / "nowhere").exists()
    assert names_in(folder) == [ATTEMPTS, FACTS]


def test_a_race_at_the_link_is_refused_and_leaves_no_temporary_file(
    tmp_path: Path, git: ScriptedGit, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = out_folder(tmp_path, START_LINE + MARK_LINE)

    def racing_link(source: Any, target: Any, *args: Any, **kwargs: Any) -> None:
        raise FileExistsError(target)

    monkeypatch.setattr(os, "link", racing_link)
    code, _, err = run(result_args(folder), capsys)
    assert code == 2
    assert "exists" in err
    assert names_in(folder) == [ATTEMPTS]


def test_a_link_that_the_file_system_refuses_leaves_no_temporary_file(
    tmp_path: Path, git: ScriptedGit, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = out_folder(tmp_path, START_LINE + MARK_LINE)

    def refusing_link(source: Any, target: Any, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(os, "link", refusing_link)
    code, _, err = run(result_args(folder), capsys)
    assert code == 2
    assert err == "f1facts: PermissionError\n"
    assert names_in(folder) == [ATTEMPTS]


def test_the_result_record_is_never_opened_read_or_stat(
    tmp_path: Path, git: ScriptedGit, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = out_folder(tmp_path, START_LINE + MARK_LINE)
    (folder / RESULT).write_bytes(b'{"kept": true}')

    def is_result(argument: Any) -> bool:
        try:
            return os.path.basename(os.fspath(argument)) == RESULT
        except TypeError:
            return False

    def guarded(original: Any, name: str) -> Any:
        def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
            if is_result(path):
                raise AssertionError(f"{name} touched the result record")
            return original(path, *args, **kwargs)

        return wrapper

    for owner, attribute in (
        (builtins, "open"),
        (io, "open"),
        (os, "open"),
        (pathlib.Path, "open"),
        (pathlib.Path, "read_bytes"),
        (pathlib.Path, "read_text"),
        (pathlib.Path, "stat"),
        (os, "stat"),
        (os, "lstat"),
    ):
        monkeypatch.setattr(owner, attribute, guarded(getattr(owner, attribute), f"{owner.__name__}.{attribute}"))
    code, _, err = run(result_args(folder), capsys)
    assert code == 0, err
    monkeypatch.undo()
    assert (folder / RESULT).read_bytes() == b'{"kept": true}'
    # "." sorts before "_", so the result record comes before the facts file
    assert names_in(folder) == [ATTEMPTS, RESULT, FACTS]


# ---------------------------------------------------------------- one real repository


def run_git(repo: Path, *args: str) -> str:
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_SYSTEM"] = "/dev/null"
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        check=True,
        text=True,
    )
    return done.stdout.strip()


def facts_of(repo: Path, ref: str, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    code, out, err = run(["--repo", str(repo), "--ref", ref, "--anchor"], capsys)
    assert code == 0, err
    return json.loads(out)


def test_a_real_repository_gives_the_facts_of_the_commit_the_ref_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    if shutil.which("git") is None:
        # A runtime condition, not a skip mark.
        assert os.environ.get("HORIZON_ZF1_REQUIRE_GIT") != "1", "HORIZON_ZF1_REQUIRE_GIT=1 but git is not installed"
        return
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-b", "main")
    f1 = repo / "scripts" / "research" / "py" / "horizon" / "f1"
    f1.mkdir(parents=True)
    (f1 / "lock.py").write_bytes(b"LOCK ONE\n")
    (f1 / "readings.py").write_bytes(b"READINGS\n")
    (f1 / "notes.txt").write_bytes(b"not code\n")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", "one")
    first = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "branch", "first")
    (f1 / "lock.py").write_bytes(b"LOCK TWO\n")
    records = repo / "scripts" / "research" / "py" / "records"
    records.mkdir(parents=True)
    (records / "horizon_f1_code_signature.json").write_bytes(b"{}\n")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", "two")
    second = run_git(repo, "rev-parse", "HEAD")
    assert first != second

    want_first = {
        "code_signature_record_exists": False,
        "head": first,
        "lock_digest": digest_of([("lock.py", b"LOCK ONE\n"), ("readings.py", b"READINGS\n")]),
    }
    want_second = {
        "code_signature_record_exists": True,
        "head": second,
        "lock_digest": digest_of([("lock.py", b"LOCK TWO\n"), ("readings.py", b"READINGS\n")]),
    }
    assert facts_of(repo, "refs/heads/first", capsys) == want_first
    assert facts_of(repo, "refs/heads/main", capsys) == want_second

    # an uncommitted change and an untracked file change nothing: the facts come from the commit
    (f1 / "lock.py").write_bytes(b"EDITED, NOT COMMITTED\n")
    (f1 / "extra.py").write_bytes(b"UNTRACKED\n")
    assert facts_of(repo, "refs/heads/main", capsys) == want_second

    # a subfolder is refused, and so is a ref that does not exist
    code, out, err = run(["--repo", str(repo / "scripts"), "--ref", "refs/heads/main", "--anchor"], capsys)
    assert code == 2 and out == ""
    assert "top folder" in err
    code, out, err = run(["--repo", str(repo), "--ref", "refs/heads/nope", "--anchor"], capsys)
    assert code == 2 and out == ""
    assert err == "f1facts: git rev-parse failed with return code 128\n"
