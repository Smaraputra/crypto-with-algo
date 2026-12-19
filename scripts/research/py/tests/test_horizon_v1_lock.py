"""Tests for horizon/v1/lock.py: the text to sign, the constants, the digest, the anchor and the placeholder rules."""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import inspect
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from horizon.v1 import judge, lock, null, repair, repair2, state, stream

PACKAGE_DIR = Path(lock.__file__).resolve().parent
DRAFT_RELATIVE = Path(".superpowers/research/reports/2026-12-01 E2 lock draft.md")
HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64


def _find_draft() -> Path | None:
    """The lock draft file, from HORIZON_V1_LOCK_DRAFT or from the checkout beside or above this worktree."""
    given = os.environ.get("HORIZON_V1_LOCK_DRAFT")
    if given:
        return Path(given) if Path(given).is_file() else None
    here = Path(__file__).resolve()
    for ancestor in here.parents:
        for base in (ancestor, ancestor.parent / "cryptowithalgo"):
            candidate = base / DRAFT_RELATIVE
            if candidate.is_file():
                return candidate
    return None


def _signed_span(draft_text: str) -> str:
    """The lines after the opening code fence of section 1 up to the line before the closing one."""
    lines = draft_text.split("\n")
    begin = lines.index("## 1. TEXT TO SIGN (begins here)")
    start = lines.index("```text", begin) + 1
    end = lines.index("```", start)
    return "\n".join(lines[start:end])


def _copy_package(tmp_path: Path) -> Path:
    destination = tmp_path / "v1"
    shutil.copytree(PACKAGE_DIR, destination, ignore=shutil.ignore_patterns("__pycache__"))
    return destination


def _normalized(text: str) -> str:
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# The text to sign
# ---------------------------------------------------------------------------


def test_docstring_is_the_text_of_the_draft() -> None:
    draft = _find_draft()
    if os.environ.get("HORIZON_V1_REQUIRE_DRAFT") == "1":
        assert draft is not None, "HORIZON_V1_REQUIRE_DRAFT=1 but the lock draft file was not found"
    if draft is None:
        # Runtime condition, not a skip mark: the draft lives outside the repository and is absent in CI.
        return
    assert lock.__doc__ == _signed_span(draft.read_text(encoding="utf-8"))


def test_signed_span_helper_takes_the_lines_between_the_fences() -> None:
    sample = "intro\n## 1. TEXT TO SIGN (begins here)\n\n```text\nline one\n  line two\n```\n\ntail"
    assert _signed_span(sample) == "line one\n  line two"


def test_docstring_shape_of_draft_17() -> None:
    doc = lock.__doc__
    assert doc is not None
    assert doc.startswith("HORIZON V1 LOCK (ledger ids horizon-v1 and horizon-v1-flag).")
    assert _normalized(doc).endswith("HIGH days being worse for a long.")
    assert doc.isascii()
    for marker in (
        "THE QUESTION.",
        "CODE IS PART OF THE LOCK.",
        "REGISTRATION ANCHOR.",
        "CHECKS, before the signature.",
        "POWER AND FALSE PASSES",
        "PREDICTION (registered before any run)",
    ):
        assert marker in doc
    # Draft 17: no `<TO BE FILLED` is left, DATA_SHA256 and P3C_SHA256 are filled, the PREDICTION is written in.
    assert doc.count("<TO BE FILLED") == 0
    assert "<THE LEAD'S TEXT" not in doc
    assert f"P3C_SHA256 = {lock.P3C_SHA256}." in doc
    assert f"DATA_SHA256 = {lock.DATA_SHA256}." in doc
    # Draft 17: the data is E2Xr2, E2Xr repaired by horizon/v1/repair2.py (E2Xr is E2X repaired by repair.py), and the
    # two repair logs are named.
    assert "E2Xr2" in doc
    assert lock.E2X_DATASET_HASH in doc
    assert lock.E2XR_DATASET_HASH in doc
    assert "repair logs" in doc
    assert "horizon/v1/repair2.py" in doc


def test_data_sha256_is_the_datasethash_of_e2xr2() -> None:
    assert lock.DATA_SHA256 == "4cd21ea2343e956f6b85de2f08d4dcb63ff194e2a5498ebcbebff4136ecda7ad"


def test_prediction_constant_is_the_prediction_paragraph() -> None:
    doc = lock.__doc__
    assert doc is not None
    marker = "PREDICTION (registered before any run): "
    paragraph = doc[doc.index(marker) + len(marker) :]
    assert _normalized(paragraph) == lock.PREDICTION
    assert lock.PREDICTION_VERSIONS[-1] == ("draft 10", "2026-12-04 20:58 UTC", lock.PREDICTION)


def test_prediction_versions_keep_draft_5_draft_6_and_draft_10_oldest_first() -> None:
    assert [(label, written) for label, written, _ in lock.PREDICTION_VERSIONS] == [
        ("draft 5", "2026-12-03 04:27 UTC"),
        ("draft 6", "2026-12-04 06:35 UTC"),
        ("draft 10", "2026-12-04 20:58 UTC"),
    ]
    assert [text for _, _, text in lock.PREDICTION_VERSIONS] == [
        lock.PREDICTION_DRAFT_5,
        lock.PREDICTION_DRAFT_6,
        lock.PREDICTION,
    ]


