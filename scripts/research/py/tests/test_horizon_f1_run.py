"""Tests for horizon-f1 run commands and guards."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from horizon.f1 import data, lock, run, runner, tapecheck


class Git:
    """A fake git runner."""

    def __init__(self, head: str = "abc123\n", status: str = "", rc: int = 0) -> None:
        self.head = head
        self.status = status
        self.rc = rc
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str], cwd: Path | str | None = None) -> object:
        self.calls.append(cmd)
        out = self.head if "rev-parse" in cmd else self.status
        return type("R", (), {"returncode": self.rc, "stdout": out})()


def files(tmp_path: Path, **override: object) -> dict[str, Path]:
    """A complete, consistent set of run inputs in tmp_path (an EMPTY tape folder, so the manifest has no file)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    tape = tmp_path / "tape"
    tape.mkdir(exist_ok=True)
    m = tapecheck.build_manifest(tape, tapecheck.MANIFEST_NOT_BEFORE)
    manifest = tmp_path / "manifest.json"
    manifest.write_bytes(tapecheck.canonical(m) + b"\n")
    hash_log = tmp_path / "hashes.log"
    hash_log.write_text("")
    gaps = tmp_path / "gaps.jsonl"
    gaps.write_text("")
    reg = {
        "ledger_id": lock.LEDGER_ID,
        "spec_digest": lock.spec_digest(),
        "owner_signature": {"spec_digest": lock.spec_digest(), "date": "2026-11-21"},
    }
    sig = {
        "owner_signature": {"lock_digest": lock.lock_digest(), "date": "2026-12-20", "how": "test"},
    }
    anchor = {
        "code_digest": lock.lock_digest(),
        "manifest_sha256": data.sha256_file(manifest),
        "hash_log_sha256": data.sha256_file(hash_log),
        "gaps_sha256": data.sha256_file(gaps),
    }
    docs: dict[str, object] = {"registration": reg, "signature": sig, "data_anchor": anchor}
    docs.update(override)
    paths: dict[str, Path] = {}
    for name, doc in docs.items():
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_text(json.dumps(doc))
    return dict(
        tape=tape,
        manifest=manifest,
        hash_log=hash_log,
        gaps=gaps,
        work=tmp_path / "work",
        out=tmp_path / "result.json",
        **paths,
    )


def stub_execute(tape, expect, gap_lines, work, *, manifest=None, progress=None, **kw):
    if progress:
        progress("ingest")
    return {
        "stub": True,
        "expect": len(expect),
        "gap_lines": len(gap_lines),
        "manifest_files": len(manifest["files"]),
    }, {}


@pytest.fixture(autouse=True)
def _threads_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    # pytest loads numpy long before run.py; the guard itself is tested on its own below
    monkeypatch.setattr(run, "THREADS_PINNED", True)


def GIT_OK() -> dict:  # noqa: N802
    return {"attested": False, "clean": True, "head": "abc123"}


def NOW() -> str:  # noqa: N802
    return "2026-12-29T00:00:00Z"


def test_git_state_with_a_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    here = repo / "sub"
    here.mkdir()

    git = Git()
    assert run.git_state(git, {}, here) == {"attested": False, "clean": True, "head": "abc123", "how": "git"}
    # both questions are asked of the package folder itself, the status about that folder only
    assert git.calls == [
        ["git", "-C", str(here), "rev-parse", "HEAD"],
        ["git", "-C", str(here), "status", "--porcelain", "--", "."],
    ]

    with pytest.raises(data.GuardError):
        run.git_state(Git(status=" M scripts/research/py/horizon/f1/fit.py\n"), {}, here)

    with pytest.raises(data.GuardError):
        run.git_state(Git(rc=1), {}, here)

    with pytest.raises(data.GuardError):
        run.git_state(Git(head=""), {}, here)


