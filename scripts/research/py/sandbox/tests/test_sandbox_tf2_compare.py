"""Tests for sandbox.tf2_compare (build brief 65, part C). Every folder here is made up, without any draw."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sandbox import tf2_compare, tf2_market

LINES = (
    "first day", "last day", "line 1 by day", "line 3 by day", "average of line 1", "average of line 3", "t of line 1",
    "t of line 3", "p of line 1", "p of line 3",
)  # fmt: skip
DAYS = ("2018-02-27", "2018-02-28", "2018-03-01", "2018-03-02")
Made = dict[str, Any]


def made() -> Made:
    """One folder as data: the JSON, the daily rows and the weight rows."""
    return {
        "json": {
            "firstDay": DAYS[0],
            "lastDay": DAYS[-1],
            "days": len(DAYS),
            "line1": {"yearlyAverage": 0.25, "t": 1.5, "p": 0.05},
            "line2": {"yearlyAverage": 0.125},
            "line3": {"yearlyAverage": 0.0625, "t": 0.75, "p": 0.25},
        },
        "daily": [[day, 0.001 * n, 0.002 * n, 0.003 * n] for n, day in enumerate(DAYS)],
        "weights": [
            [day, book, pair, weight]
            for day in DAYS
            for book, pair, weight in (
                ("L1", "ETHBTC", 0.5),
                ("L1", "LTCBTC", -0.5),
                ("L3-s2", "ETHBTC", -0.25),
                ("L14", "ADABTC", 0.125),  # before L3 in the alphabet, after it in the order of the books
            )
        ],
    }


def write(folder: Path, data: Made) -> Path:
    folder.mkdir()
    (folder / "tf2.json").write_text(json.dumps(data["json"]), encoding="utf-8")
    for name, header, rows in (
        ("tf2-daily.csv", "day,line1,line2,line3", data["daily"]),
        ("tf2-weights.csv", "day,book,symbol,weight", data["weights"]),
    ):
        text = "".join(",".join(str(field) for field in row) + "\n" for row in rows)
        (folder / name).write_text(header + "\n" + text, encoding="utf-8")
    return folder


def run(tmp_path: Path, study: Made, rebuild: Made) -> int:
    # The study adds keys for its report, the rebuild writes none.
    study["json"].setdefault("outcome", "a word")
    return tf2_compare.main(
        ["--study", str(write(tmp_path / "study", study)), "--rebuild", str(write(tmp_path / "rebuild", rebuild))]
    )


def unequal(printed: str) -> list[str]:
    return [line.removesuffix(" not equal") for line in printed.splitlines() if line.endswith(" not equal")]


def test_the_books_are_those_of_the_study_module() -> None:
    assert tf2_compare.LOOKBACKS == tf2_market.LOOKBACKS
    assert len(tf2_compare.BOOKS) == 20
    assert tf2_compare.BOOKS[:5] == ("L1", "L1-s1", "L1-s2", "L1-s3", "L3")


def test_equal_folders_say_equal_on_every_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    other = made()
    # The study adds keys for its report, and line 2 is not part of the match.
    other["json"]["outcome"] = "a word"
    other["daily"][2][2] = 9.0
    assert run(tmp_path, other, made()) == 0
    assert capsys.readouterr().out.splitlines() == [f"{name} equal" for name in LINES]


def shift_line(column: int, amount: float) -> Callable[[Made], None]:
    def change(data: Made) -> None:
        data["daily"][2][column] += amount

    return change


def shift_figure(line: str, name: str, amount: float) -> Callable[[Made], None]:
    def change(data: Made) -> None:
        data["json"][line][name] += amount

    return change


@pytest.mark.parametrize(
    ("line", "inside", "outside"),
    [
        ("line 1 by day", shift_line(1, 0.9e-9), shift_line(1, 1.1e-9)),
        ("line 3 by day", shift_line(3, -0.9e-9), shift_line(3, -1.1e-9)),
        (
            "average of line 1",
            shift_figure("line1", "yearlyAverage", 0.9e-8),
            shift_figure("line1", "yearlyAverage", 1.1e-8),
        ),
        (
            "average of line 3",
            shift_figure("line3", "yearlyAverage", 0.9e-8),
            shift_figure("line3", "yearlyAverage", 1.1e-8),
        ),
        ("t of line 1", shift_figure("line1", "t", -0.9e-6), shift_figure("line1", "t", -1.1e-6)),
        ("t of line 3", shift_figure("line3", "t", 0.9e-6), shift_figure("line3", "t", 1.1e-6)),
        ("p of line 1", shift_figure("line1", "p", 0.0099), shift_figure("line1", "p", 0.0101)),
        ("p of line 3", shift_figure("line3", "p", -0.0299), shift_figure("line3", "p", -0.0301)),
    ],
)
def test_each_line_just_matches_and_just_does_not(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    line: str,
    inside: Callable[[Made], None],
    outside: Callable[[Made], None],
) -> None:
    for name, change, code, wrong in (("in", inside, 0, []), ("out", outside, 1, [line])):
        (tmp_path / name).mkdir()
        rebuild = made()
        change(rebuild)
        assert run(tmp_path / name, made(), rebuild) == code
        assert unequal(capsys.readouterr().out) == wrong


@pytest.mark.parametrize(
    ("study_p", "rebuild_p", "same"), [(0.10, 0.115, False), (0.1001, 0.115, True), (0.005, 0.0, True)]
)
def test_the_limit_of_a_p_follows_the_p_of_the_study(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], study_p: float, rebuild_p: float, same: bool
) -> None:
    study, rebuild = made(), made()
    study["json"]["line1"]["p"] = study_p
    rebuild["json"]["line1"]["p"] = rebuild_p
    assert run(tmp_path, study, rebuild) == (0 if same else 1)
    assert unequal(capsys.readouterr().out) == ([] if same else ["p of line 1"])


@pytest.mark.parametrize("end", ["first", "last"])
def test_another_first_or_last_day_is_not_equal(tmp_path: Path, capsys: pytest.CaptureFixture[str], end: str) -> None:
    rebuild = made()
    gone = DAYS[0] if end == "first" else DAYS[-1]
    rebuild["json"].update({f"{end}Day": DAYS[1] if end == "first" else DAYS[-2], "days": 3})
    for name in ("daily", "weights"):
        rebuild[name] = [row for row in rebuild[name] if row[0] != gone]
    assert run(tmp_path, made(), rebuild) == 1
    printed = capsys.readouterr().out
    assert unequal(printed) == [f"{end} day", "line 1 by day", "line 3 by day"]
    assert printed.splitlines().count(f"first difference {gone} book L1 pair ETHBTC") == 2


def test_a_difference_by_day_names_the_day_and_the_first_book_and_pair(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rebuild = made()
    rebuild["daily"][1][1] += 0.5
    rebuild["daily"][2][1] += 0.5
    rows = {(row[0], row[1], row[2]): row for row in rebuild["weights"]}
    rows[(DAYS[0], "L1", "ETHBTC")][3] = 0.75  # a day on which the lines agree
    rows[(DAYS[1], "L1", "LTCBTC")][3] += 0.9e-9  # inside the limit
    rows[(DAYS[1], "L14", "ADABTC")][3] = 0.5
    rebuild["weights"].remove(rows[(DAYS[1], "L3-s2", "ETHBTC")])  # no row is a weight of zero
    assert run(tmp_path, made(), rebuild) == 1
    printed = capsys.readouterr().out.splitlines()
    assert printed[2:5] == [
        "line 1 by day not equal",
        f"first difference {DAYS[1]} book L3-s2 pair ETHBTC",
        "line 3 by day equal",
    ]


def test_a_difference_by_day_with_the_same_weights_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rebuild = made()
    rebuild["daily"][3][3] += 0.5
    assert run(tmp_path, made(), rebuild) == 1
    assert f"first difference {DAYS[3]} weights equal" in capsys.readouterr().out.splitlines()


def _drop_daily_row(data: Made) -> None:
    del data["daily"][1]


def _drop_figure(data: Made) -> None:
    del data["json"]["line3"]["t"]


BAD: dict[str, tuple[Callable[[Made], None], str]] = {
    "a missing row": (_drop_daily_row, "tf2-daily.csv"),
    "days in the wrong order": (lambda data: data["daily"].reverse(), "tf2-daily.csv"),
    "text for a number": (lambda data: data["daily"][1].__setitem__(1, "987.654x"), "tf2-daily.csv"),
    "a line that is not finite": (lambda data: data["daily"][1].__setitem__(3, "nan"), "tf2-daily.csv"),
    "a missing figure": (_drop_figure, "tf2.json"),
    "a figure that is not finite": (lambda data: data["json"]["line1"].__setitem__("t", float("nan")), "tf2.json"),
    "a p below zero": (lambda data: data["json"]["line1"].__setitem__("p", -0.5), "tf2.json"),
    "a p above one": (lambda data: data["json"]["line3"].__setitem__("p", 1.5), "tf2.json"),
    "another number of days": (lambda data: data["json"].__setitem__("days", 5), "tf2-daily.csv"),
    "a day twice": (lambda data: data["daily"].insert(1, data["daily"][0]), "tf2-daily.csv"),
    "another first day": (lambda data: data["daily"][0].__setitem__(0, "2018-02-26"), "tf2-daily.csv"),
    "another last day": (lambda data: data["daily"][-1].__setitem__(0, "2018-03-03"), "tf2-daily.csv"),
    "no day": (lambda data: data["json"].__setitem__("firstDay", "2018-02-30"), "tf2.json"),
    "an unknown book": (lambda data: data["weights"][0].__setitem__(1, "L2"), "tf2-weights.csv"),
    "a pair of another quote": (lambda data: data["weights"][0].__setitem__(2, "ETHUSDT"), "tf2-weights.csv"),
    "a weight twice": (lambda data: data["weights"].append(data["weights"][0]), "tf2-weights.csv"),
    "a weight on another day": (lambda data: data["weights"][0].__setitem__(0, "2018-04-01"), "tf2-weights.csv"),
    "no weight": (lambda data: data["weights"].clear(), "tf2-weights.csv"),
    "a row of another length": (lambda data: data["weights"][0].append("0.5"), "tf2-weights.csv"),
}


@pytest.mark.parametrize("fault", sorted(BAD))
@pytest.mark.parametrize("side", ["study", "rebuild"])
def test_a_bad_folder_is_named_without_a_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fault: str, side: str
) -> None:
    change, name = BAD[fault]
    folders = {"study": made(), "rebuild": made()}
    change(folders[side])
    assert run(tmp_path, folders["study"], folders["rebuild"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"bad input: {name} of the {side}: ")
    assert not re.search(r"\d\.\d|987|2018", captured.err)


@pytest.mark.parametrize("name", ["tf2.json", "tf2-daily.csv", "tf2-weights.csv"])
def test_a_missing_file_and_another_header_are_bad_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    first = made()
    first["json"]["outcome"] = "a word"
    study, rebuild = write(tmp_path / "study", first), write(tmp_path / "rebuild", made())
    command = ["--study", str(study), "--rebuild", str(rebuild)]
    (rebuild / name).write_text("[]\n", encoding="utf-8")
    assert tf2_compare.main(command) == 2
    (rebuild / name).unlink()
    assert tf2_compare.main(command) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines()[1] == f"bad input: {name} of the rebuild: cannot be read (FileNotFoundError)"


def test_one_folder_given_twice_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = write(tmp_path / "study", made())
    assert tf2_compare.main(["--study", str(folder), "--rebuild", str(tmp_path / "study" / ".." / "study")]) == 2
    assert capsys.readouterr().err == "bad input: the two folders are the same\n"


def test_a_copy_of_the_study_and_swapped_folders_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = made()
    data["json"]["outcome"] = "a word"
    study, copy = write(tmp_path / "study", data), write(tmp_path / "copy", data)
    rebuild = write(tmp_path / "rebuild", made())
    for first, second, label in ((study, copy, "rebuild"), (rebuild, study, "study")):
        assert tf2_compare.main(["--study", str(first), "--rebuild", str(second)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == f"bad input: tf2.json of the {label}: not the file of the {label}\n"


def test_no_line_of_any_branch_holds_a_decimal_number(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rebuild = made()
    for row in rebuild["daily"]:
        row[1], row[3] = row[1] + 0.7, row[3] - 0.7
    for row in rebuild["weights"]:
        row[3] = row[3] / 3.0
    for line in ("line1", "line3"):
        rebuild["json"][line] = {"yearlyAverage": 0.9, "t": 9.9, "p": 0.9}
    del rebuild["daily"][0]
    rebuild["weights"] = [row for row in rebuild["weights"] if row[0] != DAYS[0]]
    rebuild["json"].update({"firstDay": DAYS[1], "days": 3})
    assert run(tmp_path, made(), rebuild) == 1
    printed = capsys.readouterr().out
    assert unequal(printed) == [name for name in LINES if name != "last day"]
    assert not re.search(r"\d\.\d|\de[-+]?\d", printed)
    answer = r"[a-z0-9 ]+ (not )?equal"
    place = r"first difference \d{4}-\d{2}-\d{2} (weights equal|book L\d+(-s\d)? pair [A-Z0-9]+)"
    for text in printed.splitlines():
        assert re.fullmatch(f"{answer}|{place}", text)