def test_the_draft_5_and_draft_6_texts_are_the_lead_s_files_without_their_trailing_newline() -> None:
    # The lead's files end with ONE newline that is not part of the text; their sha256 values are on record.
    assert (
        hashlib.sha256((lock.PREDICTION_DRAFT_5 + "\n").encode()).hexdigest()
        == "2afc9eee406de0215513f9a225fc8edc0bab0ffdb8cd7a2a3ea6e9b436a86e4e"
    )
    assert (
        hashlib.sha256((lock.PREDICTION_DRAFT_6 + "\n").encode()).hexdigest()
        == "336cbb842f8704d840529142af181b471d6897ba9fde3976b0de48d7f917544d"
    )
    assert len((lock.PREDICTION_DRAFT_5 + "\n").encode()) == 1025
    assert len((lock.PREDICTION_DRAFT_6 + "\n").encode()) == 1025


def test_draft_6_and_draft_10_texts_are_equal_after_whitespace_is_normalised() -> None:
    # Draft 10 only re-wrapped the text of draft 6 and changed the draft status line.
    assert _normalized(lock.PREDICTION_DRAFT_6) == _normalized(lock.PREDICTION)


def test_draft_5_differs_from_draft_6_in_exactly_two_ranges() -> None:
    five, six = lock.PREDICTION_DRAFT_5, lock.PREDICTION_DRAFT_6
    assert five != six
    assert "19 to 51" in five and "15 to 51" not in five
    assert "15 to 51" in six and "19 to 51" not in six
    assert "9% to 22%" in five and "7% to 22%" not in five
    assert "7% to 22%" in six and "9% to 22%" not in six
    # Undoing those two ranges in draft 6 gives draft 5 exactly, so nothing else differs.
    assert six.replace("15 to 51", "19 to 51").replace("7% to 22%", "9% to 22%") == five


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


def test_values_come_from_the_frozen_modules() -> None:
    assert lock.SEED == null.SEED == 20261201
    assert lock.SEED_F == null.SEED_F == 20261202
    assert lock.DRAWS == null.DRAWS == 10_000
    assert lock.SHIFTS == null.CIRCULAR_SHIFT_DRAWS == 2_000
    assert lock.COST == stream.COST == 0.00074
    assert lock.P_LEVEL == judge.KILL_P_MAX == 0.10
    assert lock.MIN_SPELLS == judge.MIN_HIGH_SPELLS == 15
    assert lock.MAX_VOID_SHARE == judge.MAX_VOID_SHARE == 0.02
    assert lock.MAX_NO_READING_SHARE == judge.MAX_NO_READING_SHARE == 0.02
    assert (lock.MIN_HIGH_SHARE, lock.MAX_HIGH_SHARE) == (0.10, 0.60)
    assert lock.MIN_JUDGED_DAYS == judge.MIN_JUDGED_DAYS == 1400
    assert lock.JUDGE_LAST == state.JUDGE_LAST_DAY
    assert lock.JUDGE_LAST_DATE == dt.date(2026, 6, 29)
    assert (dt.date(1970, 1, 1) + dt.timedelta(days=lock.JUDGE_LAST)) == lock.JUDGE_LAST_DATE
    assert (lock.HIGH_ENTER_THRESHOLD, lock.HIGH_EXIT_THRESHOLD, lock.FLAG_THRESHOLD) == (0.80, 0.60, 0.80)
    assert (lock.MIN_DWELL_DAYS, lock.RANK_LOOKBACK_DAYS) == (5, 365)
    assert (lock.LEDGER_ID, lock.LEDGER_ID_F, lock.TRIALS) == ("horizon-v1", "horizon-v1-flag", 1)
    assert lock.DATA_SHA256 == "4cd21ea2343e956f6b85de2f08d4dcb63ff194e2a5498ebcbebff4136ecda7ad"


def test_constants_appear_in_the_text() -> None:
    doc = lock.__doc__
    assert doc is not None
    flat = _normalized(doc)
    for value in (
        lock.EXPORTER_SHA256,
        lock.DATASET_FORMAT_SHA256,
        lock.H_DATASET_SHA256,
        lock.D_DATASET_SHA256,
        lock.H_MANIFEST_SHA256,
        lock.POWER_RESULT_SHA256,
    ):
        assert len(value) == 64
        assert value in flat
    assert "(" + ", ".join(lock.SIGNAL_COINS) + ")" in flat
    assert f"SEED = {lock.SEED}" in flat
    assert str(lock.SEED_F) in flat
    assert f"COST = {lock.COST}" in flat
    assert lock.P3C_SHA256 is not None and lock.P3C_SHA256.startswith(lock.P3C_PREFIX)


