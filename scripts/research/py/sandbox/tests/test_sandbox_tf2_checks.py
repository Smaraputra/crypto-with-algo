"""Tests for sandbox.tf2_checks (build brief 65, part B). Every frame and pull here is made up, without any draw."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import HISTORY_END, book, pulls, tf2_checks, tf2_market
from sandbox.tf2_market import day_number, iso_day

DAY = 86_400_000
PRICE = "987.654"
PAIRS = (
    "ADABTC", "ADXBTC", "AEBTC", "AGIBTC", "AIONBTC", "AMBBTC", "ARKBTC", "ARNBTC", "ASTBTC", "BATBTC", "BLZBTC",
    "BNBBTC",
)  # fmt: skip
PLAIN = tuple(p for p in tf2_market.PAIRS if p not in tf2_market.LAST_TRADE_DAY and p not in tf2_market.REMOVED_DAYS)


def dates(first: str, last: str) -> list[str]:
    return [iso_day(n) for n in range(day_number(first), day_number(last) + 1)]


def frame(days: Sequence[str], *, share: float | Sequence[float] = 0.5) -> pd.DataFrame:
    n = len(days)
    taker = 100.0 * np.broadcast_to(np.asarray(share, dtype=np.float64), (n,))
    return pd.DataFrame(
        {
            "openTime": np.array([day_number(d) * DAY for d in days], dtype=np.int64),
            "open": np.full(n, 10.0),
            "high": np.full(n, 11.0),
            "low": np.full(n, 9.0),
            "close": np.full(n, 10.0),
            "volume": np.full(n, 100.0),
            "quoteVolume": np.full(n, 1000.0),
            "takerBuyVolume": taker.copy(),
        }
    )


def shares(days: Sequence[str], unusable: Sequence[str], value: float = 0.0) -> list[float]:
    return [value if d in unusable else 0.5 for d in days]


def key_of(symbol: str, period: str) -> str:
    cadence = "monthly" if len(period) == 7 else "daily"
    return f"data/spot/{cadence}/klines/{symbol}/1d/{symbol}-1d-{period}.zip"


def row(date: str, *, taker: float = 50.0, quote: float = 1000.0, taker_quote: float | None = None) -> str:
    t = day_number(date) * DAY
    other = taker * quote / 100.0 if taker_quote is None else taker_quote
    return f"{t},{PRICE},990,980,{PRICE},100,{t + DAY - 1},{quote},7,{taker},{other},0"


def write_pull(root: Path, files: dict[tuple[str, str], list[str]]) -> Path:
    root.mkdir(parents=True)
    symbols = sorted({s for s, _ in files})
    plan = {"dataset": "spot-1d-btc", "historyEnd": HISTORY_END, "symbols": [{"symbol": s} for s in symbols]}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    manifest = []
    for (symbol, period), lines in files.items():
        key = key_of(symbol, period)
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(f"{symbol}-1d-{period}.csv", "".join(text + "\n" for text in lines))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        # The pull script keeps the archive's checksum file beside every zip.
        path.with_name(f"{path.name}.CHECKSUM").write_text(f"{digest}  {path.name}\n", encoding="utf-8")
        manifest.append({"key": key, "symbol": symbol, "period": period, "sha256": digest})
    write_manifest(root, manifest)
    return root


def read_manifest(root: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (root / "manifest.jsonl").read_text(encoding="utf-8").splitlines()]


def write_manifest(root: Path, rows: list[dict[str, Any]]) -> None:
    (root / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def monthly(symbol: str, days: Sequence[str], **kwargs: float) -> dict[tuple[str, str], list[str]]:
    out: dict[tuple[str, str], list[str]] = {}
    for date in days:
        out.setdefault((symbol, date[:7]), []).append(row(date, **kwargs))
    return out


def books_of(rank: np.ndarray, start: dict[int, int] | None = None) -> tf2_market.Books:
    return tf2_market.Books(rank=rank, cost=np.zeros_like(rank), scores={}, cells={}, stale={}, start=start or {})


# The whole command


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A pull of twelve pairs from 2017-10 to 2019-12 that passes all five checks, with its two lists."""
    root = tmp_path_factory.mktemp("tf2")
    days = dates("2017-10-01", "2019-12-31")
    files: dict[tuple[str, str], list[str]] = {}
    for j, pair in enumerate(PAIRS):
        files.update(monthly(pair, days, taker=20.0 + 4.0 * j, quote=5000.0 - 100.0 * j))
    listed = sorted(key_of(symbol, period) for symbol, period in files)
    files[("ADABTC", "2018-03-05")] = [row("2018-03-05", taker=20.0, quote=5000.0)]
    write_pull(root / "pull", files)
    (root / "files.txt").write_text("".join(key + "\n" for key in listed), encoding="utf-8")
    named = {pair: dates("2017-10-01", "2019-12-31") for pair in PAIRS}
    (root / "names.json").write_text(json.dumps(named), encoding="utf-8")
    return root