def test_git_state_attested_by_environment(tmp_path: Path) -> None:
    here = tmp_path / "a" / "b"
    here.mkdir(parents=True)

    assert run.git_state(
        Git(),
        {"HORIZON_GIT_HEAD": "deadbeef", "HORIZON_TREE_CLEAN": "1"},
        here,
    ) == {"attested": True, "clean": True, "head": "deadbeef", "how": "attested by environment"}

    with pytest.raises(data.GuardError):
        run.git_state(Git(), {"HORIZON_TREE_CLEAN": "1"}, here)

    with pytest.raises(data.GuardError):
        run.git_state(Git(), {"HORIZON_GIT_HEAD": "", "HORIZON_TREE_CLEAN": "1"}, here)

    with pytest.raises(data.GuardError):
        run.git_state(Git(), {"HORIZON_GIT_HEAD": "deadbeef", "HORIZON_TREE_CLEAN": "0"}, here)

    with pytest.raises(data.GuardError):
        run.git_state(Git(), {"HORIZON_GIT_HEAD": "deadbeef"}, here)


def test_signed_code_digest() -> None:
    plain = {"owner_signature": {"lock_digest": "1" * 64, "date": "2026-12-20", "how": "test"}}
    assert run.signed_code_digest(plain) == "1" * 64

    with_amendments = {
        "owner_signature": {"lock_digest": "1" * 64, "date": "2026-12-20", "how": "test"},
        "amendments": [
            {"lock_digest": "a" * 64, "date": "2026-12-21", "how": "h", "reason": "r"},
            {"lock_digest": "b" * 64, "date": "2026-12-22", "how": "h", "reason": "r"},
        ],
    }
    assert run.signed_code_digest(with_amendments) == "b" * 64

    with pytest.raises(data.GuardError):
        run.signed_code_digest({})

    with pytest.raises(data.GuardError):
        run.signed_code_digest({"owner_signature": {}})

    empty_amendments = {
        "owner_signature": {"lock_digest": "1" * 64, "date": "2026-12-20", "how": "test"},
        "amendments": [],
    }
    assert run.signed_code_digest(empty_amendments) == "1" * 64

    # an entry without the owner's date and how signs nothing, wherever it stands
    owner = {"lock_digest": "1" * 64, "date": "2026-12-20", "how": "test"}
    good = {"lock_digest": "b" * 64, "date": "2026-12-22", "how": "h", "reason": "r"}
    refused = [
        {"amendments": [good]},  # no owner_signature at all
        {"owner_signature": {**owner, "how": ""}},
        {"owner_signature": {**owner, "date": None}},
        {"owner_signature": {**owner, "lock_digest": "B" * 64}},  # not lowercase hex
        {"owner_signature": {**owner, "lock_digest": "1" * 63}},
        {"owner_signature": owner, "amendments": [{**good, "reason": " "}]},
        {"owner_signature": owner, "amendments": [{"lock_digest": "c" * 64}, good]},  # an unsigned earlier entry
        {"owner_signature": owner, "amendments": [good, {k: v for k, v in good.items() if k != "how"}]},
        {"owner_signature": owner, "amendments": {"0": good}},
        {"owner_signature": owner, "amendments": [good, "b" * 64]},
    ]
    for sig in refused:
        with pytest.raises(data.GuardError):
            run.signed_code_digest(sig)


def test_run_writes_the_result_once(tmp_path: Path) -> None:
    f = files(tmp_path)
    res = run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=NOW)
    assert json.loads(f["out"].read_text()) == res
    assert res["ledger_id"] == "horizon-f1"
    assert res["lock_digest"] == lock.lock_digest()
    assert res["spec_digest"] == lock.spec_digest()
    assert res["prediction"] == lock.PREDICTION
    assert res["git"]["head"] == "abc123"
    assert res["report"] == {"stub": True, "expect": 0, "gap_lines": 0, "manifest_files": 0}
    assert res["attempts"] == [
        {"started_utc": "2026-12-29T00:00:00Z", "git_head": "abc123", "lock_digest": lock.lock_digest()}
    ]
    assert res["resumed"] is False
    assert set(res["anchors"]) == {
        "registration_sha256",
        "signature_sha256",
        "data_anchor_sha256",
        "manifest_sha256",
        "hash_log_sha256",
        "gaps_sha256",
    }

    with pytest.raises(data.GuardError):
        run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=NOW)
    assert (f["work"] / "attempts.jsonl").read_text().count("\n") == 1