def test_study_and_export_files() -> None:
    assert len(lock.STUDY_FILES) == 20 and len(set(lock.STUDY_FILES)) == 20
    assert len(lock.ALL_FILES) == 40 and len(set(lock.ALL_FILES)) == 40
    assert set(lock.STUDY_FILES) < set(lock.ALL_FILES)
    for coin in lock.SIGNAL_COINS:
        assert f"perp/{coin}/5m.jsonl.gz" in lock.STUDY_FILES
        assert f"funding/{coin}/settlements.jsonl.gz" in lock.STUDY_FILES
        assert f"perp/{coin}/1h.jsonl.gz" in lock.ALL_FILES and f"perp/{coin}/1d.jsonl.gz" in lock.ALL_FILES
    assert not [p for p in lock.STUDY_FILES if p.endswith(("1h.jsonl.gz", "1d.jsonl.gz"))]
    assert lock.SIGNAL_COINS[:2] == ("BTCUSDT", "ETHUSDT") and len(lock.SIGNAL_COINS) == 10
    assert lock.ANCHOR_PATH == "records/horizon_v1_registration.json"
    assert lock.RESULT_PATH == "records/horizon_v1_result.json"
    assert lock.ATTEMPTS_PATH == "records/horizon_v1_attempts.jsonl"
    assert sum(lock.H_FUNDING_COUNTS.values()) == 18_850
    assert list(lock.H_FUNDING_COUNTS) == list(lock.SIGNAL_COINS)


def test_the_plain_rule_constant_and_its_comment() -> None:
    assert lock.CIRCULAR_REQUIRED == {"M": False, "F": False}
    comments = [
        line.strip()
        for line in Path(lock.__file__).read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith("#")
    ]
    sentence = "The plain rule applies to both: no circular-shift p is required for either PASS."
    assert any(sentence in comment for comment in comments)


def test_dry_run_package_sha256_equals_the_files() -> None:
    assert sorted(lock.DRY_RUN_PACKAGE_SHA256) == [
        "__init__.py",
        "data.py",
        "judge.py",
        "null.py",
        "state.py",
        "stream.py",
        "synthetic.py",
    ]
    actual = lock.package_sha256()
    for name, expected in lock.DRY_RUN_PACKAGE_SHA256.items():
        assert actual[name] == expected, f"{name} differs from the dry run"
    assert lock.frozen_file_problems() == []
    doc = lock.__doc__
    assert doc is not None
    for name, expected in lock.DRY_RUN_PACKAGE_SHA256.items():
        assert expected[:8] in doc, f"{name}: the Code identity paragraph does not hold {expected[:8]}"


# ---------------------------------------------------------------------------
# lock_digest
# ---------------------------------------------------------------------------


def test_lock_digest_formula_on_a_hand_made_folder(tmp_path: Path) -> None:
    (tmp_path / "b.py").write_bytes(b"y")
    (tmp_path / "a.py").write_bytes(b"x")
    (tmp_path / "notes.txt").write_bytes(b"ignored")
    expected = hashlib.sha256(b"a.py\0x\0b.py\0y\0").hexdigest()
    assert lock.lock_digest(tmp_path) == expected
    assert lock.package_sha256(tmp_path) == {
        "a.py": hashlib.sha256(b"x").hexdigest(),
        "b.py": hashlib.sha256(b"y").hexdigest(),
    }


def test_lock_digest_follows_the_package_and_not_the_tests(tmp_path: Path) -> None:
    package = _copy_package(tmp_path)
    assert lock.lock_digest(package) == lock.lock_digest()
    # A test file or a data file beside the package changes nothing.
    (tmp_path / "test_horizon_v1_something.py").write_text("assert True\n")
    (package / "notes.md").write_text("not python\n")
    assert lock.lock_digest(package) == lock.lock_digest()
    before = lock.lock_digest(package)
    with (package / "null.py").open("ab") as handle:
        handle.write(b"\n# edited\n")
    changed = lock.lock_digest(package)
    assert changed != before
    with (package / "lock.py").open("ab") as handle:
        handle.write(b"\n# edited\n")
    assert lock.lock_digest(package) != changed
    (package / "extra.py").write_text("x = 1\n")
    assert lock.package_sha256(package)["extra.py"] == hashlib.sha256(b"x = 1\n").hexdigest()


