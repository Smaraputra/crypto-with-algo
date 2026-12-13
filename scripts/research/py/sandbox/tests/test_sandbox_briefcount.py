"""Tests for sandbox.briefcount, the logged brief-count check of the scan (build brief 44), and for its place in
`scan.main`. Every folder is built under `tmp_path` from bytes written here. No test draws a random number."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import test_sandbox_scan as ts
from test_sandbox_scan import fast, fixture_registry, fixture_run, root, small_floor

from sandbox import briefcount, runner, scan

# The fixtures of the scan's own tests, used here as they are: pytest finds them by their names in this module.
IMPORTED_FIXTURES = (fast, fixture_registry, fixture_run, root, small_floor)

RULE = (
    "every brief file that states a charged count in a fixed header line counts, "
    "the largest count over a module's drafts, once"
)
FILLER = "Written by a test."


def _write(folder: Path, name: str, lines: list[str], *, newline: str = "\n") -> bytes:
    """Write a brief file of the given lines and return its bytes."""
    folder.mkdir(parents=True, exist_ok=True)
    data = (newline.join(lines) + newline).encode("utf-8")
    (folder / name).write_bytes(data)
    return data


def _count(count: int, key: str) -> str:
    return f"Charged count: {count}, study key {key}"


def _brief(folder: Path, name: str, count: int, key: str) -> bytes:
    return _write(folder, name, ["# A brief", "", _count(count, key), "", FILLER])


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _drafts_folder(tmp_path: Path) -> tuple[Path, dict[str, bytes]]:
    """Three drafts of `a_study` (10, 12, 11) and one brief of `b_study` (4)."""
    folder = tmp_path / "briefs"
    raw = {
        "a1.md": _brief(folder, "a1.md", 10, "a_study"),
        "a2.md": _brief(folder, "a2.md", 12, "a_study"),
        "a3.md": _brief(folder, "a3.md", 11, "a_study"),
        "b1.md": _brief(folder, "b1.md", 4, "b_study"),
    }
    return folder, raw


def _refusal(folder: Path, registered: dict[str, int], briefs: dict[str, int]) -> str:
    with pytest.raises(briefcount.BriefCountError) as caught:
        briefcount.check(folder, registered, briefs)
    return str(caught.value)


# 1 and 2. The largest count of a key counts once.


def test_1_three_drafts_and_one_other_brief_pass_and_the_record_is_written_out_in_full(tmp_path: Path) -> None:
    folder, raw = _drafts_folder(tmp_path)

    record = briefcount.check(folder, {"a_study": 12}, {"b_study": 4})

    assert list(record)[:3] == ["rule", "folder", "headerLines"]
    assert record == {
        "rule": RULE,
        "folder": str(folder),
        "headerLines": 12,
        "files": [
            {"name": "a1.md", "sha256": _sha(raw["a1.md"]), "key": "a_study", "count": 10},
            {"name": "a2.md", "sha256": _sha(raw["a2.md"]), "key": "a_study", "count": 12},
            {"name": "a3.md", "sha256": _sha(raw["a3.md"]), "key": "a_study", "count": 11},
            {"name": "b1.md", "sha256": _sha(raw["b1.md"]), "key": "b_study", "count": 4},
        ],
        "keys": [{"key": "a_study", "folder": 12, "code": 12}, {"key": "b_study", "folder": 4, "code": 4}],
        "folderTotal": 16,
        "codeTotal": 16,
        "filesRead": 4,
        "filesWithCount": 4,
    }


def test_2_the_largest_count_is_taken_once(tmp_path: Path) -> None:
    folder, _ = _drafts_folder(tmp_path)

    lines = briefcount.read_folder(folder)
    counts = briefcount.folder_counts(lines)

    assert counts == {"a_study": 12, "b_study": 4}
    assert list(counts) == ["a_study", "b_study"]
    assert sum(counts.values()) == 16
    assert sum(line.count or 0 for line in lines) == 37


# 3 to 5. Short keys.


def test_3_a_key_short_by_one_is_refused_with_its_two_numbers(tmp_path: Path) -> None:
    folder, _ = _drafts_folder(tmp_path)

    message = _refusal(folder, {"a_study": 11}, {"b_study": 4})

    assert message == "brief count: a_study folder 12 code 11"


def test_4_two_short_keys_are_named_in_ascending_order_in_one_message(tmp_path: Path) -> None:
    folder, _ = _drafts_folder(tmp_path)

    message = _refusal(folder, {"b_study": 3}, {"a_study": 11})

    assert message == "brief count: a_study folder 12 code 11, brief count: b_study folder 4 code 3"
    assert "\n" not in message


def test_5_a_key_unknown_to_the_code_is_short_unless_its_count_is_zero(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    _brief(folder, "a.md", 4, "a_study")

    assert _refusal(folder, {}, {}) == "brief count: a_study folder 4 code 0"

    zero = tmp_path / "zero"
    data = _brief(zero, "a.md", 0, "a_study")
    record = briefcount.check(zero, {}, {})
    assert record["keys"] == [{"key": "a_study", "folder": 0, "code": 0}]
    assert record["files"] == [{"name": "a.md", "sha256": _sha(data), "key": "a_study", "count": 0}]
    assert record["folderTotal"] == 0 and record["codeTotal"] == 0 and record["filesWithCount"] == 1


# 6. The held remainders.


def test_6_the_held_remainders_of_a_key_count_in_the_code(tmp_path: Path) -> None:
    unrun = {"k_study_unrun": 8}
    both = {"k_study_unrun": 8, "k_study_drafts": 32}

    fits = tmp_path / "fits61"
    _brief(fits, "k.md", 61, "k_study")
    assert briefcount.check(fits, {"k_study": 53}, unrun)["keys"] == [{"key": "k_study", "folder": 61, "code": 61}]
    over = tmp_path / "over62"
    _brief(over, "k.md", 62, "k_study")
    assert _refusal(over, {"k_study": 53}, unrun) == "brief count: k_study folder 62 code 61"

    fits = tmp_path / "fits93"
    _brief(fits, "k.md", 93, "k_study")
    assert briefcount.check(fits, {"k_study": 53}, both)["keys"] == [{"key": "k_study", "folder": 93, "code": 93}]
    over = tmp_path / "over94"
    _brief(over, "k.md", 94, "k_study")
    assert _refusal(over, {"k_study": 53}, both) == "brief count: k_study folder 94 code 93"

    only_briefs = tmp_path / "t"
    _brief(only_briefs, "t.md", 10, "t_study")
    record = briefcount.check(only_briefs, {}, {"t_study": 4, "t_study_drafts": 6})
    assert record["keys"] == [{"key": "t_study", "folder": 10, "code": 10}]


@pytest.mark.parametrize("key", ["k_study_unrun", "k_study_drafts"])
def test_6_a_held_key_is_not_a_study_key_of_a_brief_file(tmp_path: Path, key: str) -> None:
    folder = tmp_path / "briefs"
    _brief(folder, "held-brief.md", 5, key)

    message = _refusal(folder, {"k_study": 53}, {"k_study_unrun": 8, "k_study_drafts": 32})

    assert "held-brief.md" in message and "held key is not a study key" in message


def test_6_code_count_adds_the_four_parts() -> None:
    assert briefcount.code_count("k", {"k": 1}, {"k": 2, "k_unrun": 4, "k_drafts": 8, "other": 16}) == 15
    assert briefcount.code_count("k", {}, {}) == 0


# 7. Files without a count line, and the header zone.


def test_7_a_file_without_a_count_line_is_listed_with_null_key_and_count_and_does_not_count(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    data = _write(folder, "plain.md", ["# No count", "", FILLER])

    record = briefcount.check(folder, {}, {})

    assert record["files"] == [{"name": "plain.md", "sha256": _sha(data), "key": None, "count": None}]
    assert record["keys"] == [] and record["folderTotal"] == 0
    assert record["filesRead"] == 1 and record["filesWithCount"] == 0


def test_7_a_count_line_on_line_13_is_ignored_and_one_on_line_12_counts(tmp_path: Path) -> None:
    late = tmp_path / "late"
    _write(late, "late.md", [FILLER] * 12 + [_count(9, "a_study")])
    on_twelve = tmp_path / "twelve"
    _write(on_twelve, "twelve.md", [FILLER] * 11 + [_count(9, "a_study")])

    assert [(ln.key, ln.count) for ln in briefcount.read_folder(late)] == [(None, None)]
    assert [(ln.key, ln.count) for ln in briefcount.read_folder(on_twelve)] == [("a_study", 9)]
    assert _refusal(on_twelve, {}, {}) == "brief count: a_study folder 9 code 0"
    assert briefcount.check(late, {}, {})["folderTotal"] == 0


def test_7_a_late_second_count_line_does_not_make_a_second_count_line(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    _write(folder, "a.md", [_count(3, "a_study")] + [FILLER] * 11 + [_count(7, "a_study")])

    assert [(ln.key, ln.count) for ln in briefcount.read_folder(folder)] == [("a_study", 3)]


# 8 and 9. Malformed lines.


@pytest.mark.parametrize(
    "line",
    [
        "Charged count: 012, study key a_study",
        "Charged count: 12 , study key a_study",
        "Charged count: 12, study key A_Study",
        "Charged count: twelve, study key a_study",
        "Charged count: 12",
        "Charged count: 12, study key a_study ",
        "Charged count: 12, study key a_study.",
        "Charged count: 1234567890, study key a_study",
        "Charged count: " + "9" * 5000 + ", study key a_study",
    ],
)
def test_8_a_malformed_count_line_is_refused_and_names_the_file(tmp_path: Path, line: str) -> None:
    folder = tmp_path / "briefs"
    _write(folder, "broken.md", ["# A brief", line])

    with pytest.raises(briefcount.BriefCountError, match=r"broken\.md.*malformed count line"):
        briefcount.read_folder(folder)


@pytest.mark.parametrize("second", [_count(5, "a_study"), _count(5, "b_study")])
def test_9_two_count_lines_in_one_header_zone_are_refused(tmp_path: Path, second: str) -> None:
    folder = tmp_path / "briefs"
    _write(folder, "twice.md", ["# A brief", _count(5, "a_study"), FILLER, second])

    with pytest.raises(briefcount.BriefCountError, match=r"twice\.md.*more than one count line"):
        briefcount.read_folder(folder)


# 10. CRLF.


def test_10_a_file_with_crlf_line_ends_matches(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    data = _write(folder, "crlf.md", ["# A brief", "", _count(6, "a_study"), FILLER], newline="\r\n")

    (line,) = briefcount.read_folder(folder)

    assert (line.key, line.count) == ("a_study", 6)
    assert line.sha256 == _sha(data) and b"\r\n" in data


# 11. What is read.


def test_11_only_md_files_directly_in_the_folder_are_read(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    data = _brief(folder, "real.md", 3, "a_study")
    _brief(folder / "sub", "inner.md", 99, "a_study")
    _write(folder, "notes.txt", [_count(99, "a_study")])

    lines = briefcount.read_folder(folder)

    assert [(ln.name, ln.sha256, ln.key, ln.count) for ln in lines] == [("real.md", _sha(data), "a_study", 3)]


def test_11_a_symbolic_link_ending_in_md_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    _brief(tmp_path / "elsewhere", "target.md", 3, "a_study")
    folder.mkdir()
    (folder / "link.md").symlink_to(tmp_path / "elsewhere" / "target.md")

    with pytest.raises(briefcount.BriefCountError, match=r"link\.md"):
        briefcount.read_folder(folder)


def test_11_a_folder_ending_in_md_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    (folder / "dir.md").mkdir(parents=True)

    with pytest.raises(briefcount.BriefCountError, match=r"dir\.md"):
        briefcount.read_folder(folder)


def test_11_a_folder_that_does_not_exist_or_is_a_file_is_refused(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(briefcount.BriefCountError) as caught:
        briefcount.read_folder(missing)
    assert str(caught.value) == f"the briefs folder {missing} is not a folder"

    a_file = tmp_path / "file"
    a_file.write_bytes(b"x")
    with pytest.raises(briefcount.BriefCountError, match="is not a folder"):
        briefcount.check(a_file, {}, {})


def test_11_an_empty_folder_gives_an_empty_record(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    folder.mkdir()

    record = briefcount.check(folder, {"a": 3}, {"b": 4})

    assert record["files"] == [] and record["keys"] == []
    assert record["folderTotal"] == 0 and record["codeTotal"] == 7
    assert record["filesRead"] == 0 and record["filesWithCount"] == 0


# 12. Not UTF-8.


def test_12_a_file_that_is_not_valid_utf8_is_refused_and_names_the_file(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    folder.mkdir()
    (folder / "bad.md").write_bytes(b"# A brief\n\xff\xfe\n")

    with pytest.raises(briefcount.BriefCountError, match=r"bad\.md.*UTF-8"):
        briefcount.read_folder(folder)


# 13. The log file.


def test_13_write_log_writes_the_record_with_one_newline_and_replaces_an_earlier_file(tmp_path: Path) -> None:
    target = tmp_path / "scans" / "a_study"
    first: dict[str, Any] = {"b": 1, "a": [1, 2], "c": None}

    path = briefcount.write_log(target, first)

    assert path == target / "brief-count.json"
    text = path.read_text(encoding="utf-8")
    assert json.loads(text) == first
    assert text.endswith("}\n") and not text.endswith("\n\n")
    assert text == json.dumps(first, indent=2, allow_nan=False) + "\n"

    second = {"only": "this"}
    assert briefcount.write_log(target, second) == path
    assert json.loads(path.read_text(encoding="utf-8")) == second
    assert sorted(p.name for p in target.iterdir()) == ["brief-count.json"]


def test_13_write_log_refuses_a_value_that_is_not_a_number(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not JSON compliant"):
        briefcount.write_log(tmp_path / "x", {"a": float("nan")})
    assert not (tmp_path / "x" / "brief-count.json").exists()


# 14. The code total.


def test_14_the_code_total_is_the_sum_of_both_mappings(tmp_path: Path) -> None:
    # The totals branch of the error cannot be reached when no key is short: each key of the folder is at most its
    # code count, and the code count of a key is a part of the code total. So it has no test of its own.
    folder, _ = _drafts_folder(tmp_path)
    registered = {"a_study": 12, "z_other": 100}
    briefs = {"b_study": 4, "x_study_drafts": 7}

    record = briefcount.check(folder, registered, briefs)

    assert record["codeTotal"] == sum(registered.values()) + sum(briefs.values()) == 123
    assert record["folderTotal"] == 16


# The scan's main.

FIT_COUNTS = {"m1_atlas": 26, "x1_cross_section": 3_370}


def _fitting_briefs(folder: Path) -> None:
    """Briefs that fit the fixture registry: M1 at 26, X1 at 3,370 with an older draft of 3,000 beside it."""
    _brief(folder, "m1.md", 26, "m1_atlas")
    _brief(folder, "x1-draft1.md", 3_000, "x1_cross_section")
    _brief(folder, "x1-draft2.md", 3_370, "x1_cross_section")


def _scan_main(out_root: Path, briefs: Path) -> int:
    return scan.main(
        ["--out-root", str(out_root), "--study", ts.STUDY, "--program-count", "4500", "--briefs-dir", str(briefs)]
    )


def test_15_a_scan_with_briefs_that_fit_writes_the_log_beside_the_record(
    root: Path, fast: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    briefs = tmp_path / "briefs"
    _fitting_briefs(briefs)

    code = _scan_main(root, briefs)

    out = capsys.readouterr()
    folder = root / "scans" / ts.STUDY
    assert code == 0 and out.err == ""
    assert sorted(p.name for p in folder.iterdir()) == ["brief-count.json", "scan.json", "scan.md"]
    log = json.loads((folder / "brief-count.json").read_text(encoding="utf-8"))
    record = json.loads((folder / scan.SCAN_JSON).read_text(encoding="utf-8"))
    assert log["codeTotal"] == record["trials"]["planned"] == 26 + 3_370
    assert log["folderTotal"] == 26 + 3_370 and log["filesRead"] == 3 and log["filesWithCount"] == 3
    assert out.out.splitlines() == [
        str(folder / scan.SCAN_JSON),
        str(folder / scan.SCAN_MD),
        str(folder / "brief-count.json"),
        "scan written",
    ]


def test_16_a_scan_with_a_key_short_by_one_is_refused_and_writes_nothing(
    root: Path, fast: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    briefs = tmp_path / "briefs"
    _brief(briefs, "x1.md", 3_371, "x1_cross_section")

    code = _scan_main(root, briefs)

    out = capsys.readouterr()
    assert code == 2 and out.out == ""
    assert out.err == "scan refused: brief count: x1_cross_section folder 3371 code 3370\n"
    assert out.err.startswith("scan refused: brief count:") and len(out.err.splitlines()) == 1
    folder = root / "scans" / ts.STUDY
    for name in (scan.SCAN_JSON, scan.SCAN_MD, "brief-count.json"):
        assert not (folder / name).exists()
    assert not (root / "scans").exists()


def test_16_a_folder_that_is_missing_is_a_refusal_of_the_scan(
    root: Path, fast: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code = _scan_main(root, tmp_path / "missing")

    out = capsys.readouterr()
    assert code == 2 and out.out == "" and out.err.startswith("scan refused: the briefs folder ")
    assert not (root / "scans").exists()


def test_17_the_briefs_folder_is_a_required_argument(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        scan.main(["--out-root", str(root), "--study", ts.STUDY, "--program-count", "4500"])

    assert caught.value.code == 2
    assert "--briefs-dir" in capsys.readouterr().err
    assert not (root / "scans").exists()


def test_18_a_second_scan_is_refused_and_the_first_log_stays_as_it_is(
    root: Path, fast: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    first = tmp_path / "first"
    _fitting_briefs(first)
    assert _scan_main(root, first) == 0
    capsys.readouterr()
    log = root / "scans" / ts.STUDY / "brief-count.json"
    before = log.read_bytes()
    second = tmp_path / "second"
    _brief(second, "other-name.md", 5, "x1_cross_section")

    code = _scan_main(root, second)

    out = capsys.readouterr()
    assert code == 2 and out.out == ""
    assert "runs once per module" in out.err
    assert log.read_bytes() == before
    assert b"other-name.md" not in before


def test_18_a_scan_that_passes_the_check_and_is_then_refused_leaves_no_log(
    root: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    briefs = tmp_path / "briefs"
    _fitting_briefs(briefs)

    code = _scan_main(root / "elsewhere", briefs)

    out = capsys.readouterr()
    assert code == 2 and out.out == "" and out.err.startswith("scan refused: no run of m1_atlas")
    assert not (root / "elsewhere" / "scans").exists() and not (root / "scans").exists()


def test_19_the_check_changes_nothing_in_the_scan_record(
    root: Path,
    fast: None,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    fixture_run: tuple[Path, runner.RunRecord],
) -> None:
    other = tmp_path / "other"
    shutil.copytree(fixture_run[0], other)
    briefs = tmp_path / "briefs"
    _fitting_briefs(briefs)

    assert _scan_main(root, briefs) == 0
    capsys.readouterr()
    direct = scan.run_scan(other, ts.STUDY, 4_500, now=lambda: ts.SCAN_NOW)

    from_main = json.loads((root / "scans" / ts.STUDY / scan.SCAN_JSON).read_text(encoding="utf-8"))
    from_run = json.loads(direct[0].read_text(encoding="utf-8"))
    # `main` has no way to fix the clock, so the two records are compared without their `time`.
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", from_main.pop("time"))
    from_run.pop("time")
    assert from_main == from_run
    assert not (other / "scans" / ts.STUDY / "brief-count.json").exists()


# The command `python -m sandbox.briefcount`: the check on record before a scan starts.


def test_20_the_command_prints_the_text_the_scan_writes_as_its_log_and_writes_no_file(
    root: Path, fast: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    briefs = tmp_path / "briefs"
    _fitting_briefs(briefs)

    code = briefcount.main(["--briefs-dir", str(briefs)])

    printed = capsys.readouterr()
    assert code == 0 and printed.err == ""
    assert not (root / "scans").exists()
    expected = briefcount.check(briefs, {"m1_atlas": 26}, {"x1_cross_section": 3_370})
    assert printed.out == briefcount.record_text(expected)
    assert json.loads(printed.out)["codeTotal"] == 26 + 3_370

    assert _scan_main(root, briefs) == 0
    capsys.readouterr()
    assert (root / "scans" / ts.STUDY / "brief-count.json").read_bytes() == printed.out.encode("utf-8")


def test_21_the_command_refuses_a_short_key_in_one_line_and_prints_no_record(
    fixture_registry: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    briefs = tmp_path / "briefs"
    _brief(briefs, "x1.md", 3_371, "x1_cross_section")

    code = briefcount.main(["--briefs-dir", str(briefs)])

    printed = capsys.readouterr()
    assert code == 2 and printed.out == ""
    assert printed.err == "brief count refused: brief count: x1_cross_section folder 3371 code 3370\n"


def test_22_the_command_reads_the_tables_of_the_scan_code_and_needs_its_argument(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    briefs = tmp_path / "briefs"
    briefs.mkdir()

    assert briefcount.main(["--briefs-dir", str(briefs)]) == 0

    record = json.loads(capsys.readouterr().out)
    registry = sum(spec.planned_cells for spec in scan.STUDIES.values())
    assert record["codeTotal"] == registry + sum(scan.PLANNED_BRIEFS.values())
    assert record["files"] == [] and record["folderTotal"] == 0
    with pytest.raises(SystemExit) as caught:
        briefcount.main([])
    assert caught.value.code == 2 and "--briefs-dir" in capsys.readouterr().err


# Brief 44b: a count line that would be read as none is refused, the record names its folder, the command keeps to
# one line and exit 2.


@pytest.mark.parametrize(
    "line",
    [
        "  Charged count: 5, study key a_study",
        "\tCharged count: 5, study key a_study",
        "- Charged count: 5, study key a_study",
        "* Charged count: 5, study key a_study",
        "> Charged count: 5, study key a_study",
        "## Charged count: 5, study key a_study",
        "**Charged count:** 5, study key a_study",
        "`Charged count: 5, study key a_study`",
        "charged count: 5, study key a_study",
        "CHARGED COUNT: 5, study key a_study",
        "Charged count : 5, study key a_study",
        "**Charged count**: 5, study key a_study",
        "`Charged count`: 5, study key a_study",
        "_Charged count_: 5, study key a_study",
        "**Charged** count: 5, study key a_study",
        "1. Charged count: 5, study key a_study",
        "12) Charged count: 5, study key a_study",
        "| Charged count: 5, study key a_study |",
        "<!-- Charged count: 5, study key a_study -->",
        "[Charged count: 5, study key a_study]",
        "(Charged count: 5, study key a_study)",
        "Charged  count: 5, study key a_study",
        "Charged\u00a0count: 5, study key a_study",
        "\u00a0Charged count: 5, study key a_study",
        "\u200bCharged count: 5, study key a_study",
        "\ufeffCharged count: 5, study key a_study",
        "Charged counts: 5, study key a_study",
        "Charged count 5, study key a_study",
        "Charged-count: 5, study key a_study",
    ],
)
def test_23_a_count_line_that_does_not_start_its_line_exactly_is_refused_and_not_skipped(
    tmp_path: Path, line: str
) -> None:
    folder = tmp_path / "briefs"
    _write(folder, "near.md", ["# A brief", "", line, FILLER])

    with pytest.raises(briefcount.BriefCountError, match=r"near\.md.*begins like a count line and is not one"):
        briefcount.read_folder(folder)


def test_23_such_a_line_beside_a_good_count_line_is_refused_too(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    _write(folder, "both.md", ["# A brief", _count(5, "a_study"), "- Charged count: 9, study key a_study"])

    with pytest.raises(briefcount.BriefCountError, match=r"both\.md.*begins like a count line and is not one"):
        briefcount.read_folder(folder)


def test_23_prose_that_names_the_words_inside_a_line_and_a_late_line_are_not_refused(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    prose = "This card carries the line `Charged count: 5, study key a_study` once."
    _write(folder, "card.md", ["# A card", "", _count(5, "a_study"), "", prose])
    _write(folder, "late.md", [FILLER] * 12 + ["- Charged count: 9, study key a_study"])
    other = ["# A note", "Uncharged count: 5, study key a_study", "The charged count: 5", "Count charged: 5"]
    _write(folder, "other.md", other)

    assert [(ln.name, ln.key, ln.count) for ln in briefcount.read_folder(folder)] == [
        ("card.md", "a_study", 5),
        ("late.md", None, None),
        ("other.md", None, None),
    ]


def test_23_the_letters_rule_reads_letters_only() -> None:
    assert briefcount._letters("  1. **Charged\u00a0Count**: 5, study key a_study") == "chargedcountstudykeyastudy"
    assert briefcount._letters("12 > # | 3") == ""
    assert briefcount.NEAR_LETTERS == "chargedcount"


def test_23_a_count_of_nine_digits_is_read(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    _brief(folder, "big.md", 999999999, "a_study")

    (line,) = briefcount.read_folder(folder)

    assert (line.key, line.count) == ("a_study", 999999999)


def test_23_a_byte_order_mark_before_line_1_does_not_hide_a_count_line(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    folder.mkdir()
    data = b"\xef\xbb\xbf" + (_count(7, "a_study") + "\n" + FILLER + "\n").encode("utf-8")
    (folder / "bom.md").write_bytes(data)

    (line,) = briefcount.read_folder(folder)

    assert (line.key, line.count, line.sha256) == ("a_study", 7, _sha(data))
    assert briefcount.check(folder, {}, {"a_study": 7})["folderTotal"] == 7
    assert _refusal(folder, {}, {"a_study": 6}) == "brief count: a_study folder 7 code 6"


def test_23_a_carriage_return_inside_a_header_line_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    folder.mkdir()
    (folder / "cr.md").write_bytes(b"# A brief\rCharged count: 5, study key a_study\r" + FILLER.encode("utf-8"))

    with pytest.raises(briefcount.BriefCountError, match=r"cr\.md.*carriage return"):
        briefcount.read_folder(folder)


def test_24_the_record_names_the_folder_as_it_was_given(tmp_path: Path) -> None:
    folder = tmp_path / "briefs"
    _brief(folder, "a.md", 3, "a_study")

    assert briefcount.check(folder, {"a_study": 3}, {})["folder"] == str(folder)
    assert briefcount.check(Path(f"{folder}/"), {"a_study": 3}, {})["folder"] == str(folder)


def test_25_the_command_keeps_to_one_line_and_exit_2_when_a_file_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def failing(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError("/a/path/that/must/not/be/printed")

    monkeypatch.setattr(briefcount, "check", failing)

    code = briefcount.main(["--briefs-dir", str(tmp_path)])

    printed = capsys.readouterr()
    assert code == 2 and printed.out == ""
    assert printed.err == "brief count refused: the briefs folder cannot be read (PermissionError)\n"