def test_a_second_start_is_listed_as_resumed(tmp_path: Path) -> None:
    f = files(tmp_path)

    def failing_execute(*args, **kwargs):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        run.cmd_run(**f, execute=failing_execute, git=GIT_OK, now=NOW)

    assert not f["out"].exists()

    res = run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=NOW)
    assert len(res["attempts"]) == 2
    assert res["resumed"] is True


def test_run_refusals(tmp_path: Path) -> None:
    # 1. the git function raises GuardError
    f1 = files(tmp_path / "c1")

    def failing_git():
        raise data.GuardError("git failed")

    with pytest.raises(data.GuardError):
        run.cmd_run(**f1, execute=stub_execute, git=failing_git, now=NOW)
    assert not f1["out"].exists()
    assert not f1["work"].exists()

    # 2. the registration file is missing
    f2 = files(tmp_path / "c2")
    f2["registration"].unlink()
    with pytest.raises(data.GuardError):
        run.cmd_run(**f2, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f2["out"].exists()
    assert not f2["work"].exists()

    # 3. registration with "spec_digest": "0" * 64
    reg3 = {
        "ledger_id": lock.LEDGER_ID,
        "spec_digest": "0" * 64,
        "owner_signature": {"spec_digest": lock.spec_digest(), "date": "2026-11-21"},
    }
    f3 = files(tmp_path / "c3", registration=reg3)
    with pytest.raises(data.GuardError):
        run.cmd_run(**f3, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f3["out"].exists()
    assert not f3["work"].exists()

    # 4. registration whose owner_signature has another spec digest
    reg4 = {
        "ledger_id": lock.LEDGER_ID,
        "spec_digest": lock.spec_digest(),
        "owner_signature": {"spec_digest": "0" * 64, "date": "2026-11-21"},
    }
    f4 = files(tmp_path / "c4", registration=reg4)
    with pytest.raises(data.GuardError):
        run.cmd_run(**f4, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f4["out"].exists()
    assert not f4["work"].exists()

    # 5. registration with "ledger_id": "x"
    reg5 = {
        "ledger_id": "x",
        "spec_digest": lock.spec_digest(),
        "owner_signature": {"spec_digest": lock.spec_digest(), "date": "2026-11-21"},
    }
    f5 = files(tmp_path / "c5", registration=reg5)
    with pytest.raises(data.GuardError):
        run.cmd_run(**f5, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f5["out"].exists()
    assert not f5["work"].exists()

    # 6. signature with "lock_digest": "0" * 64
    sig6 = {"owner_signature": {"lock_digest": "0" * 64, "date": "2026-12-20", "how": "test"}}
    f6 = files(tmp_path / "c6", signature=sig6)
    with pytest.raises(data.GuardError):
        run.cmd_run(**f6, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f6["out"].exists()
    assert not f6["work"].exists()

    # 7. signature with an amendment whose digest is not the current one
    sig7 = {
        "owner_signature": {"lock_digest": lock.lock_digest(), "date": "2026-12-20", "how": "test"},
        "amendments": [{"lock_digest": "0" * 64, "date": "d", "how": "h", "reason": "r"}],
    }
    f7 = files(tmp_path / "c7", signature=sig7)
    with pytest.raises(data.GuardError):
        run.cmd_run(**f7, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f7["out"].exists()
    assert not f7["work"].exists()

    # 8. data_anchor with a wrong code_digest
    sub8 = tmp_path / "c8"
    f8 = files(sub8)
    anchor8 = {
        "code_digest": "0" * 64,
        "manifest_sha256": data.sha256_file(f8["manifest"]),
        "hash_log_sha256": data.sha256_file(f8["hash_log"]),
        "gaps_sha256": data.sha256_file(f8["gaps"]),
    }
    f8["data_anchor"].write_text(json.dumps(anchor8))
    with pytest.raises(data.GuardError):
        run.cmd_run(**f8, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f8["out"].exists()
    assert not f8["work"].exists()

    # 9. data_anchor with a wrong manifest_sha256
    sub9 = tmp_path / "c9"
    f9 = files(sub9)
    anchor9 = {
        "code_digest": lock.lock_digest(),
        "manifest_sha256": "0" * 64,
        "hash_log_sha256": data.sha256_file(f9["hash_log"]),
        "gaps_sha256": data.sha256_file(f9["gaps"]),
    }
    f9["data_anchor"].write_text(json.dumps(anchor9))
    with pytest.raises(data.GuardError):
        run.cmd_run(**f9, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f9["out"].exists()
    assert not f9["work"].exists()

    # 10. data_anchor with a wrong hash_log_sha256
    sub10 = tmp_path / "c10"
    f10 = files(sub10)
    anchor10 = {
        "code_digest": lock.lock_digest(),
        "manifest_sha256": data.sha256_file(f10["manifest"]),
        "hash_log_sha256": "0" * 64,
        "gaps_sha256": data.sha256_file(f10["gaps"]),
    }
    f10["data_anchor"].write_text(json.dumps(anchor10))
    with pytest.raises(data.GuardError):
        run.cmd_run(**f10, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f10["out"].exists()
    assert not f10["work"].exists()

    # 11. data_anchor with a wrong gaps_sha256
    sub11 = tmp_path / "c11"
    f11 = files(sub11)
    anchor11 = {
        "code_digest": lock.lock_digest(),
        "manifest_sha256": data.sha256_file(f11["manifest"]),
        "hash_log_sha256": data.sha256_file(f11["hash_log"]),
        "gaps_sha256": "0" * 64,
    }
    f11["data_anchor"].write_text(json.dumps(anchor11))
    with pytest.raises(data.GuardError):
        run.cmd_run(**f11, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f11["out"].exists()
    assert not f11["work"].exists()

    # 12. data_anchor missing "gaps_sha256"
    sub12 = tmp_path / "c12"
    f12 = files(sub12)
    anchor12 = {
        "code_digest": lock.lock_digest(),
        "manifest_sha256": data.sha256_file(f12["manifest"]),
        "hash_log_sha256": data.sha256_file(f12["hash_log"]),
    }
    f12["data_anchor"].write_text(json.dumps(anchor12))
    with pytest.raises(data.GuardError):
        run.cmd_run(**f12, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f12["out"].exists()
    assert not f12["work"].exists()

    # 13. a registration file that holds [1, 2]
    f13 = files(tmp_path / "c13")
    f13["registration"].write_text(json.dumps([1, 2]))
    with pytest.raises(data.GuardError):
        run.cmd_run(**f13, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f13["out"].exists()
    assert not f13["work"].exists()

    # 14. a file put into the tape after the manifest
    f14 = files(tmp_path / "c14")
    (f14["tape"] / lock.READ_FIRST_DATE.isoformat()).mkdir(parents=True, exist_ok=True)
    ((f14["tape"] / lock.READ_FIRST_DATE.isoformat()) / "lighter-100ms-00.jsonl.gz").write_bytes(b"x")
    with pytest.raises(data.GuardError):
        run.cmd_run(**f14, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f14["out"].exists()
    assert not f14["work"].exists()


def test_run_accepts_a_signed_amendment(tmp_path: Path) -> None:
    signature = {
        "owner_signature": {"lock_digest": "0" * 64, "date": "d", "how": "h"},
        "amendments": [{"lock_digest": lock.lock_digest(), "date": "d", "how": "h", "reason": "r"}],
    }
    f = files(tmp_path, signature=signature)
    res = run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=NOW)
    assert res["lock_digest"] == lock.lock_digest()


def test_the_run_needs_pinned_threads_and_its_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    assert all(os.environ[v] == "1" for v in run.BLAS_THREAD_VARS)  # set by the import of run.py
    f = files(tmp_path)
    monkeypatch.setattr(run, "THREADS_PINNED", False)
    with pytest.raises(data.GuardError, match="R4.8"):
        run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f["work"].exists()
    with pytest.raises(data.GuardError, match="R4.8"):
        run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=NOW, threads_pinned=False)
    monkeypatch.setattr(run, "THREADS_PINNED", True)
    for early in ("2026-12-27T23:59:59+00:00", "2026-11-30T00:00:00+00:00"):
        with pytest.raises(data.GuardError, match="before"):
            run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=lambda early=early: early)
        assert not f["work"].exists()
    res = run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=lambda: "2026-12-28T00:00:00+00:00")
    assert res["attempts"][0]["lock_digest"] == lock.lock_digest()


def test_a_failed_run_prints_no_message(tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch) -> None:
    # R1.11: an error text can carry a number of the read span, so main prints its kind and place only
    def boom(**kw):
        raise ValueError("row count 12345 of 2026-12-01")

    monkeypatch.setattr(run, "cmd_run", boom)
    argv = ["run"] + [
        x
        for k in ("tape", "manifest", "hash-log", "gaps", "registration", "signature", "data-anchor", "work", "out")
        for x in (f"--{k}", str(tmp_path / k))
    ]
    assert run.main(argv) == 3
    err = capsys.readouterr().err
    assert "ValueError" in err and "boom" in err and "12345" not in err


def test_a_signature_and_a_data_anchor_that_agree_on_another_code_are_refused(tmp_path: Path) -> None:
    # both name the same digest, but it is not the digest of the code that is about to run
    stale = "0" * 64
    signature = {"owner_signature": {"lock_digest": stale, "date": "d", "how": "h"}}
    f = files(tmp_path)
    anchor = json.loads(f["data_anchor"].read_text())
    anchor["code_digest"] = stale
    f["data_anchor"].write_text(json.dumps(anchor))
    f["signature"].write_text(json.dumps(signature))
    with pytest.raises(data.GuardError):
        run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not f["out"].exists() and not f["work"].exists()


def test_tape_manifest_command(tmp_path: Path) -> None:
    tape = tmp_path / "tape"
    tape.mkdir()
    gaps_file = tape / "gaps.jsonl"
    line_in = {"venue": "tape", "from": lock.READ_START_MS + 5, "to": lock.READ_START_MS + 9}
    line_out = {"venue": "tape", "from": lock.READ_START_MS - 200, "to": lock.READ_START_MS - 100}
    gaps_file.write_text(json.dumps(line_in) + "\n" + json.dumps(line_out) + "\n")

    m_path = tmp_path / "manifest.json"
    g_path = tmp_path / "gaps.jsonl"
    res = run.cmd_tape_manifest(tape, m_path, g_path, tapecheck.MANIFEST_NOT_BEFORE)
    assert res["gap_lines"] == 1
    assert res["files"] == 0
    assert res["manifest_sha256"] == data.sha256_file(m_path)
    assert m_path.read_bytes() == tapecheck.canonical(json.loads(m_path.read_text())) + b"\n"
    assert len(g_path.read_text().splitlines()) == 1

    with pytest.raises(data.GuardError):
        run.cmd_tape_manifest(tape, m_path, g_path, tapecheck.MANIFEST_NOT_BEFORE)

    m_fresh = tmp_path / "m_fresh.json"
    g_fresh = tmp_path / "g_fresh.jsonl"
    with pytest.raises(data.GuardError):
        run.cmd_tape_manifest(tape, m_fresh, g_fresh, tapecheck.MANIFEST_NOT_BEFORE - dt.timedelta(days=1))
    assert not m_fresh.exists()
    assert not g_fresh.exists()


def test_register_check(tmp_path: Path) -> None:
    out, code = run.cmd_register_check()
    assert code == 0
    assert out["spec_digest"] == lock.spec_digest()
    assert out["lock_digest"] == lock.lock_digest()
    assert "lock.py" in out["files"] and "run.py" in out["files"]
    assert out["registration_ok"] is None
    assert out["signature_ok"] is None

    f = files(tmp_path)
    out_good, code_good = run.cmd_register_check(
        registration=f["registration"],
        signature=f["signature"],
    )
    assert code_good == 0
    assert out_good["registration_ok"] is True
    assert out_good["signature_ok"] is True

    bad_sig_path = tmp_path / "bad_sig.json"
    bad_sig_path.write_text(json.dumps({"owner_signature": {"lock_digest": "0" * 64}}))
    out_bad, code_bad = run.cmd_register_check(
        registration=f["registration"],
        signature=bad_sig_path,
    )
    assert code_bad == 1
    assert out_bad["signature_ok"] is False


def test_parser_and_main() -> None:
    parser = run.build_parser()
    subparsers_action = [a for a in parser._actions if getattr(a, "choices", None) and "run" in a.choices][0]
    run_parser = subparsers_action.choices["run"]
    assert "--draws" not in run_parser.format_help()

    args = parser.parse_args(
        [
            "run",
            "--tape",
            "t",
            "--manifest",
            "m",
            "--hash-log",
            "h",
            "--gaps",
            "g",
            "--registration",
            "r",
            "--signature",
            "s",
            "--data-anchor",
            "d",
            "--work",
            "w",
            "--out",
            "o",
        ]
    )
    for attr in ["tape", "manifest", "hash_log", "gaps", "registration", "signature", "data_anchor", "work", "out"]:
        assert hasattr(args, attr)

    assert run.main(["run", "--tape", "x"]) == 3
    assert run.main(["register-check"]) == 0
    assert run.main([]) == 3


def test_main_maps_a_guard_failure_to_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = run.main(
        [
            "tape-manifest",
            "--tape",
            str(tmp_path / "none"),
            "--out-manifest",
            str(tmp_path / "m"),
            "--out-gaps",
            str(tmp_path / "g"),
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    assert "guard failure" in captured.err


def test_cmd_dry_run_exits_one_on_a_failed_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for passed, code in ((True, 0), (False, 1)):
        fake = {
            "verdict": {"pass": passed, "checks": {}},
            "registered": True,
            "seed": 1,
            "seconds": 1.0,
            "peak_rss_mb": 1.0,
        }
        monkeypatch.setattr(run.dry, "dry_run", lambda *a, fake=fake, **k: fake)
        out = tmp_path / f"o{code}"
        summary, got = run.cmd_dry_run(tmp_path, out)
        assert got == code and summary["pass"] is passed
        assert json.loads((out / "dry_run.json").read_text()) == fake


def test_a_registration_signature_must_carry_the_spec_digest() -> None:
    good = {
        "ledger_id": lock.LEDGER_ID,
        "spec_digest": lock.spec_digest(),
        "owner_signature": {"spec_digest": lock.spec_digest(), "date": "2026-11-21"},
    }
    run.check_registration(good)
    for owner in ({"date": "2026-11-21"}, {"spec_digest": None}, {"spec_digest": "0" * 64}):
        with pytest.raises(data.GuardError):
            run.check_registration({**good, "owner_signature": owner})


def _fresh_python(code: str, env: dict[str, str]) -> str:
    import os
    import subprocess
    import sys

    root = Path(run.__file__).resolve().parents[2]
    clean = {k: v for k, v in os.environ.items() if k not in run.BLAS_THREAD_VARS}
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=root, env={**clean, **env}, capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def test_the_thread_pin_is_decided_when_run_is_imported() -> None:
    show = "import os; import horizon.f1.run as r; print(r.THREADS_PINNED, os.environ['OPENBLAS_NUM_THREADS'])"
    # run.py imported first: the variables are set before numpy loads, whatever was inherited
    assert _fresh_python(show, {}) == "True 1"
    assert _fresh_python(show, {"OPENBLAS_NUM_THREADS": "4"}) == "True 1"
    # numpy loaded first without the variables: not pinned
    assert _fresh_python("import numpy; " + show, {}) == "False 1"
    # numpy loaded first with all three at 1 (the wrapper sets them): pinned
    ones = {v: "1" for v in run.BLAS_THREAD_VARS}
    assert _fresh_python("import numpy; " + show, ones) == "True 1"


def test_a_refused_start_writes_nothing_into_another_runs_attempts(tmp_path: Path) -> None:
    f = files(tmp_path)
    f["work"].mkdir()
    (f["work"] / runner.IDENTITY_FILE).write_text(json.dumps({"lock_digest": "another"}))
    with pytest.raises(data.GuardError):
        run.cmd_run(**f, execute=stub_execute, git=GIT_OK, now=NOW)
    assert not (f["work"] / runner.ATTEMPTS_FILE).exists()