def test_lock_digest_changes_with_a_file_name(tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    (tmp_path / "one" / "a.py").write_bytes(b"same")
    (tmp_path / "two" / "b.py").write_bytes(b"same")
    assert lock.lock_digest(tmp_path / "one") != lock.lock_digest(tmp_path / "two")


# ---------------------------------------------------------------------------
# The import rule
# ---------------------------------------------------------------------------


def _bad_imports(source: str) -> list[str]:
    allowed_roots = set(sys.stdlib_module_names) | {"numpy", "pandas"}
    bad: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            bad.extend(alias.name for alias in node.names if alias.name.split(".")[0] not in allowed_roots)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                bad.append("." * node.level + module)
            elif module == "horizon":
                bad.extend(f"horizon.{alias.name}" for alias in node.names if alias.name != "v1")
            elif module.split(".")[0] == "horizon":
                if not (module == "horizon.v1" or module.startswith("horizon.v1.")):
                    bad.append(module)
            elif module.split(".")[0] not in allowed_roots:
                bad.append(module)
    return bad


def test_the_import_walk_flags_what_it_should() -> None:
    assert _bad_imports("import os\nimport numpy as np\nimport pandas\nfrom horizon.v1 import data\n") == []
    assert _bad_imports("import requests\n") == ["requests"]
    assert _bad_imports("from scipy import stats\n") == ["scipy"]
    assert _bad_imports("from horizon.f1 import lock\n") == ["horizon.f1"]
    assert _bad_imports("from horizon import f1\n") == ["horizon.f1"]
    assert _bad_imports("from . import data\n") == ["."]


def test_every_package_file_imports_only_the_package_the_standard_library_numpy_and_pandas() -> None:
    names = sorted(path.name for path in PACKAGE_DIR.glob("*.py"))
    assert {"lock.py", "run.py", "data.py", "judge.py", "null.py", "state.py", "stream.py", "synthetic.py"} <= set(
        names
    )
    for name in names:
        assert _bad_imports((PACKAGE_DIR / name).read_text(encoding="utf-8")) == [], name


# ---------------------------------------------------------------------------
# The anchor
# ---------------------------------------------------------------------------


def _trial_counts(k: int = 3, high: int = 12, changes: int = 6, no_reading: int = 0) -> dict[str, int]:
    return {"k_spells": k, "high_days": high, "position_changes": changes, "days_without_reading": no_reading}


def _anchor(digest: str = HEX_A) -> dict[str, object]:
    return {
        "lock_digest": digest,
        "data_sha256": HEX_B,
        "manifest_sha256": HEX_C,
        "repair_log_sha256": HEX_D,
        "repair2_log_sha256": HEX_D,
        "judge_first": "2026-05-01",
        "judge_last": "2026-06-29",
        "n": 60,
        "trials": {"M": _trial_counts(), "F": _trial_counts(k=5, high=15, changes=10, no_reading=1)},
        "ledger_ids": {"M": lock.LEDGER_ID, "F": lock.LEDGER_ID_F},
        "check_output_sha256": {"data_check": HEX_D},
        "explained_differences": [],
        "signature": {"date": "2026-12-10", "digest": digest},
        "amendments": [],
    }


def _counts() -> dict[str, object]:
    return {
        "judge_first": "2026-05-01",
        "judge_last": "2026-06-29",
        "n": 60,
        "M": _trial_counts(),
        "F": _trial_counts(k=5, high=15, changes=10, no_reading=1),
    }


def _problems(anchor: dict[str, object], **overrides: object) -> list[str]:
    arguments: dict[str, object] = {
        "digest": HEX_A,
        "data_sha256": HEX_B,
        "manifest_sha256": HEX_C,
        "counts": _counts(),
    }
    arguments.update(overrides)
    return lock.anchor_problems(anchor, **arguments)  # type: ignore[arg-type]


def _amendment(digest: str, *, signed: bool = True, reason: str = "a defect") -> dict[str, object]:
    entry: dict[str, object] = {"digest": digest, "date": "2026-12-12", "reason": reason}
    if signed:
        entry["signature"] = {"date": "2026-12-12", "digest": digest}
    return entry


def test_an_anchor_that_agrees_has_no_problem() -> None:
    assert _problems(_anchor()) == []


def test_anchor_problem_a_wrong_lock_digest() -> None:
    problems = _problems(_anchor(), digest=HEX_D)
    assert len(problems) == 1 and "differs from the digest the owner signed" in problems[0]


def test_anchor_problem_the_anchor_lock_digest_is_not_the_signed_one() -> None:
    anchor = _anchor()
    anchor["lock_digest"] = HEX_D
    problems = _problems(anchor)
    assert problems == ["the anchor's lock_digest differs from the digest named by the owner's signature"]


def test_anchor_problem_a_wrong_data_hash() -> None:
    assert _problems(_anchor(), data_sha256=HEX_D) == ["the anchor's data_sha256 differs from DATA_SHA256"]
    assert _problems(_anchor(), data_sha256=None) == ["DATA_SHA256 is not filled"]


def test_anchor_problem_a_wrong_manifest_hash() -> None:
    assert _problems(_anchor(), manifest_sha256=HEX_D) == [
        "the anchor's manifest_sha256 differs from the sha256 of manifest.json"
    ]
    assert _problems(_anchor(), manifest_sha256=None) == []


def test_anchor_problem_the_repair_log_sha256_is_a_64_hex_record_and_is_never_compared() -> None:
    """Draft 17, REGISTRATION ANCHOR: the sha256 of each of the two repair logs is a record, not recreated by run."""
    line = "the anchor's repair_log_sha256 is not a sha256"
    for bad in ("", "abc", "A" * 64, "g" * 64, HEX_A + "a", HEX_A[:-1], None, 5, [HEX_A]):
        anchor = _anchor()
        anchor["repair_log_sha256"] = bad
        assert _problems(anchor) == [line], bad
    for good in (HEX_A, HEX_B, HEX_C, HEX_D, "0123456789abcdef" * 4):
        anchor = _anchor()
        anchor["repair_log_sha256"] = good
        assert _problems(anchor) == []
    # nothing found is handed to anchor_problems for it, so no value of it can differ from anything
    parameters = inspect.signature(lock.anchor_problems).parameters
    assert not [name for name in parameters if "repair" in name]
    assert _problems(_anchor(), manifest_sha256=None, counts=None) == []


def test_the_repair_constants_are_repair_pys() -> None:
    """Draft 17, rule 1 and CHECKS A: trust.py takes the repaired rows from lock, and lock holds repair.py's values."""
    assert lock.E2X_DATASET_HASH == repair.E2X_DATASET_HASH
    assert lock.E2X_DATASET_HASH == "281ddad23113b5b196443e2479be8042adf113b696b5ecc221b013223f68975e"
    assert lock.REPAIR_5M_MS == repair.GAP_5M_MS
    assert lock.REPAIR_1H_MS == repair.HOURS_MS
    assert lock.REPAIR_1D_MS == (repair.DAY_MS,)
    assert len(lock.REPAIR_5M_MS) == 16 and len(lock.REPAIR_1H_MS) == 3 and len(lock.REPAIR_1D_MS) == 1
    assert lock.REPAIR_SCRIPT == "horizon/v1/repair.py"


def test_anchor_problem_the_repair2_log_sha256_is_a_64_hex_record_and_is_never_compared() -> None:
    """Brief 08: the repair 2 log's sha256 is a record like the first repair log's, compared with nothing."""
    line = "the anchor's repair2_log_sha256 is not a sha256"
    for bad in ("", "abc", "A" * 64, "g" * 64, HEX_A + "a", HEX_A[:-1], None, 5, [HEX_A]):
        anchor = _anchor()
        anchor["repair2_log_sha256"] = bad
        assert _problems(anchor) == [line], bad
    for good in (HEX_A, HEX_B, HEX_C, HEX_D, "0123456789abcdef" * 4):
        anchor = _anchor()
        anchor["repair2_log_sha256"] = good
        assert _problems(anchor) == []
    # the two logs are independent records: a bad first one gives its own line only
    anchor = _anchor()
    anchor["repair_log_sha256"] = "abc"
    assert _problems(anchor) == ["the anchor's repair_log_sha256 is not a sha256"]
    assert lock.ANCHOR_FIELDS.index("repair2_log_sha256") == lock.ANCHOR_FIELDS.index("repair_log_sha256") + 1
    parameters = inspect.signature(lock.anchor_problems).parameters
    assert not [name for name in parameters if "repair" in name]


def test_the_repair2_constants_are_repair2_pys() -> None:
    """Brief 08: trust.py takes the rows of the second repair from lock, and lock holds repair2.py's values."""
    assert lock.E2XR_DATASET_HASH == repair2.E2XR_DATASET_HASH
    assert lock.E2XR_DATASET_HASH == "bab0b5761958716518609717920c232f20d1d86cbe4f65258af2bfce6cca901a"
    assert lock.REPAIR2_SCRIPT == repair2.SCRIPT_NAME == "horizon/v1/repair2.py"
    assert set(lock.REPAIR2_MS) == {"BTCUSDT", "XRPUSDT"}
    pinned: dict[str, dict[str, set[int]]] = {}
    for coin_day in repair2.COIN_DAYS:
        kinds = pinned.setdefault(coin_day.coin, {"5m": set(), "1h": set(), "1d": set()})
        kinds["5m"].update(coin_day.five_ms)
        kinds["1h"].update(coin_day.hours_ms)
        kinds["1d"].update(coin_day.days_ms)
    assert set(pinned) == set(lock.REPAIR2_MS)
    for coin, kinds in lock.REPAIR2_MS.items():
        assert set(kinds) == {"5m", "1h", "1d"}
        for kind, times in kinds.items():
            assert tuple(sorted(pinned[coin][kind])) == times, (coin, kind)
    assert tuple(len(lock.REPAIR2_MS["BTCUSDT"][kind]) for kind in ("5m", "1h", "1d")) == (20, 2, 1)
    assert tuple(len(lock.REPAIR2_MS["XRPUSDT"][kind]) for kind in ("5m", "1h", "1d")) == (3, 2, 2)
    assert sum(len(times) for kinds in lock.REPAIR2_MS.values() for times in kinds.values()) == 30
    assert (
        lock.REPAIR2_MS["BTCUSDT"]["5m"][0] == 1699628700000 and lock.REPAIR2_MS["BTCUSDT"]["5m"][-1] == 1699634400000
    )
    # a repair-2 time is not a time of the first repair, so no row is named twice
    for kinds in lock.REPAIR2_MS.values():
        assert not set(kinds["5m"]) & set(lock.REPAIR_5M_MS)
        assert not set(kinds["1h"]) & set(lock.REPAIR_1H_MS)
        assert not set(kinds["1d"]) & set(lock.REPAIR_1D_MS)
    for name in ("E2XR_DATASET_HASH", "REPAIR2_SCRIPT", "REPAIR2_MS"):
        assert name in lock.__all__


def test_the_trust_export_under_test_is_e2xr2() -> None:
    assert lock.TRUST_EXPORT_NAME == "E2Xr2"
    assert lock.DATA_SHA256 == "4cd21ea2343e956f6b85de2f08d4dcb63ff194e2a5498ebcbebff4136ecda7ad"


def test_anchor_problem_ledger_ids() -> None:
    anchor = _anchor()
    anchor["ledger_ids"] = {"M": "horizon-v1", "F": "horizon-v1"}
    assert len(_problems(anchor)) == 1 and "ledger_ids" in _problems(anchor)[0]


@pytest.mark.parametrize("trial", ["M", "F"])
@pytest.mark.parametrize("field", list(lock.ANCHOR_COUNT_FIELDS))
def test_anchor_problem_each_count_of_each_trial(trial: str, field: str) -> None:
    counts = _counts()
    trial_counts = dict(counts[trial])  # type: ignore[arg-type]
    trial_counts[field] = int(trial_counts[field]) + 1
    counts[trial] = trial_counts
    problems = _problems(_anchor(), counts=counts)
    assert problems == [f"the counts differ from the anchor in: {trial}.{field}"]


@pytest.mark.parametrize("field", ["judge_first", "judge_last", "n"])
def test_anchor_problem_judge_first_last_and_n(field: str) -> None:
    counts = _counts()
    counts[field] = "2026-05-02" if field != "n" else 61
    assert _problems(_anchor(), counts=counts) == [f"the counts differ from the anchor in: {field}"]


def test_anchor_problem_a_trial_without_a_state() -> None:
    counts = _counts()
    counts["F"] = None
    problems = _problems(_anchor(), counts=counts)
    assert len(problems) == 1 and "F (no state could be built)" in problems[0]
    assert lock.count_differences(_anchor(), _counts()) == []
    assert _problems(_anchor(), counts=None) == []


@pytest.mark.parametrize(
    "signature", [None, {}, {"date": "2026-12-10"}, {"digest": HEX_A}, {"date": " ", "digest": HEX_A}]
)
def test_anchor_problem_a_missing_signature(signature: object) -> None:
    anchor = _anchor()
    anchor["signature"] = signature
    problems = _problems(anchor)
    assert any("the owner's signature is missing" in problem for problem in problems)


@pytest.mark.parametrize("field", list(lock.ANCHOR_FIELDS))
def test_anchor_problem_a_missing_field(field: str) -> None:
    anchor = _anchor()
    del anchor[field]
    assert f"anchor field {field} is missing" in _problems(anchor)


def test_a_digest_equal_to_the_newest_signed_amendment_is_accepted() -> None:
    anchor = _anchor()
    anchor["amendments"] = [_amendment(HEX_C), _amendment(HEX_D)]
    assert _problems(anchor, digest=HEX_D) == []
    # The first signature's digest and the older amendment are no longer accepted.
    assert len(_problems(anchor, digest=HEX_A)) == 1
    assert len(_problems(anchor, digest=HEX_C)) == 1
    assert lock.named_digest(anchor) == (HEX_D, [])


def test_a_digest_that_matches_neither_the_signature_nor_an_amendment_is_a_problem() -> None:
    anchor = _anchor()
    anchor["amendments"] = [_amendment(HEX_C)]
    problems = _problems(anchor, digest="e" * 64)
    assert len(problems) == 1 and "differs from the digest the owner signed" in problems[0]


# Rule 11: trial F may be struck before the signature, then "registered with trial M alone and one ledger line".


def test_registered_trials_default_to_both_and_the_ledger_ids_follow_them(monkeypatch: pytest.MonkeyPatch) -> None:
    assert lock.REGISTERED_TRIALS == ("M", "F")
    assert lock.registered_ledger_ids() == {"M": "horizon-v1", "F": "horizon-v1-flag"}
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    assert lock.registered_ledger_ids() == {"M": "horizon-v1"}


def test_anchor_problems_with_trial_f_struck_want_one_ledger_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    anchor = _anchor()
    problems = _problems(anchor)
    assert len(problems) == 1 and problems[0] == "the anchor's ledger_ids are not horizon-v1"
    anchor["ledger_ids"] = {"M": lock.LEDGER_ID}
    assert _problems(anchor) == []


def test_count_differences_compare_only_the_registered_trials(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = _counts()
    changed_f = dict(counts["F"])  # type: ignore[arg-type]
    changed_f["k_spells"] = int(changed_f["k_spells"]) + 1
    counts["F"] = changed_f
    assert lock.count_differences(_anchor(), counts) == ["F.k_spells"]
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    assert lock.count_differences(_anchor(), counts) == []
    counts["F"] = None
    anchor_without_f = _anchor()
    del anchor_without_f["trials"]["F"]  # type: ignore[attr-defined]
    assert lock.count_differences(anchor_without_f, counts) == []
    # Trial M is still compared.
    changed_m = dict(counts["M"])  # type: ignore[arg-type]
    changed_m["high_days"] = int(changed_m["high_days"]) + 1
    counts["M"] = changed_m
    assert lock.count_differences(anchor_without_f, counts) == ["M.high_days"]


def test_count_differences_compare_the_first_day_last_day_and_n_of_the_flag_series(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = _counts()
    counts["F_span"] = {"judge_first": "2026-05-01", "judge_last": "2026-06-29", "n": 60}
    assert lock.count_differences(_anchor(), counts) == []
    counts["F_span"] = {"judge_first": "2026-05-02", "judge_last": "2026-06-28", "n": 59}
    assert lock.count_differences(_anchor(), counts) == ["F.judge_first", "F.judge_last", "F.n"]
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    assert lock.count_differences(_anchor(), counts) == []


def test_anchor_problem_a_judge_last_other_than_the_fixed_day() -> None:
    # Rule 5c: "its last day equals 2026-06-29". A hand-typed anchor with another day is a problem on its own.
    anchor = _anchor()
    anchor["judge_last"] = "2026-06-28"
    assert _problems(anchor, counts=None) == ["the anchor's judge_last is not 2026-06-29"]
    anchor["judge_last"] = "2026-06-30"
    assert _problems(anchor, counts=None) == ["the anchor's judge_last is not 2026-06-29"]
    anchor["judge_last"] = lock.JUDGE_LAST_DATE.isoformat()
    assert _problems(anchor, counts=None) == []


@pytest.mark.parametrize("value", [("F",), ("F", "M"), (), ("M", "M"), ("M", "F", "F"), ("X",), ["M", "F"][::-1]])
def test_registered_trials_other_than_both_or_trial_m_alone_are_a_problem(
    monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    # Rule 11: "Trial F is not run alone".
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", value)
    assert lock.registered_trials_problems() == ['REGISTERED_TRIALS must be ("M", "F") or ("M",)']
    assert lock.registered_ledger_ids() is not None  # never a crash, whatever the value


def test_registered_trials_both_or_trial_m_alone_are_no_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    assert lock.registered_trials_problems() == []
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    assert lock.registered_trials_problems() == []


def test_an_unsigned_amendment_is_a_problem_and_is_never_accepted() -> None:
    anchor = _anchor()
    anchor["amendments"] = [_amendment(HEX_C, signed=False)]
    problems = _problems(anchor, digest=HEX_C)
    assert any("amendment 1: the owner's signature is missing" in problem for problem in problems)
    assert any("differs from the digest the owner signed" in problem for problem in problems)


def test_an_amendment_signature_must_name_its_own_digest() -> None:
    anchor = _anchor()
    entry = _amendment(HEX_C)
    entry["signature"] = {"date": "2026-12-12", "digest": HEX_D}
    anchor["amendments"] = [entry]
    assert any("signature names another digest" in problem for problem in _problems(anchor))


def test_an_amendment_needs_a_reason() -> None:
    anchor = _anchor()
    anchor["amendments"] = [_amendment(HEX_C, reason=" ")]
    assert any("amendment 1: a reason is required" in problem for problem in _problems(anchor))


def test_the_record_fields_of_the_anchor_need_the_right_types() -> None:
    anchor = _anchor()
    anchor["check_output_sha256"] = []
    anchor["explained_differences"] = {}
    problems = _problems(anchor)
    assert "the anchor's check_output_sha256 is not an object" in problems
    assert "the anchor's explained_differences is not a list" in problems


def test_load_anchor(tmp_path: Path) -> None:
    path = tmp_path / "anchor.json"
    with pytest.raises(lock.AnchorError, match="absent"):
        lock.load_anchor(path)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(lock.AnchorError, match="cannot be read"):
        lock.load_anchor(path)
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(lock.AnchorError, match="not a JSON object"):
        lock.load_anchor(path)
    path.write_text(json.dumps(_anchor()), encoding="utf-8")
    assert lock.load_anchor(path) == _anchor()
    assert lock.anchor_sha256(path) == hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# Placeholders and the frozen text
# ---------------------------------------------------------------------------


def test_placeholder_problems_name_each_pattern() -> None:
    assert lock.placeholder_problems("nothing to fill") == []
    for pattern in lock.PLACEHOLDER_PATTERNS:
        problems = lock.placeholder_problems(f"text {pattern} more text")
        assert problems == [f"the lock text still holds the placeholder {pattern}"]
    assert len(lock.placeholder_problems(" ".join(lock.PLACEHOLDER_PATTERNS))) == 4
    # The real text of draft 17 holds two of the four (the two signature placeholders, filled at the signature).
    assert len(lock.placeholder_problems()) == 2


def test_frozen_text_problems_look_at_two_patterns_and_two_constants() -> None:
    filled = {"data_sha256": HEX_B, "p3c_sha256": lock.P3C_PREFIX + "0" * 52}
    assert lock.frozen_text_problems("filled text", **filled) == []
    assert lock.frozen_text_problems("<LIST EACH OUTPUT x <SESSIONS AND THE OWNER y", **filled) == []
    assert lock.frozen_text_problems("a <TO BE FILLED b", **filled) == [
        "the lock text still holds the placeholder <TO BE FILLED"
    ]
    assert lock.frozen_text_problems("a <THE LEAD'S TEXT b", **filled) == [
        "the lock text still holds the placeholder <THE LEAD'S TEXT"
    ]
    assert lock.frozen_text_problems("filled text", data_sha256=None, p3c_sha256=filled["p3c_sha256"]) == [
        "DATA_SHA256 is not filled"
    ]


@pytest.mark.parametrize(
    "value", [None, "", "b4c1a0461ca5", "0" * 64, lock.P3C_PREFIX + "G" * 52, lock.P3C_PREFIX.upper() + "0" * 52]
)
def test_an_unfilled_p3c_value_is_refused(value: str | None) -> None:
    problems = lock.p3c_problems(value)
    assert len(problems) == 1 and "P3C_SHA256 is not filled" in problems[0]
    assert lock.frozen_text_problems("filled text", data_sha256=HEX_B, p3c_sha256=value) == problems


def test_a_filled_p3c_value_passes() -> None:
    assert lock.p3c_problems(lock.P3C_PREFIX + "0" * 52) == []
    assert lock.p3c_problems() == []
    assert lock.frozen_text_problems("filled text", data_sha256=HEX_B) == []


def test_the_real_text_is_frozen_once_data_sha256_is_filled() -> None:
    assert lock.frozen_text_problems() == []


def test_the_text_is_not_frozen_while_data_sha256_is_unfilled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lock, "DATA_SHA256", None)
    monkeypatch.setattr(lock, "__doc__", f"{lock.__doc__}\nDATA_SHA256 = <TO BE FILLED AFTER THE TRUST CHECKS PASS.")
    problems = lock.frozen_text_problems()
    assert "DATA_SHA256 is not filled" in problems
    assert "the lock text still holds the placeholder <TO BE FILLED" in problems


# ---------------------------------------------------------------------------
# Code identity
# ---------------------------------------------------------------------------


def _doc_listing(name: str, old: str, new: str) -> str:
    doc = lock.__doc__
    assert doc is not None
    marker = "register-check compares them."
    return doc.replace(marker, f"{marker}\n{name} {old} {new} rule 4a, corrected", 1)


def test_a_changed_frozen_file_is_a_problem_unless_it_is_listed_with_both_values(tmp_path: Path) -> None:
    package = _copy_package(tmp_path)
    assert lock.frozen_file_problems(package) == []
    with (package / "data.py").open("ab") as handle:
        handle.write(b"\n# edited\n")
    new = lock.package_sha256(package)["data.py"]
    old = lock.DRY_RUN_PACKAGE_SHA256["data.py"]
    problems = lock.frozen_file_problems(package)
    assert len(problems) == 1 and "data.py" in problems[0]
    assert lock.frozen_file_problems(package, _doc_listing("data.py", old, new)) == []
    assert len(lock.frozen_file_problems(package, _doc_listing("data.py", old, old))) == 1
    assert len(lock.frozen_file_problems(package, _doc_listing("data.py", new, new))) == 1
    assert len(lock.frozen_file_problems(package, _doc_listing("null.py", old, new))) == 1


def _changed_data_py(tmp_path: Path) -> tuple[Path, str, str]:
    package = _copy_package(tmp_path)
    with (package / "data.py").open("ab") as handle:
        handle.write(b"\n# edited\n")
    return package, lock.DRY_RUN_PACKAGE_SHA256["data.py"], lock.package_sha256(package)["data.py"]


def test_a_listing_with_an_8_hex_prefix_is_refused(tmp_path: Path) -> None:
    # Draft, Code identity: "listed below this paragraph with its old and new sha256": a prefix is not the sha256.
    package, old, new = _changed_data_py(tmp_path)
    assert len(lock.frozen_file_problems(package, _doc_listing("data.py", old[:8], new[:8]))) == 1
    assert len(lock.frozen_file_problems(package, _doc_listing("data.py", old, new[:8]))) == 1
    assert len(lock.frozen_file_problems(package, _doc_listing("data.py", old[:8], new))) == 1
    assert len(lock.frozen_file_problems(package, _doc_listing("data.py", old[:63], new[:63]))) == 1


def test_a_listing_without_a_rule_is_refused_and_a_full_line_is_accepted(tmp_path: Path) -> None:
    package, old, new = _changed_data_py(tmp_path)
    doc = lock.__doc__
    assert doc is not None
    marker = "register-check compares them."

    def listing(line: str) -> str:
        return doc.replace(marker, f"{marker}\n{line}", 1)

    assert lock.frozen_file_problems(package, listing(f"data.py {old} {new}")) != []
    assert lock.frozen_file_problems(package, listing(f"data.py {old} {new} corrects the day count")) != []
    assert lock.frozen_file_problems(package, listing(f"data.py {old} {new} rule")) != []
    assert lock.frozen_file_problems(package, listing(f"data.py {old} {new} rule 4a")) == []
    assert lock.frozen_file_problems(package, listing(f"data.py {old}, {new}. It corrects rule 7")) == []
    # The line starts with the file name: a line that only mentions it does not count.
    assert lock.frozen_file_problems(package, listing(f"the file data.py {old} {new} rule 4a")) != []
    # A line that repeats the new value where the old one belongs does not name the dry run's file.
    assert lock.frozen_file_problems(package, listing(f"data.py {new} {new} rule 4a")) != []
    # A line of another file does not help.
    assert lock.frozen_file_problems(package, listing(f"null.py {old} {new} rule 4a")) != []
    problems = lock.frozen_file_problems(package, listing(f"data.py {old} {new}"))
    assert len(problems) == 1 and "full old and new sha256 and the rule it corrects" in problems[0]


def test_synthetic_py_is_never_accepted_when_it_differs(tmp_path: Path) -> None:
    package = _copy_package(tmp_path)
    with (package / "synthetic.py").open("ab") as handle:
        handle.write(b"\n# edited\n")
    new = lock.package_sha256(package)["synthetic.py"]
    old = lock.DRY_RUN_PACKAGE_SHA256["synthetic.py"]
    assert len(lock.frozen_file_problems(package, _doc_listing("synthetic.py", old[:8], new[:8]))) == 1


def test_a_missing_frozen_file_is_a_problem(tmp_path: Path) -> None:
    package = _copy_package(tmp_path)
    (package / "stream.py").unlink()
    assert lock.frozen_file_problems(package) == ["frozen file stream.py is missing"]


def test_listed_code_changes_reads_only_the_region_below_the_paragraph() -> None:
    assert lock.listed_code_changes() == {}
    listing = lock.listed_code_changes(_doc_listing("data.py", "8c195ebc...", "0123abcd"))
    assert listing == {"data.py": ["8c195ebc", "0123abcd"]}
    assert lock.listed_code_changes("no markers at all") == {}
