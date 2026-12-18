"""Commands of the horizon-f1 lock: pattern, dry-run, tape-manifest, register-check, run."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

# R4.8: one BLAS thread, so that a rerun and a resumed run give the same bits. The variables count only when they
# are set before numpy is first loaded, which is why this block stands above the imports of the package.
BLAS_THREAD_VARS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")
THREADS_PINNED = "numpy" not in sys.modules or all(os.environ.get(v) == "1" for v in BLAS_THREAD_VARS)
for _var in BLAS_THREAD_VARS:
    os.environ[_var] = "1"

from horizon.f1 import data, dry, gate, lock, pattern, readings, runner, tapecheck  # noqa: E402

__all__ = [
    "BLAS_THREAD_VARS",
    "PACKAGE_PATH",
    "THREADS_PINNED",
    "build_parser",
    "check_data_anchor",
    "check_registration",
    "check_signature",
    "cmd_dry_run",
    "cmd_pattern",
    "cmd_register_check",
    "cmd_run",
    "cmd_tape_manifest",
    "git_state",
    "load_json_object",
    "main",
    "signed_code_digest",
]

PACKAGE_PATH = "scripts/research/py/horizon/f1"

_CMD_START: float = time.monotonic()


def _reset_start_time() -> None:
    global _CMD_START
    _CMD_START = time.monotonic()


def _progress(stage: str) -> None:
    elapsed = time.monotonic() - _CMD_START
    sys.stderr.write(f"[{elapsed:8.1f} s] {stage}\n")
    sys.stderr.flush()


def _iso_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _find_repo_root(start: Path) -> Path | None:
    p_cur = Path(start).resolve()
    for p in [p_cur, *p_cur.parents]:
        if (p / ".git").exists():
            return p
    return None


def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def git_state(
    runner_fn: Callable[..., Any] | None = None,
    env: Mapping[str, str] | None = None,
    here: Path | None = None,
) -> dict:
    """As horizon/l1/run.py `git_state`: with a .git above `here` (default this file's folder): `git -C here
    rev-parse HEAD` must succeed and `git -C here status --porcelain -- .` must be empty (the package folder itself,
    wherever the repository holds it), result {"attested": False, "clean": True, "head": <sha>, "how": "git"};
    without a .git: env HORIZON_GIT_HEAD must be non-empty and HORIZON_TREE_CLEAN == "1", result {"attested": True,
    "clean": True, "head": <value>, "how": "attested by environment"} (the lock's words). data.GuardError
    otherwise. `runner_fn(cmd: list[str])` returns an object with returncode and stdout (default subprocess.run with
    capture_output, text)."""
    if env is None:
        env = os.environ
    if runner_fn is None:
        runner_fn = _default_runner
    if here is None:
        here = Path(__file__).resolve().parent

    repo_root = _find_repo_root(here)
    if repo_root is not None:
        try:
            res_head = runner_fn(["git", "-C", str(here), "rev-parse", "HEAD"])
            rc_head = getattr(res_head, "returncode", -1)
            out_head = getattr(res_head, "stdout", "")
            if rc_head != 0 or not out_head.strip():
                raise data.GuardError(f"git rev-parse HEAD failed with exit code {rc_head}")
            git_head = out_head.strip()

            res_status = runner_fn(["git", "-C", str(here), "status", "--porcelain", "--", "."])
            rc_status = getattr(res_status, "returncode", -1)
            out_status = getattr(res_status, "stdout", "")
            if rc_status != 0:
                raise data.GuardError(f"git status failed with exit code {rc_status}")
            if len(out_status.strip()) != 0:
                raise data.GuardError(f"git working tree under {PACKAGE_PATH} is not clean")

            return {
                "attested": False,
                "clean": True,
                "head": git_head,
                "how": "git",
            }
        except data.GuardError:
            raise
        except Exception as exc:
            raise data.GuardError(f"git command execution failed: {exc}") from exc

    head = env.get("HORIZON_GIT_HEAD")
    if not head or not head.strip():
        raise data.GuardError("HORIZON_GIT_HEAD is missing or empty")

    clean_val = env.get("HORIZON_TREE_CLEAN")
    if clean_val != "1":
        raise data.GuardError(f"HORIZON_TREE_CLEAN is not '1' (got {clean_val!r})")

    return {
        "attested": True,
        "clean": True,
        "head": head.strip(),
        "how": "attested by environment",
    }


def load_json_object(path: Path, what: str) -> dict:
    """data.GuardError when the file is missing, is not valid JSON or is not an object (message names `what`)."""
    p = Path(path)
    if not p.is_file():
        raise data.GuardError(f"{what} file missing: {path}")
    try:
        with open(p, encoding="utf-8") as f:
            obj = json.load(f)
    except json.JSONDecodeError as exc:
        raise data.GuardError(f"{what} is not valid JSON: {exc}") from exc
    except Exception as exc:
        raise data.GuardError(f"{what} cannot be read: {exc}") from exc
    if not isinstance(obj, dict):
        raise data.GuardError(f"{what} must be a JSON object, got {type(obj).__name__}")
    return obj


def _signed_entry(entry: object, what: str, keys: tuple[str, ...]) -> str:
    if not isinstance(entry, dict):
        raise data.GuardError(f"{what} missing or not an object")
    for key in keys:
        value = entry.get(key)
        if not isinstance(value, str) or not value.strip():
            raise data.GuardError(f"{what} has no {key}")
    digest = entry["lock_digest"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise data.GuardError(f"{what} lock_digest is not a sha256")
    return digest


def signed_code_digest(signature: dict) -> str:
    """The code digest the owner has signed. signature["owner_signature"] is ALWAYS required: an object with
    "lock_digest" (64 lowercase hex), "date" and "how" (non-empty strings). signature.get("amendments"), when
    present, is a list whose EVERY entry is an object with "lock_digest", "date", "how" and "reason" of the same
    kind (an entry without the owner's date and how signs nothing). The digest is that of the LAST amendment, or
    the owner_signature's when there is none. data.GuardError otherwise."""
    if not isinstance(signature, dict):
        raise data.GuardError("signature must be a dict")
    digest = _signed_entry(signature.get("owner_signature"), "owner_signature", ("lock_digest", "date", "how"))
    amendments = signature.get("amendments")
    if amendments is not None:
        if not isinstance(amendments, list):
            raise data.GuardError("amendments must be a list")
        for number, entry in enumerate(amendments, 1):
            digest = _signed_entry(entry, f"amendment {number}", ("lock_digest", "date", "how", "reason"))
    return digest


def check_registration(registration: dict) -> None:
    """data.GuardError unless registration["ledger_id"] == lock.LEDGER_ID, registration["spec_digest"] ==
    lock.spec_digest(), and registration["owner_signature"] is a dict whose "spec_digest" == lock.spec_digest()."""
    if not isinstance(registration, dict):
        raise data.GuardError("registration must be a dict")
    if registration.get("ledger_id") != lock.LEDGER_ID:
        raise data.GuardError(f"registration ledger_id mismatch: {registration.get('ledger_id')!r}")
    if registration.get("spec_digest") != lock.spec_digest():
        raise data.GuardError("registration spec_digest mismatch")
    owner_sig = registration.get("owner_signature")
    if not isinstance(owner_sig, dict):
        raise data.GuardError("registration owner_signature missing or not a dict")
    if owner_sig.get("spec_digest") != lock.spec_digest():
        raise data.GuardError("registration owner_signature spec_digest mismatch")


def check_signature(signature: dict) -> str:
    """data.GuardError unless signed_code_digest(signature) == lock.lock_digest(). Returns that digest."""
    digest = signed_code_digest(signature)
    if digest != lock.lock_digest():
        raise data.GuardError(f"signed code digest mismatch: {digest} != {lock.lock_digest()}")
    return digest


def check_data_anchor(
    anchor: dict,
    code_digest: str,
    manifest_path: Path,
    hash_log_path: Path,
    gaps_path: Path,
) -> None:
    """data.GuardError unless anchor["code_digest"] == code_digest, anchor["manifest_sha256"] ==
    data.sha256_file(manifest_path), anchor["hash_log_sha256"] == data.sha256_file(hash_log_path) and
    anchor["gaps_sha256"] == data.sha256_file(gaps_path) (a missing key is a GuardError)."""
    if not isinstance(anchor, dict):
        raise data.GuardError("data anchor must be a dict")
    for key in ("code_digest", "manifest_sha256", "hash_log_sha256", "gaps_sha256"):
        if key not in anchor:
            raise data.GuardError(f"data anchor missing required key: {key}")
    if anchor["code_digest"] != code_digest:
        raise data.GuardError("data anchor code_digest mismatch")
    if anchor["manifest_sha256"] != data.sha256_file(Path(manifest_path)):
        raise data.GuardError("data anchor manifest_sha256 mismatch")
    if anchor["hash_log_sha256"] != data.sha256_file(Path(hash_log_path)):
        raise data.GuardError("data anchor hash_log_sha256 mismatch")
    if anchor["gaps_sha256"] != data.sha256_file(Path(gaps_path)):
        raise data.GuardError("data anchor gaps_sha256 mismatch")


def cmd_pattern(tape: Path, out_dir: Path) -> dict:
    """out_dir must not exist (GuardError) and is created. gap_lines = data.read_gap_lines(tape / "gaps.jsonl",
    log). For i, day in enumerate(readings.PATTERN_DAYS): pattern.save_day(out_dir / dry.PATTERN_FILES[i],
    pattern.extract_day(tape, day, gap_lines, log)). Returns {"days": [ISO], "files": {name: sha256}}."""
    tape = Path(tape)
    out_dir = Path(out_dir)
    if out_dir.exists():
        raise data.GuardError(f"output directory already exists: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=False)
    _reset_start_time()

    log = data.ReadLog()
    gap_lines = data.read_gap_lines(tape / "gaps.jsonl", log)
    files: dict[str, str] = {}
    for i, day in enumerate(readings.PATTERN_DAYS):
        dest_name = dry.PATTERN_FILES[i]
        dest_path = out_dir / dest_name
        pat = pattern.extract_day(tape, day, gap_lines, log)
        pattern.save_day(dest_path, pat)
        actual_path = dest_path if dest_path.name.endswith(".npz") else dest_path.with_name(f"{dest_path.name}.npz")
        file_key = dest_name if dest_path.exists() else actual_path.name
        files[file_key] = data.sha256_file(actual_path)

    return {
        "days": [day.isoformat() for day in readings.PATTERN_DAYS],
        "files": files,
    }


def cmd_tape_manifest(
    tape: Path,
    out_manifest: Path,
    out_gaps: Path,
    today: dt.date | None = None,
) -> dict:
    """today defaults to the current UTC date. Both outputs must not exist (GuardError). manifest =
    tapecheck.build_manifest(tape, today), written with open(out_manifest, "xb") as tapecheck.canonical(manifest) +
    b"\n". The gap lines: tapecheck.span_gap_lines(data.read_gap_lines(tape / "gaps.jsonl", data.ReadLog())),
    written with open(out_gaps, "x") one json.dumps per line. Returns {"manifest_sha256":
    data.sha256_file(out_manifest), "gaps_sha256": data.sha256_file(out_gaps), "files": len(manifest["files"]),
    "gap_lines": n}."""
    tape = Path(tape)
    out_manifest = Path(out_manifest)
    out_gaps = Path(out_gaps)
    if out_manifest.exists() or out_gaps.exists():
        raise data.GuardError("output file already exists")

    if today is None:
        today = dt.datetime.now(dt.UTC).date()

    _reset_start_time()
    manifest = tapecheck.build_manifest(tape, today)

    raw_gaps = data.read_gap_lines(tape / "gaps.jsonl", data.ReadLog())
    span_gaps = tapecheck.span_gap_lines(raw_gaps)

    out_manifest.parent.mkdir(parents=True, exist_ok=True)
    with open(out_manifest, "xb") as f:
        f.write(tapecheck.canonical(manifest) + b"\n")

    out_gaps.parent.mkdir(parents=True, exist_ok=True)
    with open(out_gaps, "x", encoding="utf-8") as f:
        for line in span_gaps:
            f.write(json.dumps(line) + "\n")

    return {
        "manifest_sha256": data.sha256_file(out_manifest),
        "gaps_sha256": data.sha256_file(out_gaps),
        "files": len(manifest["files"]),
        "gap_lines": len(span_gaps),
    }


def cmd_register_check(
    registration: Path | None = None,
    signature: Path | None = None,
) -> tuple[dict, int]:
    """({"ledger_id": lock.LEDGER_ID, "spec_digest": lock.spec_digest(), "lock_digest": lock.lock_digest(),
    "files": sorted names of the *.py files beside lock.py, "registration_ok": bool or None, "signature_ok": bool or
    None}, code): the two flags are None when the path is not given, else whether check_registration /
    check_signature pass; code 1 when a given check fails, else 0."""
    _reset_start_time()
    files = sorted(p.name for p in Path(lock.__file__).resolve().parent.glob("*.py"))

    registration_ok: bool | None = None
    if registration is not None:
        try:
            reg_obj = load_json_object(Path(registration), "registration anchor")
            check_registration(reg_obj)
            registration_ok = True
        except Exception:
            registration_ok = False

    signature_ok: bool | None = None
    if signature is not None:
        try:
            sig_obj = load_json_object(Path(signature), "code signature")
            check_signature(sig_obj)
            signature_ok = True
        except Exception:
            signature_ok = False

    failed = (registration_ok is False) or (signature_ok is False)
    code = 1 if failed else 0

    result = {
        "ledger_id": lock.LEDGER_ID,
        "spec_digest": lock.spec_digest(),
        "lock_digest": lock.lock_digest(),
        "files": files,
        "registration_ok": registration_ok,
        "signature_ok": signature_ok,
    }
    return result, code


def cmd_dry_run(
    pattern_dir: Path,
    out_dir: Path,
    draws: int = lock.FIT_NULL_DRAWS,
    seed: int | None = None,
) -> tuple[dict, int]:
    """res = dry.dry_run(pattern_dir, out_dir, draws=draws, progress=_progress); the result is written to out_dir /
    "dry_run.json" (json.dumps(res, sort_keys=True, indent=1) + "\n", mode "x"); returns ({"pass":
    res["verdict"]["pass"], "registered": res["registered"], "checks": res["verdict"]["checks"], "seconds":
    res["seconds"], "peak_rss_mb": res["peak_rss_mb"], "lock_digest": lock.lock_digest()}, 0 if pass else 1)."""
    pattern_dir = Path(pattern_dir)
    out_dir = Path(out_dir)
    _reset_start_time()
    res = dry.dry_run(
        pattern_dir, out_dir, draws=draws, seed=dry.synth.SEED if seed is None else seed, progress=_progress
    )

    out_file = out_dir / "dry_run.json"
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_file, "x", encoding="utf-8") as f:
        f.write(json.dumps(res, sort_keys=True, indent=1) + "\n")

    is_pass = bool(res["verdict"]["pass"])
    summary = {
        "pass": is_pass,
        "registered": res["registered"],
        "seed": res["seed"],
        "checks": res["verdict"]["checks"],
        "seconds": res["seconds"],
        "peak_rss_mb": res["peak_rss_mb"],
        "lock_digest": lock.lock_digest(),
    }
    return summary, 0 if is_pass else 1


def cmd_run(
    *,
    tape: Path,
    manifest: Path,
    hash_log: Path,
    gaps: Path,
    registration: Path,
    signature: Path,
    data_anchor: Path,
    work: Path,
    out: Path,
    execute: Callable[..., Any] | None = None,
    git: Callable[..., Any] | None = None,
    now: Callable[[], str] | None = None,
    threads_pinned: bool | None = None,
) -> dict:
    """The registered horizon-f1 run with all guards. Refused, before the work folder is touched: an existing
    output, BLAS threads not pinned (THREADS_PINNED), a start before tapecheck.MANIFEST_NOT_BEFORE (the date of
    now()), a dirty tree, and every anchor, signature, manifest and hash-log check. Each start is one line of
    work/attempts.jsonl with its time, git head and code digest, written before the pipeline is entered."""
    out_path = Path(out)
    if out_path.exists():
        raise data.GuardError("output file already exists")
    if threads_pinned is None:
        threads_pinned = THREADS_PINNED
    if not threads_pinned:
        raise data.GuardError("numpy was loaded before the BLAS thread variables were 1 (R4.8)")
    if now is None:
        now = _iso_now
    started = now()
    if dt.date.fromisoformat(started[:10]) < tapecheck.MANIFEST_NOT_BEFORE:
        raise data.GuardError(f"the run is not allowed before {tapecheck.MANIFEST_NOT_BEFORE.isoformat()}")

    _reset_start_time()

    if git is None:
        git = git_state
    state = git()

    reg = load_json_object(Path(registration), "registration anchor")
    check_registration(reg)

    sig = load_json_object(Path(signature), "code signature")
    code = check_signature(sig)

    anchor = load_json_object(Path(data_anchor), "data anchor")
    check_data_anchor(anchor, code, Path(manifest), Path(hash_log), Path(gaps))

    m = load_json_object(Path(manifest), "tape manifest")
    expect = tapecheck.check_tape(Path(tape), m, tapecheck.parse_hash_log(Path(hash_log)))

    gap_lines = data.read_gap_lines(Path(gaps), data.ReadLog())

    if execute is None:
        execute = runner.execute

    work_path = Path(work)
    # the work folder must belong to this run before this start is written into its attempts log (R1.13)
    runner.bind_work(
        work_path,
        runner.work_identity(expect, gap_lines, m, lock.FIT_NULL_DRAWS, data.span_dates(), gate.judged_days()),
    )
    attempts_path = work_path / runner.ATTEMPTS_FILE
    attempt_entry = {"started_utc": started, "git_head": state["head"], "lock_digest": code}
    with open(attempts_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(attempt_entry) + "\n")

    attempts: list[dict] = []
    with open(attempts_path, encoding="utf-8") as f:
        for line in f:
            line_str = line.strip()
            if line_str:
                attempts.append(json.loads(line_str))

    res, _ = execute(Path(tape), expect, gap_lines, work_path, manifest=m, progress=_progress)

    result = {
        "ledger_id": lock.LEDGER_ID,
        "spec_digest": lock.spec_digest(),
        "lock_digest": lock.lock_digest(),
        "git": state,
        "prediction": lock.PREDICTION,
        "attempts": attempts,
        "resumed": len(attempts) > 1,
        "finished_utc": now(),
        "anchors": {
            "registration_sha256": data.sha256_file(Path(registration)),
            "signature_sha256": data.sha256_file(Path(signature)),
            "data_anchor_sha256": data.sha256_file(Path(data_anchor)),
            "manifest_sha256": data.sha256_file(Path(manifest)),
            "hash_log_sha256": data.sha256_file(Path(hash_log)),
            "gaps_sha256": data.sha256_file(Path(gaps)),
        },
        "report": res,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "x", encoding="utf-8") as f:
        f.write(json.dumps(result, sort_keys=True, indent=1) + "\n")

    return result


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser for horizon-f1."""
    parser = argparse.ArgumentParser(
        prog="python -m horizon.f1.run",
        description="Commands of the horizon-f1 lock: pattern, dry-run, tape-manifest, register-check, run.",
    )
    subparsers = parser.add_subparsers(dest="cmd")

    p_pat = subparsers.add_parser("pattern")
    p_pat.add_argument("--tape", required=True, type=Path)
    p_pat.add_argument("--out", required=True, type=Path)

    p_dry = subparsers.add_parser("dry-run")
    p_dry.add_argument("--pattern", required=True, type=Path)
    p_dry.add_argument("--out", required=True, type=Path)
    p_dry.add_argument("--draws", required=False, type=int, default=lock.FIT_NULL_DRAWS)
    p_dry.add_argument("--seed", required=False, type=int, default=None)  # R9.6: the one repeat only

    p_tm = subparsers.add_parser("tape-manifest")
    p_tm.add_argument("--tape", required=True, type=Path)
    p_tm.add_argument("--out-manifest", required=True, type=Path)
    p_tm.add_argument("--out-gaps", required=True, type=Path)

    p_rc = subparsers.add_parser("register-check")
    p_rc.add_argument("--registration", required=False, default=None, type=Path)
    p_rc.add_argument("--signature", required=False, default=None, type=Path)

    p_run = subparsers.add_parser("run")
    p_run.add_argument("--tape", required=True, type=Path)
    p_run.add_argument("--manifest", required=True, type=Path)
    p_run.add_argument("--hash-log", required=True, type=Path)
    p_run.add_argument("--gaps", required=True, type=Path)
    p_run.add_argument("--registration", required=True, type=Path)
    p_run.add_argument("--signature", required=True, type=Path)
    p_run.add_argument("--data-anchor", required=True, type=Path)
    p_run.add_argument("--work", required=True, type=Path)
    p_run.add_argument("--out", required=True, type=Path)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Main command-line entrypoint for horizon-f1."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        return 3
    except Exception as exc:
        sys.stderr.write(f"argument error: {exc}\n")
        return 3

    if getattr(args, "cmd", None) is None:
        sys.stderr.write("no sub-command specified\n")
        return 3

    try:
        if args.cmd == "pattern":
            res = cmd_pattern(tape=args.tape, out_dir=args.out)
            print(json.dumps(res, sort_keys=True, indent=1))
            return 0

        if args.cmd == "dry-run":
            res, code = cmd_dry_run(pattern_dir=args.pattern, out_dir=args.out, draws=args.draws, seed=args.seed)
            print(json.dumps(res, sort_keys=True, indent=1))
            return code

        if args.cmd == "tape-manifest":
            res = cmd_tape_manifest(tape=args.tape, out_manifest=args.out_manifest, out_gaps=args.out_gaps)
            print(json.dumps(res, sort_keys=True, indent=1))
            return 0

        if args.cmd == "register-check":
            res, code = cmd_register_check(registration=args.registration, signature=args.signature)
            print(json.dumps(res, sort_keys=True, indent=1))
            return code

        if args.cmd == "run":
            cmd_run(
                tape=args.tape,
                manifest=args.manifest,
                hash_log=args.hash_log,
                gaps=args.gaps,
                registration=args.registration,
                signature=args.signature,
                data_anchor=args.data_anchor,
                work=args.work,
                out=args.out,
            )
            print(
                json.dumps(
                    {"written": str(args.out), "lock_digest": lock.lock_digest()},
                    sort_keys=True,
                    indent=1,
                )
            )
            return 0

        sys.stderr.write(f"unknown command: {args.cmd}\n")
        return 3
    except data.GuardError as exc:
        sys.stderr.write(f"guard failure: {exc}\n")
        return 2
    except Exception as exc:
        if args.cmd == "run":
            # R1.11: a message can carry a number of the read span, so only the kind and the place are printed
            where = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(exc.__traceback__)]
            sys.stderr.write(f"error: {type(exc).__name__} at {' < '.join(reversed(where))}\n")
        else:
            sys.stderr.write(f"error: {exc}\n")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