@pytest.fixture
def pinned(made: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(tf2_market, "PAIRS", PAIRS)
    digest = hashlib.sha256((made / "files.txt").read_bytes()).hexdigest()
    monkeypatch.setattr(tf2_market, "FILES_SHA256", digest)
    digest = hashlib.sha256((made / "names.json").read_bytes()).hexdigest()
    monkeypatch.setattr(tf2_checks, "DAY_NAMES_SHA256", digest)
    return made


def command(made: Path, out: Path, pull: Path | None = None) -> int:
    return tf2_checks.main(
        [
            "--pull",
            str(pull or made / "pull"),
            "--files",
            str(made / "files.txt"),
            "--day-names",
            str(made / "names.json"),
            "--out",
            str(out),
        ]
    )


def floats_in(value: Any, path: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    if isinstance(value, float):
        return [path]
    if isinstance(value, dict):
        return [p for name, item in value.items() for p in floats_in(item, (*path, name))]
    if isinstance(value, list):
        return [p for item in value for p in floats_in(item, path)]
    return []


def test_the_command_says_yes_without_computing_a_return(
    pinned: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(panel: book.Panel) -> None:
        raise AssertionError("daily_returns was called")

    monkeypatch.setattr(book, "daily_returns", refuse)
    out = tmp_path / "checks.json"
    assert command(pinned, out) == 0
    printed = capsys.readouterr().out.splitlines()
    data = out.read_bytes()
    assert printed == [
        "CHECK 1 yes",
        "CHECK 2 yes",
        "CHECK 3 yes",
        "CHECK 4 yes",
        "CHECK 5 yes",
        "first judged day 2018-02-06",
        "last judged day 2019-12-31",
        "judged days 694",
        f"json hash {hashlib.sha256(data).hexdigest()}",
    ]
    document = json.loads(data)
    assert document["check1"]["dailyFiles"] == [{"pair": "ADABTC", "date": "2018-03-05"}]
    assert PRICE not in data.decode()
    assert {path[:2] for path in floats_in(document)} <= {("beside", "sysOn2018-07-02")}
    assert set(document["beside"]["candidates"]) == {"L1", "L3", "L7", "L14", "L30"}
    assert document["beside"]["pairsByMonth"]["2018-01"] == 12


def test_the_command_says_no_and_exits_one(pinned: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pull = tmp_path / "pull"
    shutil.copytree(pinned / "pull", pull)
    rows = read_manifest(pull)
    rows[0]["sha256"] = "0" * 64
    write_manifest(pull, rows)
    assert command(pinned, tmp_path / "checks.json", pull) == 1
    printed = capsys.readouterr().out.splitlines()
    assert printed[:5] == ["CHECK 1 no", "CHECK 2 yes", "CHECK 3 yes", "CHECK 4 yes", "CHECK 5 yes"]
    for text in printed[5:]:
        assert re.fullmatch(r"(first|last) judged day \d{4}-\d{2}-\d{2}|judged days \d+|json hash [0-9a-f]{64}", text)


def test_the_command_lists_a_row_that_is_no_bar_by_erratum_5(pinned: Path, tmp_path: Path) -> None:
    pull = tmp_path / "pull"
    shutil.copytree(pinned / "pull", pull)
    key = key_of("AEBTC", "2019-01")
    path = pull.joinpath("zips", *key.split("/"))
    lines = [row(date, taker=28.0, quote=4800.0) for date in dates("2019-01-01", "2019-01-31")]
    lines[30] = lines[30].replace(",100,", ",-100,", 1)  # a volume below zero, the kind that the pull holds
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AEBTC-1d-2019-01.csv", "".join(text + "\n" for text in lines))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(f"{path.name}.CHECKSUM").write_text(f"{digest}  {path.name}\n", encoding="utf-8")
    write_manifest(pull, [{**r, "sha256": digest} if r["key"] == key else r for r in read_manifest(pull)])
    assert command(pinned, tmp_path / "checks.json", pull) == 0
    document = json.loads((tmp_path / "checks.json").read_bytes())
    where = {"pair": "AEBTC", "date": "2019-01-31"}
    assert document["loader"]["unusableRows"] == {"AEBTC": ["2019-01-31"]}
    assert document["check2"]["unusableRows"] == 1
    assert document["check2"]["namedWithoutBar"] == [where]
    assert document["beside"]["daysWithoutBar"] == [where]


@pytest.mark.parametrize("pin", ["FILES_SHA256", "DAY_NAMES_SHA256"])
def test_another_list_is_bad_input(
    pinned: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pin: str
) -> None:
    monkeypatch.setattr(tf2_market if pin == "FILES_SHA256" else tf2_checks, pin, "0" * 64)
    assert command(pinned, tmp_path / "checks.json") == 2
    assert capsys.readouterr().out == ""
    assert not (tmp_path / "checks.json").exists()


def test_an_existing_output_is_bad_input(pinned: Path, tmp_path: Path) -> None:
    out = tmp_path / "checks.json"
    out.write_text("kept", encoding="utf-8")
    assert command(pinned, out) == 2
    assert out.read_text(encoding="utf-8") == "kept"


def test_a_refusal_of_the_loader_is_bad_input(
    pinned: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(tf2_market, "LAST_TRADE_DAY", {"ADABTC": "2019-01-01"})
    assert command(pinned, tmp_path / "checks.json") == 2
    assert capsys.readouterr().err == "bad input: ADABTC 2019-01-02: a row after the end of trading\n"


# The return-free inputs


def test_the_last_bar_flag_is_the_one_of_daily_returns() -> None:
    market = tf2_market.market_from_frames(
        {
            "ADABTC": frame([d for d in dates("2018-01-01", "2018-01-20") if d not in ("2018-01-05", "2018-01-06")]),
            "ADXBTC": frame(dates("2018-01-03", "2018-01-12")),
            "AEBTC": frame(dates("2018-01-01", "2018-01-20")),
        }
    )
    R, last_bar = tf2_checks.return_free_inputs(market.panel)
    np.testing.assert_array_equal(last_bar, book.daily_returns(market.panel)[1])
    has = book.has_bar(market.panel)
    assert (R[has] == 0.0).all() and np.isnan(R[~has]).all()
    assert last_bar.sum() == 4


# Check 1


BASE = (("ADABTC", "2018-01"), ("VENBTC", "2018-10"), ("ADABTC", "2018-01-05"))


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "listedAbsent",
        "unlistedMonthly",
        "dailyOutsideListedMonths",
        "leftOutDays",
        "afterLastDay",
        "repeatedKeys",
        "keysNotOfTheirPair",
        "shaDiffers",
        "checksumDiffers",
        "filesNotInManifest",
    ],
)
def test_check_1_fails_on_each_fault_alone(tmp_path: Path, fault: str | None) -> None:
    files = {entry: [row("2018-01-05")] for entry in BASE}
    listed = {key_of("ADABTC", "2018-01"), key_of("VENBTC", "2018-10")}
    extra = {
        "unlistedMonthly": ("ADABTC", "2018-02"),
        "dailyOutsideListedMonths": ("ADABTC", "2018-03-05"),
        "leftOutDays": ("VENBTC", "2018-10-19"),
        "afterLastDay": ("ADABTC", "2020-01"),
    }
    if fault in extra:
        files[extra[fault]] = [row("2018-01-05")]
    if fault == "afterLastDay":
        listed.add(key_of("ADABTC", "2020-01"))
    if fault == "listedAbsent":
        listed.add(key_of("ADABTC", "2018-04"))
    pull = write_pull(tmp_path / "pull", files)
    rows = read_manifest(pull)
    if fault == "repeatedKeys":
        write_manifest(pull, [*rows, rows[0]])
    if fault == "keysNotOfTheirPair":
        rows[0]["symbol"] = "ETHBTC"
        write_manifest(pull, rows)
    if fault == "shaDiffers":
        rows[0]["sha256"] = "0" * 64
        write_manifest(pull, rows)
    if fault == "checksumDiffers":
        beside = pull.joinpath("zips", *f"{rows[0]['key']}.CHECKSUM".split("/"))
        beside.write_text("0" * 64 + "  a.zip\n", encoding="utf-8")
    if fault == "filesNotInManifest":
        (pull / "zips" / "stray.zip").write_bytes(b"x")
    ok, detail = tf2_checks.check_files(pull, frozenset(listed))
    wrong = [name for name, value in detail.items() if isinstance(value, list) and value and name != "dailyFiles"]
    assert ok is (fault is None)
    assert wrong == ([] if fault is None else [fault])


def test_check_1_fails_without_the_checksum_file_of_a_zip_and_with_one_of_no_zip(tmp_path: Path) -> None:
    pull = write_pull(tmp_path / "pull", {("ADABTC", "2018-01"): [row("2018-01-05")]})
    key = key_of("ADABTC", "2018-01")
    beside = pull.joinpath("zips", *f"{key}.CHECKSUM".split("/"))
    beside.rename(beside.with_name("other.zip.CHECKSUM"))
    ok, detail = tf2_checks.check_files(pull, frozenset({key}))
    assert not ok
    assert detail["checksumDiffers"] == [key]
    assert detail["filesNotInManifest"] == ["data/spot/monthly/klines/ADABTC/1d/other.zip.CHECKSUM"]


# Check 2


def named_of(market: tf2_market.SpotMarket) -> dict[str, list[str]]:
    has = book.has_bar(market.panel)
    all_days = [iso_day(int(d) // DAY) for d in market.panel.days]
    return {p: [d for d, b in zip(all_days, has[:, j], strict=True) if b] for j, p in enumerate(market.panel.symbols)}


@pytest.mark.parametrize(("pairs", "expected"), [(5, True), (6, False)])
def test_check_2_allows_five_pairs_on_a_day(pairs: int, expected: bool) -> None:
    market = tf2_market.market_from_frames({p: frame(dates("2018-03-01", "2018-03-20")) for p in PAIRS[:6]})
    named = named_of(market)
    for pair in PAIRS[:pairs]:
        named[pair].append("2018-05-01")
    ok, detail = tf2_checks.check_days(market, named)
    assert ok is expected
    assert detail["mostPairsOnADay"] == pairs
    assert detail["namedWithoutBar"][0] == {"pair": "ADABTC", "date": "2018-05-01"}


@pytest.mark.parametrize(("days", "expected"), [(10, True), (11, False)])
def test_check_2_allows_ten_days_of_a_pair(days: int, expected: bool) -> None:
    market = tf2_market.market_from_frames({"ADABTC": frame(dates("2018-03-01", "2018-03-20"))})
    named = named_of(market)
    named["ADABTC"] = named["ADABTC"][days:]
    ok, detail = tf2_checks.check_days(market, named)
    assert ok is expected
    assert detail["mostDaysOfAPair"] == days and len(detail["barNotNamed"]) == days


@pytest.mark.parametrize(("rows", "expected"), [(10, True), (11, False)])
def test_check_2_allows_ten_rows_that_are_no_bar_by_erratum_5(rows: int, expected: bool) -> None:
    days = dates("2018-03-01", "2018-03-20")
    frames = {p: frame(days) for p in PAIRS[:4]}
    for n in range(rows):  # at most four pairs on a day and three days of a pair, so only their number can fail
        frames[PAIRS[n % 4]].loc[1 + 2 * (n // 4), "low"] = 0.0
    ok, detail = tf2_checks.check_days(tf2_market.market_from_frames(frames), {p: days for p in PAIRS[:4]})
    assert ok is expected
    assert detail["unusableRows"] == rows and len(detail["namedWithoutBar"]) == rows
    assert (detail["mostPairsOnADay"], detail["mostDaysOfAPair"]) == (4, 3)


def test_check_2_leaves_out_sys_and_the_late_days_only() -> None:
    market = tf2_market.market_from_frames({p: frame(["2018-07-02"]) for p in ("ADABTC", "BCNBTC", "SYSBTC")})
    named = named_of(market)
    named["SYSBTC"] += ["2018-07-03", "2018-07-04"]
    named["BCNBTC"] += ["2018-10-19"]
    assert tf2_checks.check_days(market, named)[1]["namedWithoutBar"] == []
    named["ADABTC"] += ["2018-07-03", "2018-10-19"]
    assert tf2_checks.check_days(market, named)[1]["namedWithoutBar"] == [
        {"pair": "ADABTC", "date": "2018-07-03"},
        {"pair": "ADABTC", "date": "2018-10-19"},
    ]


# Check 3


def share_market(lacking: int, last: str = "2019-12-31") -> tf2_market.SpotMarket:
    """Twenty pairs. `lacking` of them have two unusable days in 2018-05, one more has a single one."""
    days = dates("2018-01-01", last)
    frames = {}
    for j, pair in enumerate(PLAIN[:20]):
        unusable = ["2018-05-02", "2018-05-03"] if j < lacking else ["2018-05-02"] if j == lacking else []
        frames[pair] = frame(days, share=shares(days, unusable))
    return tf2_market.market_from_frames(frames)


@pytest.mark.parametrize(("lacking", "expected"), [(1, True), (2, False)])
def test_check_3_needs_95_percent_of_the_pairs_in_every_month(
    monkeypatch: pytest.MonkeyPatch, lacking: int, expected: bool
) -> None:
    monkeypatch.setattr(tf2_checks, "field9_counts", lambda pull, market: (0, 1000))
    ok, detail = tf2_checks.check_flow(None, share_market(lacking))
    assert ok is expected
    assert detail["failingMonths"] == ([] if expected else ["2018-05"])
    may = detail["months"][4]
    assert may == {"month": "2018-05", "pairsWithBars": 20, "pairsWithInput": 20 - lacking}


def test_check_3_fails_a_month_without_a_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tf2_checks, "field9_counts", lambda pull, market: (0, 1000))
    ok, detail = tf2_checks.check_flow(None, share_market(0, last="2019-11-30"))
    assert not ok and detail["failingMonths"] == ["2019-12"]


@pytest.mark.parametrize(("bad", "expected"), [(1, True), (2, False)])
def test_check_3_allows_one_row_in_a_thousand_that_does_not_confirm_field_9(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: int, expected: bool
) -> None:
    pairs = ("ADABTC", "ADXBTC")
    monkeypatch.setattr(tf2_market, "PAIRS", pairs)
    monkeypatch.setattr(tf2_checks, "MONTHS", ("2018-02",))
    days = dates("2018-01-01", iso_day(day_number("2018-01-01") + 499))
    files = {**monthly("ADABTC", days), **monthly("ADXBTC", days)}
    for n in range(bad):
        files[("ADABTC", "2018-01")][n] = row(days[n], taker_quote=1.0)
    # A daily row that the monthly row overrides does not count.
    files[("ADXBTC", "2018-01-09")] = [row("2018-01-09", taker_quote=1.0)]
    pull = pulls.open_pull(write_pull(tmp_path / "pull", files))
    ok, detail = tf2_checks.check_flow(pull, tf2_market.load_market(pull))
    assert detail["field9"] == {"notConfirming": bad, "barRows": 1000, "confirmed": expected}
    assert ok is expected


def test_check_3_counts_only_the_rows_the_loader_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tf2_market, "PAIRS", ("SYSBTC",))
    files = monthly("SYSBTC", dates("2018-07-01", "2018-07-05"))
    files[("SYSBTC", "2018-07")][2] = row("2018-07-03", taker_quote=1.0)
    pull = pulls.open_pull(write_pull(tmp_path / "pull", files))
    assert tf2_checks.field9_counts(pull, tf2_market.load_market(pull)) == (0, 3)


def test_check_3_leaves_out_a_row_that_is_no_bar_by_erratum_5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tf2_market, "PAIRS", ("ETHBTC",))
    files = monthly("ETHBTC", dates("2018-07-01", "2018-07-03"))
    wrong = row("2018-07-02", taker_quote=1.0)
    for name, line, counts in (("bar", wrong, (1, 3)), ("no-bar", wrong.replace(",980,", ",0.00000000,", 1), (0, 2))):
        files[("ETHBTC", "2018-07")][1] = line
        pull = pulls.open_pull(write_pull(tmp_path / name, files))
        assert tf2_checks.field9_counts(pull, tf2_market.load_market(pull)) == counts


# Check 4


def two_years() -> book.Panel:
    return tf2_market.market_from_frames({"ADABTC": frame(dates("2018-01-01", "2019-12-31"))}).panel


def invested_on(panel: book.Panel, days: np.ndarray, count: int) -> dict[int, np.ndarray]:
    full = np.ones(len(panel.days), dtype=np.int64)
    short = np.zeros(len(panel.days), dtype=np.int64)
    short[days[:count] - day_number("2018-01-01")] = 1
    return {1: full, 3: short}


@pytest.mark.parametrize(("count", "expected"), [(608, True), (607, False)])
def test_check_4_needs_95_percent_of_the_days_in_every_book(count: int, expected: bool) -> None:
    panel = two_years()
    days = np.arange(day_number("2018-04-01"), day_number("2019-12-31") + 1)
    assert len(days) == 640
    ok, detail = tf2_checks.check_span(panel, days, invested_on(panel, days, count))
    assert ok is expected
    assert detail["books"]["L3"]["daysInvested"] == count
    assert detail["books"]["L1"]["byMonth"]["2018-04"] == {"tranchesInvested": 30, "tranches": 210}


@pytest.mark.parametrize(("first", "expected"), [("2018-04-01", True), ("2018-04-02", False)])
def test_check_4_needs_a_start_by_april_2018(first: str, expected: bool) -> None:
    panel = two_years()
    books = books_of(np.ones((len(panel.days), 1)), start={1: 0, 30: day_number(first) - day_number("2018-01-01")})
    days = tf2_checks.judged_days(panel, books)
    assert iso_day(days[0]) == first and iso_day(days[-1]) == "2019-12-31"
    ok, _ = tf2_checks.check_span(panel, days, {1: np.ones(len(panel.days), dtype=np.int64)})
    assert ok is expected


def test_check_4_says_no_when_a_book_never_invests() -> None:
    panel = two_years()
    books = books_of(np.ones((len(panel.days), 1)), start={1: 0, 30: len(panel.days)})
    days = tf2_checks.judged_days(panel, books)
    assert len(days) == 0
    assert not tf2_checks.check_span(panel, days, {1: np.ones(len(panel.days), dtype=np.int64)})[0]


# Check 5


RANKED = ("ADABTC", "ADXBTC", "AEBTC", "AGIBTC", "CLOAKBTC", "SYSBTC")


def ranked_answer(date: str, unusable: Sequence[str], unranked: Sequence[str] = (), value: float = 0.0) -> bool:
    """Check 5 on one day, with the named pairs holding no usable taker volume on it."""
    days = dates("2018-02-07", "2019-03-05")
    frames = {}
    for pair in RANKED:
        own = [d for d in days if not (pair == "CLOAKBTC" and d > "2019-02-22")]
        frames[pair] = frame(own, share=shares(own, [date] if pair in unusable else [], value))
    market = tf2_market.market_from_frames(frames)
    rank = np.ones(market.panel.open.shape)
    for pair in unranked:
        rank[:, market.panel.symbols.index(pair)] = 31
    return tf2_checks.check_ranked(market, books_of(rank), np.array([day_number(date)]))[0]


def test_check_5_allows_three_lacking_ranked_pairs() -> None:
    three = ["ADABTC", "ADXBTC", "AEBTC"]
    assert ranked_answer("2018-03-01", three)
    assert not ranked_answer("2018-03-01", [*three, "AGIBTC"])
    assert ranked_answer("2018-03-01", [*three, "AGIBTC"], unranked=["AGIBTC"])


def test_check_5_counts_a_missing_bar() -> None:
    days = dates("2018-03-01", "2018-03-03")
    frames = {p: frame([d for d in days if d != "2018-03-02"]) for p in RANKED[:4]}
    frames["SYSBTC"] = frame(days)
    market = tf2_market.market_from_frames(frames)
    books = books_of(np.ones(market.panel.open.shape))
    ok, detail = tf2_checks.check_ranked(market, books, np.array([day_number("2018-03-02")]))
    assert not ok
    assert detail["daysAboveTheLimit"] == [{"date": "2018-03-02", "pairs": list(RANKED[:4])}]


def test_check_5_excuses_the_day_of_the_halt_sys_and_a_pair_after_its_end() -> None:
    three = ["ADABTC", "ADXBTC", "AEBTC"]
    four = [*three, "AGIBTC"]
    assert ranked_answer("2018-02-08", four)
    assert not ranked_answer("2018-02-09", four)
    assert ranked_answer("2018-02-08", four, value=1.0)
    assert not ranked_answer("2018-02-09", four, value=1.0)
    # SYS has no bar on its two days and is not counted there.
    assert ranked_answer("2018-07-03", three)
    assert not ranked_answer("2018-07-05", [*three, "SYSBTC"])
    # CLOAK has no bar after its end and is not counted there.
    assert ranked_answer("2019-02-23", three)
    assert not ranked_answer("2019-02-22", [*three, "CLOAKBTC"])


def test_check_5_does_not_excuse_a_bar_without_volume_on_the_day_of_the_halt() -> None:
    """Three pairs lack a taker volume. The fourth has a bar with a range and no volume: neither buys nor sells."""
    days = dates("2018-02-07", "2018-02-09")
    frames = {p: frame(days, share=shares(days, ["2018-02-08"], float("nan"))) for p in RANKED[:3]}
    frames["AGIBTC"] = frame(days)
    market = tf2_market.market_from_frames(frames)
    books = books_of(np.ones(market.panel.open.shape))
    halt = np.array([day_number("2018-02-08")])
    assert tf2_checks.check_ranked(market, books, halt)[0]
    frames["AGIBTC"].loc[1, ["volume", "takerBuyVolume"]] = 0.0
    market = tf2_market.market_from_frames(frames)
    ok, detail = tf2_checks.check_ranked(market, books, halt)
    assert not ok and detail["mostLackingOnADay"] == 4


@pytest.mark.parametrize(("bad", "expected"), [(1, True), (2, False)])
def test_check_5_allows_one_bar_in_a_thousand_outside_low_and_high(bad: int, expected: bool) -> None:
    days = dates("2018-01-01", iso_day(day_number("2018-01-01") + 499))
    frames = {"ADABTC": frame(days), "ADXBTC": frame(days)}
    for n in range(bad):
        frames["ADABTC"].loc[n, "close" if n else "open"] = float(PRICE)
    market = tf2_market.market_from_frames(frames)
    books = books_of(np.ones(market.panel.open.shape))
    ok, detail = tf2_checks.check_ranked(market, books, np.array([day_number("2018-03-01")]))
    assert ok is expected
    assert (detail["barsOutsideLowAndHigh"], detail["bars"]) == (bad, 1000)
    assert PRICE not in json.dumps(detail)


@pytest.mark.parametrize(("date", "expected"), [("2018-06-30", True), ("2018-07-01", False)])
def test_check_5_holds_the_judged_days_to_the_same_limit(date: str, expected: bool) -> None:
    """One bad bar in 1,000 bars. On a judged day it is one in 368, on the day before the first one it is none."""
    days = dates("2018-01-01", iso_day(day_number("2018-01-01") + 499))
    frames = {"ADABTC": frame(days), "ADXBTC": frame(days)}
    frames["ADABTC"].loc[days.index(date), "close"] = float(PRICE)
    market = tf2_market.market_from_frames(frames)
    judged = np.arange(day_number("2018-07-01"), day_number("2018-12-31") + 1)
    ok, detail = tf2_checks.check_ranked(market, books_of(np.ones(market.panel.open.shape)), judged)
    assert ok is expected
    assert (detail["barsOutsideLowAndHigh"], detail["bars"]) == (1, 1000)
    assert (detail["barsOutsideLowAndHighOnJudgedDays"], detail["barsOnJudgedDays"]) == (0 if expected else 1, 368)


# Shown beside


def test_days_without_a_bar_run_from_the_first_bar_to_the_end_of_the_pair() -> None:
    market = tf2_market.market_from_frames(
        {
            "CLOAKBTC": frame(["2019-02-20", "2019-02-22"]),
            "ETHBTC": frame(["2017-12-29", "2017-12-31", "2018-01-01"]),
            "ZRXBTC": frame(dates("2019-02-19", "2019-02-25")),
        }
    )
    listed = tf2_checks._days_without_bar(market.panel)
    assert [c for c in listed if c["pair"] == "CLOAKBTC"] == [{"pair": "CLOAKBTC", "date": "2019-02-21"}]
    tail = [c["date"] for c in listed if c["pair"] == "ZRXBTC"]
    assert tail[0] == "2019-02-26" and tail[-1] == "2019-12-31"
    assert {"pair": "ETHBTC", "date": "2017-12-30"} in listed


def test_the_sys_position_gives_side_and_weight_of_2018_07_02() -> None:
    market = tf2_market.market_from_frames({p: frame(dates("2018-07-01", "2018-07-02")) for p in ("ADABTC", "SYSBTC")})
    cells = {}
    for length, weight in ((1, 0.25), (3, -0.125), (7, 0.0)):
        W = np.zeros(market.panel.open.shape)
        W[1, 1] = weight
        cells[length] = SimpleNamespace(W=W)
    books = SimpleNamespace(cells=cells)
    assert tf2_checks._sys_position(market.panel, books) == {
        "L1": {"side": "long", "weight": 0.25},
        "L3": {"side": "short", "weight": -0.125},
        "L7": {"side": "none", "weight": 0.0},
    }
